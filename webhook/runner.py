"""
webhook/runner.py

Core pipeline for processing a single TradingView bar-close alert.

Flow per bar:
  1. Restore any open position from today's journal and try to resolve it
     with this bar's OHLC (target/stop check).
  2. Check daily limits (max trades, loss lockout).
  3. Run the DecisionEngine → RiskEngine chain.
  4. If approved: execute a bracket order via the configured broker and log it.
  5. Return a structured result dict.

Broker selection is intentionally paper-only for Hetzner deployment.
Position resolution uses PaperBroker simulated fills and never routes orders to
Tradovate (or paper simulation).
"""

from __future__ import annotations

import logging
import math
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

from config.settings import SystemConfig, load_config, options_companion_sqlite_path
from execution.broker_interface import BracketOrder, BrokerInterface
from context.bar_history import BarHistory
from context.structural_regime import (
    classify_structural_regime,
    observe_structured_range_candidates,
)
from context.live_direction import apply_live_direction
from context.signa_futures_context import build_signa_futures_context
from context.mnq_orb_reclaim_proof import (
    evaluate_mnq_orb_reclaim_proof,
    is_mnq_orb_reclaim_candidate,
    record_campaign_attempt,
)
from context.mnq_vwap_hold_proof import (
    evaluate_mnq_vwap_hold_proof,
    is_mnq_vwap_hold_candidate,
    record_campaign_attempt as record_vwap_hold_campaign_attempt,
)
from context.mnq_orb_breakout_proof import (
    evaluate_mnq_orb_breakout_proof,
    is_mnq_orb_breakout_candidate,
    record_campaign_attempt as record_orb_breakout_campaign_attempt,
)
from context.mnq_orb_breakout_inverse_paper import (
    MARKETABLE_TICKS as ORB_INVERSE_MARKETABLE_TICKS,
    evaluate as evaluate_mnq_orb_breakout_inverse,
    mirror_order as mirror_mnq_orb_breakout_order,
)
from context.mnq_entry_refresh import (
    entry_refresh_instruments,
    entry_refresh_max_detachment_r,
    entry_refresh_mode,
    entry_refresh_strategies,
    is_entry_refresh_candidate,
    observe_entry_refresh_decision,
    refresh_detached_entry,
)
from context.strategy_context_observer import append_strategy_context_observation
from execution.entry_refresh_shadow import (
    append_entry_refresh_shadow_evidence,
    close_shadow_position,
    get_pending_shadow_position,
    open_shadow_position,
    resolve_shadow_position,
)
from context.mnq_vwap_hold_early import (
    detect_early_vwap_hold,
    is_vwap_hold_early_candidate,
    vwap_hold_early_mode,
)
from execution.vwap_hold_early_shadow import (
    append_vwap_hold_early_shadow_evidence,
    close_shadow_position as close_vwap_hold_early_shadow_position,
    get_pending_shadow_position as get_pending_vwap_hold_early_shadow_position,
    open_shadow_position as open_vwap_hold_early_shadow_position,
    resolve_shadow_position as resolve_vwap_hold_early_shadow_position,
)
from execution.forward_evidence_campaign import (
    append_record as append_forward_campaign_record,
    campaign_enabled as forward_campaign_enabled,
    candidate_record as forward_candidate_record,
    outcome_record as forward_outcome_record,
    record_canonical_candidates,
    resolve_canonical_positions,
)
from context.five_min_feed import (
    arm_fifteen_min_setup,
    clear_armed_setup,
    five_min_enabled,
    is_five_min,
    record_five_min,
    recent_five_min,
    triggered_armed_setup,
)
from context.four_hr_observation import four_hr_observation_enabled
from context.one_min_trigger import (
    evaluate_armed_4hr_touch,
    is_one_min,
    one_min_enabled,
    record_one_min,
)
from context.one_min_322_observer import (
    advance_322_observer_from_five_min,
    evaluate_armed_322_touch,
    one_min_322_observer_enabled,
)
from execution.mnq_strat_evidence import process_mnq_strat_evidence
from execution.mes_trend_consolidation_break_evidence import (
    process_mes_trend_consolidation_break_evidence,
)
from execution.paper_broker import NextBarOHLC, PaperBroker
from config.futures_contracts import (
    contract_root as _contract_root,
    round_to_tick as _contract_round_to_tick,
    symbol_economics as _symbol_economics,
)
from execution.order_submission_store import (
    OrderSubmissionStore,
    SubmissionStoreError,
)
from journal.journal_logger import JournalLogger, JournalWriteError, journal_write_failed
from notifications import plain_english as _pe
from risk.risk_engine import DailyState, RiskEngine, RiskResult, TradeSetup
from strategy.confluence_scorer import score_setup as _score_setup
from strategy.stop_sizing import apply_stop_multiplier
from strategy.strat_212_122 import STRAT_122, STRAT_212
from strategy.shadow_resolver import resolve_pending_shadow_outcomes
from strategy.shadow_setups import evaluate_shadow_setups
from strategy.signal_engine import DecisionEngine
from webhook.payload import AlertPayload
from webhook.startup_gate import startup_entry_block
from execution import cross_instrument_observation as _cio
from webhook.state_builder import build_market_state
from context.wall_context import build_wall_context as _build_wall_context
from context.range_signal import (
    RangeBreakArmState as _RangeBreakArmState,
    build_range_state as _build_range_state,
    build_range_signal as _build_range_signal,
)


def _inverse_accounting_epoch_start(cfg: SystemConfig) -> Optional[datetime]:
    if getattr(cfg, "mnq_orb_breakout_inverse_mode", "observe_only") != "paper_sim":
        return None
    raw = getattr(cfg, "mnq_orb_breakout_inverse_epoch_start", None)
    if not raw:
        raise ValueError(
            "active MNQ inverse ORB lane has no accounting epoch start"
        )
    parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError(
            "active MNQ inverse ORB accounting epoch start has no UTC offset"
        )
    return parsed.astimezone(timezone.utc)

# One-shot gate so a single structural break does not re-emit a BREAK_CLOSE
# candidate every 15m bar (context/range_signal.RangeBreakArmState).
_RANGE_BREAK_ARM = _RangeBreakArmState()

logger = logging.getLogger(__name__)

# ── Contract economics ───────────────────────────────────────────────────────
# Tick size / tick value come ONLY from config/futures_contracts.py. Unknown
# roots raise (fail closed) instead of inheriting MES/MNQ economics.

# Maximum price deviation from entry before a position is considered stale
# (as a fraction of entry price). Equity index futures trade in a narrow
# daily range — a 5% move vs entry means the wrong chart/instrument is feeding
# the webhook. Commodity futures get a slightly wider 10% threshold.
_STALE_PRICE_MISMATCH_THRESHOLD: dict[str, float] = {
    "MES": 0.05,
    "ES":  0.05,
    "MNQ": 0.05,
    "NQ":  0.05,
    "MGC": 0.10,
    "MCL": 0.10,
}

def _tick_value_for(instrument: str) -> float:
    return _symbol_economics(instrument)[1]


def _tick_size_for(instrument: str) -> float:
    return _symbol_economics(instrument)[0]


def _record_candidate_audit(
    decision,
    state,
    log_dir: str,
    for_date: date,
) -> list[str]:
    """Persist every formed strategy candidate, not only the selected one."""
    rows = list(getattr(decision, "candidate_audit", []) or [])
    if not rows or not any(row.get("direction_role") for row in rows):
        return []
    try:
        from adaptive.opportunity_tracker import (
            NO_SETUP,
            QUALITY_BLOCKED,
            OpportunityCandidate,
            OpportunityStore,
        )

        store = OpportunityStore(log_dir=str(Path(log_dir) / "opportunities"))
        candidate_ids: list[str] = []
        source_bar_id = state.timestamp.isoformat()
        for row in rows:
            candidate_id = OpportunityCandidate.make_id(
                state.instrument,
                source_bar_id,
                str(row.get("strategy") or "unknown"),
                str(row.get("direction") or "unknown"),
            )
            if row.get("selected"):
                candidate_ids.append(candidate_id)
            reject_code = row.get("reject_code")
            candidate = OpportunityCandidate(
                candidate_id=candidate_id,
                source_bar_id=source_bar_id,
                detected_at=state.timestamp.isoformat(),
                instrument=state.instrument,
                session=state.session,
                timeframe=str(getattr(state.ohlc, "timeframe", "15")),
                strategy=str(row.get("strategy") or "unknown"),
                direction=str(row.get("direction") or ""),
                entry=float(row.get("entry")),
                stop=float(row.get("stop")),
                target=float(row.get("target")),
                failed_gates=[reject_code] if reject_code else [],
                market_condition=decision.market_condition,
                block_type=QUALITY_BLOCKED if reject_code else NO_SETUP,
                snapshots={"decision": decision.decision},
                expires_at=(state.timestamp + timedelta(hours=8)).isoformat(),
                direction_role=row.get("direction_role"),
                htf_primary_direction=row.get("htf_primary_direction"),
                daily_direction=row.get("daily_direction"),
                four_hour_direction=row.get("four_hour_direction"),
                direction_reason=row.get("direction_reason"),
                selected=bool(row.get("selected")),
                attempted=bool(row.get("attempted")),
                fallback_attempt=bool(row.get("fallback_attempt")),
                reject_code=reject_code,
                reject_reason=row.get("reject_reason"),
            )
            store.record_candidate(candidate, for_date=for_date)
        return candidate_ids
    except Exception:
        logger.warning("opportunity candidate audit write failed", exc_info=True)
        return []


def _record_candidate_lifecycle(
    candidate_ids: list[str],
    log_dir: str,
    for_date: date,
    stage: str,
    **fields,
) -> None:
    if not candidate_ids:
        return
    try:
        from adaptive.opportunity_tracker import OpportunityStore

        store = OpportunityStore(log_dir=str(Path(log_dir) / "opportunities"))
        for candidate_id in candidate_ids:
            store.record_lifecycle(
                candidate_id, stage, for_date=for_date, **fields
            )
    except Exception:
        logger.warning("opportunity lifecycle write failed", exc_info=True)


def _resolve_pending_opportunities(
    state,
    log_dir: str,
    for_date: date,
) -> None:
    """Resolve earlier same-day candidates from causal future bars."""
    try:
        from adaptive.opportunity_tracker import (
            OpportunityCandidate,
            OpportunityStore,
            resolve_outcome,
        )

        store = OpportunityStore(log_dir=str(Path(log_dir) / "opportunities"))
        rows = store.read_day(for_date)
        resolved_ids = {
            row.get("candidate_id")
            for row in rows
            if row.get("_type") == "outcome"
        }
        bars = BarHistory(log_dir=log_dir).recent(
            state.instrument, 500, for_date=for_date
        )
        for row in rows:
            if row.get("_type") != "candidate":
                continue
            if row.get("instrument") != state.instrument:
                continue
            if row.get("candidate_id") in resolved_ids:
                continue
            candidate = OpportunityCandidate.from_dict(row)
            future = [
                bar
                for bar in bars
                if str(bar.get("ts") or "") > candidate.detected_at
            ]
            if not future:
                continue
            outcome = resolve_outcome(candidate, future)
            expired = False
            if candidate.expires_at:
                expires = datetime.fromisoformat(
                    candidate.expires_at.replace("Z", "+00:00")
                )
                expired = state.timestamp >= expires
            if outcome.result in {"TARGET_HIT", "STOP_HIT"} or expired:
                store.record_outcome(outcome, for_date=for_date)
    except Exception:
        logger.warning("opportunity resolution failed", exc_info=True)


def _paper_broker(starting_balance: float, cfg: Optional[SystemConfig]) -> PaperBroker:
    """PaperBroker wired with the configured fill-realism settings."""
    return PaperBroker(
        starting_balance=starting_balance,
        slippage_ticks=float(getattr(cfg, "fill_slippage_ticks", 0.0) or 0.0),
        pessimistic_both_hit=bool(getattr(cfg, "fill_pessimistic_both_hit", False)),
        breakeven_at_1r=bool(getattr(cfg, "breakeven_at_1r", False)),
        runner_mode=bool(getattr(cfg, "runner_mode", False)),
        runner_activation_r=float(getattr(cfg, "runner_activation_r", 1.0) or 1.0),
        runner_trail_r=float(getattr(cfg, "runner_trail_r", 0.5) or 0.5),
        entry_fill_model=str(getattr(cfg, "entry_fill_model", "market") or "market"),
        entry_tolerance_ticks_by_root=dict(
            getattr(cfg, "entry_tolerance_ticks_by_root", {}) or {}
        ),
    )


def _make_broker(
    starting_balance: float = 1500.0, cfg: Optional[SystemConfig] = None
) -> BrokerInterface:
    """Return the configured broker.

    BROKER env var controls selection:
      - "tradovate" → TradovateBroker (demo/live per TRADOVATE_ENV)
      - anything else (default) → PaperBroker (local simulation)

    LIVE_TRADING_ENABLED must never be set to true — the LiveTradingBlockedError
    guard in RiskEngine will raise at startup if it is.
    """
    broker_type = os.getenv("BROKER", "paper").strip().lower()
    if broker_type == "tradovate":
        from execution.tradovate_broker import TradovateBroker, TradovateConfig
        config = TradovateConfig.from_env()
        logger.info("Using TradovateBroker (env=%s)", config.env)
        return TradovateBroker(config=config)
    return _paper_broker(starting_balance, cfg)


# Tick size per instrument root — used to align entry/stop/target to valid broker
# prices. A non-tick price (e.g. 30342.1613) is rejected or silently re-rounded by
# Tradovate, which also breaks exit reconciliation against the bracket prices.
def _round_to_tick(price: Optional[float], instrument: str) -> Optional[float]:
    if price is None:
        return None
    return _contract_round_to_tick(price, instrument)


def _candidate_snapshot(
    *,
    setup,
    instrument: str,
    session: Optional[str],
    timeframe,
    reject_code: Optional[str],
    reject_reason: Optional[str],
    blocking_gate: Optional[str],
    contracts: Optional[int] = None,
    entry: Optional[float] = None,
    stop: Optional[float] = None,
    target: Optional[float] = None,
    event_id: Optional[str] = None,
) -> dict:
    """Return an audit-only snapshot of a rejected would-be trade.

    The snapshot is derived only after a decision or risk gate has rejected the
    setup. It is never queued, retried, or routed to a broker.
    """
    candidate_entry = entry if entry is not None else getattr(setup, "entry", None)
    candidate_stop = stop if stop is not None else getattr(setup, "stop", None)
    candidate_target = target if target is not None else getattr(setup, "target", None)
    snapshot = {
        "symbol": instrument,
        "direction": getattr(setup, "direction", None),
        "strategy": getattr(setup, "strategy", None),
        "entry": candidate_entry,
        "stop": candidate_stop,
        "target": candidate_target,
        "contracts": contracts,
        "timeframe": timeframe,
        "session": session,
        "rr": getattr(setup, "rr_ratio", None),
        "reject_code": reject_code,
        "reject_reason": reject_reason,
        "blocking_gate": blocking_gate,
        "no_trade_taken": True,
    }
    snapshot["missing_fields"] = [
        key
        for key in ("symbol", "direction", "strategy", "entry", "stop", "target", "session")
        if snapshot.get(key) in (None, "")
    ]
    if event_id:
        snapshot["event_id"] = event_id
    for key in (
        "direction_role",
        "htf_primary_direction",
        "daily_direction",
        "four_hour_direction",
        "direction_reason",
    ):
        value = getattr(setup, key, None)
        if value is not None:
            snapshot[key] = value
    return snapshot


def _startup_execution_block():
    """BLOCKED_RECONCILE_REQUIRED when startup reconciliation did not clear.

    Deleting this call in ``process_alert`` lets a bar through after an
    unresolved startup result. The startup latch is the authority for that
    process; the store check below it is the later-bar check.
    """
    block = startup_entry_block()
    if not block:
        return None
    return {
        "code": "BLOCKED_RECONCILE_REQUIRED",
        "reason": "Unresolved broker submission; new entries are blocked until reconciliation.",
        **block,
    }


def process_alert(
    payload: AlertPayload,
    config: Optional[SystemConfig] = None,
    log_dir: str = "logs",
    for_date: Optional[date] = None,
) -> dict:
    """
    Run one bar-close alert through the paper-trading pipeline.

    Args:
        payload:  Validated AlertPayload from the webhook endpoint.
        config:   SystemConfig (loaded from risk_rules.yaml if not provided).
        log_dir:  Journal directory.
        for_date: Override date for testing; defaults to date.today().

    Returns:
        A dict with keys:
            timestamp, instrument, session,
            resolution  (WIN | LOSS | None),
            decision    (TRADE | NO_TRADE | BLOCKED_* | RISK_REJECTED),
            risk        ({result, failed_rule, reason} | None),
            fill        ({status, instrument, direction, entry, stop, target,
                          strategy} | None),
    """
    cfg = config or load_config()
    five_min_trigger = None
    five_min_trigger_payload = None
    four_hr_five_min = False
    one_min_322_observer_event = None
    one_min_322_observer_error = None

    # ── Hard boundary: collection-only roots never enter this pipeline ────────
    # webhook/app.py routes M2K/MGC/MCL/MBT to the observation transport, so
    # this is a structural backstop for any other caller. Nothing below this
    # line (journal, daily state, DecisionEngine, RiskEngine, broker) runs.
    if _cio.is_collection_only(payload.ticker):
        return {
            "timestamp": payload.timestamp,
            "instrument": _cio.contract_root(payload.ticker),
            "session": getattr(payload, "session", None),
            "resolution": None,
            "decision": _cio.DECISION_OBSERVATION_ONLY,
            "reason": "collection-only root: never enters the execution path (use webhook.observation_transport)",
            "risk": None,
            "fill": None,
            "context": None,
            "regime": None,
            "gex_status": None,
            "signa_status": None,
            "failed_gates": [],
            "confidence_score": None,
            "event_id": getattr(payload, "event_id", None),
            "execution_reachable": False,
        }

    # In paper mode we SIMULATE entry + resolution locally via PaperBroker
    # (next-bar OHLC), regardless of the BROKER env var. BROKER=tradovate is kept
    # for live price quotes and eventual live trading, but routing automated paper
    # fills through the Tradovate demo broker means resolve_position() has no
    # surviving order IDs across webhook calls and never closes the position —
    # the trade stays open forever. paper_mode → simulate is the correct,
    # self-contained behavior (and what the $1,500 paper balance + fill model
    # were built for). Default True so a missing flag fails safe (never live).
    simulate = bool(getattr(cfg, "paper_mode", True))

    # ── Isolated MES 1-2-2 forward-paper evidence lane ────────────────────────
    # Additive observer, in its OWN error boundary, running BEFORE the real
    # book's own gates because MES is deliberately parked in the shipped
    # `instruments.allowed` and would otherwise return NO_TRADE above every
    # point this could be hooked. The lane re-evaluates the alert on its own
    # isolated config copy (PaperBroker forced, `strat_122` the only enabled
    # concept), writes only to its own journal root, and can neither reach an
    # external broker nor mutate anything the real book reads. Inactive by
    # default; `mes_122_paper_lane.observe_alert` returns None on every
    # non-lane path, including the lane's own re-entrant call.
    try:
        from context import mes_122_paper_lane as _mes122

        _mes_122_audit = _mes122.observe_alert(
            payload, cfg=cfg, log_dir=log_dir, for_date=for_date
        )
        if _mes_122_audit is not None:
            logger.info(
                "mes_122 paper lane: %s (ledger %s)",
                _mes_122_audit.get("lane_result"),
                (_mes_122_audit.get("ledger_status") or {}).get("realistic_balance"),
            )
    except Exception as _exc:  # never let an evidence lane break the real book
        logger.warning("mes_122 paper lane hook skipped: %s", _exc)

    # ── Step 0: Data-quality gate ─────────────────────────────────────────────
    quality_error = _check_payload_quality(payload, cfg)
    if quality_error:
        today = for_date or date.today()
        journal = JournalLogger(log_dir=log_dir)
        journal.log_decision(
            {
                "ts": _safe_bar_ts(payload),
                "instrument": payload.ticker,
                "session": payload.session,
                "decision": "BLOCKED_DATA_QUALITY",
                "reason": quality_error,
                "market_condition": payload.market_condition,
                "setup": None,
                "failed_gates": [quality_error],
                "received_timeframe": payload.timeframe,
                "timeframe_minutes": _bar_timeframe_minutes(payload, cfg),
                "event_id": getattr(payload, "event_id", None),
            },
            None,
            for_date=today,
        )
        return {
            "timestamp": payload.timestamp,
            "instrument": payload.ticker,
            "session": None,
            "resolution": None,
            "decision": "BLOCKED_DATA_QUALITY",
            "risk": None,
            "fill": None,
            "context": None,
            "regime": None,
            "gex_status": None,
            "signa_status": None,
            "failed_gates": [quality_error],
            "confidence_score": None,
            "event_id": getattr(payload, "event_id", None),
        }

    # ── Step 0a0: isolated 1-minute armed-trigger evidence lane ───────────────
    # Default OFF. A 1m alert can observe only an already-published observation
    # snapshot: the isolated MNQ 4HR observation file when its own flag is on,
    # and the isolated MNQ 3-2-2 observer state when its flag is on. It returns
    # before DecisionEngine, RiskEngine, and all broker paths, so 1m cannot
    # discover, authorize, or execute a trade. Executable enabled_concepts are
    # not consulted.
    if one_min_enabled() and is_one_min(payload.timeframe):
        one_min_event = None
        one_min_error = None
        one_min_recorded = False
        try:
            record_one_min(payload, log_dir, for_date=for_date)
            one_min_recorded = True
            if four_hr_observation_enabled():
                one_min_event = evaluate_armed_4hr_touch(
                    payload, log_dir, for_date=for_date
                )
        except Exception as _exc:  # evidence ingestion must never break webhook
            logger.warning("1m trigger lane skipped: %s", _exc)
            one_min_error = str(_exc)

        if one_min_recorded and one_min_322_observer_enabled():
            try:
                one_min_322_observer_event = evaluate_armed_322_touch(
                    payload, log_dir, for_date=for_date
                )
            except Exception as _exc:  # observer must never break 1m ingestion
                logger.warning("1m 3-2-2 observer skipped: %s", _exc)
                one_min_322_observer_error = str(_exc)

        return {
            "timestamp": payload.timestamp,
            "instrument": _contract_root(payload.ticker) or payload.ticker,
            "session": payload.session,
            "resolution": None,
            "decision": "ONE_MIN_CONTEXT",
            "risk": None,
            "fill": None,
            "context": None,
            "regime": None,
            "gex_status": None,
            "signa_status": None,
            "failed_gates": [],
            "confidence_score": None,
            "event_id": getattr(payload, "event_id", None),
            "one_min_trigger": one_min_event,
            "one_min_error": one_min_error,
            "one_min_322_observer": one_min_322_observer_event,
            "one_min_322_observer_error": one_min_322_observer_error,
            "execution_reachable": False,
        }

    # ── Step 0a: 5-minute entry feed ──────────────────────────────────────────
    # When FIVE_MIN_FEED_ENABLED, a 5M alert is NOT a misconfigured 15M bar — it
    # is entry-timing context. Store it on its own lane. The legacy retest path
    # may trigger only an exact bracket armed by an authoritative 15M decision.
    # Separately, the optional 3-2-2 observer may classify the completed
    # 7/8/9AM setup with the canonical pure state machine, but writes only to
    # isolated tf1m evidence state and never enters the executable pipeline.
    # Default OFF → 5M falls through to the timeframe guard exactly as before.
    if five_min_enabled() and is_five_min(payload.timeframe):
        five_min_trigger_payload = payload
        five_min_recorded = False
        try:
            record_five_min(payload, log_dir, for_date=for_date)
            five_min_recorded = True
            five_min_trigger = triggered_armed_setup(payload, log_dir, for_date)
        except Exception as _exc:  # ingestion must never break alert handling
            logger.warning("5m feed: record skipped: %s", _exc)
            five_min_trigger = None

        if five_min_recorded and one_min_322_observer_enabled():
            try:
                one_min_322_observer_event = advance_322_observer_from_five_min(
                    five_min_trigger_payload, log_dir, for_date=for_date
                )
            except Exception as _exc:  # observer must never break 5m ingestion
                logger.warning("5m 3-2-2 observer skipped: %s", _exc)
                one_min_322_observer_error = str(_exc)
        if five_min_trigger:
            try:
                payload = AlertPayload(**five_min_trigger["payload"])
            except Exception as _exc:
                logger.warning("5m feed: invalid armed 15m payload: %s", _exc)
                five_min_trigger = None
        # ── vwap_hold early-signal shadow lane (upstream-timing fix) ──────────
        # Detection: does THIS SAME 5-minute alert, run through the real
        # decision pipeline in isolation (context.mnq_vwap_hold_early), produce
        # a qualifying vwap_hold TRADE 10-14 minutes before the corresponding
        # 15-minute bar would close? Independent of the retest mechanism above
        # — runs regardless of whether five_min_trigger fired. No risk engine,
        # no broker, never touches `result`/`five_min_trigger`/the main
        # decision or journal. Fail-soft: never breaks the 5-minute lane.
        if is_vwap_hold_early_candidate(
            five_min_trigger_payload.ticker, five_min_trigger_payload.timeframe, cfg
        ):
            try:
                _vhe_today = for_date or date.today()
                _vhe_state = build_market_state(five_min_trigger_payload)
                _vhe_daily = JournalLogger(log_dir=log_dir).get_daily_state(_vhe_today)
                vwap_hold_early_audit = detect_early_vwap_hold(_vhe_state, _vhe_daily, cfg)
                if vwap_hold_early_audit is not None:
                    append_vwap_hold_early_shadow_evidence(
                        log_dir,
                        {
                            "kind": "detection",
                            "mode": vwap_hold_early_mode(cfg),
                            "ts": _vhe_state.timestamp.isoformat(),
                            **vwap_hold_early_audit,
                        },
                    )
                    if (
                        vwap_hold_early_audit.get("signal_detected")
                        and vwap_hold_early_mode(cfg) == "shadow"
                    ):
                        _vhe_campaign_record = None
                        if forward_campaign_enabled():
                            _vhe_campaign_record = forward_candidate_record(
                                strategy="vwap_hold",
                                variant="modified",
                                direction=vwap_hold_early_audit["direction"],
                                signal_timestamp=_vhe_state.timestamp.isoformat(),
                                source_timeframe="5m",
                                session=_vhe_state.session,
                                regime=vwap_hold_early_audit.get("regime"),
                                market_condition=vwap_hold_early_audit.get("market_condition"),
                                original_entry=vwap_hold_early_audit["entry"],
                                original_stop=vwap_hold_early_audit["stop"],
                                original_target=vwap_hold_early_audit["target"],
                                modified_entry=vwap_hold_early_audit["entry"],
                                modified_stop=vwap_hold_early_audit["stop"],
                                modified_target=vwap_hold_early_audit["target"],
                                entry_policy="confirmed_5m_close",
                                exit_policy="runner_1R_0.5R",
                                fillable_state="FILLED",
                                hypothetical_fill_price=vwap_hold_early_audit["entry"],
                            )
                        _vhe_opened = open_vwap_hold_early_shadow_position(
                            log_dir,
                            direction=vwap_hold_early_audit["direction"],
                            entry=vwap_hold_early_audit["entry"],
                            stop=vwap_hold_early_audit["stop"],
                            target=vwap_hold_early_audit["target"],
                            entry_ts=_vhe_state.timestamp.isoformat(),
                            rr_ratio=vwap_hold_early_audit.get("rr_ratio"),
                            campaign_record=_vhe_campaign_record,
                        )
                        if _vhe_opened and _vhe_campaign_record is not None:
                            append_forward_campaign_record(log_dir, _vhe_campaign_record)
            except Exception:
                logger.debug("vwap_hold early-signal detection skipped", exc_info=True)

        # Resolution: walk any pending shadow position forward against every
        # 5-minute bar since its entry. Independent of detection above — runs
        # on every 5-minute bar so a position opened earlier keeps resolving.
        if vwap_hold_early_mode(cfg) == "shadow":
            try:
                _vhe_position = get_pending_vwap_hold_early_shadow_position(log_dir)
                if _vhe_position is not None:
                    _vhe_entry_ts = str(_vhe_position.get("entry_ts") or "")
                    _vhe_bars = [
                        b for b in recent_five_min("MNQ", log_dir, 500, for_date=for_date)
                        if str(b.get("ts") or "") > _vhe_entry_ts
                    ]
                    _vhe_outcome = resolve_vwap_hold_early_shadow_position(
                        _vhe_position,
                        _vhe_bars,
                        activation_r=float(os.getenv("RUNNER_ACTIVATION_R", "1.0") or 1.0),
                        trail_r=float(os.getenv("RUNNER_TRAIL_R", "0.5") or 0.5),
                    )
                    if _vhe_outcome is not None:
                        append_vwap_hold_early_shadow_evidence(
                            log_dir,
                            {"kind": "resolution", "position": _vhe_position, **_vhe_outcome},
                        )
                        if _vhe_position.get("campaign_record"):
                            append_forward_campaign_record(
                                log_dir,
                                forward_outcome_record(_vhe_position, _vhe_outcome),
                            )
                        close_vwap_hold_early_shadow_position(log_dir)
            except Exception:
                logger.debug("vwap_hold early-signal resolution skipped", exc_info=True)

        if not five_min_trigger and (
            "strat_4hr_retrigger" in cfg.enabled_concepts
            or "strat_322_first_live" in cfg.enabled_concepts
        ):
            # Unlike legacy concepts, the resolved 4HR Re-Trigger and 3-2-2
            # First Live setups are established and triggered by the
            # authoritative 5-minute stream itself (see signal_engine.py's
            # _FIVE_MINUTE_NATIVE_STRATEGIES).
            four_hr_five_min = True

        if not five_min_trigger and not four_hr_five_min:
            return {
                "timestamp": five_min_trigger_payload.timestamp,
                "instrument": five_min_trigger_payload.ticker,
                "session": five_min_trigger_payload.session,
                "resolution": None,
                "decision": "FIVE_MIN_CONTEXT",
                "risk": None,
                "fill": None,
                "context": None,
                "regime": None,
                "gex_status": None,
                "signa_status": None,
                "failed_gates": [],
                "confidence_score": None,
                "event_id": getattr(five_min_trigger_payload, "event_id", None),
                "one_min_322_observer": one_min_322_observer_event,
                "one_min_322_observer_error": one_min_322_observer_error,
                "execution_reachable": False,
            }

    # ── Step 0b: Timeframe guard (CONFIG_BLOCKED / TIMEFRAME_MISMATCH) ─────────
    # The strategy is tuned and replay-validated on 15m. A webhook arriving on
    # any other timeframe (e.g. 5m) is a MISCONFIGURED ALERT, not a tradeable
    # bar — its trend reads SIDEWAYS/WEAK and every setup gets silently filtered.
    # Reject it as a config error and journal it under a distinct category so it
    # is NEVER counted or evaluated as a normal NO_TRADE. The dashboard reads
    # these entries to raise the "LIVE ALERT MISCONFIGURED" banner.
    tf_mismatch = None if four_hr_five_min else _check_timeframe(payload, cfg)
    if tf_mismatch:
        today = for_date or date.today()
        journal = JournalLogger(log_dir=log_dir)
        journal.log_decision(
            {
                "ts": _safe_bar_ts(payload),
                "instrument": payload.ticker,
                "session": payload.session,
                "decision": "CONFIG_BLOCKED",
                "config_block": "TIMEFRAME_MISMATCH",
                "reason": tf_mismatch["reason"],
                "expected_timeframe": tf_mismatch["expected"],
                "received_timeframe": tf_mismatch["received"],
                "timeframe_minutes": _bar_timeframe_minutes(payload, cfg),
                "event_id": getattr(payload, "event_id", None),
            },
            None,
            for_date=today,
        )
        return {
            "timestamp": payload.timestamp,
            "instrument": payload.ticker,
            "session": payload.session,
            "resolution": None,
            "decision": "CONFIG_BLOCKED",
            "config_block": "TIMEFRAME_MISMATCH",
            "expected_timeframe": tf_mismatch["expected"],
            "received_timeframe": tf_mismatch["received"],
            "risk": None,
            "fill": None,
            "context": None,
            "regime": None,
            "gex_status": None,
            "signa_status": None,
            "failed_gates": [tf_mismatch["reason"]],
            "confidence_score": None,
            "event_id": getattr(payload, "event_id", None),
        }

    _maybe_enrich_payload_with_signa(payload, cfg)
    state = build_market_state(payload)
    if five_min_trigger and five_min_trigger_payload:
        # Keep strategy authority/context from the validated 15M payload, but
        # execute and journal against the CURRENT 5M bar's timestamp and prices.
        # Otherwise risk/confluence would see the stale 15M close while an order
        # is being sent from a later 5M retest.
        _trigger_state = build_market_state(five_min_trigger_payload)
        state.timestamp = _trigger_state.timestamp
        state.session = _trigger_state.session
        state.ohlc = _trigger_state.ohlc
    if four_hr_five_min:
        state.canonical_4hr_only = True
        state.bar_history_5m = recent_five_min(
            state.instrument,
            log_dir,
            3000,
            for_date=for_date,
            lookback_days=10,
        )

    # ── Rolling bar history (Phase 3): continuous price record + gap detection ──
    # Record EVERY ingested bar (traded or not) so regime can be judged over a
    # window and ingestion gaps are visible. Fail-soft: a history hiccup must
    # never affect ingestion, the decision, or risk.
    bar_gap = None
    recent_bars: list[dict] = []
    structural_bars: list[dict] = []
    if not five_min_trigger and not four_hr_five_min:
        try:
            bar_hist = BarHistory(log_dir=log_dir)
            tf_min = _bar_timeframe_minutes(payload, cfg)
            # Reference date for gap/window reads. Defaults to today (live behavior);
            # an explicit for_date (replay/tests) anchors reads to the bar's own day so
            # they don't depend on wall-clock now.
            bar_gap = bar_hist.detect_gap(
                state.instrument, payload.timestamp, tf_min, for_date=for_date
            )
            bar_hist.record(
                state.instrument,
                ts=payload.timestamp,
                open=state.ohlc.open,
                high=state.ohlc.high,
                low=state.ohlc.low,
                close=state.ohlc.close,
                volume=state.volume.current_bar if state.volume else None,
                timeframe=state.ohlc.timeframe,
                source_ticker=payload.ticker,
                contract_hint=payload.contract_hint,
            )
            _observe_alert_contract_identity(payload, state.instrument, log_dir)
            # Window regime: include this just-recorded bar in the lookback.
            state.window_direction = BarHistory.window_direction(
                bar_hist.recent(state.instrument, 6, for_date=for_date)
            )
            recent_bars = bar_hist.recent(state.instrument, 8, for_date=for_date)
            structural_bars = bar_hist.recent(state.instrument, 64, for_date=for_date)
            if getattr(cfg, "htf_direction_mode", "off") == "prioritize":
                _resolve_pending_opportunities(
                    state, log_dir, for_date or date.today()
                )
        except Exception:  # noqa: BLE001 — fail-soft, never break ingestion
            logger.warning("bar history update failed", exc_info=True)

    # Shared MES/MNQ structural regime — observation only.  The result is
    # additive journal evidence and has no authority over decision/risk/routing.
    try:
        if state.instrument in {"MES", "MNQ"}:
            structural = classify_structural_regime(
                structural_bars, instrument=state.instrument
            )
            state.structural_regime = structural.to_dict(
                current_market_condition=state.market_condition
            )
            state.structural_range_candidates = observe_structured_range_candidates(
                structural, structural_bars, instrument=state.instrument
            )
    except Exception:  # noqa: BLE001 — evidence must never affect ingestion
        logger.warning("structural regime observation failed", exc_info=True)
        state.structural_regime = None
        state.structural_range_candidates = []

    # Premarket location context — observation only (operator 2026-07-16).
    # Supply/demand + key-level location evidence journaled beside every
    # candidate; has no authority over decision/risk/routing.
    try:
        if state.instrument in {"MES", "MNQ"} and not five_min_trigger:
            from context.location_context import (
                build_location_context,
                read_other_instrument_regime,
            )
            _loc_bars = BarHistory(log_dir=log_dir).recent(
                state.instrument, 960, for_date=for_date, lookback_days=14
            )
            state.location_context = build_location_context(
                bars15=_loc_bars,
                price=float(state.ohlc.close),
                now=state.timestamp,
                market_condition=state.market_condition,
                other_regime=read_other_instrument_regime(
                    log_dir, state.instrument, state.timestamp,
                    for_date=for_date,
                ),
            )
    except Exception:  # noqa: BLE001 — evidence must never affect ingestion
        logger.warning("location context observation failed", exc_info=True)
        state.location_context = None

    # ── Live HTF direction (opt-in): compute daily/4H from price, not labels ──
    # The payload's higher-TF labels come from completed bars and lag turns
    # (2026-07-02: UP labels through a full-afternoon FULL_SHORT selloff kept
    # gate_direction LONG on every bar). With htf_direction_source=live the two
    # direction fields are always live-computed; on any failure they are
    # cleared to None (source unavailable) — never left holding a stale payload
    # label the operator believes was replaced. Runs for the 5m-trigger path
    # too so execution bars are judged with the same direction source.
    if getattr(cfg, "htf_direction_source", "payload") == "live":
        try:
            _dir_bars = BarHistory(log_dir=log_dir).recent(
                state.instrument, 40, for_date=for_date
            )
            apply_live_direction(state, _dir_bars)
        except Exception:  # noqa: BLE001 — ingestion survives; direction fails closed
            logger.warning("live direction computation failed", exc_info=True)
            if state.htf is not None:
                state.htf.daily_direction = None
                state.htf.four_hour_direction = None
                state.htf.direction_source = "live"

    # ── Range observation (journal-only, no effect on decisions) ──────────────
    # Wall context + range state/signal, mirroring the GEX observe pattern: we
    # measure whether range structure predicts our outcomes BEFORE letting it
    # gate anything. Disabled by default (range_observe_enabled); fail-soft —
    # a build hiccup must never affect ingestion, the decision, or risk.
    _wall_ctx_dict: dict = {}
    _range_state_dict: dict = {}
    _range_signal_dict: dict = {}
    if getattr(cfg, "range_observe_enabled", False):
        try:
            _wall_ctx = _build_wall_context(
                state, zone_state=getattr(payload, "zone_state", None)
            )
            _wall_ctx_dict = _wall_ctx.to_dict()
            _orb_status = str(getattr(getattr(state, "orb", None), "status", None) or "")
            _range_state = _build_range_state(
                _wall_ctx, state.market_condition or "", orb_status=_orb_status
            )
            _range_state_dict = _range_state.to_dict()
            _range_signal = _RANGE_BREAK_ARM.apply(
                state.instrument, _build_range_signal(_range_state, _wall_ctx)
            )
            _range_signal_dict = _range_signal.to_dict()
        except Exception:  # noqa: BLE001 — fail-soft, never break ingestion
            logger.debug("wall_context/range_signal build failed", exc_info=True)

    journal = JournalLogger(log_dir=log_dir)
    today = for_date or date.today()
    daily_state = journal.get_daily_state(today)
    open_position_date = today
    open_pos = journal.get_open_position(today) if daily_state.has_open_position else None
    if open_pos is None:
        # Walk back up to 7 calendar days so Friday→Monday carry works across weekends.
        for days_back in range(1, 8):
            candidate = today - timedelta(days=days_back)
            candidate_state = journal.get_daily_state(candidate)
            if candidate_state.has_open_position:
                open_pos = journal.get_open_position(candidate)
                open_position_date = candidate
                daily_state.has_open_position = True
                break

    # A clean inverse-ORB paper epoch owns its risk counters from the declared
    # boundary forward. Keep the global open-position result authoritative so
    # an older position can never be hidden by the accounting isolation.
    _inverse_epoch_start = _inverse_accounting_epoch_start(cfg)
    if _inverse_epoch_start is not None:
        _global_has_open_position = daily_state.has_open_position
        daily_state = journal.get_daily_state_since(_inverse_epoch_start, today)
        daily_state.has_open_position = _global_has_open_position

    result: dict = {
        "timestamp": (
            five_min_trigger_payload.timestamp if five_min_trigger_payload else payload.timestamp
        ),
        "instrument": state.instrument,
        "session": state.session,
        "resolution": None,
        "decision": None,
        "risk": None,
        "fill": None,
        "context": _market_state_context(state),
        "regime": None,
        "gex_status": None,
        "signa_status": None,
        "failed_gates": [],
        "confidence_score": None,
        "bar_gap": bar_gap,
        "window_direction": state.window_direction,
        "event_id": getattr(payload, "event_id", None),
    }
    context_observation_written = False

    def _observe_strategy_context_once(decision_snapshot) -> None:
        """Write at most one observe-only context row for an accepted 15m bar.

        Capacity and open-position checks intentionally run before the strategy
        engine, but those downstream controls must not erase otherwise-valid
        context evidence.  Keep this helper side-effect-free with respect to
        decisions, risk, and execution; failures remain fail-soft.
        """
        nonlocal context_observation_written
        if (
            context_observation_written
            or five_min_trigger
            or state.instrument not in {"MNQ", "MES"}
        ):
            return
        try:
            observation = append_strategy_context_observation(
                log_dir=log_dir,
                state=state,
                decision=decision_snapshot,
                recent_bars=recent_bars,
                for_date=for_date,
            )
            if observation is not None:
                context_observation_written = True
                result["strategy_context_observation"] = {
                    "observation_only": True,
                    "gate_authoritative": False,
                    "path": "strategy_context_observations.jsonl",
                }
        except Exception:  # noqa: BLE001 - observation must never affect trading
            logger.warning("strategy context observation failed", exc_info=True)

    def _capacity_observation(decision_code: str, reason: str):
        return SimpleNamespace(
            decision=decision_code,
            reason=reason,
            failed_gates=[decision_code],
            setup=None,
            candidate_audit=[],
        )

    # Shadow setups: audit-only observation of fade/reclaim/range opportunities
    # the live strategy does NOT trade. Read-only — never places an order; just
    # surfaced on `result` + journal for offline study. Fail-soft.
    try:
        shadow_candidates = [
            c.to_dict() for c in evaluate_shadow_setups(state, recent_bars, cfg)
        ]
    except Exception:
        shadow_candidates = []
    if shadow_candidates:
        result["shadow_candidates"] = shadow_candidates

    bar_ts = state.timestamp.isoformat()
    # The bar whose OWN timestamp/timeframe state.timestamp actually reflects:
    # the 5m retest-trigger payload when one fired (state.timestamp was
    # overridden to it above), otherwise the alert `payload` itself -- which
    # is the raw 5m bar in the four_hr_five_min case (payload is never
    # reassigned on that path) and the ordinary alert otherwise. Never the
    # possibly-reassigned `payload` when a retest trigger fired, since that
    # would wrongly tag a 5-minute bar's claim as the original armed 15m
    # timeframe.
    _claim_timeframe_source = (
        five_min_trigger_payload if (five_min_trigger and five_min_trigger_payload) else payload
    )
    bar_timeframe_minutes = _bar_timeframe_minutes(_claim_timeframe_source, cfg)
    if not journal.claim_bar(
        instrument=state.instrument,
        bar_ts=bar_ts,
        for_date=today,
        timeframe_minutes=bar_timeframe_minutes,
    ):
        result["decision"] = "BLOCKED_DUPLICATE_BAR"
        result["failed_gates"] = [f"Duplicate bar already processed: {state.instrument} {bar_ts}"]
        return result

    # Cross-instrument observation campaign (MNQ/MES leg). Runs HERE — after the
    # bar claim, BEFORE the max-trades / loss-lockout / open-position early
    # returns below — so trading state can never suppress observation state.
    # Separate campaign + state file; never touches forward_ab_2026_08_v1.
    if _cio.campaign_enabled() and not five_min_trigger and _cio.is_observation_instrument(state.instrument):
        try:
            _cio_hist = BarHistory(log_dir=log_dir).recent(state.instrument, 500, for_date=today, lookback_days=1)
            _cio_resolved = _cio.resolve_pending(
                log_dir, instrument=state.instrument, bars=_cio_hist, current_bar_ts=bar_ts, for_date=today,
            )
            _cio_summary = _cio.observe_bar(
                log_dir, state, shadow_candidates,
                timeframe=str(getattr(payload, "timeframe", "") or ""), for_date=today, source="process_alert",
                pine_advisory_ignored=None,
            )
            result["cross_instrument_observation"] = {
                "campaign_id": _cio.CAMPAIGN_ID, "observation_only": True,
                "written": _cio_summary.get("written", 0), "outcomes_resolved": len(_cio_resolved),
            }
            # Campaign-specific informational notice on the optional
            # "observation" Discord route. The MNQ/MES strategy "signal" route
            # below is untouched; this is a side effect of the evidence write.
            try:
                from notifications.observation_notifier import notify_observation

                notify_observation(list(_cio_summary.get("events") or []) + list(_cio_resolved))
            except Exception:  # noqa: BLE001
                logger.warning("observation Discord notification failed", exc_info=True)
        except Exception:  # noqa: BLE001 — observation evidence must fail soft
            logger.warning("cross-instrument observation skipped", exc_info=True)

    # Forward A/B campaign: resolve prior canonical VWAP candidates, then arm
    # only this bar's new canonical observers. This is an isolated evidence
    # state file; it cannot affect the active decision, risk, or broker path.
    if forward_campaign_enabled() and state.instrument == "MNQ" and not five_min_trigger:
        try:
            _fab_bars = BarHistory(log_dir=log_dir).recent("MNQ", 500, for_date=today)
            _fab_resolved = resolve_canonical_positions(
                log_dir,
                instrument="MNQ",
                bars=_fab_bars,
                current_bar_ts=bar_ts,
                activation_r=float(os.getenv("RUNNER_ACTIVATION_R", "1.0") or 1.0),
                trail_r=float(os.getenv("RUNNER_TRAIL_R", "0.5") or 0.5),
            )
            _fab_created = record_canonical_candidates(log_dir, state, shadow_candidates)
            if _fab_resolved or _fab_created:
                result["forward_campaign"] = {
                    "campaign_id": "forward_ab_2026_08_v1",
                    "canonical_candidates": len(_fab_created),
                    "canonical_outcomes": len(_fab_resolved),
                    "observation_only": True,
                }
        except Exception:  # noqa: BLE001 — campaign evidence must fail soft
            logger.warning("forward evidence campaign canonical lane skipped", exc_info=True)

    # Four independent MNQ Strat evidence lanes. Additive only: this service
    # writes its own evidence/state files, owns hypothetical positions solely
    # through PaperBroker, and never changes this result's decision/risk/broker
    # path. It runs only on authoritative decision bars, never the 5m retest.
    if not five_min_trigger and not four_hr_five_min and state.instrument == "MNQ":
        try:
            _strat_events = process_mnq_strat_evidence(
                state=state,
                cfg=cfg,
                log_dir=log_dir,
                recent_bars=recent_bars,
                for_date=for_date,
            )
            if _strat_events:
                result["mnq_strat_evidence_events"] = [
                    {
                        "lane": event.get("lane"),
                        "event": event.get("event"),
                        "candidate_key": event.get("candidate_key"),
                    }
                    for event in _strat_events
                ]
        except Exception:  # noqa: BLE001 — evidence must never affect trading
            logger.warning("MNQ Strat evidence collection failed", exc_info=True)

    # Asia-session D+EMA forward paper cohort (approved 2026-09-16, paper-only).
    # Isolated sibling lane: OFF by default (the module returns None before any
    # file I/O), own campaign id / epoch / evidence + state files, PaperBroker
    # only, one open cohort position at a time. Consumes this bar's already
    # computed observe-only `shadow_candidates`; never changes this result's
    # decision, risk or broker path and never touches the other lanes' files.
    if not five_min_trigger and not four_hr_five_min and state.instrument == "MNQ":
        try:
            from context import asia_d_ema_paper_cohort as _asia_cohort

            _asia_summary = _asia_cohort.process_bar(
                state=state,
                cfg=cfg,
                log_dir=log_dir,
                shadow_candidates=shadow_candidates,
                for_date=for_date,
            )
            if _asia_summary is not None:
                result["asia_d_ema_cohort"] = _asia_summary
        except Exception:  # noqa: BLE001 — evidence must never affect trading
            logger.warning("asia_d_ema paper cohort skipped", exc_info=True)

        # Session-scoped 2-2 continuation forward paper lane (prereg H6/H7).
        # Same isolation contract as the cohort above: OFF by default, own
        # files, PaperBroker only, never changes this result's decision.
        try:
            from context import session_22c_paper_lane as _s22c

            _s22c_summary = _s22c.process_bar(
                state=state,
                cfg=cfg,
                log_dir=log_dir,
                shadow_candidates=shadow_candidates,
                for_date=for_date,
            )
            if _s22c_summary is not None:
                result["session_22c_lane"] = _s22c_summary
        except Exception:  # noqa: BLE001 — evidence must never affect trading
            logger.warning("session_22c paper lane skipped", exc_info=True)

    # Two-setup Tradovate DEMO lane (strat_22_continuation + ema_pullback_trend,
    # MES/MNQ). Disabled by default: with no lane flag and no lane state file the
    # call returns None before any file I/O. Consumes this 15M bar's already
    # computed shadow candidates; never changes this result's decision, risk or
    # broker path. Own state, own submission store, own evidence directory.
    if (
        not five_min_trigger
        and not four_hr_five_min
        and state.instrument in {"MES", "MNQ"}
        and bar_timeframe_minutes == 15
    ):
        try:
            from context import two_setup_demo_runtime as _two_setup

            _two_setup_summary = _two_setup.process_bar(
                cfg=cfg,
                log_dir=log_dir,
                instrument=state.instrument,
                bar_ts=bar_ts,
                bar_close=float(state.ohlc.close),
                timeframe_minutes=15,
                shadow_candidates=shadow_candidates,
            )
            if _two_setup_summary is not None:
                result["two_setup_demo_lane"] = {
                    "events": [e.get("event") for e in _two_setup_summary.get("events", [])],
                    "active": _two_setup_summary.get("settings", {}).get("active"),
                }
        except Exception as exc:  # noqa: BLE001 — the lane must never affect trading
            logger.warning("two-setup demo lane failed closed", exc_info=True)
            _alert_two_setup_lane_failed(cfg, exc)

    # Shadow candidate resolution: causally resolve PRIOR bars' journaled
    # observe-only candidates (shadow_setups + range_signal lanes) against the
    # bars ingested since, appending SHADOW_OUTCOME evidence rows. Runs AFTER
    # claim_bar (its rows must never precede a bar claim) and only on the 15M
    # ingestion path. Read-only for trading; fail-soft — a resolver hiccup must
    # never affect the decision, risk, or execution.
    if (
        not five_min_trigger
        and not four_hr_five_min
        and getattr(cfg, "shadow_resolver_enabled", True)
    ):
        try:
            _resolved_shadow = resolve_pending_shadow_outcomes(
                log_dir=log_dir,
                instrument=state.instrument,
                current_bar_ts=bar_ts,
                for_date=for_date,
            )
            if _resolved_shadow:
                result["shadow_outcomes_resolved"] = len(_resolved_shadow)
                try:
                    from notifications.futures_advisory import attach_runtime_sources

                    attach_runtime_sources(result, shadow_outcomes=_resolved_shadow)
                except Exception:  # noqa: BLE001 — presentation plumbing must never affect trading
                    logger.warning("futures advisory outcome attach failed", exc_info=True)
        except Exception:  # noqa: BLE001 — evidence lane must never break ingestion
            logger.warning("shadow outcome resolution failed", exc_info=True)

    # ── Entry-refresh shadow resolution (Phase 1, PR #265) ────────────────────
    # Resolve any pending hypothetical REFRESHED position for THIS instrument
    # against bars ingested since it opened, using the same runner-exit math
    # real positions use. Independent of today's decision — a shadow position
    # opened on an earlier NO_TRADE bar is checked here on every later bar
    # until it resolves. Sends no order, calls no risk engine, calls no
    # broker. Fail-soft: a resolution hiccup must never affect trading.
    if entry_refresh_mode(cfg) == "shadow":
        _er_root = (state.instrument or "").upper().replace("1!", "")
        if _er_root in entry_refresh_instruments(cfg):
            for _er_strategy in entry_refresh_strategies(cfg):
                try:
                    _er_pos = get_pending_shadow_position(log_dir, _er_root, _er_strategy)
                    if _er_pos is None:
                        continue
                    _er_bars = BarHistory(log_dir=log_dir).recent(_er_root, 200, for_date=today)
                    _er_entry_ts = str(_er_pos.get("entry_ts") or "")
                    # STRICTLY after the entry bar — the hypothetical entry is
                    # priced at that bar's own close, so checking that same
                    # bar's low/high for a stop/target hit is invalid
                    # look-ahead (it "sees" price action from before the
                    # entry existed).
                    _er_since = (
                        [b for b in _er_bars if str(b.get("ts", "")) > _er_entry_ts]
                        if _er_entry_ts else _er_bars
                    )
                    _er_outcome = resolve_shadow_position(
                        _er_pos, _er_since,
                        activation_r=float(os.getenv("RUNNER_ACTIVATION_R", "1.0") or 1.0),
                        trail_r=float(os.getenv("RUNNER_TRAIL_R", "0.5") or 0.5),
                    )
                    if _er_outcome is not None:
                        append_entry_refresh_shadow_evidence(log_dir, {
                            "instrument": _er_root,
                            "strategy": _er_strategy,
                            "direction": _er_pos.get("direction"),
                            "original_entry": _er_pos.get("entry"),
                            "original_stop": _er_pos.get("stop"),
                            "original_target": _er_pos.get("target"),
                            "refresh_policy": _er_pos.get("refresh_policy"),
                            "detachment_ticks": _er_pos.get("detachment_ticks"),
                            "detachment_r": _er_pos.get("detachment_r"),
                            "entry_ts": _er_pos.get("entry_ts"),
                            "opened_at": _er_pos.get("opened_at"),
                            **_er_outcome,
                        })
                        if _er_pos.get("campaign_record"):
                            append_forward_campaign_record(
                                log_dir,
                                forward_outcome_record(_er_pos, _er_outcome),
                            )
                        close_shadow_position(log_dir, _er_root, _er_strategy)
                except Exception:  # noqa: BLE001 — shadow lane must never break ingestion
                    logger.debug("entry-refresh shadow resolution skipped", exc_info=True)

    # Companion options paper lane: refresh marks on any OPEN paper option rows so
    # each incoming bar advances them toward WIN/LOSS/EXPIRED. Independent of whether
    # THIS alert produces a futures fill. Fail-soft; never touches futures state.
    _maybe_resolve_companions(cfg, state)

    # ── Step 1: Resolve any open position ────────────────────────────────────
    # Paper mode: simulate using next-bar OHLC.
    # Tradovate mode: query actual fills from the broker — the bracket child
    # orders (stop and target) are already live on Tradovate's side.
    if daily_state.has_open_position:
        if open_pos and _position_is_complete(open_pos):
            broker_type = os.getenv("BROKER", "paper").strip().lower()
            _open_pos_strategy = open_pos.get("strategy") or (open_pos.get("setup") or {}).get("strategy")
            _reclaim_proof_audit = open_pos.get("mnq_orb_reclaim_proof_audit")
            _breakout_proof_audit = open_pos.get("mnq_orb_breakout_proof_audit")
            _breakout_inverse_audit = open_pos.get(
                "mnq_orb_breakout_inverse_audit"
            )
            _vwap_hold_proof_audit = open_pos.get("mnq_vwap_hold_proof_audit")
            _inverse_paper_position = bool(
                isinstance(_breakout_inverse_audit, dict)
                and _breakout_inverse_audit.get("paper_mode") == "paper_sim"
                and _breakout_inverse_audit.get("force_paper_broker") is True
                and is_mnq_orb_breakout_candidate(
                    open_pos.get("instrument"), _open_pos_strategy
                )
            )
            _proof_paper_position = bool(
                (
                    isinstance(_reclaim_proof_audit, dict)
                    and _reclaim_proof_audit.get("proof_mode") == "paper_sim"
                    and _reclaim_proof_audit.get("force_paper_broker") is True
                    and is_mnq_orb_reclaim_candidate(open_pos.get("instrument"), _open_pos_strategy)
                )
                or (
                    isinstance(_breakout_proof_audit, dict)
                    and _breakout_proof_audit.get("proof_mode") == "paper_sim"
                    and _breakout_proof_audit.get("force_paper_broker") is True
                    and is_mnq_orb_breakout_candidate(open_pos.get("instrument"), _open_pos_strategy)
                )
                or (
                    isinstance(_vwap_hold_proof_audit, dict)
                    and _vwap_hold_proof_audit.get("proof_mode") == "paper_sim"
                    and _vwap_hold_proof_audit.get("force_paper_broker") is True
                    and is_mnq_vwap_hold_candidate(open_pos.get("instrument"), _open_pos_strategy)
                )
            )
            # A proof paper position remains paper-owned for its entire
            # lifecycle. Global BROKER=tradovate must never pull it into the
            # Tradovate resolver on a later bar.
            _using_tradovate_position = (
                not simulate
                and broker_type == "tradovate"
                and not _proof_paper_position
                and not _inverse_paper_position
            )
            # Only resolve a position against bars of its OWN instrument. An MNQ
            # position must never be resolved against a MES bar's OHLC (different
            # price scale → false no-hit, and the price-mismatch safety net would
            # then force-close at the wrong instrument's price). Each instrument's
            # own next bar resolves its own position.
            _open_root = (open_pos.get("instrument") or "").upper().rstrip("!1234567890HMUZ")
            _bar_root = (state.instrument or "").upper().rstrip("!1234567890HMUZ")
            same_instrument = bool(_open_root) and _open_root == _bar_root
            if _using_tradovate_position:
                from execution.tradovate_broker import TradovateBroker, TradovateConfig
                from execution.broker_interface import Position as _Position
                tv = TradovateBroker(config=TradovateConfig.from_env())
                tv._last_position = _Position(
                    instrument=open_pos["instrument"] or state.instrument,
                    direction=open_pos["direction"],
                    entry_price=float(open_pos["entry"]),
                    stop=float(open_pos["stop"]),
                    target=(
                        None
                        if open_pos.get("exit_mode") == "runner_live"
                        else float(open_pos["target"])
                    ),
                    quantity=int(open_pos.get("contracts", 1)),
                    open=True,
                )
                # Restore the OSO order ids (if persisted) so exit attribution uses
                # order-id matching instead of degrading to price-matching after a
                # restart. Only restore a dict — absent or a corrupt/typed payload
                # → None → resolve_position falls back to price-matching safely
                # (never stalls on a non-dict ids.get()).
                _restored_ids = open_pos.get("order_ids")
                tv._last_order_ids = _restored_ids if isinstance(_restored_ids, dict) else None
                fill = tv.resolve_position()
            elif same_instrument:
                # Paper simulation: resolve against THIS bar's OHLC.
                if _inverse_paper_position:
                    _position_epoch_raw = (
                        open_pos.get("mnq_orb_breakout_inverse_audit") or {}
                    ).get("accounting_epoch_start")
                    _position_epoch = (
                        datetime.fromisoformat(
                            str(_position_epoch_raw).replace("Z", "+00:00")
                        )
                        if _position_epoch_raw
                        else _inverse_epoch_start
                    )
                    if _position_epoch is None:
                        raise ValueError(
                            "inverse paper position has no accounting epoch start"
                        )
                    _paper_balance, _ = journal.get_account_state_since(
                        cfg.position_sizing.starting_balance,
                        _position_epoch,
                        today,
                    )
                    broker = PaperBroker(
                        starting_balance=_paper_balance,
                        slippage_ticks=1.0,
                        pessimistic_both_hit=True,
                        breakeven_at_1r=False,
                        runner_mode=False,
                        entry_fill_model="ioc_limit",
                        entry_tolerance_ticks_by_root={
                            "MNQ": ORB_INVERSE_MARKETABLE_TICKS
                        },
                    )
                elif _proof_paper_position:
                    _paper_balance = journal.get_account_balance(
                        cfg.position_sizing.starting_balance, today
                    )
                    broker = PaperBroker(
                        starting_balance=_paper_balance,
                        slippage_ticks=float(getattr(cfg, "fill_slippage_ticks", 0.0) or 0.0),
                        pessimistic_both_hit=bool(getattr(cfg, "fill_pessimistic_both_hit", False)),
                        runner_mode=True,
                        runner_activation_r=float(getattr(cfg, "runner_activation_r", 1.0) or 1.0),
                        runner_trail_r=float(getattr(cfg, "runner_trail_r", 0.5) or 0.5),
                        entry_fill_model="market",
                    )
                else:
                    _paper_balance = journal.get_account_balance(
                        cfg.position_sizing.starting_balance, today
                    )
                    broker = _paper_broker(_paper_balance, cfg)
                broker.restore_position(
                    instrument=open_pos["instrument"] or state.instrument,
                    direction=open_pos["direction"],
                    entry=float(open_pos["entry"]),
                    stop=float(open_pos["stop"]),
                    target=float(open_pos["target"]),
                    contracts=int(open_pos.get("contracts", 1)),
                )
                broker._active_order_id = open_pos.get("paper_order_id")
                # Active runner: the broker is rebuilt every bar, so its
                # _runner_max_fav resets to entry each call and the trail can never
                # accumulate (the runner is inert without this). Reconstruct the
                # favourable extreme from bars-since-entry (PRIOR bars only — drop
                # the current bar, no intra-bar look-ahead) and seed it so
                # _resolve_runner trails correctly across the trade's life.
                if bool(getattr(cfg, "runner_mode", False)):
                    try:
                        _r_inst = open_pos.get("instrument") or state.instrument
                        _r_bars = BarHistory(log_dir=log_dir).recent(_r_inst, 200, for_date=today)
                        _r_ets = str(open_pos.get("bar_ts") or open_pos.get("ts") or "")
                        _r_since = [b for b in _r_bars if str(b.get("ts", "")) >= _r_ets] if _r_ets else _r_bars
                        _r_prior = _r_since[:-1]  # exclude the current (latest) bar
                        if _r_prior:
                            if open_pos["direction"] == "LONG":
                                broker._runner_max_fav = max(float(b["high"]) for b in _r_prior)
                            else:
                                broker._runner_max_fav = min(float(b["low"]) for b in _r_prior)
                    except Exception as _exc:  # never break resolution
                        logger.debug("runner max-fav reconstruct skipped: %s", _exc)
                fill = broker.resolve_position(
                    NextBarOHLC(open=payload.open, high=payload.high, low=payload.low)
                )
            else:
                # Different-instrument bar (e.g. MES bar while an MNQ position is
                # open) — leave the position untouched for its own next bar.
                fill = None

            # Canonical day-only close. Stop/target resolution above always gets
            # first claim on the same 15:55 ET bar; this fallback runs only when
            # that resolution returned no fill. It is allowlist-scoped and exact-
            # bar-only, so unrelated strategies and later bars are untouched.
            if fill is None and same_instrument:
                from execution.day_only_exit import (
                    BROKER_FLAT_FILL_PRICE_MISSING,
                    build_day_only_fill,
                    is_exact_eod_bar,
                    resolve_paper_eod,
                    strategy_is_day_only,
                )

                if strategy_is_day_only(_open_pos_strategy) and is_exact_eod_bar(
                    payload.timestamp, payload.timeframe
                ):
                    if _using_tradovate_position:
                        _flatten = tv.flatten_position()
                        _actual_exit = _flatten.get("close_fill_price")
                        if _flatten.get("flat_confirmed") and _actual_exit is not None:
                            fill = build_day_only_fill(open_pos, float(_actual_exit))
                        elif _flatten.get("error"):
                            logger.error(
                                "DAY_ONLY_FLATTEN not journaled: %s",
                                _flatten.get("error"),
                            )
                        elif _flatten.get("flat_confirmed"):
                            # Broker is flat but the fill price is unavailable —
                            # never fabricate an exit price. Record the issue
                            # durably (visible without inferring a WIN/LOSS);
                            # a later resolution sees the broker already flat
                            # and cannot submit another liquidation.
                            logger.error(
                                "DAY_ONLY_FLATTEN broker-flat but fill price missing: %s",
                                open_pos.get("instrument"),
                            )
                            journal.log_day_only_exit_issue(
                                instrument=open_pos.get("instrument") or "",
                                strategy=_open_pos_strategy or "",
                                reason=BROKER_FLAT_FILL_PRICE_MISSING,
                                for_date=open_position_date,
                            )
                    else:
                        fill = resolve_paper_eod(
                            broker,
                            open_pos,
                            timestamp=payload.timestamp,
                            timeframe=payload.timeframe,
                            close=payload.close,
                        )

            # ── Trailing-stop SHADOW (log-only — sends NOTHING) ───────────────
            # Increment 2 of the live-trailing build: observe where a runner trail
            # WOULD move the stop this bar, using the SAME math as the sim. Flag-
            # gated (RUNNER_SHADOW_ENABLED) and fail-soft — inert by default and
            # never affects resolution, orders, or state.
            _explicit_exit_mode = os.getenv("EXIT_MODE")
            _shadow_exit_active = (
                getattr(cfg, "exit_mode", "static") == "runner_shadow"
                if _explicit_exit_mode is not None
                else os.getenv("RUNNER_SHADOW_ENABLED", "").strip().lower()
                in ("1", "true", "yes")
            )
            if same_instrument and _shadow_exit_active:
                try:
                    from execution.trail_shadow import shadow_trail, format_shadow_log
                    _inst = open_pos.get("instrument") or state.instrument
                    _bars = BarHistory(log_dir=log_dir).recent(_inst, 60, for_date=today)
                    _entry_ts = str(open_pos.get("bar_ts") or open_pos.get("ts") or "")
                    _since = [b for b in _bars if str(b.get("ts", "")) >= _entry_ts] if _entry_ts else _bars
                    _shadow = shadow_trail(
                        open_pos, _since,
                        activation_r=float(os.getenv("RUNNER_ACTIVATION_R", "1.0") or 1.0),
                        trail_r=float(os.getenv("RUNNER_TRAIL_R", "0.5") or 0.5),
                    )
                    if _shadow:
                        logger.info(format_shadow_log(_shadow, _inst))
                        try:
                            from ops.runner_shadow_evidence import append_runner_shadow_evidence
                            # Fill-fiction guard (2026-07-02 incident): a journal-
                            # open position whose IOC entry NEVER filled at the
                            # broker still produces shadow math here — armed
                            # evidence for a trade that didn't exist (same
                            # artifact class PR #150 exposed in replay). Gate the
                            # evidence row on the broker-confirmed entry fill:
                            # definitive no-fill → suppress (the reconciler will
                            # phantom-clear the position); unreadable → keep the
                            # row tagged fill_confirmed=null so review filters it.
                            if _using_tradovate_position:
                                _oids = open_pos.get("order_ids")
                                _entry_oid = (
                                    _oids.get("entry") if isinstance(_oids, dict) else None
                                )
                                _fill_confirmed = tv.entry_order_filled(_entry_oid)
                            else:
                                # Paper sim: the entry fills by construction.
                                _fill_confirmed = True
                            if _fill_confirmed is False:
                                logger.info(
                                    "[trail-shadow] %s evidence suppressed — entry "
                                    "order never filled at broker (fill fiction)",
                                    _inst,
                                )
                            else:
                                _setup = open_pos.get("strategy")
                                append_runner_shadow_evidence(
                                    log_dir,
                                    instrument=_inst,
                                    setup=str(_setup) if _setup else None,
                                    bar_ts=getattr(payload, "timestamp", None),
                                    result=_shadow,
                                    fill_confirmed=_fill_confirmed,
                                )
                        except Exception as _evidence_exc:
                            logger.debug("runner shadow evidence write skipped: %s", _evidence_exc)
                except Exception as _exc:  # shadow must never affect trading
                    logger.debug("trail-shadow skipped: %s", _exc)

            # ── Trailing-stop LIVE (active stop-replace) ──────────────────────
            # Increment 3: actually MOVE the resting Tradovate stop where the
            # shadow trail (same math) says it should go. Flag-gated
            # (RUNNER_LIVE_ENABLED, default OFF), Tradovate path only, and only
            # when this bar did NOT already resolve the position (fill is None).
            # replace_stop is atomic + never-loosen + fail-safe, and this whole
            # block is fail-soft, so it can never break trading or leave a naked
            # position even if it errors.
            if (
                _using_tradovate_position
                and same_instrument
                and fill is None
                and open_pos.get("direction_role") != "COUNTERTREND_SCALP"
                and (
                    getattr(cfg, "exit_mode", "static") == "runner_live"
                    if _explicit_exit_mode is not None
                    else os.getenv("RUNNER_LIVE_ENABLED", "").strip().lower()
                    in ("1", "true", "yes")
                )
            ):
                try:
                    from execution.trail_shadow import shadow_trail
                    _inst = open_pos.get("instrument") or state.instrument
                    _bars = BarHistory(log_dir=log_dir).recent(_inst, 60, for_date=today)
                    _entry_ts = str(open_pos.get("bar_ts") or open_pos.get("ts") or "")
                    _since = [b for b in _bars if str(b.get("ts", "")) >= _entry_ts] if _entry_ts else _bars
                    _t = shadow_trail(
                        open_pos, _since,
                        activation_r=float(os.getenv("RUNNER_ACTIVATION_R", "1.0") or 1.0),
                        trail_r=float(os.getenv("RUNNER_TRAIL_R", "0.5") or 0.5),
                    )
                    if _t and _t.get("moved") and tv.replace_stop(_t["would_stop"]):
                        logger.info(
                            "[trail-live] %s stop %s → %s (order sent)",
                            _inst, _t["original_stop"], _t["would_stop"],
                        )
                        # Persist both the possibly-reminted stop order id and
                        # accepted stop price. A restart must resume from the
                        # broker-confirmed trail, never the original bracket.
                        journal.log_order_ids(
                            instrument=_inst,
                            session=state.session,
                            order_ids=getattr(tv, "_last_order_ids", None) or {},
                            for_date=open_position_date,
                            stop=float(_t["would_stop"]),
                            exit_mode="runner_live",
                            client_order_id=open_pos.get("client_order_id"),
                        )
                except Exception as _exc:  # live trail must never break trading
                    logger.warning("trail-live skipped: %s", _exc)

            # ── Stale-position safety net (paper mode only) ───────────────────
            # If resolve_position returned None (stop/target not hit), check
            # whether the position has gone stale:
            #   (a) price-scale mismatch: current close differs from stored entry
            #       by more than 5% — prices are from wrong instrument/chart.
            #   (b) age timeout: position has been open for more than 8 hours —
            #       intraday paper positions should not survive a full session.
            # In either case, force-close at the current bar's close price so
            # the system never stays blocked by an unresolvable open position.
            # Tradovate mode: skip — the broker manages the bracket; None just
            # means still open.
            if fill is None and not _using_tradovate_position and same_instrument:
                entry_price = float(open_pos["entry"])
                price_ratio = abs(payload.close - entry_price) / entry_price if entry_price else 1.0
                position_age_hours: float = 999.0
                open_pos_ts = open_pos.get("ts") or open_pos.get("opened_at")
                if open_pos_ts:
                    try:
                        opened_at = datetime.fromisoformat(str(open_pos_ts).replace("Z", "+00:00"))
                        position_age_hours = (datetime.now(timezone.utc) - opened_at).total_seconds() / 3600
                    except (ValueError, TypeError):
                        pass

                instrument_root = (open_pos.get("instrument") or state.instrument or "").upper().rstrip("!1234567890HMUZ")
                mismatch_threshold = _STALE_PRICE_MISMATCH_THRESHOLD.get(instrument_root, 0.05)
                is_price_mismatch = price_ratio > mismatch_threshold
                # MES strat_122 is the one swing-capable paper strategy/instrument
                # pair under evidence collection: replay carries its OPEN positions
                # across day and weekend boundaries, so an age-only 8h paper
                # flatten would make forward-paper evidence incomparable with
                # replay evidence. This exemption is earned for MES strat_122
                # only -- MNQ strat_122 and every other instrument/strategy pair
                # keep the existing 8h stale timeout unchanged. The price-scale
                # mismatch safety close still applies to MES strat_122 too.
                is_mes_strat_122_swing = (
                    _open_pos_strategy == STRAT_122 and instrument_root == "MES"
                )
                is_timed_out = position_age_hours > 8.0 and not is_mes_strat_122_swing
                is_stale = is_price_mismatch or is_timed_out

                if is_stale:
                    reason = "PRICE_MISMATCH" if is_price_mismatch else "SESSION_TIMEOUT"
                    direction = open_pos.get("direction", "LONG")
                    contracts = int(open_pos.get("contracts", 1))
                    # Compute realistic P&L at current close vs entry
                    tick_size, tick_value = _symbol_economics(open_pos.get("instrument") or state.instrument)
                    raw_ticks = (payload.close - entry_price) / tick_size
                    signed_ticks = raw_ticks if direction == "LONG" else -raw_ticks
                    pnl_dollars = round(signed_ticks * tick_value * contracts, 2)
                    exit_result = "WIN" if signed_ticks > 0 else "LOSS" if signed_ticks < 0 else "BREAKEVEN"
                    logger.warning(
                        "Force-closing stale paper position: instrument=%s reason=%s "
                        "entry=%.2f current_close=%.2f age_hours=%.1f pnl=$%.2f",
                        open_pos.get("instrument"), reason, entry_price,
                        payload.close, position_age_hours, pnl_dollars,
                    )
                    journal.log_outcome(
                        critical=True,  # FI-5 fix (F4): this journal feeds the RiskEngine
                        instrument=open_pos.get("instrument") or state.instrument,
                        session=state.session,
                        result=exit_result,
                        entry_price=entry_price,
                        exit_price=payload.close,
                        exit_reason=f"FORCE_CLOSE_{reason}",
                        pnl_ticks=signed_ticks,
                        pnl_dollars=pnl_dollars,
                        contracts=contracts,
                        for_date=open_position_date,
                        paper_order_id=open_pos.get("paper_order_id"),
                        # Metadata only. Without it an OUTCOME row carries no
                        # strategy and per-strategy evidence readers (e.g. the
                        # MES 1-2-2 lane ledger) silently skip this close.
                        strategy=_open_pos_strategy,
                    )
                    result["resolution"] = f"FORCE_CLOSE_{reason}"
                    daily_state.has_open_position = False
                    daily_state.realized_pnl_dollars += pnl_dollars
                    if exit_result == "LOSS":
                        daily_state.consecutive_losses += 1
                        daily_state.last_loss_at = state.timestamp
                    elif exit_result in ("WIN", "BREAKEVEN"):
                        daily_state.consecutive_losses = 0
                    # Discord alert — force-close means something went wrong with
                    # the candle feed or position tracking; needs operator attention.
                    _notify_force_close(
                        instrument=open_pos.get("instrument") or state.instrument,
                        reason=reason,
                        contracts=contracts,
                        pnl_dollars=pnl_dollars,
                        config=cfg,
                        simulate=simulate,
                    )

            if fill is not None:
                journal.log_outcome(
                    critical=True,  # FI-5 fix (F4): this journal feeds the RiskEngine
                    instrument=fill.instrument,
                    session=state.session,
                    result=fill.result,
                    entry_price=fill.entry_price,
                    exit_price=fill.exit_price,
                    exit_reason=fill.exit_reason,
                    pnl_ticks=fill.pnl_ticks,
                    pnl_dollars=fill.pnl_dollars,
                    contracts=fill.contracts,
                    for_date=open_position_date,
                    paper_order_id=getattr(fill, "paper_order_id", None),
                    client_order_id=open_pos.get("client_order_id"),
                    # Metadata only. Without it an OUTCOME row carries no
                    # strategy and per-strategy evidence readers (e.g. the
                    # MES 1-2-2 lane ledger) silently skip this resolution.
                    strategy=_open_pos_strategy,
                )
                result["resolution"] = fill.result
                if fill.result in {"WIN", "LOSS"}:
                    logger.info(
                        "%s: %s %sc P&L $%.2f",
                        fill.result, fill.instrument, fill.contracts, float(fill.pnl_dollars or 0),
                    )
                daily_state.has_open_position = False
                daily_state.realized_pnl_dollars += float(fill.pnl_dollars or 0.0)
                if fill.result == "LOSS":
                    daily_state.consecutive_losses += 1
                    daily_state.last_loss_at = state.timestamp
                elif fill.result in ("WIN", "BREAKEVEN"):
                    daily_state.consecutive_losses = 0
                if fill.result in {"WIN", "LOSS", "BREAKEVEN"}:
                    _notify_trade_closed(
                        fill=fill,
                        session=state.session,
                        day_pnl_dollars=daily_state.realized_pnl_dollars,
                        config=cfg,
                        simulate=simulate,
                    )

    # ── Step 2: Check hard daily capacity — record the block, keep observing ──
    # The shared main journal's trade_count is rebuilt from EVERY approved
    # TRADE row regardless of lane, so a paper_sim proof lane can exhaust the
    # daily execution budget. That budget governs EXECUTION only. Until
    # 2026-09-16 this step returned before the decision engine ran, so a
    # budget-exhausted day left no candidate audit, no journal row and no
    # why-no-trade reason for any later setup. The checks and their limits are
    # unchanged; the early return moved to after Step 3's candidate audit, and
    # the RiskEngine's own daily_trade_limit / consecutive_losses checks remain
    # the second layer behind it.
    execution_block = _startup_execution_block()
    total_daily_capacity = cfg.max_trades_per_day + int(getattr(cfg, "bonus_trades_after_max", 0) or 0)
    _journal_failure = journal_write_failed()
    if execution_block is not None:
        _send_reconcile_required_alert(cfg, execution_block)
    elif _journal_failure is not None:
        # FI-5 fix: a critical journal row was lost earlier in this process, so
        # the book's own position/risk state can no longer be trusted. Block all
        # new entries until a restart; resolution above has already run.
        execution_block = {
            "code": "BLOCKED_JOURNAL_UNWRITABLE",
            "reason": "The trade journal could not be written; new entries are blocked until restart.",
            "journal_failure": _journal_failure,
        }
        _send_journal_write_alert(cfg, _journal_failure)
    elif daily_state.trade_count >= total_daily_capacity:
        execution_block = {
            "code": "BLOCKED_MAX_TRADES",
            "reason": "Daily trade capacity reached; setup observed, execution blocked.",
            "trade_count": daily_state.trade_count,
            "limit": total_daily_capacity,
        }
    # max_consecutive_losses is the hard stop regardless of circuit breaker setting.
    # circuit_breaker_losses (lower threshold) triggers a temporary pause via adaptive layer.
    elif daily_state.consecutive_losses >= cfg.max_consecutive_losses:
        execution_block = {
            "code": "BLOCKED_LOSS_LOCKOUT",
            "reason": "Maximum consecutive-loss limit reached; setup observed, execution blocked.",
            "consecutive_losses": daily_state.consecutive_losses,
            "limit": cfg.max_consecutive_losses,
        }
    else:
        try:
            _submission_block = OrderSubmissionStore().entry_block()
        except SubmissionStoreError as exc:
            _submission_block = {
                "reason": "store_untrusted",
                "error": str(exc),
                "entries_blocked": True,
                "recovery_required": True,
            }
        if _submission_block:
            execution_block = {
                "code": "BLOCKED_RECONCILE_REQUIRED",
                "reason": "Unresolved broker submission; new entries are blocked until reconciliation.",
                **_submission_block,
            }
            _send_reconcile_required_alert(cfg, _submission_block)
    if execution_block is not None:
        result["execution_block"] = execution_block
    if daily_state.has_open_position:
        result["decision"] = "BLOCKED_OPEN_POSITION"
        # Visibility layer (#304): the gate above is unchanged and still blocks —
        # but it used to early-return before any log_decision, so a blocked bar
        # left NO journal record (the 2026-07-22 orphan blinded the pipeline for a
        # whole session and the journal just showed zero decisions). Journal an
        # INERT BLOCK_VISIBILITY record classifying WHY evaluation did not run.
        # Broker state is not read here (no hot-path I/O); the reconciler remains
        # the broker-authoritative drift detector. Fail-soft.
        try:
            from ops.block_visibility import build_block_record
            _vis = build_block_record(
                open_pos or {},
                state.timestamp.isoformat(),
                instrument=state.instrument,
                session=state.session,
                last_reconcile_ts=journal.last_reconcile_ts(open_position_date),
            )
            result["block_visibility"] = _vis
            journal.log_block_visibility(_vis, for_date=today)
        except Exception:  # noqa: BLE001 — visibility is never allowed to break the gate
            logger.debug("block visibility record failed", exc_info=True)
        # Context-feed: also preserve the observe-only market-context row that the
        # post-decision path would otherwise skip on this early return. Distinct
        # data from the visibility record above (context evidence vs block reason);
        # both are fail-soft and neither affects the decision/risk/broker path.
        _observe_strategy_context_once(
            _capacity_observation(
                "BLOCKED_OPEN_POSITION",
                "Existing position remains open before strategy evaluation.",
            )
        )
        return result

    # ── Step 3: Decision engine ───────────────────────────────────────────────
    if five_min_trigger:
        from strategy.signal_engine import DecisionOutput, SetupDetail
        _s = five_min_trigger["setup"]
        decision = DecisionOutput(
            timestamp=state.timestamp,
            instrument=state.instrument,
            session=state.session,
            decision="TRADE",
            reason="Armed 15m setup triggered by 5m retest of original entry.",
            market_condition=five_min_trigger.get("payload", {}).get("market_condition"),
            setup=SetupDetail(**_s),
            failed_gates=[],
        )
    else:
        # Every new authoritative 15M decision invalidates the previous arm.
        if five_min_enabled() and not four_hr_five_min:
            clear_armed_setup(state.instrument, log_dir, for_date)
        if execution_block is not None:
            # Budget already spent (Step 2): evaluate for observation only;
            # the block branch after the candidate audit returns before any
            # risk/broker step, so this decision can never execute.
            decision = DecisionEngine(config=cfg).evaluate(
                state, daily_state, observe_past_capacity=True
            )
        else:
            decision = DecisionEngine(config=cfg).evaluate(state, daily_state)

    # ── MNQ orb_reclaim proof mode (Stage 2, 2026-07-11) ──────────────────────
    # Scoped narrowly: only ever runs for instrument==MNQ, strategy==orb_reclaim.
    # Never touches MNQ range_break_close, MES, or the RANGE_BOUND/
    # require_trending_condition gate above (this block runs strictly after a
    # TRADE decision has already cleared that gate). This block is PURE
    # AUDIT/OVERRIDE-COMPUTATION — it never changes decision.decision or
    # decision.setup. The existing MNQ orb_reclaim path (TRADE_INTENT → risk →
    # broker, current entry-type/exit-mode config) is byte-for-byte unaffected
    # in observe_only mode; only paper_sim/tradovate_demo apply the market-entry
    # + runner-exit override, and only at the broker/BracketOrder layer further
    # below — never by suppressing or redirecting the decision itself. See
    # context/mnq_orb_reclaim_proof.py for the mode semantics.
    # Restoration candidate #2 (2026-07-13/14, docs/orb-breakout-entry-study-
    # 2026-07-11.md): identical architecture, independent lane, MNQ orb_breakout
    # only. A decision matches at most ONE of these two candidate checks
    # (decision.setup.strategy is a single string), so they are mutually
    # exclusive by construction — never both active for the same decision.
    mnq_proof_decision = None
    mnq_proof_audit = None
    mnq_breakout_proof_decision = None
    mnq_breakout_proof_audit = None
    mnq_breakout_inverse_decision = None
    mnq_breakout_inverse_audit = None
    mnq_vwap_hold_proof_decision = None
    mnq_vwap_hold_proof_audit = None
    if (
        decision.decision == "TRADE"
        and decision.setup is not None
        and is_mnq_orb_reclaim_candidate(state.instrument, decision.setup.strategy)
    ):
        mnq_proof_decision = evaluate_mnq_orb_reclaim_proof(
            cfg=cfg,
            log_dir=log_dir,
            orb_high=getattr(state.orb, "high", None) if state.orb else None,
            orb_low=getattr(state.orb, "low", None) if state.orb else None,
            direction=decision.setup.direction,
            for_date=for_date,
        )
        mnq_proof_audit = {
            **mnq_proof_decision.to_audit_dict(),
            "would_be_setup": {
                "direction": decision.setup.direction,
                "entry": decision.setup.entry,
                "stop": decision.setup.stop,
                "target": decision.setup.target,
                "rr_ratio": decision.setup.rr_ratio,
            },
        }
        if mnq_proof_decision.suppress:
            # Only reachable when an operator has explicitly opted into
            # paper_sim/tradovate_demo AND this exact ORB campaign already had
            # its one proof attempt today — never reachable under the default
            # observe_only mode, so default behavior is unaffected.
            import dataclasses as _dataclasses
            decision = _dataclasses.replace(
                decision,
                decision="NO_TRADE",
                setup=None,
                reason=mnq_proof_decision.reason,
                failed_gates=list(decision.failed_gates or []) + ["MNQ_ORB_RECLAIM_PROOF_DUPLICATE"],
            )
    elif (
        decision.decision == "TRADE"
        and decision.setup is not None
        and is_mnq_orb_breakout_candidate(state.instrument, decision.setup.strategy)
    ):
        # A 5m retest re-runs the ORIGINAL armed 15m decision (`payload` was
        # swapped back to the armed 15m payload above), but
        # bar_timeframe_minutes deliberately reports 5 so the bar claim is
        # tagged to the 5m bar the alert actually arrived on. That made BOTH
        # halves of the old `not five_min_trigger and bar_timeframe_minutes ==
        # 15` guard false, so a re-triggered candidate skipped the inverse lane
        # and fell through to the non-inverse branch — all-history journal
        # accounting (peak frozen from a pre-epoch drawdown) plus the
        # configured external broker, for a candidate the active lane owns.
        # ENTRY_DETACHED_FROM_PRICE is the arming gate AND this lane's most
        # common miss, so the retest is its main second-chance route, not an
        # edge case. It is the same 15m bracket, so it gets the same isolation.
        _inverse_lane_bar = bool(five_min_trigger) or bar_timeframe_minutes == 15
        if _inverse_lane_bar:
            mnq_breakout_inverse_decision = evaluate_mnq_orb_breakout_inverse(cfg)
            mnq_breakout_inverse_audit = mnq_breakout_inverse_decision.audit(
                source_direction=decision.setup.direction,
                entry=decision.setup.entry,
                stop=decision.setup.stop,
                target=decision.setup.target,
            )
        if (
            mnq_breakout_inverse_decision is None
            or not mnq_breakout_inverse_decision.apply_override
        ):
            mnq_breakout_proof_decision = evaluate_mnq_orb_breakout_proof(
                cfg=cfg,
                log_dir=log_dir,
                orb_high=getattr(state.orb, "high", None) if state.orb else None,
                orb_low=getattr(state.orb, "low", None) if state.orb else None,
                direction=decision.setup.direction,
                for_date=for_date,
            )
            mnq_breakout_proof_audit = {
                **mnq_breakout_proof_decision.to_audit_dict(),
                "would_be_setup": {
                    "direction": decision.setup.direction,
                    "entry": decision.setup.entry,
                    "stop": decision.setup.stop,
                    "target": decision.setup.target,
                    "rr_ratio": decision.setup.rr_ratio,
                },
            }
            if mnq_breakout_proof_decision.suppress:
                import dataclasses as _dataclasses
                decision = _dataclasses.replace(
                    decision,
                    decision="NO_TRADE",
                    setup=None,
                    reason=mnq_breakout_proof_decision.reason,
                    failed_gates=list(decision.failed_gates or []) + ["MNQ_ORB_BREAKOUT_PROOF_DUPLICATE"],
                )
    elif (
        decision.decision == "TRADE"
        and decision.setup is not None
        and is_mnq_vwap_hold_candidate(state.instrument, decision.setup.strategy)
    ):
        # Restoration candidate #3 (2026-07-14, docs/strategy-matrix-tranche1-
        # 2026-07-14.md): MNQ + vwap_hold + new_york only. A vwap_hold TRADE
        # can only exist here because the signal engine's permission-gate
        # exception opened for paper_sim+new_york (vwap_hold is SHADOW_ONLY
        # globally) — or because an operator re-promoted it in risk_rules.yaml,
        # in which case evaluate() returns a no-op and the normal path is
        # their explicit choice. In paper_sim the decision below either gets
        # the full paper override or is suppressed as a duplicate: it never
        # falls through to the normal IOC/static/Tradovate path.
        mnq_vwap_hold_proof_decision = evaluate_mnq_vwap_hold_proof(
            cfg=cfg,
            log_dir=log_dir,
            session=state.session,
            direction=decision.setup.direction,
            for_date=for_date,
        )
        mnq_vwap_hold_proof_audit = {
            **mnq_vwap_hold_proof_decision.to_audit_dict(),
            "would_be_setup": {
                "direction": decision.setup.direction,
                "entry": decision.setup.entry,
                "stop": decision.setup.stop,
                "target": decision.setup.target,
                "rr_ratio": decision.setup.rr_ratio,
            },
        }
        if mnq_vwap_hold_proof_decision.suppress:
            import dataclasses as _dataclasses
            decision = _dataclasses.replace(
                decision,
                decision="NO_TRADE",
                setup=None,
                reason=mnq_vwap_hold_proof_decision.reason,
                failed_gates=list(decision.failed_gates or []) + ["MNQ_VWAP_HOLD_PROOF_DUPLICATE"],
            )
    # Unified handle for the downstream broker/BracketOrder override layer,
    # which does not need to know WHICH proof lane is active, only whether
    # one is. Mutually exclusive per decision, so at most one is ever non-None.
    _active_mnq_proof_decision = (
        mnq_proof_decision or mnq_breakout_proof_decision or mnq_vwap_hold_proof_decision
    )
    result["decision"] = decision.decision
    result["regime"] = decision.regime
    result["gex_status"] = decision.gex_status
    result["signa_status"] = decision.signa_status
    result["failed_gates"] = decision.failed_gates
    result["confidence_score"] = decision.confidence_score
    try:
        from notifications.futures_advisory import attach_runtime_sources

        attach_runtime_sources(result, decision=decision)
    except Exception:  # noqa: BLE001 — presentation plumbing must never affect trading
        logger.warning("futures advisory source attach failed", exc_info=True)
    opportunity_candidate_ids = _record_candidate_audit(
        decision, state, log_dir, today
    )
    if execution_block is not None:
        # Execution budget exhausted (Step 2). The engine has run and the
        # candidate audit is written; journal what was observed under the
        # block label and stop here — before Step 3a/3b, before any broker is
        # instantiated, before RiskEngine and before any proof/paper lane can
        # open a position. Nothing below this point runs on such a bar,
        # exactly as before the reposition.
        _block_code = execution_block["code"]
        result["decision"] = _block_code
        result["reason"] = execution_block["reason"]
        result["observed_decision"] = decision.decision
        result["failed_gates"] = list(decision.failed_gates or []) + [_block_code]
        # Post-cap eligibility observer: run the same local post-decision
        # transforms/risk checks with ONLY the daily trade-count gate removed.
        # This is inert evidence: journal-ledger account state only, no broker
        # construction/read, no order path, no mutation of decision/daily_state.
        _post_cap_eligibility = None
        if (
            _block_code == "BLOCKED_MAX_TRADES"
            and decision.decision == "TRADE"
            and decision.setup is not None
        ):
            try:
                from adaptive.post_cap_eligibility import evaluate_post_cap_eligibility

                _shadow_balance = journal.get_account_balance(
                    cfg.position_sizing.starting_balance, today
                )
                _shadow_peak = journal.get_account_peak_balance(
                    cfg.position_sizing.starting_balance, today
                )
                _inverse_shadow = bool(
                    mnq_breakout_inverse_decision is not None
                    and mnq_breakout_inverse_decision.apply_override
                )
                _post_cap_eligibility = evaluate_post_cap_eligibility(
                    state=state,
                    setup=decision.setup,
                    cfg=cfg,
                    daily_state=daily_state,
                    account_balance=_shadow_balance,
                    account_peak_balance=_shadow_peak,
                    skip_stop_multiplier=_inverse_shadow,
                    force_one_contract=_inverse_shadow,
                )
            except Exception as _post_cap_exc:  # evidence must never affect the block
                logger.warning(
                    "post-cap eligibility observer failed: %s", _post_cap_exc
                )
                _post_cap_eligibility = {
                    "schema_version": 1,
                    "observation_only": True,
                    "execution_reachable": False,
                    "status": "ERROR",
                    "error": str(_post_cap_exc),
                }
            result["post_cap_eligibility"] = _post_cap_eligibility

        journal_entry = decision.to_dict()
        journal_entry["observed_decision"] = decision.decision
        journal_entry["observed_reason"] = decision.reason
        journal_entry["decision"] = _block_code
        journal_entry["reason"] = execution_block["reason"]
        journal_entry["failed_gates"] = result["failed_gates"]
        journal_entry["execution_block"] = execution_block
        if _post_cap_eligibility is not None:
            journal_entry["post_cap_eligibility"] = _post_cap_eligibility
        journal_entry["event_id"] = getattr(payload, "event_id", None)
        journal_entry["timeframe_minutes"] = bar_timeframe_minutes
        journal_entry["strategy_state"] = {
            "strat_4hr_retrigger": dict(daily_state.four_hr_retrigger_state),
            "strat_212_122": dict(daily_state.strat_212_122_state),
            "strat_322_first_live": dict(
                daily_state.strat_322_first_live_state
            ),
        }
        journal_entry["context"] = _market_state_context(state, _decision_direction(decision))
        if shadow_candidates:
            journal_entry["shadow_candidates"] = shadow_candidates
        _annotate_candidate_locations(journal_entry, state)
        if mnq_proof_audit is not None:
            journal_entry["mnq_orb_reclaim_proof_audit"] = mnq_proof_audit
        if mnq_breakout_proof_audit is not None:
            journal_entry["mnq_orb_breakout_proof_audit"] = mnq_breakout_proof_audit
        if mnq_breakout_inverse_audit is not None:
            journal_entry["mnq_orb_breakout_inverse_audit"] = mnq_breakout_inverse_audit
        if mnq_vwap_hold_proof_audit is not None:
            journal_entry["mnq_vwap_hold_proof_audit"] = mnq_vwap_hold_proof_audit
        try:
            journal.log_decision(journal_entry, None, for_date=today)
        except JournalWriteError as _jw_exc:  # no order on this path; latch is set
            _send_journal_write_alert(cfg, str(_jw_exc))
        if decision.setup is not None:
            result["candidate"] = _candidate_snapshot(
                setup=decision.setup,
                instrument=state.instrument,
                session=state.session,
                timeframe=state.ohlc.timeframe if state.ohlc else None,
                reject_code=_block_code,
                reject_reason=execution_block["reason"],
                blocking_gate=_block_code,
                event_id=result.get("event_id"),
            )
        _record_candidate_lifecycle(
            opportunity_candidate_ids,
            log_dir,
            today,
            "DECISION_BLOCKED",
            decision=_block_code,
            failed_gates=result["failed_gates"],
        )
        _observe_strategy_context_once(
            SimpleNamespace(
                decision=_block_code,
                reason=execution_block["reason"],
                failed_gates=result["failed_gates"],
                setup=decision.setup,
                candidate_audit=list(getattr(decision, "candidate_audit", []) or []),
            )
        )
        return result
    # MES trend-consolidation-break proof lane. Additive only: reuses the
    # existing shadow observer, records the normal gate that blocked/allowed the
    # bar, and owns any paper_sim order solely through PaperBroker. It never
    # mutates decision/risk/broker state and never reaches Tradovate.
    if not five_min_trigger and not four_hr_five_min and state.instrument == "MES":
        try:
            _mes_tcb_events = process_mes_trend_consolidation_break_evidence(
                state=state,
                cfg=cfg,
                log_dir=log_dir,
                recent_bars=recent_bars,
                decision=decision,
                for_date=for_date,
            )
            if _mes_tcb_events:
                result["mes_trend_consolidation_break_evidence_events"] = [
                    {
                        "lane": event.get("lane"),
                        "event": event.get("event"),
                        "candidate_key": event.get("candidate_key"),
                    }
                    for event in _mes_tcb_events
                ]
        except Exception:  # noqa: BLE001 — evidence must never affect trading
            logger.warning(
                "MES trend-consolidation-break evidence collection failed",
                exc_info=True,
            )
    _observe_strategy_context_once(decision)

    # ── Entry-refresh decision (Phase 1, PR #265) ──────────────────────────────
    # Pure audit/decision computation on an ENTRY_DETACHED_FROM_PRICE candidate,
    # scoped to context.mnq_entry_refresh's configured instrument/strategy set
    # (default MNQ + orb_reclaim only). NEVER changes decision.decision or
    # decision.setup — the existing NO_TRADE outcome is unaffected in every
    # mode. observe_only/shadow both attach a pure audit dict; only shadow may
    # additionally open a hypothetical position (never a real order, never
    # risk-evaluated, never broker-evaluated).
    entry_refresh_audit = None
    _er_mode = entry_refresh_mode(cfg)
    _er_candidate = None
    _er_observed = None
    if _er_mode != "off" and decision.decision != "TRADE":
        # PR #448 isolation: the entry-refresh candidate comes from the
        # canonical DecisionEngine run on a THROWAWAY config scoped to the
        # entry-refresh strategy (default orb_reclaim) over deep-copied state,
        # so it keeps flowing even when the ACTIVE enabled_concepts deliberately
        # omit orb_reclaim (e.g. the isolated orb_breakout inverse lane). The
        # observed decision is evidence input only: it never replaces or
        # mutates `decision`, never enters ranking/RiskEngine/broker, and the
        # campaign rows below take failed_gates/reason/regime/market_condition
        # from IT, not from the unrelated active decision.
        _er_observed = observe_entry_refresh_decision(state, daily_state, cfg)
        if (
            _er_observed is not None
            and _er_observed.decision != "TRADE"
            and "ENTRY_DETACHED_FROM_PRICE" in (_er_observed.failed_gates or [])
        ):
            _er_candidate = next(
                (
                    c for c in (_er_observed.candidate_audit or [])
                    if c.get("reject_code") == "ENTRY_DETACHED_FROM_PRICE"
                    and is_entry_refresh_candidate(state.instrument, c.get("strategy"), cfg)
                ),
                None,
            )
        if _er_candidate is not None:
            try:
                _er_tick = _tick_size_for(state.instrument)
                _er_live_price = float(state.ohlc.close) if state.ohlc else float(_er_candidate["entry"])
                _er_decision = refresh_detached_entry(
                    direction=_er_candidate["direction"],
                    entry=float(_er_candidate["entry"]),
                    stop=float(_er_candidate["stop"]),
                    target=float(_er_candidate["target"]),
                    live_price=_er_live_price,
                    tick=_er_tick,
                    max_detachment_r=entry_refresh_max_detachment_r(cfg),
                )
                entry_refresh_audit = {
                    "mode": _er_mode,
                    "strategy": _er_candidate.get("strategy"),
                    **_er_decision.to_audit_dict(),
                }
                _er_control_campaign_record = None
                _er_modified_campaign_record = None
                if forward_campaign_enabled() and _er_root == "MNQ":
                    _er_control_campaign_record = forward_candidate_record(
                        strategy="orb_reclaim",
                        variant="control",
                        direction=_er_decision.direction,
                        signal_timestamp=bar_ts,
                        source_timeframe=f"{bar_timeframe_minutes}m",
                        session=state.session,
                        regime=_er_observed.regime,
                        market_condition=_er_observed.market_condition,
                        original_entry=_er_decision.original_entry,
                        original_stop=_er_decision.original_stop,
                        original_target=_er_decision.original_target,
                        entry_policy="current_disposition",
                        exit_policy="none",
                        failed_gates=list(_er_observed.failed_gates or []),
                        reject_reason=_er_observed.reason,
                        fillable_state="REJECTED",
                        terminal_state="REJECTED",
                    )
                    append_forward_campaign_record(log_dir, _er_control_campaign_record)
                    _er_modified_campaign_record = forward_candidate_record(
                        strategy="orb_reclaim",
                        variant="modified",
                        direction=_er_decision.direction,
                        signal_timestamp=bar_ts,
                        source_timeframe=f"{bar_timeframe_minutes}m",
                        session=state.session,
                        regime=_er_observed.regime,
                        market_condition=_er_observed.market_condition,
                        original_entry=_er_decision.original_entry,
                        original_stop=_er_decision.original_stop,
                        original_target=_er_decision.original_target,
                        modified_entry=_er_decision.refreshed_entry,
                        modified_stop=_er_decision.refreshed_stop,
                        modified_target=_er_decision.refreshed_target,
                        entry_policy="translate_lte_1R",
                        exit_policy="runner_1R_0.5R",
                        detachment_ticks=_er_decision.detachment_ticks,
                        detachment_r=_er_decision.detachment_r,
                        failed_gates=[] if _er_decision.outcome == "REFRESHED" else [_er_decision.outcome],
                        reject_reason=None if _er_decision.outcome == "REFRESHED" else _er_decision.reason,
                        fillable_state="FILLED" if _er_decision.outcome == "REFRESHED" else "REJECTED",
                        hypothetical_fill_price=_er_decision.refreshed_entry,
                        terminal_state="OPEN" if _er_decision.outcome == "REFRESHED" else "REJECTED",
                        event_id=_er_control_campaign_record["event_id"],
                    )
                if _er_mode == "shadow" and _er_decision.outcome == "REFRESHED":
                    _er_opened = open_shadow_position(
                        log_dir,
                        instrument=_er_root,
                        strategy=_er_candidate.get("strategy"),
                        direction=_er_decision.direction,
                        entry=_er_decision.refreshed_entry,
                        stop=_er_decision.refreshed_stop,
                        target=_er_decision.refreshed_target,
                        entry_ts=bar_ts,
                        refresh_policy="translate",
                        detachment_ticks=_er_decision.detachment_ticks,
                        detachment_r=_er_decision.detachment_r,
                        campaign_record=_er_modified_campaign_record,
                    )
                    if _er_modified_campaign_record is not None:
                        if not _er_opened:
                            # The control arm for this event_id was written above,
                            # so dropping the modified arm here would leave an
                            # unpaired control and condition A/B coverage on slot
                            # availability. Record it as not-filled instead.
                            #
                            # open_shadow_position() collapses two causes into
                            # False: an occupied slot, and an OSError persisting
                            # the shadow state. Only claim SHADOW_SLOT_OCCUPIED
                            # when a pending position is POSITIVELY observed --
                            # otherwise an infrastructure failure would be filed
                            # as clean campaign evidence. A verification that
                            # cannot read the state is itself unverified.
                            try:
                                _er_pending = get_pending_shadow_position(
                                    log_dir, _er_root, _er_candidate.get("strategy")
                                )
                            except Exception:  # noqa: BLE001 — unreadable == unverified
                                _er_pending = None
                            _er_open_failure = (
                                "SHADOW_SLOT_OCCUPIED"
                                if _er_pending is not None
                                else "SHADOW_STATE_OPEN_FAILED"
                            )
                            _er_modified_campaign_record = {
                                **_er_modified_campaign_record,
                                "fillable_state": "REJECTED",
                                "terminal_state": "REJECTED",
                                "reject_reason": _er_open_failure,
                                "exit_reason": _er_open_failure,
                                "exit_timestamp": bar_ts,
                                "hypothetical_fill_price": None,
                                "failed_gates": [
                                    *(_er_modified_campaign_record.get("failed_gates") or []),
                                    _er_open_failure,
                                ],
                            }
                        append_forward_campaign_record(log_dir, _er_modified_campaign_record)
                elif _er_modified_campaign_record is not None:
                    append_forward_campaign_record(log_dir, _er_modified_campaign_record)
            except Exception:  # noqa: BLE001 — entry-refresh audit must never break decisions
                logger.debug("entry-refresh decision skipped", exc_info=True)
                entry_refresh_audit = None

    if decision.decision != "TRADE" or decision.setup is None:
        if (
            five_min_enabled()
            and decision.setup is not None
            and (
                "ENTRY_DETACHED_FROM_PRICE" in decision.failed_gates
                or "COUNTERTREND_REQUIRES_5M" in decision.failed_gates
            )
        ):
            try:
                arm_fifteen_min_setup(
                    state.instrument,
                    log_dir,
                    setup=decision.to_dict()["setup"],
                    payload=payload.model_dump(),
                    for_date=for_date,
                )
            except OSError as _exc:
                logger.warning("5m feed: setup arm skipped: %s", _exc)
        journal_entry = decision.to_dict()
        journal_entry["event_id"] = getattr(payload, "event_id", None)
        journal_entry["timeframe_minutes"] = bar_timeframe_minutes
        journal_entry["strategy_state"] = {
            "strat_4hr_retrigger": dict(daily_state.four_hr_retrigger_state),
            "strat_212_122": dict(daily_state.strat_212_122_state),
            "strat_322_first_live": dict(
                daily_state.strat_322_first_live_state
            ),
        }
        journal_entry["context"] = _market_state_context(state, _decision_direction(decision))
        if shadow_candidates:
            journal_entry["shadow_candidates"] = shadow_candidates
        _annotate_candidate_locations(journal_entry, state)
        if mnq_proof_audit is not None:
            journal_entry["mnq_orb_reclaim_proof_audit"] = mnq_proof_audit
        if mnq_breakout_proof_audit is not None:
            journal_entry["mnq_orb_breakout_proof_audit"] = mnq_breakout_proof_audit
        if mnq_vwap_hold_proof_audit is not None:
            journal_entry["mnq_vwap_hold_proof_audit"] = mnq_vwap_hold_proof_audit
        if entry_refresh_audit is not None:
            journal_entry["entry_refresh_audit"] = entry_refresh_audit
        gex_observed = _maybe_observe_gex(state, cfg)
        if gex_observed:
            journal_entry["gex_observed"] = gex_observed
        if _wall_ctx_dict:
            journal_entry["wall_context"] = _wall_ctx_dict
        if state.market_condition in ("RANGE_BOUND", "CHOPPY"):
            if _range_state_dict:
                journal_entry["range_state"] = _range_state_dict
            if _range_signal_dict:
                journal_entry["range_signal"] = _range_signal_dict
        try:
            journal.log_decision(journal_entry, None, for_date=today)
        except JournalWriteError as _jw_exc:  # no order on this path; latch is set
            _send_journal_write_alert(cfg, str(_jw_exc))
        if decision.setup is not None:
            result["candidate"] = _candidate_snapshot(
                setup=decision.setup,
                instrument=state.instrument,
                session=state.session,
                timeframe=state.ohlc.timeframe if state.ohlc else None,
                reject_code=decision.decision,
                reject_reason=decision.reason,
                blocking_gate=(
                    decision.failed_gates[-1] if decision.failed_gates else None
                ),
                event_id=result.get("event_id"),
            )
        _record_candidate_lifecycle(
            opportunity_candidate_ids,
            log_dir,
            today,
            "DECISION_BLOCKED",
            decision=decision.decision,
            failed_gates=list(decision.failed_gates or []),
        )
        return result

    # ── Step 3a: Per-instrument stop-width multiplier ─────────────────────────
    # MNQ's tight stops get swept then reverse (81% of stopped MNQ trades later
    # hit the original target vs 43% MES), so widen the stop (entry→stop risk) by
    # the configured multiplier BEFORE sizing/bracketing. Target is left fixed
    # (matches the validated backtest); the runner, when on, drops it anyway.
    # 1.0 / unset instrument = no change. Mutates the SetupDetail in place so the
    # journal records the actual stop used.
    _inverse_candidate_active = bool(
        mnq_breakout_inverse_decision is not None
        and mnq_breakout_inverse_decision.apply_override
    )
    _mult = (
        1.0
        if _inverse_candidate_active
        else apply_stop_multiplier(
            decision.setup,
            state.instrument,
            getattr(cfg, "stop_multiplier_per_instrument", {}) or {},
        )
    )
    if _mult != 1.0:
        logger.info(
            "stop-width ×%.2f on %s: stop→%s (R/R %.2f)",
            _mult, state.instrument, decision.setup.stop, decision.setup.rr_ratio,
        )

    # ── Step 3b: Score confluence ─────────────────────────────────────────────
    confluence = _score_setup(state, decision.setup)
    result["confidence_score"] = confluence.score
    result["confluence"] = {
        "score": confluence.score,
        "grade": confluence.grade,
        "factors": confluence.factors,
        "penalties": confluence.penalties,
    }
    journal_entry = decision.to_dict()
    journal_entry["event_id"] = getattr(payload, "event_id", None)
    journal_entry["timeframe_minutes"] = bar_timeframe_minutes
    journal_entry["strategy_state"] = {
        "strat_4hr_retrigger": dict(daily_state.four_hr_retrigger_state),
        "strat_212_122": dict(daily_state.strat_212_122_state),
        "strat_322_first_live": dict(
            daily_state.strat_322_first_live_state
        ),
    }
    journal_entry["context"] = _market_state_context(state, _decision_direction(decision))
    if shadow_candidates:
        journal_entry["shadow_candidates"] = shadow_candidates
    _annotate_candidate_locations(journal_entry, state)
    if mnq_proof_audit is not None:
        journal_entry["mnq_orb_reclaim_proof_audit"] = mnq_proof_audit
    if mnq_breakout_proof_audit is not None:
        journal_entry["mnq_orb_breakout_proof_audit"] = mnq_breakout_proof_audit
    if mnq_breakout_inverse_audit is not None:
        journal_entry["mnq_orb_breakout_inverse_audit"] = mnq_breakout_inverse_audit
    if mnq_vwap_hold_proof_audit is not None:
        journal_entry["mnq_vwap_hold_proof_audit"] = mnq_vwap_hold_proof_audit
    journal_entry["confluence"] = result["confluence"]
    gex_observed = _maybe_observe_gex(state, cfg)
    if gex_observed:
        journal_entry["gex_observed"] = gex_observed
    if _wall_ctx_dict:
        journal_entry["wall_context"] = _wall_ctx_dict
    if _range_signal_dict:
        journal_entry["shadow_range_signal"] = _range_signal_dict

    # ── Step 4: Risk validation ───────────────────────────────────────────────
    _inverse_paper_active = (
        mnq_breakout_inverse_decision is not None
        and mnq_breakout_inverse_decision.apply_override
    )
    _inverse_epoch_peak = None
    if _inverse_paper_active:
        if _inverse_epoch_start is None:
            raise ValueError("inverse paper candidate has no accounting epoch start")
        journal_balance, _inverse_epoch_peak = journal.get_account_state_since(
            cfg.position_sizing.starting_balance,
            _inverse_epoch_start,
            today,
        )
    else:
        journal_balance = journal.get_account_balance(
            cfg.position_sizing.starting_balance, today
        )
    if _inverse_paper_active:
        # Construct the isolated paper adapter directly. Do not even
        # instantiate the configured external broker before replacing it.
        broker = PaperBroker(
            starting_balance=journal_balance,
            slippage_ticks=1.0,
            pessimistic_both_hit=True,
            breakeven_at_1r=False,
            runner_mode=False,
            entry_fill_model="ioc_limit",
            entry_tolerance_ticks_by_root={
                "MNQ": ORB_INVERSE_MARKETABLE_TICKS
            },
        )
    else:
        broker = (
            _paper_broker(journal_balance, cfg)
            if simulate
            else _make_broker(starting_balance=journal_balance, cfg=cfg)
        )
    if (
        not _inverse_paper_active
        and _active_mnq_proof_decision is not None
        and _active_mnq_proof_decision.apply_override
        and _active_mnq_proof_decision.force_paper_broker
    ):
        # paper_sim mode: force a dedicated PaperBroker (market entry, runner
        # exit) regardless of the box's normal paper_mode/BROKER selection —
        # this proof mode never touches the real broker in paper_sim.
        broker = PaperBroker(
            starting_balance=journal_balance,
            slippage_ticks=float(getattr(cfg, "fill_slippage_ticks", 0.0) or 0.0),
            pessimistic_both_hit=bool(getattr(cfg, "fill_pessimistic_both_hit", False)),
            runner_mode=True,
            runner_activation_r=float(getattr(cfg, "runner_activation_r", 1.0) or 1.0),
            runner_trail_r=float(getattr(cfg, "runner_trail_r", 0.5) or 0.5),
            entry_fill_model="market",
        )
    account_balance = broker.get_account_balance()
    if account_balance is None:
        account_balance = journal_balance
    daily_state.account_balance = account_balance
    daily_state.account_peak_balance = (
        _inverse_epoch_peak
        if _inverse_paper_active
        else journal.get_account_peak_balance(
            cfg.position_sizing.starting_balance, today
        )
    )
    risk_engine = RiskEngine(config=cfg)
    recommended_contracts = risk_engine.recommended_contracts(
        state.instrument, account_balance
    )
    contracts = recommended_contracts
    if (
        mnq_breakout_inverse_decision is not None
        and mnq_breakout_inverse_decision.apply_override
    ):
        contracts = 1
        mnq_breakout_inverse_audit["recommended_contracts"] = recommended_contracts
        mnq_breakout_inverse_audit["submitted_contracts"] = contracts
    if decision.setup.direction_role == "COUNTERTREND_SCALP":
        contracts = 1
    # Tick-align entry/stop/target to valid broker prices.
    entry_px = _round_to_tick(decision.setup.entry, state.instrument)
    stop_px = _round_to_tick(decision.setup.stop, state.instrument)
    target_px = _round_to_tick(decision.setup.target, state.instrument)
    # Persist the real contract count + rounded prices into the journaled setup so
    # stateless resolution uses the correct quantity (was None → defaulted to 1).
    if isinstance(journal_entry.get("setup"), dict):
        journal_entry["setup"].update(
            {"contracts": contracts, "entry": entry_px, "stop": stop_px, "target": target_px}
        )
    trade_setup = TradeSetup(
        direction=decision.setup.direction,
        entry=entry_px,
        stop=stop_px,
        target=target_px,
        rr_ratio=decision.setup.rr_ratio,
        strategy=decision.setup.strategy,
        instrument=state.instrument,
        session=state.session,
        notes=decision.setup.notes,
        entry_time=decision.setup.entry_time or state.timestamp,
        contracts=contracts,
        confluence_grade=confluence.grade,
    )
    risk_result = risk_engine.validate(trade_setup, daily_state)

    # ── Wide-stop hypothetical-ledger lane (observe-only by default) ──────
    # Additive and isolated: reads/writes only its own journal, balance and
    # PaperBroker on an explicitly HYPOTHETICAL $4k/$6k ledger, and cannot
    # change `risk_result`, `broker`, `daily_state`, the real journal, or this
    # decision. Returns None on the common path (lane off, or not a member).
    # See docs/wide-stop-hypothetical-ledger-lane-spec-2026-09-07.md.
    try:
        from context.wide_stop_ledger_runtime import observe_candidate as _wide_stop_observe

        _wide_stop_audit = _wide_stop_observe(
            cfg=cfg,
            setup=trade_setup,
            global_risk_result=risk_result,
            log_dir=log_dir,
            for_date=today,
            market_price=(state.ohlc.close if state.ohlc is not None else None),
        )
        if _wide_stop_audit is not None:
            journal_entry["wide_stop_ledger"] = _wide_stop_audit
    except Exception as _wide_stop_exc:  # pragma: no cover - research lane only
        logger.warning("wide-stop ledger lane skipped: %s", _wide_stop_exc)
    if risk_result.approved and decision.setup.direction_role == "COUNTERTREND_SCALP":
        root = _contract_root(state.instrument) or state.instrument
        tick_size, tick_value = _symbol_economics(root)
        stop_ticks = abs(float(entry_px) - float(stop_px)) / tick_size
        planned_risk = stop_ticks * tick_value
        normal_budget = (
            float(account_balance or 0)
            * float(getattr(cfg, "max_account_risk_per_trade_percent", 1.0) or 1.0)
            / 100.0
        )
        countertrend_budget = normal_budget * 0.5
        if planned_risk > countertrend_budget:
            risk_result = RiskResult(
                result="REJECTED",
                failed_rule="countertrend_risk_cap",
                reason=(
                    f"Countertrend scalp risk ${planned_risk:.2f} exceeds "
                    f"50% risk budget ${countertrend_budget:.2f}; structural stop "
                    "is not tightened or widened."
                ),
            )
    risk_dict = {
        "result": risk_result.result,
        "failed_rule": risk_result.failed_rule,
        "reason": risk_result.reason,
    }
    result["risk"] = risk_dict
    _record_candidate_lifecycle(
        opportunity_candidate_ids,
        log_dir,
        today,
        "RISK_CHECK",
        risk_result=risk_result.result,
        risk_failed_rule=risk_result.failed_rule,
    )
    _client_order_id = None
    _execution_direction = None
    if not risk_result.approved:
        # Update journal entry decision before writing so the log reflects reality.
        journal_entry["decision"] = "RISK_REJECTED"
        journal_entry["reason"] = risk_result.reason or journal_entry.get("reason")
    else:
        # Mint the same deterministic identity the broker order already uses,
        # but do it before the intent is journaled so intent/order/outcome can be
        # joined exactly. strat_212/122 evidence is already decided by its watched
        # bar and never submits this normal bracket, so it deliberately carries no
        # broker client-order identity.
        if decision.setup.strategy not in (STRAT_212, STRAT_122):
            import hashlib as _hashlib
            _execution_direction = (
                mnq_breakout_inverse_audit["submitted_setup"]["direction"]
                if (
                    mnq_breakout_inverse_decision is not None
                    and mnq_breakout_inverse_decision.apply_override
                )
                else decision.setup.direction
            )
            _signal_identity = "|".join(
                str(part)
                for part in (
                    state.instrument,
                    decision.setup.strategy,
                    _execution_direction,
                    getattr(state, "timestamp", ""),
                )
            )
            _client_order_id = "AFS-" + _hashlib.sha1(_signal_identity.encode()).hexdigest()[:24]
            journal_entry["client_order_id"] = _client_order_id
        # Confirmed-execution model (2026-07-10, EXECUTION_STATE_BUG fix): the
        # pre-broker row is an INTENT, not an open position. Log it as
        # decision="TRADE_INTENT" so NO reader (get_open_position /
        # _compute_daily_state / risk gates / reconciler / status) treats it as an
        # open, counted trade. The authoritative decision="TRADE" row — the only row
        # any reader treats as an open position — is written ONLY after the broker
        # confirms an OPEN position with order ids, further below.
        journal_entry["decision"] = "TRADE_INTENT"
    try:
        journal.log_decision(journal_entry, risk_dict, for_date=today)
    except JournalWriteError as _jw_exc:
        # FI-5 fix (D2): if the intent cannot be recorded, nothing is sent.
        _send_journal_write_alert(cfg, str(_jw_exc))
        result["decision"] = "BLOCKED_JOURNAL_UNWRITABLE"
        result["reason"] = "The trade journal could not be written; no order was sent."
        return result

    if not risk_result.approved:
        result["decision"] = "RISK_REJECTED"
        result["candidate"] = _candidate_snapshot(
            setup=decision.setup,
            instrument=state.instrument,
            session=state.session,
            timeframe=state.ohlc.timeframe if state.ohlc else None,
            reject_code=risk_result.failed_rule,
            reject_reason=risk_result.reason,
            blocking_gate=risk_result.failed_rule,
            contracts=contracts,
            entry=entry_px,
            stop=stop_px,
            target=target_px,
            event_id=result.get("event_id"),
        )
        if risk_result.failed_rule in {"circuit_breaker", "max_daily_loss", "max_drawdown"}:
            logger.warning("CIRCUIT_BREAKER: %s", risk_result.reason)
        return result

    # ── Step 4b: strat_212/122 — the watched bar already decided this ────────
    # strategy/strat_212_122.py's causal resolver only ever hands back a
    # candidate for strat_212/strat_122 once the watched bar has already
    # shown what happened to the armed order: it triggered and is still
    # open (OPEN, priced at its causal fill — gap-through-at-open or the
    # exact boundary, never the naive structural level), it triggered and
    # closed same-bar (pre_resolved WIN/LOSS), or it never triggered at all
    # (no candidate, handled upstream of this point). In every one of these
    # cases the outcome already exists as of this bar's close — no real
    # order, on ANY broker including Tradovate, was ever armed ahead of the
    # watched bar to have captured it causally. Submitting a fresh order now
    # (at whatever price the market happens to be after the fact) would be a
    # completely different, unrelated trade — never do that on a live
    # broker connection; refuse instead. PaperBroker/replay carry the
    # already-decided outcome forward directly: an OPEN position is
    # restored at its causal fill and left open for normal future-bar
    # resolution; a RESOLVED outcome is journaled directly with no broker
    # order and no P&L fabrication (the exit price is exactly what the
    # watched bar already showed).
    if decision.setup.strategy in (STRAT_212, STRAT_122):
        if not isinstance(broker, PaperBroker):
            logger.warning(
                "strat_212/122 candidate already decided by the watched bar "
                "on a live broker connection — no order was ever armed "
                "ahead of it; refusing to submit a substitute order. "
                "%s %s entry=%s pre_resolved=%s",
                decision.setup.strategy, decision.setup.direction,
                decision.setup.entry, decision.setup.pre_resolved,
            )
            result["decision"] = "NO_TRADE"
            result["reason"] = (
                "strat_212/122 candidate has no live-broker equivalent "
                "order to submit — no order was armed ahead of the watched "
                "bar that already decided this outcome."
            )
            return result

        if decision.setup.pre_resolved is not None:
            _pre = decision.setup.pre_resolved
            broker.restore_position(
                instrument=state.instrument,
                direction=decision.setup.direction,
                entry=entry_px,
                stop=stop_px,
                target=target_px,
                contracts=contracts,
            )
            fill = broker.force_resolve(_pre["result"], float(_pre["exit_price"]))
            fill.exit_reason = _pre["exit_reason"]
            journal.log_outcome(
                critical=True,  # FI-5 fix (F4): this journal feeds the RiskEngine
                instrument=fill.instrument,
                session=state.session,
                result=fill.result,
                entry_price=fill.entry_price,
                exit_price=fill.exit_price,
                exit_reason=fill.exit_reason,
                pnl_ticks=fill.pnl_ticks,
                pnl_dollars=fill.pnl_dollars,
                contracts=fill.contracts,
                for_date=today,
                strategy=decision.setup.strategy,
                execution_audit={"source": "strat_212_122_same_bar_resolution"},
            )
            daily_state.trade_count += 1
            daily_state.realized_pnl_dollars += float(fill.pnl_dollars or 0.0)
            if fill.result == "LOSS":
                daily_state.consecutive_losses += 1
                daily_state.last_loss_at = state.timestamp
            elif fill.result in ("WIN", "BREAKEVEN"):
                daily_state.consecutive_losses = 0
            result["decision"] = "RESOLVED_EVIDENCE"
            result["resolution"] = fill.result
            return result

        # OPEN: already triggered inside the watched bar at its causal fill
        # price (decision.setup.entry). Carry it forward as an open
        # position — never resubmit it as a fresh order at post-close price.
        broker.restore_position(
            instrument=state.instrument,
            direction=decision.setup.direction,
            entry=entry_px,
            stop=stop_px,
            target=target_px,
            contracts=contracts,
        )
        journal_entry = decision.to_dict()
        journal_entry["decision"] = "TRADE"
        journal_entry["event_id"] = getattr(payload, "event_id", None)
        journal_entry["timeframe_minutes"] = bar_timeframe_minutes
        journal_entry["strategy_state"] = {
            "strat_4hr_retrigger": dict(daily_state.four_hr_retrigger_state),
            "strat_212_122": dict(daily_state.strat_212_122_state),
            "strat_322_first_live": dict(
                daily_state.strat_322_first_live_state
            ),
        }
        journal_entry["context"] = _market_state_context(state, _decision_direction(decision))
        try:
            journal.log_decision(
                journal_entry,
                {"result": "APPROVED"},
                for_date=today,
            )
        except JournalWriteError as _jw_exc:
            _send_journal_write_alert(cfg, str(_jw_exc))
            result["decision"] = "BLOCKED_JOURNAL_UNWRITABLE"
            result["reason"] = "The trade journal could not be written; the position was not recorded."
            return result
        daily_state.trade_count += 1
        daily_state.has_open_position = True
        result["decision"] = "TRADE"
        result["fill"] = {
            "status": "OPEN",
            "instrument": state.instrument,
            "direction": decision.setup.direction,
            "entry": entry_px,
            "stop": stop_px,
            "target": target_px,
        }
        return result

    # ── Step 5: Execute bracket order ────────────────────────────────────────
    # Safety: if the broker itself reports live env, block unless the config
    # flag agrees. This catches TRADOVATE_ENV=live overriding LIVE_TRADING_ENABLED.
    if getattr(broker, "is_live", False) and not getattr(cfg, "live_trading_enabled", False):
        logger.error(
            "BLOCKED: broker.is_live=True but live_trading_enabled=False — "
            "set LIVE_TRADING_ENABLED=true in config to allow real orders"
        )
        result["decision"] = "LIVE_TRADING_BLOCKED"
        return result

    # `_client_order_id` was minted before TRADE_INTENT so the append-only
    # journal and broker order share one identity. This fallback preserves the
    # pre-existing order behavior if a future control-flow change reaches Step 5
    # without the earlier persistence block.
    if _client_order_id is None:
        import hashlib as _hashlib
        _execution_direction = decision.setup.direction
        _signal_identity = "|".join(
            str(part)
            for part in (
                state.instrument,
                decision.setup.strategy,
                _execution_direction,
                getattr(state, "timestamp", ""),
            )
        )
        _client_order_id = "AFS-" + _hashlib.sha1(_signal_identity.encode()).hexdigest()[:24]

    order = BracketOrder(
        instrument=state.instrument,
        direction=decision.setup.direction,
        entry=entry_px,
        stop=stop_px,
        target=target_px,
        rr_ratio=decision.setup.rr_ratio,
        strategy=decision.setup.strategy,
        notes=decision.setup.notes,
        contracts=contracts,
        client_order_id=_client_order_id,
        contract_hint=payload.contract_hint,
        force_market_entry=bool(_active_mnq_proof_decision and _active_mnq_proof_decision.force_market_entry),
        force_runner_exit=bool(_active_mnq_proof_decision and _active_mnq_proof_decision.force_runner_exit),
        min_rr_ratio=float(getattr(cfg, "min_rr_ratio", 2.0)),
        max_dollar_risk=(
            (
                abs(float(entry_px) - float(stop_px)) / _tick_size_for(state.instrument)
                + float((getattr(cfg, "entry_tolerance_ticks_by_root", {}) or {}).get(state.instrument, 0) or 0)
            )
            * _tick_value_for(state.instrument)
            * contracts
        ),
        max_stop_ticks=float((getattr(cfg, "max_stop_ticks", {}) or {}).get(state.instrument, 0) or 0) or None,
        max_slippage_ticks=float(
            (getattr(cfg, "entry_tolerance_ticks_by_root", {}) or {}).get(state.instrument, 0) or 0
        ) or None,
        execution_model="anchored_structure",
        # This gate protects external broker fills. Paper/proof lanes keep their
        # isolated simulator contract and use the shared formula only in explicit
        # parity/replay studies.
        post_fill_validation_required=not isinstance(broker, PaperBroker),
    )
    if (
        mnq_breakout_inverse_decision is not None
        and mnq_breakout_inverse_decision.apply_override
    ):
        order = mirror_mnq_orb_breakout_order(order)

    # ── Schedule-mode execution gate (Phase 3 safety chokepoint) ──────────────
    # In "current" this always allows (no behavior change). always_on_shadow
    # suppresses ALL orders; always_on_paper allows only paper_eligible_sessions.
    # demo_execution_hold_sessions denies external-broker placement for the
    # listed sessions while paper/proof routes keep collecting evidence.
    from adaptive.execution_gate import order_placement_allowed
    _allowed, _gate_reason = order_placement_allowed(
        schedule_mode=getattr(cfg, "schedule_mode", "current"),
        session=state.session,
        live_trading_enabled=getattr(cfg, "live_trading_enabled", False),
        paper_eligible_sessions=getattr(cfg, "paper_eligible_sessions", []),
        demo_execution_hold_sessions=getattr(
            cfg, "demo_execution_hold_sessions", []
        ),
        broker_is_paper=isinstance(broker, PaperBroker),
    )
    if not _allowed:
        logger.info("Order suppressed by schedule gate: %s", _gate_reason)
        result["decision"] = "SHADOW_NO_ORDER"
        result["gate_reason"] = _gate_reason
        _record_candidate_lifecycle(
            opportunity_candidate_ids,
            log_dir,
            today,
            "ORDER_SUPPRESSED",
            broker_result="NOT_SENT",
            gate_reason=_gate_reason,
        )
        journal.log_order_suppression(
            instrument=state.instrument,
            session=state.session,
            final_decision="SHADOW_NO_ORDER",
            gate_reason=_gate_reason,
            strategy=order.strategy,
            signal_timestamp=state.timestamp.isoformat() if state.timestamp else None,
            client_order_id=order.client_order_id,
            for_date=today,
        )
        return result

    # ── Final working-order recheck (execution-safety gate) ──────────────────
    # Immediately before sending a real order: re-read the broker's own order
    # book for this account. A working/pending order the local journal/paper
    # state doesn't know about (manual intervention, a crashed prior run, an
    # order placed outside this system) must block a new entry, not be
    # silently missed. Only meaningful for a real broker connection — PaperBroker
    # cannot have this conflict (execute_bracket already refuses a second
    # concurrent order internally: `self._position is not None or
    # self._pending_stop_entry is not None`) and has no order book to read.
    # Gated on "not PaperBroker" rather than broker.is_live: TradovateBroker.is_live
    # is True ONLY for TRADOVATE_ENV=live, not demo, but this recheck must run for
    # Tradovate demo too (demo is the realistic dry run for this exact gate).
    if getattr(cfg, "working_order_recheck_enabled", True) and not isinstance(broker, PaperBroker):
        _wo_reason = None
        try:
            from execution.live_preflight import (
                TERMINAL_ORDER_STATUSES,
                _list_orders,
                _order_status,
            )

            _account_id = getattr(broker, "_account_id", None)
            _existing_orders = _list_orders(broker)
            _working = [
                o for o in _existing_orders
                if _order_status(o) not in TERMINAL_ORDER_STATUSES
                and (_account_id is None or o.get("accountId") in (None, _account_id))
            ]
            if _working:
                _wo_reason = (
                    f"working_order_conflict: {len(_working)} working order(s) on account"
                )
        except Exception as exc:
            # Fail closed: an unreadable order book is NOT the same as "no
            # working orders." Never treat a failed read as clear.
            logger.warning("Working-order recheck failed to read broker state: %s", exc)
            _wo_reason = f"order_state_unreadable: {exc}"

        # Position recheck (FI-3): the journal's open-position gate already
        # stopped every position we KNOW about, so any open position the broker
        # still reports here is unreconciled (a lost submit, an uncancelled
        # order that filled later, manual activity). Never stack a new entry on
        # it. Same fail-closed rule: an unreadable position list is not flat.
        if not _wo_reason:
            try:
                from execution.live_preflight import _list_positions, _position_qty

                _account_id = getattr(broker, "_account_id", None)
                _open_positions = [
                    p for p in _list_positions(broker)
                    if (_account_id is None or p.get("accountId") in (None, _account_id))
                    and abs(_position_qty(p)) > 0
                ]
                if _open_positions:
                    _wo_reason = (
                        f"broker_position_unreconciled: {len(_open_positions)} "
                        "open position(s) on account"
                    )
            except Exception as exc:
                logger.warning("Position recheck failed to read broker state: %s", exc)
                _wo_reason = f"position_state_unreadable: {exc}"

        if _wo_reason:
            logger.info("Order suppressed by working-order recheck: %s", _wo_reason)
            result["decision"] = "ORDER_SUPPRESSED"
            result["gate_reason"] = _wo_reason
            _record_candidate_lifecycle(
                opportunity_candidate_ids,
                log_dir,
                today,
                "ORDER_SUPPRESSED",
                broker_result="NOT_SENT",
                gate_reason=_wo_reason,
            )
            journal.log_order_suppression(
                instrument=state.instrument,
                session=state.session,
                final_decision="ORDER_SUPPRESSED",
                gate_reason=_wo_reason,
                strategy=order.strategy,
                signal_timestamp=state.timestamp.isoformat() if state.timestamp else None,
                client_order_id=order.client_order_id,
                for_date=today,
            )
            return result

    # Diagnostic-only tracing around the broker call (EXECUTION_STATE_BUG
    # investigation, 2026-07-10): confirms whether execute_bracket is reached
    # and what it actually returns, independent of whether the broker's own
    # internal success/failure logging fires. No behavior depends on these
    # log lines — safe to remove once the mechanism is understood.
    logger.info(
        "EXEC_TRACE pre-submit: instrument=%s strategy=%s direction=%s "
        "entry=%s stop=%s target=%s broker=%s paper_mode=%s broker_env=%s",
        order.instrument, order.strategy, order.direction,
        order.entry, order.stop, order.target,
        type(broker).__name__, getattr(cfg, "paper_mode", None),
        getattr(getattr(broker, "config", None), "env", None),
    )
    if mnq_proof_decision is not None and mnq_proof_decision.apply_override:
        # Record the campaign attempt right before the real broker call — a
        # schedule-gate/working-order suppression above never reaches here, so
        # a legitimately-retried attempt is not falsely deduped. Recorded
        # whether or not this attempt fills.
        record_campaign_attempt(
            log_dir,
            orb_high=getattr(state.orb, "high", None) if state.orb else None,
            orb_low=getattr(state.orb, "low", None) if state.orb else None,
            direction=decision.setup.direction,
            for_date=for_date,
        )
    elif mnq_breakout_proof_decision is not None and mnq_breakout_proof_decision.apply_override:
        record_orb_breakout_campaign_attempt(
            log_dir,
            orb_high=getattr(state.orb, "high", None) if state.orb else None,
            orb_low=getattr(state.orb, "low", None) if state.orb else None,
            direction=decision.setup.direction,
            for_date=for_date,
        )
    elif mnq_vwap_hold_proof_decision is not None and mnq_vwap_hold_proof_decision.apply_override:
        record_vwap_hold_campaign_attempt(
            log_dir,
            direction=decision.setup.direction,
            for_date=for_date,
        )
    # Proof-lane paper market entry fills at the LIVE price (decision bar's
    # close — the same reference the entry-sanity guard uses), never at the
    # anchored plan level. Only the forced PaperBroker takes this argument;
    # Tradovate's force_market_entry is a real Market order and needs nothing.
    _proof_market_px = (
        state.ohlc.close
        if (
            state.ohlc is not None
            and isinstance(broker, PaperBroker)
            and _active_mnq_proof_decision is not None
            and _active_mnq_proof_decision.apply_override
            and _active_mnq_proof_decision.force_market_entry
        )
        else None
    )
    _inverse_ioc_market_px = (
        state.ohlc.close
        if (
            state.ohlc is not None
            and mnq_breakout_inverse_decision is not None
            and mnq_breakout_inverse_decision.apply_override
        )
        else None
    )
    _paper_market_px = (
        _inverse_ioc_market_px
        if _inverse_ioc_market_px is not None
        else _proof_market_px
        if _proof_market_px is not None
        else (
            state.ohlc.close
            if (
                state.ohlc is not None
                and isinstance(broker, PaperBroker)
                and getattr(broker, "_entry_fill_model", None) == "ioc_limit"
            )
            else None
        )
    )
    if not isinstance(broker, PaperBroker) and not str(getattr(order, "client_order_id", "") or "").strip():
        logger.error("BLOCKED Tradovate order: missing client_order_id")
        result["decision"] = "BLOCKED_CLIENT_ORDER_ID_REQUIRED"
        result["fill"] = {"status": "CANCELLED", "reason": "CLIENT_ORDER_ID_REQUIRED"}
        return result
    _submit_ts = datetime.now(timezone.utc)
    fill = (
        broker.execute_bracket(order, market_price=_paper_market_px)
        if _paper_market_px is not None
        else broker.execute_bracket(order)
    )
    _cancel_ts = datetime.now(timezone.utc)
    logger.info(
        "EXEC_TRACE post-submit: instrument=%s fill_result=%s fill_reason=%s "
        "order_ids_present=%s",
        order.instrument, fill.result, getattr(fill, "reason", None),
        bool(getattr(broker, "_last_order_ids", None)),
    )
    _record_candidate_lifecycle(
        opportunity_candidate_ids,
        log_dir,
        today,
        "BROKER_RESULT",
        broker_result=fill.result,
    )
    # ── Ambiguous submit (FI-1): the order may exist at the broker ──────────
    # A timeout / missing orderId / unconfirmed entry is NOT proof of "no
    # position". Look at the broker once: only a definitive flat position AND
    # no live order on the account books CANCELLED; anything else journals the
    # attempt as an OPEN trade marked AMBIGUOUS_SUBMIT, which the per-bar
    # resolver (real exit) or the reconciler (phantom clear) then settles.
    _ambiguous_submit = None
    _flat_confirmed_audit = None
    if _fill_needs_reconciliation(fill):
        _audit = {
            "reason": getattr(fill, "exit_reason", None) or "RECONCILE_REQUIRED",
            "broker_truth": "reconcile_required",
            "execution_state": "RECONCILE_REQUIRED",
            "execution_audit": getattr(fill, "execution_audit", None),
        }
        logger.error(
            "RECONCILE_REQUIRED: %s %s — %s; not booking CANCELLED and not clearing exposure",
            order.instrument, order.direction, _audit["reason"],
        )
        _send_ambiguous_submit_alert(cfg, order, _audit)
        result["decision"] = "RECONCILE_REQUIRED"
        result["fill"] = {
            "status": "UNKNOWN",
            "execution_state": "RECONCILE_REQUIRED",
            "instrument": state.instrument,
            "direction": order.direction,
            "entry": order.entry,
            "stop": order.stop,
            "target": order.target,
            "reason": _audit["reason"],
            "execution_audit": getattr(fill, "execution_audit", None),
        }
        return result
    if (
        fill.result != "OPEN"
        and not isinstance(broker, PaperBroker)
        and str(getattr(fill, "exit_reason", "") or "") in _AMBIGUOUS_SUBMIT_REASONS
    ):
        _truth = _ambiguous_submit_broker_truth(broker)
        _audit = {"reason": fill.exit_reason, "broker_truth": _truth}
        if _truth == "flat_confirmed":
            _flat_confirmed_audit = {
                **(getattr(fill, "execution_audit", None) or {}),
                "ambiguous_submit": _audit,
            }
        else:
            _ambiguous_submit = _audit

    if fill.result != "OPEN" and _ambiguous_submit is None:
        # Broker did NOT establish a position. A CANCELLED result is an EXPECTED
        # IOC limit no-fill (the broker accepted the order; the limit just didn't
        # fill) — log it at WARNING so it doesn't pollute error counts / alerting.
        # Anything else (rejected / exception / naked-flatten) is a genuine
        # execution failure: log ERROR and fire the live-order-blocked alert.
        _post_fill_failed = str(getattr(fill, "exit_reason", "") or "").startswith("POST_FILL_INVALID")
        if fill.result == "CANCELLED" and not _post_fill_failed:
            logger.warning(
                "ENTRY_NOT_FILLED: %s %s — limit not filled (CANCELLED)",
                order.instrument, order.direction,
            )
        else:
            logger.error("ORDER FAILED: %s %s — %s", order.instrument, order.direction, fill.result)
            if os.getenv("BROKER", "paper").strip().lower() == "tradovate":
                try:
                    from notifications.discord_notifier import send_operational_alert
                    send_operational_alert(
                        cfg,
                        "🚨 Order did not stay open — check Tradovate\n"
                        f"Trade: {_pe.side(order.direction)} {_pe.contracts(order.contracts)} "
                        f"{_pe.market(order.instrument)}\n"
                        f"Prices: entry {_pe.price(order.entry)}, stop-loss {_pe.price(order.stop)}, "
                        f"profit target {_pe.price(order.target)}\n"
                        "What happened: "
                        f"{_pe.order_problem(getattr(fill, 'exit_reason', None) or fill.result)}\n"
                        "What the bot did: it is not counting this as an open trade\n"
                        "What to do: check Tradovate that no position is open\n"
                        f"-# details: {getattr(fill, 'exit_reason', None) or fill.result}",
                    )
                except Exception as exc:  # pragma: no cover - notification must never affect trading
                    logger.warning("Live-order-blocked Discord alert failed: %s", exc)
        # The decision was journaled as a TRADE (open) above, but the broker did
        # NOT establish a position (rejected / no-fill / naked-flattened). Book a
        # CANCELLED outcome NOW so the journal doesn't carry a phantom-open that
        # blocks this instrument until the 20-min reconciler sweeps it. Mirrors the
        # reconciler's own clear, and via CANCELLED-not-counted it also un-counts
        # the failed attempt from the daily/session trade limits.
        journal.log_outcome(
            critical=True,  # FI-5 fix (F4): this journal feeds the RiskEngine
            instrument=order.instrument,
            session=state.session,
            result="CANCELLED",
            entry_price=float(getattr(fill, "entry_price", None) or order.entry),
            exit_price=getattr(fill, "exit_price", None),
            exit_reason=(
                getattr(fill, "exit_reason", None)
                if _post_fill_failed
                else f"execution_failed:{fill.result}"
            ),
            pnl_ticks=getattr(fill, "pnl_ticks", None),
            pnl_dollars=getattr(fill, "pnl_dollars", None),
            contracts=order.contracts,
            for_date=today,
            no_fill_reason=getattr(fill, "no_fill_reason", None),
            order_type=getattr(fill, "order_type", None),
            broker_status_raw=fill.exit_reason,
            strategy=order.strategy,
            signal_timestamp=state.timestamp.isoformat() if state.timestamp else None,
            submit_timestamp=_submit_ts.isoformat(),
            cancel_timestamp=_cancel_ts.isoformat(),
            seconds_until_cancel=(_cancel_ts - _submit_ts).total_seconds(),
            requested_entry=order.entry,
            # Not currently captured anywhere in the execution path (no live
            # quote/order-book snapshot at submit or cancel time) — reserved
            # for future instrumentation rather than faked.
            last_price_at_submit=None,
            last_price_at_cancel=None,
            best_bid_at_submit=None,
            best_ask_at_submit=None,
            ticks_moved_from_entry=None,
            client_order_id=order.client_order_id,
            execution_audit=(
                _flat_confirmed_audit
                if _flat_confirmed_audit is not None
                else getattr(fill, "execution_audit", None)
            ),
        )
        daily_state.has_open_position = False
        result["decision"] = "BLOCKED_EXECUTION_FAILED"
        result["fill"] = {
            "status": fill.result,
            "instrument": state.instrument,
            "direction": order.direction,
            "entry": order.entry,
            "stop": order.stop,
            "target": order.target,
        }
        return result

    # ── Broker returned OPEN: confirm before journaling an open position ──────
    # Fail closed if either adapter reports OPEN without its required identity:
    # structured broker ids for real adapters, or the synthetic PAPER-* id for
    # the internal simulator. Never journal an untraceable confirmed trade.
    _order_ids = getattr(broker, "_last_order_ids", None)
    _requires_order_ids = not isinstance(broker, PaperBroker)
    _paper_order_id = getattr(fill, "paper_order_id", None)
    _confirmation_missing = (
        (_requires_order_ids and not _order_ids)
        or (isinstance(broker, PaperBroker) and not _paper_order_id)
    )
    if _confirmation_missing and _requires_order_ids and _ambiguous_submit is None:
        # A real broker SAID the position is open; missing ids make it
        # untraceable, not flat (FI-1). Journal it open as AMBIGUOUS_SUBMIT.
        _ambiguous_submit = {
            "reason": "ORDER_CONFIRMATION_MISSING",
            "broker_truth": "broker_reported_open",
        }
    if _confirmation_missing and _ambiguous_submit is None:
        logger.error(
            "ORDER_CONFIRMATION_MISSING: %s %s — broker returned OPEN but no order "
            "ids; failing closed (not marking open, not counting the trade).",
            order.instrument, order.direction,
        )
        if _requires_order_ids and os.getenv("BROKER", "paper").strip().lower() == "tradovate":
            try:
                from notifications.discord_notifier import send_operational_alert
                send_operational_alert(
                    cfg,
                    "🚨 Live order blocked — check Tradovate now\n"
                    f"Trade: {_pe.side(order.direction)} {_pe.contracts(order.contracts)} "
                    f"{_pe.market(order.instrument)}\n"
                    f"Prices: entry {_pe.price(order.entry)}, stop-loss {_pe.price(order.stop)}, "
                    f"profit target {_pe.price(order.target)}\n"
                    "What happened: Tradovate said the order went through but sent back no order "
                    "number, so the bot can't track it\n"
                    "What the bot did: to be safe, it is NOT treating this as an open trade\n"
                    "What to do: open Tradovate and check whether a position is open\n"
                    "-# details: broker reported OPEN with no order ids",
                )
            except Exception as exc:  # pragma: no cover - notification must never affect trading
                logger.warning("Order-confirmation-missing Discord alert failed: %s", exc)
        # Book a non-open CANCELLED so the attempt is un-counted and audit-visible,
        # exactly like the non-OPEN path. no_fill_reason distinguishes it from a
        # plain IOC no-fill for the taxonomy.
        journal.log_outcome(
            critical=True,  # FI-5 fix (F4): this journal feeds the RiskEngine
            instrument=order.instrument,
            session=state.session,
            result="CANCELLED",
            entry_price=order.entry,
            exit_price=None,
            exit_reason="order_confirmation_missing:OPEN_without_order_identity",
            pnl_ticks=0.0,
            pnl_dollars=0.0,
            contracts=order.contracts,
            for_date=today,
            no_fill_reason="ORDER_CONFIRMATION_MISSING",
            order_type=getattr(fill, "order_type", None),
            broker_status_raw=fill.exit_reason,
            strategy=order.strategy,
            signal_timestamp=state.timestamp.isoformat() if state.timestamp else None,
            submit_timestamp=_submit_ts.isoformat(),
            cancel_timestamp=_cancel_ts.isoformat(),
            seconds_until_cancel=(_cancel_ts - _submit_ts).total_seconds(),
            requested_entry=order.entry,
            client_order_id=order.client_order_id,
        )
        daily_state.has_open_position = False
        result["decision"] = "BLOCKED_ORDER_CONFIRMATION_MISSING"
        result["fill"] = {
            "status": "ORDER_CONFIRMATION_MISSING",
            "instrument": state.instrument,
            "direction": order.direction,
            "entry": order.entry,
            "stop": order.stop,
            "target": order.target,
        }
        return result

    if isinstance(broker, PaperBroker):
        journal_entry["paper_order_id"] = _paper_order_id

    # Broker confirmed an OPEN position (with order ids on a real broker). NOW write
    # the authoritative decision="TRADE" row — the ONLY row any reader treats as an
    # open, counted position — carrying the same full payload as the TRADE_INTENT row.
    journal_entry["decision"] = "TRADE"
    if _ambiguous_submit is not None:
        journal_entry["execution_state"] = "AMBIGUOUS_SUBMIT"
        journal_entry["ambiguous_submit"] = _ambiguous_submit
        logger.error(
            "AMBIGUOUS_SUBMIT: %s %s — %s (broker_truth=%s); journaling OPEN until "
            "the resolver or reconciler proves the broker state",
            order.instrument, order.direction,
            _ambiguous_submit["reason"], _ambiguous_submit["broker_truth"],
        )
        _send_ambiguous_submit_alert(cfg, order, _ambiguous_submit)
    if (
        mnq_breakout_inverse_decision is not None
        and mnq_breakout_inverse_decision.apply_override
        and isinstance(journal_entry.get("setup"), dict)
    ):
        journal_entry["setup"] = {
            **journal_entry["setup"],
            "direction": order.direction,
            "entry": order.entry,
            "stop": order.stop,
            "target": order.target,
            "contracts": order.contracts,
        }
    # Proof-lane market entry: the paper fill was at the LIVE price, not the
    # anchored plan. Position reconstruction (get_open_position -> restore_
    # position) and P&L both resolve from THIS row's setup.entry, so the
    # confirmed row must carry the actual fill; the anchored plan remains on
    # the TRADE_INTENT row and in the proof audit's would_be_setup.
    _proof_fill_entry = (
        None if _ambiguous_submit is not None else getattr(fill, "entry_price", None)
    )
    if _proof_fill_entry is not None and isinstance(journal_entry.get("setup"), dict):
        journal_entry["requested_entry"] = order.entry
        journal_entry["setup"] = {**journal_entry["setup"], "entry": _proof_fill_entry}
        journal_entry["actual_fill_entry_price"] = _proof_fill_entry
        if _proof_market_px is not None:
            journal_entry["proof_fill_entry_price"] = _proof_fill_entry
    if getattr(fill, "execution_audit", None) is not None:
        journal_entry["execution_audit"] = fill.execution_audit
    _trade_row_lost = None
    try:
        journal.log_decision(journal_entry, risk_dict, for_date=today)
    except JournalWriteError as _jw_exc:
        # FI-5 fix: the order is already at the broker but the book has no
        # record of it. The latch (set in _append) blocks every new entry;
        # report it as unrecorded, never as a clean TRADE.
        _trade_row_lost = str(_jw_exc)

    logger.info(
        "TRADE: %s %s %sc @ %s stop %s target %s",
        order.instrument, order.direction, order.contracts, order.entry, order.stop, order.target,
    )
    if five_min_trigger:
        # Consume the 15M authority only after the broker confirms an OPEN
        # position. Risk/schedule/capacity blocks and IOC no-fills may retry
        # within the short arm TTL.
        clear_armed_setup(state.instrument, log_dir, for_date)
    daily_state.trade_count += 1
    daily_state.has_open_position = True

    # Persist the broker's OSO order ids next to the open position so a restart can
    # restore order-id exit attribution (see resolve_position) rather than degrade
    # to price-matching. Tradovate only — PaperBroker has none, so this is skipped.
    # Fail-soft: a persistence hiccup must never affect trading.
    try:
        if _order_ids:
            journal.log_order_ids(
                instrument=order.instrument,
                session=state.session,
                order_ids=_order_ids,
                for_date=today,
                stop=decision.setup.stop,
                exit_mode=getattr(cfg, "exit_mode", "static"),
                client_order_id=order.client_order_id,
            )
    except Exception as _exc:  # pragma: no cover - persistence must never break trading
        logger.warning("order-id persist skipped: %s", _exc)

    result["fill"] = {
        "status": "OPEN",
        "instrument": state.instrument,
        "direction": order.direction,
        "entry": (
            _proof_fill_entry if _proof_fill_entry is not None else order.entry
        ),
        "stop": order.stop,
        "target": order.target,
        "rr_ratio": order.rr_ratio,
        "strategy": order.strategy,
        "contracts": order.contracts,
        "paper_order_id": _paper_order_id,
        "execution_audit": getattr(fill, "execution_audit", None),
    }

    if _trade_row_lost is not None:
        _send_journal_write_alert(cfg, _trade_row_lost, order=order)
        result["decision"] = "JOURNAL_WRITE_FAILED_OPEN"
        result["reason"] = "The order was sent but the trade journal could not record it."
        result["fill"]["status"] = "UNRECORDED"
        return result

    if _ambiguous_submit is not None:
        # Unconfirmed position: no companion candidate from it.
        result["decision"] = "AMBIGUOUS_SUBMIT_OPEN"
        result["fill"]["status"] = "AMBIGUOUS_OPEN"
        result["fill"]["ambiguous_submit"] = _ambiguous_submit
        return result

    # Companion options paper lane: a fully-approved, OPENED futures trade derives an
    # internal paper options candidate (Signa-gated). Fail-soft, audit-only; never
    # mutates futures state/journal/counts. No-op unless the lane is enabled.
    _maybe_create_companion(cfg, state, decision, order, result)
    return result


# ─── Helpers ──────────────────────────────────────────────────────────────────

# Broker results where the order may have reached Tradovate even though no
# position was confirmed (FI-1). DUPLICATE_CLIENT_ORDER_ID and
# SUBMIT_AMBIGUOUS_UNRECONCILED are refusals to re-send: nothing new was sent.
_AMBIGUOUS_SUBMIT_REASONS = frozenset({
    "TRADOVATE_ORDER_ERROR",
    "TRADOVATE_NO_ORDER_ID",
    "ENTRY_UNCONFIRMED",
    "CANCEL_UNCONFIRMED",  # FI-4: a resting entry's cancel was not confirmed
})


def _ambiguous_submit_broker_truth(broker) -> str:
    """One read-only look after an ambiguous submit. Only a definitive flat
    position read AND no live order on the account is "flat_confirmed"."""
    try:
        from execution.live_preflight import (
            TERMINAL_ORDER_STATUSES,
            _list_orders,
            _order_status,
        )

        confirmed, position = broker.get_position_snapshot()
        if not confirmed:
            return "position_unconfirmed"
        if position is not None:
            return "position_open"
        account_id = getattr(broker, "_account_id", None)
        live = [
            o for o in _list_orders(broker)
            if _order_status(o) not in TERMINAL_ORDER_STATUSES
            and (account_id is None or o.get("accountId") in (None, account_id))
        ]
        return "orders_working" if live else "flat_confirmed"
    except Exception as exc:
        logger.warning("Ambiguous-submit broker read failed: %s", exc)
        return "broker_state_unreadable"


_journal_alert_sent = False


def _send_journal_write_alert(cfg, reason: str, order=None) -> None:
    """One operator alert per process when the trade journal becomes unwritable
    (FI-5 fix, operator D1). Sent whatever the broker is: the paper path has no
    broker-side backstop at all."""
    global _journal_alert_sent
    if _journal_alert_sent:
        return
    _journal_alert_sent = True
    trade = ""
    if order is not None:
        trade = (
            f"Trade sent but NOT recorded: {_pe.side(order.direction)} "
            f"{_pe.contracts(order.contracts)} {_pe.market(order.instrument)}\n"
        )
    try:
        from notifications.discord_notifier import send_operational_alert
        send_operational_alert(
            cfg,
            "🚨 Trade journal cannot be written — new trades stopped\n"
            f"{trade}"
            "What happened: the bot could not save a trade record (usually a full disk)\n"
            "What the bot did: it has stopped opening new trades; exits still run\n"
            "What to do: free disk space, check the broker for open positions, then restart the bot\n"
            f"-# details: JOURNAL_WRITE_FAILED {reason}",
        )
    except Exception as exc:  # pragma: no cover - notification must never affect trading
        logger.warning("Journal-write Discord alert failed: %s", exc)


_two_setup_failure_alerted: set[str] = set()


def _alert_two_setup_lane_failed(cfg, exc: BaseException) -> None:
    """One alert per day when the two-setup demo lane raises. Never raises."""
    try:
        day = datetime.now(timezone.utc).date().isoformat()
        if day in _two_setup_failure_alerted:
            return
        _two_setup_failure_alerted.add(day)
        from notifications.discord_notifier import send_operational_alert

        send_operational_alert(
            cfg,
            "🚨 Demo two-setup lane stopped — no new two-setup demo trades\n"
            "What happened: the lane hit an error while handling a bar\n"
            "What the bot did: skipped the lane for this bar; 4HR and other lanes are unchanged\n"
            "What to do: check the Tradovate demo account for two-setup orders\n"
            f"-# details: TWO_SETUP_DEMO_LANE_FAILED {type(exc).__name__}: {str(exc)[:200]}",
        )
    except Exception:  # pragma: no cover - notification must never affect trading
        logger.warning("two-setup lane alert failed", exc_info=True)


def _fill_needs_reconciliation(fill) -> bool:
    """UNKNOWN is unresolved execution, not a cancelled-reason membership."""
    if getattr(fill, "result", None) == "UNKNOWN":
        return True
    audit = getattr(fill, "execution_audit", None) or {}
    return isinstance(audit, dict) and audit.get("execution_state") == "RECONCILE_REQUIRED"


def _send_reconcile_required_alert(cfg, block: dict) -> None:
    """Startup/unresolved alert. A notifier failure does not clear the block."""
    ids = [str(item) for item in (block or {}).get("client_order_ids") or [] if item]
    try:
        store = OrderSubmissionStore()
        if ids and not any(store.claim_alert(item) for item in ids):
            return
    except Exception:
        logger.warning("reconcile-required alert dedupe failed", exc_info=True)
    try:
        from notifications.discord_notifier import send_operational_alert
        send_operational_alert(
            cfg,
            "🚨 Broker submission needs reconciliation — new entries stopped\n"
            f"Client ids: {', '.join(ids) or 'unavailable'}\n"
            "What happened: an order may already exist at the broker and the bot cannot prove it is flat\n"
            "What the bot did: it will not open a new trade until that order is identified\n"
            "What to do: check Tradovate for working orders and positions before any restart retry\n"
            f"-# details: RECONCILE_REQUIRED {block.get('reason')}",
        )
    except Exception as exc:  # pragma: no cover - notification must never affect trading
        logger.warning("Reconcile-required Discord alert failed: %s", exc)


def _send_ambiguous_submit_alert(cfg, order, ambiguous: dict) -> None:
    if os.getenv("BROKER", "paper").strip().lower() != "tradovate":
        return
    try:
        from notifications.discord_notifier import send_operational_alert
        send_operational_alert(
            cfg,
            "🚨 Order status unknown — check Tradovate now\n"
            f"Trade: {_pe.side(order.direction)} {_pe.contracts(order.contracts)} "
            f"{_pe.market(order.instrument)}\n"
            f"Prices: entry {_pe.price(order.entry)}, stop-loss {_pe.price(order.stop)}, "
            f"profit target {_pe.price(order.target)}\n"
            "What happened: the bot could not confirm whether Tradovate accepted this order\n"
            "What the bot did: it is treating this as an OPEN trade until Tradovate confirms, "
            "and it will not place another order meanwhile\n"
            "What to do: open Tradovate and check whether a position is open\n"
            f"-# details: AMBIGUOUS_SUBMIT {ambiguous.get('reason')} "
            f"broker_truth={ambiguous.get('broker_truth')}",
        )
    except Exception as exc:  # pragma: no cover - notification must never affect trading
        logger.warning("Ambiguous-submit Discord alert failed: %s", exc)



def _companion_provider_and_store(cfg: SystemConfig):
    """Build a read-only Public chain provider + companion ledger. Returns
    (provider, store) or None if the lane is disabled/misconfigured. Never raises."""
    try:
        from options_companion.chain_provider import PublicChainProvider
        from options_companion.store import OptionsCompanionStore

        provider = PublicChainProvider(
            base_url=getattr(cfg, "public_base_url", "https://api.public.com"),
            api_key=os.getenv("PUBLIC_API_KEY", "").strip(),
            account_id=os.getenv("PUBLIC_ACCOUNT_ID", "").strip(),
        )
        store = OptionsCompanionStore(
            getattr(
                cfg,
                "options_companion_sqlite_path",
                str(options_companion_sqlite_path()),
            )
        )
        return provider, store
    except Exception:  # noqa: BLE001 — companion setup must never affect futures
        logger.warning("companion provider/store init failed", exc_info=True)
        return None


def _maybe_create_companion(cfg: SystemConfig, state, decision, order, result: dict) -> None:
    """Post-fill hook: derive a paper options companion from an OPENED futures trade.

    Fail-soft and isolated — a companion error must NEVER affect the futures result.
    Gated on cfg.options_companion_enabled. Attaches audit to result["companion"].
    """
    if not getattr(cfg, "options_companion_enabled", False):
        return
    try:
        built = _companion_provider_and_store(cfg)
        if built is None:
            return
        provider, store = built
        from options_companion.evaluator import CompanionConfig, run_companion_create

        companion_cfg = CompanionConfig(
            enforce_signa_gate=getattr(cfg, "options_companion_strict_signa", True),
        )
        result["companion"] = run_companion_create(
            state=state,
            futures_instrument=state.instrument,
            futures_direction=decision.setup.direction,
            provider=provider,
            store=store,
            config=companion_cfg,
            now=state.timestamp,
            futures_timestamp=state.timestamp.isoformat() if state.timestamp else None,
        )
    except Exception:  # noqa: BLE001 — never break futures on a companion error
        logger.warning("companion create hook failed", exc_info=True)


def _maybe_resolve_companions(cfg: SystemConfig, state) -> None:
    """Per-webhook hook: refresh open companion paper marks. Fail-soft, isolated."""
    if not getattr(cfg, "options_companion_enabled", False):
        return
    try:
        built = _companion_provider_and_store(cfg)
        if built is None:
            return
        provider, store = built
        from options_companion.resolver import run_companion_resolve

        run_companion_resolve(provider, store, now=state.timestamp)
    except Exception:  # noqa: BLE001 — never break ingestion on a companion error
        logger.warning("companion resolve hook failed", exc_info=True)


def _observe_alert_contract_identity(payload: AlertPayload, instrument: str, log_dir: str) -> None:
    """#960 / design #966, OBSERVE ONLY: record the alert's asserted dated contract
    against the symbol the Tradovate adapter's own rule would route to today.

    Gives roll-seam evidence while no orders are sent (shadow mode). Uses the
    broker's existing `_front_month_symbol` and its ET trading date — no new
    roll rule, no network. Never raises and never changes the decision.

    Recorded for every MNQ/MES bar, WITH OR WITHOUT a hint: a missing hint is a
    CONTRACT_IDENTITY_UNKNOWN row, so the Pine price-proof's false-null rate is
    measurable (#968 §8). Other roots are recorded only if they carry a hint.
    """
    try:
        from zoneinfo import ZoneInfo

        from execution.contract_identity import SUPPORTED_ROOTS, compare, record_observation, verdict_row
        from execution.tradovate_broker import _front_month_symbol

        if not payload.contract_hint and str(instrument).upper() not in SUPPORTED_ROOTS:
            return

        today_et = datetime.now(ZoneInfo("America/New_York")).date()
        routed = _front_month_symbol(instrument, today_et)
        verdict = compare(payload.contract_hint, routed, context_date=today_et)
        record_observation(log_dir, verdict_row(
            verdict,
            source="alert",
            instrument=instrument,
            ticker=payload.ticker,
            bar_ts=_safe_bar_ts(payload),
            timeframe=payload.timeframe,
            routed_basis="_front_month_symbol(ET date) — the adapter's routing rule, predicted",
        ))
    except Exception:  # noqa: BLE001 — observation must never affect ingestion
        logger.warning("contract identity alert observation failed", exc_info=True)


def _maybe_enrich_payload_with_signa(payload: AlertPayload, cfg: SystemConfig) -> None:
    """Best-effort Signa shadow enrichment. Never raises, never blocks."""
    if not getattr(cfg, "signa_api_enabled", False):
        return
    try:
        from sources.signa_client import enrich_payload_with_signa
        signal = enrich_payload_with_signa(payload, cfg)
        if signal and not signal.ok:
            logger.info("Signa enrichment skipped: %s", signal.error)
    except Exception as exc:  # pragma: no cover - defensive guard
        logger.warning("Signa enrichment failed: %s", exc)


def _maybe_observe_gex(state, cfg: SystemConfig) -> Optional[dict]:
    """Observe-only GEX context for the journal, computed in-house from the
    Public.com chain (sources/gex_observer.py).

    Disabled by default (gex_observe_enabled). When on, returns a compact GEX
    record (net GEX / gamma-flip / walls for the instrument's tracking ETF) to be
    journaled as `gex_observed`. NEVER mutates state.gex or the gex_gate — this
    exists so the GEX shadow analysis can measure whether the gamma context
    predicts our outcomes BEFORE letting it gate anything. Never raises, blocks.
    """
    if not getattr(cfg, "gex_observe_enabled", False):
        return None
    try:
        from sources.gex_observer import observe_gex
        record = observe_gex(getattr(state, "instrument", ""), cfg)
        if record and record.get("ok"):
            return record
        return None
    except Exception as exc:  # pragma: no cover - defensive guard
        logger.warning("GEX observe failed: %s", exc)
        return None


def _notify_force_close(
    *,
    instrument: str,
    reason: str,
    contracts: int,
    pnl_dollars: float,
    config,
    simulate: bool = False,
) -> None:
    """Fire a Discord notification when a position is force-closed.

    Force-close means the candle feed or position tracking has drifted —
    the operator should investigate. Runs in a background thread so it
    never blocks the webhook response. Simulated paper/replay closes never
    notify live operator channels. Prefers the DiscordRouter "error" channel
    when configured; falls back to the legacy single webhook URL.
    """
    if simulate:
        return
    import threading
    from notifications.discord_notifier import _post_json
    import json as _json

    message = (
        f"⚠️ Safety net closed an open {instrument} trade\n"
        f"Trade: {_pe.contracts(contracts)} {_pe.market(instrument)}\n"
        f"Result: {_pe.money(pnl_dollars)}\n"
        f"Why: {_pe.exit_reason(reason)}\n"
        "What to check: the bot's price feed or its record of the open position may be out of "
        "step with Tradovate\n"
        f"-# details: FORCE_CLOSE ({reason})"
    )

    def _send():
        try:
            from notifications.discord_router import DiscordRouter

            router = DiscordRouter()
            if router.is_enabled("error"):
                router.send("error", message)
                return
        except Exception as exc:
            logger.debug("Discord error route unavailable: %s", exc)
        # Legacy fallback — gated on its OWN config, independent of the router
        # attempt above, so an unset DISCORD_WEBHOOK_URL never suppresses the
        # router path (that was the bug: these checks used to gate the entire
        # function, before the router was ever tried).
        if not getattr(config, "discord_notifications_enabled", False):
            return
        url = getattr(config, "discord_webhook_url", "")
        if not url:
            return
        try:
            from notifications.discord_card import post_card_or_text

            post_card_or_text(
                lambda body: _post_json(url, _json.dumps(body).encode("utf-8"), {"Content-Type": "application/json"}),
                message,
                source="force-close",
            )
        except Exception as exc:
            from notifications.discord_router import redact_webhooks

            logger.warning("Force-close Discord notification failed: %s", redact_webhooks(exc))

    threading.Thread(target=_send, daemon=True).start()


def _notify_trade_closed(
    *,
    fill,
    session: str,
    day_pnl_dollars: float,
    config,
    simulate: bool = False,
) -> None:
    """Send one fail-soft live broker outcome notification in the background."""
    if simulate:
        return

    import threading

    pnl = float(fill.pnl_dollars or 0.0)
    ticks = float(fill.pnl_ticks or 0.0)
    if fill.result == "WIN":
        icon, label = "🟢", "won"
    elif fill.result == "LOSS":
        icon, label = "🔴", "lost"
    else:
        icon, label = "⚪", "broke even"
    points = abs(ticks) * _tick_size_for(fill.instrument)
    points_sign = "+" if ticks >= 0 else "-"
    reason = fill.exit_reason or "CLOSED"
    message = (
        f"{icon} Practice trade {label} {_pe.money(pnl)}\n"
        f"Trade: {_pe.side(fill.direction)} {_pe.contracts(fill.contracts)} {_pe.market(fill.instrument)}\n"
        f"Prices: in at {_pe.price(fill.entry_price)}, out at {_pe.price(fill.exit_price)}\n"
        f"Price move: {points_sign}{points:.2f} points\n"
        f"How it ended: {_pe.exit_reason(reason)}\n"
        f"Session: {_pe.session(session)}\n"
        f"Profit today: {_pe.money(day_pnl_dollars)}"
    )

    def _send() -> None:
        try:
            from notifications.discord_router import DiscordRouter

            router = DiscordRouter()
            if router.is_enabled("daily_report"):
                router.send("daily_report", message)
                return
        except Exception as exc:
            logger.debug("Discord daily_report route unavailable: %s", exc)
        try:
            from notifications.discord_notifier import send_discord_alert

            send_discord_alert(config, message)
        except Exception as exc:
            logger.warning("Trade-closed Discord notification failed: %s", exc)

    threading.Thread(target=_send, daemon=True).start()


def _position_is_complete(pos: dict) -> bool:
    """All required keys present and non-None."""
    return all(pos.get(k) is not None for k in ("direction", "entry", "stop", "target"))


def _decision_direction(decision) -> str | None:
    setup = getattr(decision, "setup", None)
    if setup is not None and getattr(setup, "direction", None) is not None:
        return setup.direction
    return None


def _shared_signa_snapshot_db_path() -> str | None:
    """Resolve the scanner's existing snapshot DB; never use the companion DB.

    Futures only reads the scanner database, never creates it or calls Signa.
    An explicitly configured scanner path must exist; do not silently switch
    to another database if that path is absent.
    """
    try:
        configured = os.getenv("OPTIONS_SCANNER_SQLITE_PATH", "").strip()
        path = (
            Path(configured)
            if configured
            else Path(os.getenv("LOG_DIR", "logs")) / "options_scanner.sqlite"
        )
        return str(path) if path.is_file() else None
    except (OSError, ValueError):  # evidence-only; missing context fails closed
        return None


def _market_state_context(state, futures_direction: str | None = None) -> dict:
    """Public, JSON-safe snapshot of the market state derived from the alert."""
    context = {
        "instrument": state.instrument,
        "session": state.session,
        "timestamp": state.timestamp.isoformat(),
        "close": state.ohlc.close,
        "timeframe": state.ohlc.timeframe,
        "vwap": {
            "value": state.vwap.value,
            "price_vs_vwap": state.vwap.price_vs_vwap,
            "reclaimed": state.vwap.reclaimed,
            "holding": state.vwap.holding,
            # Serialized so the journal can answer whether Pine actually sent
            # the field. It gates the vwap_rejection observer and is populated
            # live ONLY from payload.vwap_failed_reclaim, which defaults to
            # False — so an unset field and a genuine False were previously
            # indistinguishable in every recorded surface.
            "failed_reclaim": state.vwap.failed_reclaim,
        },
        "orb": {
            "high": state.orb.high,
            "low": state.orb.low,
            "status": state.orb.status,
        },
        "trend": {
            "direction": state.trend.direction if state.trend else None,
            "strength": state.trend.strength if state.trend else None,
        },
        "market_condition": state.market_condition,
        "previous_day": {
            "high": state.previous_day.high,
            "low": state.previous_day.low,
            "close": state.previous_day.close,
            "price_vs_pdh": state.previous_day.price_vs_pdh,
            "price_vs_pdl": state.previous_day.price_vs_pdl,
        },
        "volume": {
            "current_bar": state.volume.current_bar,
            "avg_bar": state.volume.avg_bar,
            "relative": state.volume.relative,
        },
        "strat": {
            "current_bar_type": state.strat.current_bar_type if state.strat else None,
            "previous_bar_type": state.strat.previous_bar_type if state.strat else None,
            "two_bars_back_type": state.strat.two_bars_back_type if state.strat else None,
            "strat_sequence": state.strat.strat_sequence if state.strat else None,
            "strat_trigger": state.strat.strat_trigger if state.strat else None,
            "strat_direction": state.strat.strat_direction if state.strat else None,
        },
        "htf": {
            "daily_direction": state.htf.daily_direction if state.htf else None,
            "four_hour_direction": state.htf.four_hour_direction if state.htf else None,
            "one_hour_direction": state.htf.one_hour_direction if state.htf else None,
            "ftfc_direction": state.htf.ftfc_direction if state.htf else None,
            "ftfc_aligned": state.htf.ftfc_aligned if state.htf else None,
        },
        "gex": {
            "gex_flip": state.gex.gex_flip if state.gex else None,
            "call_wall": state.gex.call_wall if state.gex else None,
            "put_wall": state.gex.put_wall if state.gex else None,
            "hvl": state.gex.hvl if state.gex else None,
            "max_pain": state.gex.max_pain if state.gex else None,
            "ghost": state.gex.ghost if state.gex else None,
            "mid_upper": state.gex.mid_upper if state.gex else None,
            "mid_lower": state.gex.mid_lower if state.gex else None,
            "vol_trigger_up": state.gex.vol_trigger_up if state.gex else None,
            "vol_trigger_down": state.gex.vol_trigger_down if state.gex else None,
            "gex_regime": state.gex.gex_regime if state.gex else None,
            "delta_bias": state.gex.delta_bias if state.gex else None,
        },
        "signa": {
            "grade": state.signa.grade if state.signa else None,
            "score": state.signa.score if state.signa else None,
            "daily_direction": state.signa.daily_direction if state.signa else None,
            "weekly_direction": state.signa.weekly_direction if state.signa else None,
        },
        "signa_futures_context": build_signa_futures_context(
            state,
            futures_direction=futures_direction,
            snapshot_db_path=_shared_signa_snapshot_db_path(),
            now=state.timestamp,
        ),
        "icc": {
            "phase": state.icc.phase if state.icc else None,
            "entry_signal": state.icc.entry_signal if state.icc else None,
            "indication_type": state.icc.indication_type if state.icc else None,
            "indication_level": state.icc.indication_level if state.icc else None,
            "last_swing_high": state.icc.last_swing_high if state.icc else None,
            "last_swing_low": state.icc.last_swing_low if state.icc else None,
            "correction_high": state.icc.correction_high if state.icc else None,
            "correction_low": state.icc.correction_low if state.icc else None,
            "stop_loss": state.icc.stop_loss if state.icc else None,
            "tp1": state.icc.tp1 if state.icc else None,
            "tp2": state.icc.tp2 if state.icc else None,
            "htf_phase": state.icc.htf_phase if state.icc else None,
        },
    }
    if state.structural_regime is not None:
        context.update(state.structural_regime)
    if state.structural_range_candidates:
        context["structural_range_candidates"] = state.structural_range_candidates
    if getattr(state, "location_context", None) is not None:
        context["location_context"] = state.location_context
    return context


def _annotate_candidate_locations(journal_entry: dict, state) -> None:
    """Attach per-candidate location fields (observation only) to every
    candidate_audit row and shadow candidate in a journal entry. Fail-soft:
    annotation must never break journaling."""
    loc = getattr(state, "location_context", None)
    if not loc:
        return
    try:
        from context.location_context import candidate_location
        for c in (journal_entry.get("candidate_audit") or []):
            if isinstance(c, dict) and "location" not in c:
                c["location"] = candidate_location(
                    loc, direction=c.get("direction"),
                    entry=c.get("entry"), target=c.get("target"))
        for c in (journal_entry.get("shadow_candidates") or []):
            if isinstance(c, dict) and "location" not in c:
                c["location"] = candidate_location(
                    loc, direction=c.get("direction"),
                    entry=c.get("entry"), target=c.get("target"))
    except Exception:  # noqa: BLE001 — evidence must never affect journaling
        logger.debug("candidate location annotation skipped", exc_info=True)


def _safe_bar_ts(payload: AlertPayload) -> str:
    """Best-effort ISO bar timestamp for journaling a pre-state-build rejection."""
    try:
        from webhook.state_builder import parse_timestamp
        return parse_timestamp(payload.timestamp).isoformat()
    except Exception:
        return str(payload.timestamp)


def normalize_timeframe_minutes(timeframe: object) -> Optional[int]:
    """Normalize a TradingView timeframe token to whole minutes.

    Accepts the forms TradingView's `{{interval}}` / `timeframe.period` emit:
        "15", "5", "1"        → minutes as-is
        "15m", "5min"         → minutes (strip suffix)
        "1h", "60"            → 60
        "1D"/"D", "1W"/"W"    → 1440 / 10080
    Returns None if the token cannot be parsed (treated as a mismatch).
    """
    if timeframe is None:
        return None
    s = str(timeframe).strip().lower()
    if not s:
        return None
    # Pure number → minutes (TradingView intraday intervals are minute counts).
    if s.isdigit():
        return int(s)
    # Day / week / month tokens.
    if s in ("d", "1d", "day", "1day"):
        return 1440
    if s in ("w", "1w", "week", "1week"):
        return 10080
    if s in ("m_month", "mo", "1mo", "month"):
        return 43200
    # Suffixed forms: 15m, 5min, 1h, 2h, 4h.
    import re
    match = re.fullmatch(r"(\d+)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours)", s)
    if match:
        value = int(match.group(1))
        unit = match.group(2)
        if unit.startswith("h"):
            return value * 60
        return value
    return None


def _check_timeframe(payload: AlertPayload, cfg: SystemConfig) -> Optional[dict]:
    """Return mismatch info if the alert's timeframe != the expected one, else None.

    Disabled (returns None) when expected_timeframe_minutes <= 0.
    """
    expected = int(getattr(cfg, "expected_timeframe_minutes", 15) or 0)
    if expected <= 0:
        return None
    received_raw = payload.timeframe
    received = normalize_timeframe_minutes(received_raw)
    if received == expected:
        return None

    def _label(minutes: Optional[int], raw: object) -> str:
        if minutes is None:
            return f"{raw!r}"
        if minutes % 1440 == 0:
            return f"{minutes // 1440}D"
        if minutes % 60 == 0:
            return f"{minutes // 60}h"
        return f"{minutes}m"

    exp_label = _label(expected, expected)
    recv_label = _label(received, received_raw)
    return {
        "expected": exp_label,
        "received": recv_label,
        "expected_minutes": expected,
        "received_minutes": received,
        "reason": (
            f"Live alert misconfigured: expected {exp_label} chart, "
            f"received {recv_label}. Recreate the TradingView alert on the "
            f"{exp_label} chart."
        ),
    }


def _bar_timeframe_minutes(payload: AlertPayload, cfg: SystemConfig) -> int:
    """Bar timeframe in minutes for gap detection: the payload's own timeframe,
    falling back to the configured expected timeframe (default 15)."""
    received = normalize_timeframe_minutes(payload.timeframe)
    if received and received > 0:
        return received
    expected = int(getattr(cfg, "expected_timeframe_minutes", 15) or 0)
    return expected if expected > 0 else 15


def _check_payload_quality(payload: AlertPayload, cfg: SystemConfig) -> Optional[str]:
    """
    Return a rejection reason string if the bar data is clearly bad, else None.
    Checks: non-finite or non-positive OHLC, contradictory OHLC (high < low),
    and stale bar timestamp.
    """
    # Before the high/low comparison: every comparison with NaN is False, so a
    # NaN price would otherwise pass (FI-5a/5b). TradingView renders an unset
    # Pine value as "NaN" in the alert body.
    for field_name in ("open", "high", "low", "close"):
        value = getattr(payload, field_name, None)
        try:
            ok = value is not None and math.isfinite(float(value)) and float(value) > 0
        except (TypeError, ValueError):
            ok = False
        if not ok:
            return f"Invalid OHLC: {field_name} {value!r} is not a finite positive price"
    if payload.high < payload.low:
        return f"Contradictory OHLC: high {payload.high} < low {payload.low}"

    max_staleness = int(getattr(cfg, "max_staleness_seconds", 300) or 0)
    if max_staleness > 0:
        try:
            from webhook.state_builder import parse_timestamp
            bar_open_ts = parse_timestamp(payload.timestamp)
            # TradingView stamps a bar with its OPEN time, so a freshly-closed
            # bar is already (timeframe) seconds old. Measure staleness from the
            # bar CLOSE instead — that keeps max_staleness a pure delivery-lag
            # budget, independent of the decision timeframe (5m vs 15m). Without
            # this, every 15m bar reads as ~900s old and trips the 600s cap.
            tf_digits = "".join(c for c in str(payload.timeframe) if c.isdigit())
            tf_minutes = int(tf_digits) if tf_digits else 0
            bar_close_ts = bar_open_ts + timedelta(seconds=tf_minutes * 60)
            age_seconds = (datetime.now(timezone.utc) - bar_close_ts).total_seconds()
            if age_seconds > max_staleness:
                return f"Stale bar: {int(age_seconds)}s past close (max {max_staleness}s)"
        except Exception as exc:
            return f"Invalid bar timestamp: {payload.timestamp!r} ({exc})"

    return None
