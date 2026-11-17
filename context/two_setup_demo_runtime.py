"""Tradovate DEMO runtime for the two-setup lane (MES/MNQ).

Policy, limits and state live in ``context/two_setup_demo_lane.py``. This
module adds only the broker envelope:

* Order type: ONE resting OSO per signal — parent entry + GTC Limit target +
  GTC Stop. The parent rests at the shadow entry price, the same level the
  shadow resolver treats as a touch fill:
    - entry beyond the signal-bar close in the trade direction -> ``StopLimit``
      with stop = limit = entry (triggers at the level, never fills worse);
    - entry at/behind the close -> ``Limit`` at entry (fills at entry or better).
  Never a market or marketable-through order, never a re-price. No chasing.
  The parent is ``Day``; the lane cancels it at 15:45 ET if still unfilled.
* Every order is tracked by its own broker order ids. Closure is read from the
  lane's own target/stop child orders, never from "contract is flat", because
  Tradovate nets every lane and 4HR on the same contract.
* EOD (15:45 ET): cancel the lane's own resting entries; for open positions
  cancel the lane's own two children and send one 1-lot offsetting market
  order. ``liquidateposition`` (whole contract) is never used by this lane.
* Its own order-submission store under ``two_setup_demo/order_submissions`` so
  a resting lane order (store state OPEN) never sits in the shared store that
  gates every other Tradovate entry.
* A demo broker only; a live broker raises before any request.
* 4HR priority on MNQ: when a 4HR entry is the other direction from a lane
  MNQ order, the lane steps aside (``four_hr_entry_gate``) — cancels its
  resting MNQ entries, closes its open MNQ positions by id — and those trades
  are journaled ``YIELDED_TO_4HR`` with ``valid_outcome=False``. 4HR enters
  only after the account is confirmed explained; otherwise 4HR is blocked.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import time as _time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from context import two_setup_demo_lane as lane
from context.bar_history import _parse_dt

logger = logging.getLogger(__name__)

ENTRY_LIMIT = "Limit"
ENTRY_STOP_LIMIT = "StopLimit"
#: A signal older than this at decision time is not placed (no chasing a
#: stale bar after a delayed webhook).
MAX_SIGNAL_AGE = timedelta(minutes=10)
EVENTS_PREFIX = "events_"
DAILY_METRICS_PREFIX = "daily_metrics_"
_LIVE_ORDER_STATES = {"working", "pending", "pendingnew", "accepted", "suspended",
                      "pendingreplace", "pendingcancel"}
_DEAD_ORDER_STATES = {"rejected", "canceled", "cancelled", "expired"}

#: 4HR has priority on MNQ. When a 4HR entry is the other direction from an
#: open/resting lane MNQ order, the lane steps aside: it cancels/closes its own
#: MNQ orders by id and 4HR enters once the account is confirmed explained.
YIELD_REASON = "YIELDED_TO_4HR"
#: Lock ordering: the lane takes lane-lock -> 4HR-lock; the 4HR gate holds the
#: 4HR lock and then takes the lane lock. Both are timed and the lane gives up
#: first, so the two can never deadlock and 4HR wins a collision.
LANE_WAITS_FOR_4HR_SECONDS = 15.0
FOUR_HR_WAITS_FOR_LANE_SECONDS = 60.0
LOCK_POLL_SECONDS = 0.05
#: After stepping aside the broker's position list can lag the close fill.
YIELD_ACCOUNT_CHECKS = 3
YIELD_ACCOUNT_CHECK_PAUSE_SECONDS = 1.0
_monotonic = _time.monotonic
_sleep = _time.sleep


# ─────────────────────────────── broker adapter ─────────────────────────────


class TradovateLaneAdapter:
    """Narrow, demo-only wrapper over ``TradovateBroker`` internals."""

    def __init__(self, broker) -> None:
        if getattr(broker, "is_live", True):
            raise ValueError("two-setup demo lane refuses a live broker")
        if str(getattr(getattr(broker, "config", None), "env", "")).lower() != "demo":
            raise ValueError("two-setup demo lane refuses a non-demo broker")
        self.broker = broker

    # -- entry ---------------------------------------------------------------
    def submit_resting_bracket(
        self, *, market: str, direction: str, entry: float, stop: float, target: float,
        entry_order_type: str, client_order_id: str, strategy: str,
    ) -> dict[str, Any]:
        from config.settings import guarded_hard_cap_refusal
        from execution.broker_interface import BracketOrder
        from execution.order_submission_store import OPEN, RECONCILE_REQUIRED, REJECTED, SUBMITTED
        from execution.tradovate_broker import _front_month_symbol
        from execution.tradovate_supervisor import tradovate_order_ready

        b = self.broker
        if guarded_hard_cap_refusal(lane.CONTRACTS_PER_ORDER):
            return {"result": "REFUSED", "reason": "MAX_CONTRACTS_HARD_CAP"}
        if entry_order_type not in {ENTRY_LIMIT, ENTRY_STOP_LIMIT}:
            return {"result": "REFUSED", "reason": "ENTRY_ORDER_TYPE_INVALID"}
        if not tradovate_order_ready():
            return {"result": "REFUSED", "reason": "BROKER_NOT_READY"}
        if not b._authenticate():
            return {"result": "REFUSED", "reason": "TRADOVATE_AUTH_FAILED"}
        account_block = b._verify_account_for_order()
        if account_block:
            return {"result": "REFUSED", "reason": str(account_block)}
        try:
            b._find_contract_id(market)
        except Exception:  # noqa: BLE001
            return {"result": "REFUSED", "reason": "CONTRACT_RESOLUTION_FAILED"}
        symbol = b._contract_symbol_cache.get(market)
        desired = _front_month_symbol(market, b._trading_date())
        if not symbol or desired is None or str(symbol).upper() != desired:
            return {"result": "REFUSED", "reason": "CONTRACT_IDENTITY_UNRESOLVED"}
        order = BracketOrder(
            instrument=market, direction=direction, entry=entry, stop=stop, target=target,
            rr_ratio=abs(target - entry) / abs(entry - stop), strategy=strategy,
            contracts=lane.CONTRACTS_PER_ORDER, client_order_id=client_order_id,
        )
        identity = b._contract_identity_gate(order, symbol)
        if identity.get("blocked"):
            return {"result": "REFUSED", "reason": str(identity.get("status"))}
        action, close_action = ("Buy", "Sell") if direction == "LONG" else ("Sell", "Buy")
        if entry_order_type == ENTRY_LIMIT:
            entry_leg = {"orderType": "Limit", "price": entry, "timeInForce": "Day"}
        else:
            entry_leg = {"orderType": "StopLimit", "stopPrice": entry, "price": entry,
                         "timeInForce": "Day"}
        body = {
            "accountSpec": b.config.username,
            "accountId": b._account_id,
            "action": action,
            "symbol": symbol,
            "orderQty": lane.CONTRACTS_PER_ORDER,
            **entry_leg,
            "isAutomated": True,
            "bracket1": {"action": close_action, "orderType": "Limit", "price": target,
                         "timeInForce": "GTC"},
            "bracket2": {"action": close_action, "orderType": "Stop", "stopPrice": stop,
                         "timeInForce": "GTC"},
            "clOrdId": client_order_id[:64],
        }
        blocked = b._guard_submission(order, client_order_id, symbol)
        if blocked is not None:
            reason = str(blocked.exit_reason or "SUBMISSION_GUARD")
            # Only a prior send of THIS id is ambiguous; any other guard means
            # nothing was sent now.
            if reason == "SUBMIT_AMBIGUOUS_UNRECONCILED":
                return {"result": "AMBIGUOUS", "reason": reason}
            return {"result": "REFUSED", "reason": reason}
        try:
            result = b._post("/order/placeOSO", body)
        except Exception as exc:  # noqa: BLE001 — transport uncertainty
            b._note_submission(client_order_id, RECONCILE_REQUIRED, last_error=str(exc)[:200],
                               evidence="transport")
            return {"result": "AMBIGUOUS", "reason": "TRADOVATE_ORDER_ERROR"}
        if not isinstance(result, dict):
            b._note_submission(client_order_id, RECONCILE_REQUIRED, last_error="malformed ack",
                               evidence="malformed")
            return {"result": "AMBIGUOUS", "reason": "TRADOVATE_MALFORMED_ACK"}
        failure = b._business_failure(result)
        if failure:
            b._note_submission(client_order_id, REJECTED, last_error=str(failure)[:200],
                               evidence="application_reject")
            return {"result": "REJECTED", "reason": "TRADOVATE_REJECTED",
                    "broker_reason": str(failure)[:200]}
        order_id = result.get("orderId") or (result.get("orderStatus") or {}).get("orderId")
        if not order_id:
            b._note_submission(client_order_id, RECONCILE_REQUIRED, last_error="missing orderId",
                               evidence="no_order_id")
            return {"result": "AMBIGUOUS", "reason": "TRADOVATE_NO_ORDER_ID"}
        ids = {"entry": order_id, "target": result.get("oso1Id"), "stop": result.get("oso2Id")}
        b._note_submission(client_order_id, SUBMITTED, parent_id=str(order_id), evidence="accepted")
        if ids["target"] is None or ids["stop"] is None:
            # No provable protective children: tear the parent down now.
            outcome = self.cancel_confirmed(order_id, ids["target"], ids["stop"])
            if outcome.get(order_id) == "dead":
                b._note_submission(client_order_id, OPEN, evidence="resting_tracked")
                return {"result": "REJECTED", "reason": "BRACKET_CHILD_IDS_MISSING",
                        "order_ids": ids, "store_open": True}
            return {"result": "AMBIGUOUS", "reason": "BRACKET_CHILD_IDS_MISSING", "order_ids": ids}
        # OPEN = accepted and tracked by the lane state; it is not a blocking
        # store state, so a resting lane order never blocks the next one.
        b._note_submission(client_order_id, OPEN, evidence="resting_tracked")
        return {"result": "RESTING", "reason": "ACCEPTED", "order_ids": ids,
                "entry_order_type": entry_order_type}

    def note_closed(self, client_order_id: str) -> None:
        from execution.order_submission_store import CLOSED

        self.broker._note_submission(client_order_id, CLOSED, evidence="lane_terminal")

    # -- reads ---------------------------------------------------------------
    def order_status(self, order_id) -> Optional[str]:
        """'filled' | 'working' | 'dead' | None (unknown — never assumed dead)."""
        if order_id is None:
            return None
        b = self.broker
        status = ""
        try:
            row = b._get(f"/order/item?id={order_id}")
            if isinstance(row, dict):
                status = str(row.get("ordStatus") or "").replace(" ", "").lower()
        except Exception:  # noqa: BLE001
            status = ""
        if not status:
            try:
                rows = b._get("/order/list")
                for row in rows if isinstance(rows, list) else []:
                    if row.get("id") == order_id:
                        status = str(row.get("ordStatus") or "").replace(" ", "").lower()
                        break
            except Exception:  # noqa: BLE001
                status = ""
        if status == "filled":
            return "filled"
        if status in _DEAD_ORDER_STATES:
            return "dead"
        if status in _LIVE_ORDER_STATES:
            return "working"
        if status == "completed":
            filled = b.entry_order_filled(order_id)
            if filled is True:
                return "filled"
            if filled is False:
                return "dead"
        return None

    def fill_price(self, order_id, market: str) -> Optional[float]:
        return self.broker._entry_fill_price(order_id, market)

    def cancel_confirmed(self, *order_ids) -> dict:
        """Cancel exactly these ids; per id 'dead' | 'filled' | 'unconfirmed'."""
        ids = [oid for oid in order_ids if oid is not None]
        self.broker._cancel_oso(*ids)
        out: dict = {}
        for oid in ids:
            if self.broker._cancel_confirmed(oid):
                out[oid] = "dead"
            elif self.order_status(oid) == "filled":
                out[oid] = "filled"
            else:
                out[oid] = "unconfirmed"
        return out

    def _exit_preflight(self, market: str) -> tuple[Optional[str], Optional[str]]:
        """(refusal reason or None, symbol): the entry path's broker-ready,
        login, account-pin and contract checks, for exit-side orders."""
        from execution.tradovate_broker import _front_month_symbol
        from execution.tradovate_supervisor import tradovate_order_ready

        b = self.broker
        if not tradovate_order_ready():
            return "BROKER_NOT_READY", None
        if not b._authenticate():
            return "TRADOVATE_AUTH_FAILED", None
        account_block = b._verify_account_for_order()
        if account_block:
            return str(account_block), None
        if b._account_id is None:
            return "ACCOUNT_UNRESOLVED", None
        try:
            b._find_contract_id(market)
        except Exception:  # noqa: BLE001
            return "CONTRACT_RESOLUTION_FAILED", None
        symbol = b._contract_symbol_cache.get(market)
        desired = _front_month_symbol(market, b._trading_date())
        if not symbol or desired is None or str(symbol).upper() != desired:
            return "CONTRACT_IDENTITY_UNRESOLVED", None
        return None, symbol

    def close_preflight(self, market: str) -> Optional[str]:
        """Refusal reason, or None when a close could be sent right now. Run
        BEFORE the protective children are cancelled."""
        return self._exit_preflight(market)[0]

    def close_at_market(self, *, market: str, direction: str, client_order_id: str) -> dict:
        """One-lot offsetting market order for ONE lane position.

        'refused' means nothing reached the book (a pre-send refusal or a
        broker business rejection); 'unknown' means it may have.
        """
        b = self.broker
        refusal, symbol = self._exit_preflight(market)
        if refusal:
            return {"status": "refused", "reason": refusal}
        body = {
            "accountSpec": b.config.username,
            "accountId": b._account_id,
            "action": "Sell" if direction == "LONG" else "Buy",
            "symbol": symbol,
            "orderQty": lane.CONTRACTS_PER_ORDER,
            "orderType": "Market",
            "isAutomated": True,
            "clOrdId": client_order_id[:64],
        }
        try:
            result = b._post("/order/placeorder", body)
        except Exception as exc:  # noqa: BLE001
            return {"status": "unknown", "reason": f"transport:{type(exc).__name__}"}
        if not isinstance(result, dict):
            return {"status": "unknown", "reason": "malformed_ack"}
        failure = b._business_failure(result)
        if failure:
            return {"status": "refused", "reason": f"rejected:{str(failure)[:120]}"}
        order_id = result.get("orderId")
        if not order_id:
            return {"status": "unknown", "reason": "no_order_id"}
        price = self.fill_price(order_id, market)
        if price is None:
            return {"status": "unknown", "reason": "close_fill_unconfirmed", "order_id": order_id}
        return {"status": "filled", "order_id": order_id, "fill_price": float(price)}

    def place_protective_stop(self, *, market: str, direction: str, stop: float,
                              client_order_id: str) -> dict:
        """Re-place a 1-lot GTC stop for ONE lane position whose close was
        refused after its bracket children were cancelled."""
        b = self.broker
        refusal, symbol = self._exit_preflight(market)
        if refusal:
            return {"status": "refused", "reason": refusal}
        body = {
            "accountSpec": b.config.username,
            "accountId": b._account_id,
            "action": "Sell" if direction == "LONG" else "Buy",
            "symbol": symbol,
            "orderQty": lane.CONTRACTS_PER_ORDER,
            "orderType": "Stop",
            "stopPrice": stop,
            "timeInForce": "GTC",
            "isAutomated": True,
            "clOrdId": client_order_id[:64],
        }
        try:
            result = b._post("/order/placeorder", body)
        except Exception as exc:  # noqa: BLE001
            return {"status": "unknown", "reason": f"transport:{type(exc).__name__}"}
        if not isinstance(result, dict):
            return {"status": "unknown", "reason": "malformed_ack"}
        failure = b._business_failure(result)
        if failure:
            return {"status": "refused", "reason": f"rejected:{str(failure)[:120]}"}
        order_id = result.get("orderId")
        if not order_id:
            return {"status": "unknown", "reason": "no_order_id"}
        if self.order_status(order_id) != "working":
            return {"status": "unknown", "reason": "stop_not_confirmed_working",
                    "order_id": order_id}
        return {"status": "working", "order_id": order_id}

    def account_state(self) -> tuple[dict[str, int], set]:
        """(signed net qty per root, working order ids). Raises when unreadable."""
        from execution.live_preflight import (
            TERMINAL_ORDER_STATUSES, _list_orders, _list_positions, _order_status, _position_qty,
        )

        b = self.broker
        net: dict[str, int] = {}
        for row in _list_positions(b):
            qty = _position_qty(row)
            if qty == 0:
                continue
            root = b._contract_id_to_name(row.get("contractId"))
            if root is None:
                raise ValueError("position on an unprovable contract")
            net[root] = net.get(root, 0) + int(qty)
        working = set()
        for row in _list_orders(b):
            if _order_status(row) in TERMINAL_ORDER_STATUSES:
                continue
            if row.get("id") is None:
                raise ValueError("working order without id")
            working.add(row["id"])
        return net, working


def _broker_factory(base_log_dir: Path):
    from execution.order_submission_store import OrderSubmissionStore
    from execution.tradovate_broker import TradovateBroker, TradovateConfig

    broker = TradovateBroker(config=TradovateConfig.from_env())
    if broker.config.env != "demo" or broker.is_live:
        raise ValueError("two-setup demo lane refuses a non-demo broker")
    if broker.config.expected_account_id is None:
        raise ValueError("two-setup demo lane requires TRADOVATE_EXPECTED_ACCOUNT_ID")
    broker._submission_store = OrderSubmissionStore(lane.lane_dir(base_log_dir) / "order_submissions")
    return broker


# ─────────────────────────────── journal / metrics ──────────────────────────


def _base_row(settings: lane.LaneSettings, event: str, **fields) -> dict[str, Any]:
    row = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "event": event,
        "lane": lane.LANE_ID,
        "evidence_lane": lane.LANE_ID,
        "evidence_class": lane.EVIDENCE_CLASS,
        # Never pooled with 4HR demo, shadow, paper or real-book evidence.
        "pooled_with": [],
        "promotion_path": False,
        "broker_environment": "demo",
        "live_trading_authorized": False,
        "epoch_start": settings.epoch_start,
        "contracts": lane.CONTRACTS_PER_ORDER,
    }
    row.update(fields)
    return row


def _append_event(base_log_dir: Path, day: str, row: dict[str, Any]) -> None:
    path = lane.lane_dir(base_log_dir) / f"{EVENTS_PREFIX}{day}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        handle.write(json.dumps(row, sort_keys=True, default=str) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _write_daily_metrics(base_log_dir: Path, state: dict[str, Any], settings) -> None:
    day = state["trading_date"]
    path = lane.lane_dir(base_log_dir) / f"{DAILY_METRICS_PREFIX}{day}.json"
    payload = {
        "lane": lane.LANE_ID,
        "evidence_class": lane.EVIDENCE_CLASS,
        "trading_date": day,
        "trading_day_boundary": "America/New_York calendar date; lane active 09:30-15:45 ET",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "peak_concurrent_positions": state["peaks"],
        "peak_open_risk_usd": state["peaks"].get("open_risk_usd", 0.0),
        "realized_net_pnl_usd": round(float(state["realized_net_pnl"]), 2),
        "closed_trades": int(state["closed_trades"]),
        "margin_used": lane.MARGIN_NOT_AVAILABLE,
        "margin_note": "no verified Tradovate demo margin read exists in this codebase",
        "settings": settings.public(),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, sort_keys=True, default=str) + "\n")
    os.replace(tmp, path)


def _metrics_fields(state, four_hr) -> dict[str, Any]:
    current = lane.update_peaks(state, four_hr)
    return {
        "concurrent_now": current,
        "peaks_today": json.loads(json.dumps(state["peaks"])),
        "margin_used": lane.MARGIN_NOT_AVAILABLE,
    }


def _alert(cfg, text: str) -> None:
    try:
        from notifications.discord_notifier import send_operational_alert

        send_operational_alert(cfg, text)
    except Exception:  # noqa: BLE001 — an alert never affects the lane
        logger.warning("two-setup demo alert failed", exc_info=True)


def _alert_manual_check(cfg, row: dict[str, Any], what: str) -> None:
    side = "Buy" if str(row.get("direction")).upper() == "LONG" else "Sell"
    _alert(
        cfg,
        "⚠️ Demo two-setup trade needs a manual check\n"
        f"Trade: {side} 1 {row.get('market')} ({row.get('setup')}) at {row.get('entry')}\n"
        f"What happened: {what}\n"
        "What the bot did: stopped new two-setup demo entries; 4HR is unchanged\n"
        "What to do: check the Tradovate demo account and close or cancel by hand\n"
        "-# details: TWO_SETUP_DEMO_RECONCILE_REQUIRED",
    )


# ─────────────────────────────── helpers ────────────────────────────────────


def client_order_id(candidate_key: str) -> str:
    return "t2-" + hashlib.sha256(candidate_key.encode("utf-8")).hexdigest()[:32]


def entry_order_type(direction: str, entry: float, bar_close: float) -> str:
    """StopLimit when price must travel to the entry; Limit otherwise."""
    if direction == "LONG":
        return ENTRY_STOP_LIMIT if entry > bar_close else ENTRY_LIMIT
    return ENTRY_STOP_LIMIT if entry < bar_close else ENTRY_LIMIT


def round_geometry(market: str, direction: str, entry: float, stop: float, target: float):
    """Tick grid. Entry/target nearest tick; stop rounded AWAY from entry so the
    order is never tighter than the shadow invalidation."""
    import math

    from config.futures_contracts import tick_size

    tick = tick_size(market)
    nearest = lambda p: round(round(float(p) / tick) * tick, 4)  # noqa: E731
    if direction == "LONG":
        r_stop = round(math.floor(float(stop) / tick + 1e-9) * tick, 4)
    else:
        r_stop = round(math.ceil(float(stop) / tick - 1e-9) * tick, 4)
    return nearest(entry), r_stop, nearest(target)


def dedupe_key(market: str, cand: dict[str, Any]) -> str:
    return "|".join([
        lane.LANE_ID, market, str(cand.get("strategy")), str(cand.get("direction")).upper(),
        f"{float(cand['entry']):.4f}", f"{float(cand['stop']):.4f}",
    ])


class LockBusy(RuntimeError):
    """A timed lock was not acquired before its deadline."""


@contextlib.contextmanager
def _timed_flock(path: Path, timeout_s: float, *, local_lock=None, create_parent: bool = True):
    """Exclusive flock on ``path`` (plus an optional in-process lock), giving
    up with LockBusy after ``timeout_s`` instead of waiting forever."""
    import fcntl

    deadline = _monotonic() + float(timeout_s)
    if local_lock is not None and not local_lock.acquire(timeout=max(0.0, float(timeout_s))):
        raise LockBusy(str(path))
    try:
        if create_parent:
            path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as handle:
            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if _monotonic() >= deadline:
                        raise LockBusy(str(path)) from None
                    _sleep(LOCK_POLL_SECONDS)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        if local_lock is not None:
            local_lock.release()


def _four_hr_lock(base_log_dir: Path):
    """The 4HR demo collector's own lock, so a lane submission and a 4HR
    entry never interleave their account checks on the shared account.

    Same file and in-process lock as ``wide_stop_forward_collector._collector_lock``
    but TIMED: the 4HR entry gate may hold this lock while it waits for the
    lane lock (to make the lane step aside), so the lane must give up first —
    the lane waits ``LANE_WAITS_FOR_4HR_SECONDS``, 4HR waits longer.
    """
    from context import wide_stop_forward_collector as collector
    from context import wide_stop_ledger_paper as ledger
    from context.wide_stop_demo_runtime import isolated_log_dir

    isolated = isolated_log_dir(base_log_dir)
    if not (isolated / ledger.JOURNAL_ROOT).is_dir():
        # 4HR demo has never run here: nothing to serialize with, and the
        # lane must not create files in the 4HR tree.
        return contextlib.nullcontext()
    path = isolated / collector.contract.JOURNAL_ROOT / ".forward_collector.lock"
    return _timed_flock(path, LANE_WAITS_FOR_4HR_SECONDS, local_lock=collector._LOCAL_LOCK)


def _lane_lock(base_log_dir: Path):
    import contextlib
    import fcntl

    @contextlib.contextmanager
    def _cm():
        path = lane.lane_dir(base_log_dir) / ".lane.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    return _cm()


def account_explained(
    net: dict[str, int], working: set, *, own: Optional[dict[str, Any]],
    four_hr_net: dict[str, int], four_hr_ids: set,
) -> tuple[bool, str]:
    """Every position and working order on the account belongs to 4HR or this lane.

    Per root the account net must lie between the known open net and that
    plus the lane's own resting entries (same direction), because a resting
    lane entry may have filled since the lane last polled.
    """
    own = own or {"order_ids": set(), "net_qty": {}, "resting_qty": {}}
    expected: dict[str, int] = {}
    for source in (own.get("net_qty") or {}, four_hr_net):
        for root, qty in source.items():
            expected[root] = expected.get(root, 0) + int(qty)
    resting = own.get("resting_qty") or {}
    actual = {k: int(v) for k, v in net.items() if v}
    for root in set(expected) | set(actual) | set(resting):
        lo = expected.get(root, 0)
        hi = lo + int(resting.get(root, 0))
        if not min(lo, hi) <= actual.get(root, 0) <= max(lo, hi):
            return False, (f"account_positions_unexplained:{root}:actual={actual.get(root, 0)},"
                           f"expected={lo}..{hi}")
    unknown = set(working) - set(own.get("order_ids") or set()) - set(four_hr_ids)
    if unknown:
        return False, f"account_working_orders_unexplained:{len(unknown)}"
    return True, "account_explained"


# ─────────────────────────────── manage ─────────────────────────────────────


def _record_outcome(base, state, settings, four_hr, key, row, exit_price, exit_reason,
                    *, valid: bool, adapter: Optional[TradovateLaneAdapter]) -> dict[str, Any]:
    entry = float(row.get("actual_entry") if row.get("actual_entry") is not None else row["entry"])
    ticks, gross = lane.pnl_usd(row["market"], row["direction"], entry, exit_price)
    net = round(gross - lane.COMMISSION_ROUND_TRIP, 2)
    row.update(status=lane.CLOSED, exit_price=float(exit_price), exit_reason=exit_reason,
               pnl_ticks=ticks, gross_pnl_usd=gross, net_pnl_usd=net, valid_outcome=valid,
               closed_at=datetime.now(timezone.utc).isoformat())
    state["realized_net_pnl"] = round(float(state["realized_net_pnl"]) + net, 2)
    state["closed_trades"] = int(state["closed_trades"]) + 1
    if adapter is not None:
        adapter.note_closed(row["client_order_id"])
    event = _base_row(
        settings, "OUTCOME", candidate_key=key, **{k: row.get(k) for k in (
            "strategy", "setup", "market", "direction", "entry", "actual_entry", "stop", "target",
            "risk_usd", "entry_order_type", "order_ids", "exit_price", "exit_reason",
            "pnl_ticks", "gross_pnl_usd", "net_pnl_usd", "valid_outcome")},
        commission_round_trip=lane.COMMISSION_ROUND_TRIP,
        result="WIN" if net > 0 else "LOSS" if net < 0 else "BREAKEVEN",
        realized_net_pnl_today_usd=state["realized_net_pnl"],
        **_metrics_fields(state, four_hr),
    )
    _append_event(base, state["trading_date"], event)
    return event


def _mark_reconcile(cfg, base, state, settings, key, row, why: str) -> dict[str, Any]:
    first = row["status"] != lane.RECONCILE_REQUIRED
    row["status"] = lane.RECONCILE_REQUIRED
    row["reconcile_reason"] = why
    event = _base_row(settings, "RECONCILE_REQUIRED", candidate_key=key, reason=why,
                      market=row["market"], strategy=row["strategy"], order_ids=row.get("order_ids"))
    if first:
        _append_event(base, state["trading_date"], event)
        _alert_manual_check(cfg, row, why)
    return event


def _close_event(cfg, base, state, settings, key, row, event_name: str, *, close_reason: str,
                 detail: str, what: str, did: str) -> dict[str, Any]:
    """Journal a close that did not happen while the trade keeps a working stop.
    The row stays OPEN and is retried on the next bar; one alert per row."""
    event = _base_row(settings, event_name, candidate_key=key, market=row["market"],
                      strategy=row["strategy"], close_reason=close_reason, detail=detail,
                      order_ids=row.get("order_ids"))
    _append_event(base, state["trading_date"], event)
    flag = f"alerted_{event_name.lower()}"
    if not row.get(flag):
        row[flag] = True
        side = "Buy" if str(row.get("direction")).upper() == "LONG" else "Sell"
        _alert(
            cfg,
            "⚠️ Demo two-setup trade not closed yet\n"
            f"Trade: {side} 1 {row.get('market')} ({row.get('setup')}) at {row.get('entry')}\n"
            f"What happened: {what}\n"
            f"What the bot did: {did}; it tries the close again on the next bar\n"
            "What to do: nothing yet; check the Tradovate demo account if this is still open "
            "after the close\n"
            f"-# details: TWO_SETUP_DEMO_{event_name} {close_reason} {detail}",
        )
    return event


def _close_open_position(cfg, base, state, settings, four_hr, adapter, key, row, *, reason: str,
                         valid: bool) -> Optional[dict[str, Any]]:
    ids = row.get("order_ids") or {}
    # Prove a close could be sent BEFORE removing protection: a refusal here
    # leaves the bracket working and the close is retried on the next bar.
    refusal = adapter.close_preflight(row["market"])
    if refusal:
        return _close_event(
            cfg, base, state, settings, key, row, "CLOSE_DEFERRED", close_reason=reason,
            detail=str(refusal), what="the bot could not send the close order to Tradovate",
            did="left the trade's stop and target in place")
    children = [ids.get(role) for role in ("target", "stop") if ids.get(role) is not None]
    cancelled = adapter.cancel_confirmed(*children)
    for role in ("target", "stop"):
        if ids.get(role) is not None and cancelled.get(ids.get(role)) == "filled":
            price = adapter.fill_price(ids.get(role), row["market"])
            if price is None:
                return _mark_reconcile(cfg, base, state, settings, key, row,
                                       f"{role}_filled_price_unreadable")
            return _record_outcome(base, state, settings, four_hr, key, row, price,
                                   "TARGET_HIT" if role == "target" else "STOP_HIT",
                                   valid=True, adapter=adapter)
    if (ids.get("stop") is None or len(cancelled) != len(children)
            or any(v != "dead" for v in cancelled.values())):
        return _mark_reconcile(cfg, base, state, settings, key, row,
                               f"{reason.lower()}_child_cancel_unconfirmed")
    attempt = int(row.get("close_attempts") or 0) + 1
    row["close_attempts"] = attempt
    closed = adapter.close_at_market(
        market=row["market"], direction=row["direction"],
        client_order_id=row["client_order_id"] + ("-x" if attempt == 1 else f"-x{attempt}"))
    if closed.get("order_id") is not None:
        row.setdefault("order_ids", {})["close"] = closed["order_id"]
    if closed.get("status") == "refused":
        # Nothing reached the book, so the position is still open and now
        # unprotected: put a stop back at the original level.
        restored = adapter.place_protective_stop(
            market=row["market"], direction=row["direction"], stop=float(row["stop"]),
            client_order_id=row["client_order_id"] + f"-rs{attempt}")
        if restored.get("order_id") is not None:
            row.setdefault("replaced_order_ids", []).append(
                {"target": ids.get("target"), "stop": ids.get("stop")})
            row["order_ids"] = {**ids, "target": None, "stop": restored["order_id"]}
        if restored.get("status") == "working":
            return _close_event(
                cfg, base, state, settings, key, row, "CLOSE_REFUSED_STOP_RESTORED",
                close_reason=reason, detail=str(closed.get("reason")),
                what="Tradovate refused the close order",
                did=f"put the trade's stop back at {row['stop']} (the profit target is not "
                    "re-placed)")
        return _mark_reconcile(cfg, base, state, settings, key, row,
                               f"{reason.lower()}_close_{closed.get('reason')}"
                               f"_stop_not_restored_{restored.get('reason')}")
    if closed.get("status") != "filled":
        return _mark_reconcile(cfg, base, state, settings, key, row,
                               f"{reason.lower()}_close_{closed.get('reason')}")
    return _record_outcome(base, state, settings, four_hr, key, row, closed["fill_price"],
                           reason, valid=valid, adapter=adapter)


def _mark_filled(base, state, settings, four_hr, adapter, key, row) -> dict[str, Any]:
    """RESTING -> OPEN once the lane's own entry order is filled."""
    ids = row.get("order_ids") or {}
    actual = adapter.fill_price(ids.get("entry"), row["market"])
    row["status"] = lane.OPEN
    row["actual_entry"] = actual
    row["entry_fill_confirmed"] = actual is not None
    basis = actual if actual is not None else row["entry"]
    row["open_risk_usd"] = max(float(row["risk_usd"]),
                               lane.stop_risk_usd(row["market"], basis, row["stop"]))
    row["filled_at"] = datetime.now(timezone.utc).isoformat()
    event = _base_row(
        settings, "FILL", candidate_key=key, **{k: row.get(k) for k in (
            "strategy", "setup", "market", "direction", "entry", "actual_entry", "stop",
            "target", "risk_usd", "open_risk_usd", "entry_order_type", "order_ids")},
        entry_slippage_ticks=(None if actual is None else lane.pnl_usd(
            row["market"], row["direction"], actual, row["entry"])[0]),
        **_metrics_fields(state, four_hr),
    )
    _append_event(base, state["trading_date"], event)
    return event


def _manage(cfg, base, state, settings, four_hr, adapter, decision_time) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    eod = lane.at_or_after_eod(decision_time) or state.get("rollover_blocked")
    for key, row in list(lane.live_orders(state).items()):
        ids = row.get("order_ids") or {}
        status = row["status"]
        if status == lane.PENDING_SUBMIT:
            # Crash between the durable intent and a known broker answer.
            events.append(_mark_reconcile(cfg, base, state, settings, key, row,
                                          "submission_outcome_unknown_after_restart"))
            continue
        if status == lane.RECONCILE_REQUIRED:
            continue
        if status == lane.RESTING:
            entry_state = adapter.order_status(ids.get("entry"))
            if entry_state == "working" and eod:
                result = adapter.cancel_confirmed(ids.get("entry"), ids.get("target"), ids.get("stop"))
                entry_state = {"dead": "eod_cancelled", "filled": "filled"}.get(
                    result.get(ids.get("entry")), "unconfirmed")
                if entry_state == "unconfirmed":
                    events.append(_mark_reconcile(cfg, base, state, settings, key, row,
                                                  "eod_entry_cancel_unconfirmed"))
                    continue
            if entry_state in {"dead", "eod_cancelled"}:
                row["status"] = lane.CANCELLED
                row["cancel_reason"] = "EOD_UNFILLED" if entry_state == "eod_cancelled" else "BROKER_DEAD"
                adapter.note_closed(row["client_order_id"])
                event = _base_row(settings, "NO_FILL", candidate_key=key, market=row["market"],
                                  strategy=row["strategy"], setup=row["setup"],
                                  reason=row["cancel_reason"], order_ids=ids)
                _append_event(base, state["trading_date"], event)
                events.append(event)
                continue
            if entry_state != "filled":
                continue
            events.append(_mark_filled(base, state, settings, four_hr, adapter, key, row))
            status = lane.OPEN
        if status == lane.OPEN:
            target_state = adapter.order_status(ids.get("target"))
            stop_state = adapter.order_status(ids.get("stop"))
            if target_state == "filled" or stop_state == "filled":
                role = "target" if target_state == "filled" else "stop"
                price = adapter.fill_price(ids.get(role), row["market"])
                if price is None:
                    events.append(_mark_reconcile(cfg, base, state, settings, key, row,
                                                  f"{role}_filled_price_unreadable"))
                    continue
                events.append(_record_outcome(
                    base, state, settings, four_hr, key, row, price,
                    "TARGET_HIT" if role == "target" else "STOP_HIT", valid=True, adapter=adapter))
                continue
            if eod:
                events.append(_close_open_position(cfg, base, state, settings, four_hr, adapter,
                                                   key, row, reason="EOD_CLOSE", valid=True))
                continue
            if stop_state == "dead":
                if not row.get("alerted_protection_lost"):
                    row["alerted_protection_lost"] = True
                    _alert_manual_check(cfg, row, "the stop order for an open demo trade is no "
                                        "longer working; the bot is closing that one trade at market")
                events.append(_close_open_position(cfg, base, state, settings, four_hr, adapter,
                                                   key, row, reason="PROTECTION_LOST", valid=False))
    return events


# ─────────────────────────────── admit ──────────────────────────────────────


def _skip(base, state, settings, key, cand, market, reason, detail=None) -> dict[str, Any]:
    event = _base_row(settings, "SKIP", candidate_key=key, market=market,
                      strategy=cand.get("strategy"), setup=lane.SETUPS.get(str(cand.get("strategy"))),
                      direction=str(cand.get("direction") or "").upper(),
                      entry=cand.get("entry"), stop=cand.get("stop"), target=cand.get("target"),
                      skip_reason=reason, detail=detail or {})
    _append_event(base, state["trading_date"], event)
    return event


def _admit(cfg, base, state, settings, adapter_factory, *, market, candidates, bar_ts, bar_close,
           decision_time, now) -> list[dict[str, Any]]:
    from adaptive.execution_gate import order_placement_allowed

    events: list[dict[str, Any]] = []
    four_hr_busy = False  # one timed wait per bar: never stack them while 4HR waits on us
    for cand in candidates:
        if not isinstance(cand, dict) or cand.get("strategy") not in lane.SETUPS:
            continue
        try:
            direction = str(cand.get("direction") or "").upper()
            entry, stop, target = round_geometry(market, direction, cand["entry"], cand["stop"],
                                                 cand["target"])
        except (KeyError, TypeError, ValueError):
            continue
        key = dedupe_key(market, cand)
        if key in state["seen"]:
            continue
        lane.mark_seen(state, key)
        geometry = {"entry": entry, "stop": stop, "target": target, "signal_bar_ts": bar_ts,
                    "signal_bar_close": bar_close, "shadow_entry": cand.get("entry"),
                    "shadow_stop": cand.get("stop"), "shadow_target": cand.get("target")}
        if state.get("rollover_blocked"):
            events.append(_skip(base, state, settings, key, cand, market,
                                "prior_day_orders_unresolved", geometry))
            continue
        if any(r["status"] in {lane.PENDING_SUBMIT, lane.RECONCILE_REQUIRED}
               for r in state["orders"].values()):
            events.append(_skip(base, state, settings, key, cand, market,
                                "lane_submission_unresolved", geometry))
            continue
        if now - decision_time > MAX_SIGNAL_AGE:
            events.append(_skip(base, state, settings, key, cand, market, "stale_signal", geometry))
            continue
        try:
            four_hr = lane.four_hr_exposures(base)
        except lane.LaneStateError as exc:
            events.append(_skip(base, state, settings, key, cand, market,
                                "four_hr_state_unreadable", {**geometry, "error": str(exc)[:200]}))
            continue
        admission = lane.evaluate_admission(
            settings, strategy=cand["strategy"], market=market, direction=direction,
            entry=entry, stop=stop, target=target, now=decision_time,
            exposures=lane.lane_exposures(state) + four_hr,
            realized_net_pnl_today=float(state["realized_net_pnl"]),
        )
        if not admission.allowed:
            events.append(_skip(base, state, settings, key, cand, market, admission.reason,
                                {**geometry, **admission.detail}))
            continue
        allowed, why = order_placement_allowed(
            schedule_mode="current",  # lane-local; armed only via the lane's own pinned flag
            session="new_york",
            live_trading_enabled=False,
            paper_eligible_sessions=getattr(cfg, "paper_eligible_sessions", ()),
            demo_execution_hold_sessions=getattr(cfg, "demo_execution_hold_sessions", ()),
            broker_is_paper=False,
        )
        if not allowed:
            events.append(_skip(base, state, settings, key, cand, market, "execution_gate",
                                {**geometry, "gate": why}))
            continue

        if four_hr_busy:
            # Already timed out on 4HR's lock this bar: skip at once.
            events.append(_skip(base, state, settings, key, cand, market,
                                "four_hr_lock_busy", geometry))
            continue
        adapter = adapter_factory()
        cid = client_order_id(key)
        order_type = entry_order_type(direction, entry, float(bar_close))
        with contextlib.ExitStack() as held:
            try:
                held.enter_context(_four_hr_lock(base))
            except LockBusy:
                # 4HR is mid-entry (possibly waiting for this lane to step
                # aside): 4HR has priority, so this signal is not placed.
                four_hr_busy = True
                events.append(_skip(base, state, settings, key, cand, market,
                                    "four_hr_lock_busy", geometry))
                continue
            # Re-read 4HR inside its lock: it may have moved since admission.
            try:
                four_hr = lane.four_hr_exposures(base)
                four_hr_ids, attributable = lane.four_hr_owned_order_ids(base)
            except lane.LaneStateError as exc:
                events.append(_skip(base, state, settings, key, cand, market,
                                    "four_hr_state_unreadable", {**geometry, "error": str(exc)[:200]}))
                continue
            recheck = lane.evaluate_admission(
                settings, strategy=cand["strategy"], market=market, direction=direction,
                entry=entry, stop=stop, target=target, now=decision_time,
                exposures=lane.lane_exposures(state) + four_hr,
                realized_net_pnl_today=float(state["realized_net_pnl"]),
            )
            if not recheck.allowed:
                events.append(_skip(base, state, settings, key, cand, market, recheck.reason,
                                    {**geometry, **recheck.detail}))
                continue
            if not attributable:
                events.append(_skip(base, state, settings, key, cand, market,
                                    "four_hr_orders_unattributable", geometry))
                continue
            try:
                net, working = adapter.account_state()
            except Exception as exc:  # noqa: BLE001
                events.append(_skip(base, state, settings, key, cand, market,
                                    "account_state_unreadable",
                                    {**geometry, "error": type(exc).__name__}))
                continue
            four_hr_net: dict[str, int] = {}
            for exp in four_hr:
                if exp.status == "position":
                    four_hr_net[exp.market] = four_hr_net.get(exp.market, 0) + (
                        1 if exp.direction == "LONG" else -1)
            own = _own_snapshot(state)
            ok, why = account_explained(net, working, own=own, four_hr_net=four_hr_net,
                                        four_hr_ids=four_hr_ids)
            if not ok:
                events.append(_skip(base, state, settings, key, cand, market, "account_not_explained",
                                    {**geometry, "why": why}))
                continue
            row = {
                "candidate_key": key, "strategy": cand["strategy"],
                "setup": lane.SETUPS[cand["strategy"]], "market": market, "direction": direction,
                "entry": entry, "stop": stop, "target": target,
                "risk_usd": lane.stop_risk_usd(market, entry, stop),
                "status": lane.PENDING_SUBMIT, "client_order_id": cid,
                "entry_order_type": order_type, "order_ids": {}, "signal_bar_ts": bar_ts,
                "submitted_at": datetime.now(timezone.utc).isoformat(),
            }
            state["orders"][key] = row
            lane.save_state(base, state)  # durable intent BEFORE the broker call
            result = adapter.submit_resting_bracket(
                market=market, direction=direction, entry=entry, stop=stop, target=target,
                entry_order_type=order_type, client_order_id=cid, strategy=cand["strategy"],
            )
            row["order_ids"] = dict(result.get("order_ids") or {})
            row["submit_result"] = result.get("result")
            row["submit_reason"] = result.get("reason")
            if result.get("result") == "RESTING":
                row["status"] = lane.RESTING
            elif result.get("result") in {"REJECTED", "REFUSED"}:
                row["status"] = lane.REJECTED
            else:
                row["status"] = lane.RECONCILE_REQUIRED
            lane.save_state(base, state)
        if row["status"] == lane.RECONCILE_REQUIRED:
            _alert_manual_check(cfg, row, f"the order submission result is unknown ({result.get('reason')})")
        event = _base_row(
            settings, "ORDER_SUBMITTED" if row["status"] == lane.RESTING else "ORDER_NOT_PLACED",
            candidate_key=key, **{k: row.get(k) for k in (
                "strategy", "setup", "market", "direction", "entry", "stop", "target", "risk_usd",
                "entry_order_type", "order_ids", "client_order_id", "submit_result", "submit_reason",
                "status")},
            admission=admission.detail, shadow_geometry={
                "entry": cand.get("entry"), "stop": cand.get("stop"), "target": cand.get("target")},
            signal_bar_ts=bar_ts, signal_bar_close=bar_close,
            **_metrics_fields(state, four_hr),
        )
        _append_event(base, state["trading_date"], event)
        events.append(event)
    return events


def _own_snapshot(state: dict[str, Any]) -> dict[str, Any]:
    return lane._ownership(state["orders"].values())


# ─────────────────────────────── entry points ───────────────────────────────


def _decision_time(bar_ts: str, timeframe_minutes: int) -> datetime:
    parsed = _parse_dt(str(bar_ts))
    if parsed is None or parsed.tzinfo is None:
        raise ValueError(f"two-setup lane needs an offset-aware bar timestamp, got {bar_ts!r}")
    return parsed + timedelta(minutes=int(timeframe_minutes))


def process_bar(
    *, cfg, log_dir, instrument: str, bar_ts: str, bar_close: float,
    timeframe_minutes: int, shadow_candidates: Optional[Iterable[dict]] = None,
    broker_factory: Optional[Callable[[], Any]] = None, now: Optional[datetime] = None,
    env: Optional[dict] = None,
) -> Optional[dict[str, Any]]:
    """One completed MES/MNQ bar. ``shadow_candidates`` only on the 15m path.

    Returns ``None`` with NO file I/O when the lane is disabled and has never
    written state. A disabled lane with live orders still manages exits.
    """
    settings = lane.load_settings(env)
    base = Path(log_dir)
    market = str(instrument or "").upper().replace("1!", "")
    if market not in lane.MARKETS:
        return None
    if not settings.enabled and not lane.state_path(base).exists():
        return None
    decision_time = _decision_time(bar_ts, timeframe_minutes)
    now = now or datetime.now(timezone.utc)
    factory = broker_factory or (lambda: _broker_factory(base))
    adapter_cache: dict[str, TradovateLaneAdapter] = {}

    def adapter_factory() -> TradovateLaneAdapter:
        if "a" not in adapter_cache:
            adapter_cache["a"] = TradovateLaneAdapter(factory())
        return adapter_cache["a"]

    summary: dict[str, Any] = {"lane": lane.LANE_ID, "settings": settings.public(), "events": []}
    with _lane_lock(base):
        state = lane.load_state(base, lane.trading_day(decision_time))
        four_hr: list = []
        try:
            four_hr = lane.four_hr_exposures(base)
        except lane.LaneStateError:
            four_hr = []
        if lane.live_orders(state):
            if lane.broker_env_errors(os.environ if env is None else env):
                summary["manage_blocked"] = "broker_env_invalid"
                _alert(cfg, "⚠️ Demo two-setup lane cannot manage its open demo orders\n"
                            "What happened: the broker settings are no longer Tradovate demo\n"
                            "What to do: check the Tradovate demo account by hand\n"
                            "-# details: TWO_SETUP_DEMO_MANAGE_BLOCKED")
            else:
                summary["events"] += _manage(cfg, base, state, settings, four_hr,
                                             adapter_factory(), decision_time)
        candidates = list(shadow_candidates or [])
        if settings.active and candidates and not lane.at_or_after_eod(decision_time):
            summary["events"] += _admit(
                cfg, base, state, settings, adapter_factory, market=market,
                candidates=candidates, bar_ts=str(bar_ts), bar_close=bar_close,
                decision_time=decision_time, now=now,
            )
        elif candidates and not settings.active:
            for cand in candidates:
                if isinstance(cand, dict) and cand.get("strategy") in lane.SETUPS:
                    key = dedupe_key(market, cand)
                    if key in state["seen"]:
                        continue
                    lane.mark_seen(state, key)
                    reason = "lane_config_error" if settings.enabled else "lane_disabled"
                    summary["events"].append(_skip(base, state, settings, key, cand, market, reason,
                                                   {"errors": list(settings.errors)}))
        lane.update_peaks(state, four_hr)
        lane.save_state(base, state)
        _write_daily_metrics(base, state, settings)
    return summary


def run_eod(*, cfg, log_dir, now: Optional[datetime] = None,
            broker_factory: Optional[Callable[[], Any]] = None, env: Optional[dict] = None):
    """Timer fallback: manage + EOD-close lane orders without a bar."""
    now = now or datetime.now(timezone.utc)
    base = Path(log_dir)
    if not lane.state_path(base).exists():
        return {"ok": True, "action": "NO_ACTION", "reason": "NO_LANE_STATE"}
    if not lane.at_or_after_eod(now):
        return {"ok": False, "action": "FAIL_CLOSED", "reason": "BEFORE_LANE_EOD"}
    stamp = (now - timedelta(minutes=5)).isoformat()
    summary = process_bar(cfg=cfg, log_dir=base, instrument="MNQ", bar_ts=stamp, bar_close=0.0,
                          timeframe_minutes=5, shadow_candidates=None,
                          broker_factory=broker_factory, now=now, env=env)
    state = lane.load_state(base, lane.trading_day(now))
    remaining = lane.live_orders(state)
    return {"ok": not remaining, "action": "LANE_EOD", "remaining_live_orders": len(remaining),
            "summary": summary}


# ─────────────────────── 4HR coexistence (read-only) ────────────────────────


def four_hr_entry_gate(broker, base_log_dir, direction: str, *, cfg=None,
                       lane_broker_factory: Optional[Callable[[], Any]] = None,
                       env: Optional[dict] = None, allow_yield: bool = True) -> tuple[bool, str]:
    """Replacement for the 4HR flat-account gate while lane state exists.

    4HR has priority. When the lane holds or rests MNQ in the OPPOSITE
    direction (Tradovate nets by contract, so the two would offset), the lane
    steps aside first: it cancels its resting MNQ entries and closes its open
    MNQ positions by its own order ids (stop + target cancelled first, then one
    1-lot market close each). Those trades are journaled ``YIELDED_TO_4HR`` with
    ``valid_outcome=False``. 4HR then passes only when every position/working
    order on the account is confirmed to be the lane's (by id and net qty).
    Anything unconfirmed or unreadable -> 4HR is blocked this time (fail closed).
    ``allow_yield=False`` (4HR would be refused by a later check anyway, e.g.
    its daily slot is used) keeps the old block instead of closing lane trades
    for nothing.
    """
    base = Path(base_log_dir)
    try:
        with _timed_flock(lane.lane_dir(base) / ".lane.lock", FOUR_HR_WAITS_FOR_LANE_SECONDS):
            return _four_hr_entry_gate_locked(broker, base, direction, cfg=cfg,
                                              lane_broker_factory=lane_broker_factory, env=env,
                                              allow_yield=allow_yield)
    except LockBusy:
        return False, "two_setup_lane_busy"


def _opposite_mnq(own: dict[str, Any], want_long: bool) -> bool:
    for bucket in ("net_qty", "resting_qty"):
        qty = int(own[bucket].get(lane.FOUR_HR_MARKET, 0))
        if qty and (qty > 0) != want_long:
            return True
    return False


def _four_hr_entry_gate_locked(broker, base: Path, direction: str, *, cfg, lane_broker_factory,
                               env, allow_yield: bool) -> tuple[bool, str]:
    side = str(direction or "").upper()
    if side not in {"LONG", "SHORT"}:
        return False, "four_hr_direction_unknown"
    want_long = side == "LONG"
    try:
        own = lane.ownership_snapshot(base)
    except lane.LaneStateError as exc:
        return False, f"two_setup_state_unreadable:{str(exc)[:80]}"
    if own is None:
        return False, "two_setup_state_missing"
    if own["unresolved"]:
        return False, "two_setup_submission_unresolved"
    yielded = False
    if _opposite_mnq(own, want_long):
        if not allow_yield:
            return False, "two_setup_opposite_direction_open"
        ok, why = _yield_mnq_to_four_hr(base, want_long, cfg=cfg,
                                        lane_broker_factory=lane_broker_factory, env=env)
        if not ok:
            return False, why
        yielded = True
        try:
            own = lane.ownership_snapshot(base)
        except lane.LaneStateError as exc:
            return False, f"two_setup_state_unreadable:{str(exc)[:80]}"
        if own is None or own["unresolved"] or _opposite_mnq(own, want_long):
            return False, "two_setup_yield_incomplete"
    attempts = YIELD_ACCOUNT_CHECKS if yielded else 1
    why = "account_not_checked"
    for attempt in range(attempts):
        try:
            net, working = TradovateLaneAdapter(broker).account_state()
        except Exception as exc:  # noqa: BLE001
            why = f"broker_state_unreadable:{type(exc).__name__}"
        else:
            ok, why = account_explained(net, working, own=own, four_hr_net={}, four_hr_ids=set())
            if ok:
                return True, ("broker_account_explained_after_two_setup_yield" if yielded
                              else "broker_account_explained_by_two_setup_lane")
        if attempt + 1 < attempts:
            _sleep(YIELD_ACCOUNT_CHECK_PAUSE_SECONDS)
    return False, (f"two_setup_yield_account_unconfirmed:{why}" if yielded else why)


def _yield_one(cfg, base, state, settings, four_hr, adapter, key, row) -> Optional[dict[str, Any]]:
    """Step one opposite-direction lane MNQ order aside. Returns the outcome event."""
    ids = row.get("order_ids") or {}
    if row["status"] == lane.RESTING:
        result = adapter.cancel_confirmed(ids.get("entry"), ids.get("target"), ids.get("stop"))
        entry_result = result.get(ids.get("entry"))
        if entry_result == "dead":
            row["status"] = lane.CANCELLED
            row["cancel_reason"] = YIELD_REASON
            adapter.note_closed(row["client_order_id"])
            event = _base_row(settings, "NO_FILL", candidate_key=key, market=row["market"],
                              strategy=row["strategy"], setup=row["setup"],
                              reason=YIELD_REASON, order_ids=ids)
            _append_event(base, state["trading_date"], event)
            return event
        if entry_result != "filled":
            return _mark_reconcile(cfg, base, state, settings, key, row,
                                   "yield_entry_cancel_unconfirmed")
        # Filled since the last poll: it is an open position now (its children
        # were just cancelled), so close it like any other open one.
        _mark_filled(base, state, settings, four_hr, adapter, key, row)
    if row["status"] == lane.OPEN:
        return _close_open_position(cfg, base, state, settings, four_hr, adapter, key, row,
                                    reason=YIELD_REASON, valid=False)
    return None


def _yield_mnq_to_four_hr(base: Path, want_long: bool, *, cfg, lane_broker_factory,
                          env) -> tuple[bool, str]:
    env = os.environ if env is None else env
    if lane.broker_env_errors(env):
        return False, "two_setup_yield_broker_env_invalid"
    settings = lane.load_settings(env)
    try:
        factory = lane_broker_factory or (lambda: _broker_factory(base))
        adapter = TradovateLaneAdapter(factory())
    except Exception as exc:  # noqa: BLE001
        return False, f"two_setup_yield_broker_unavailable:{type(exc).__name__}"
    try:
        state = lane.load_state(base, lane.trading_day(datetime.now(timezone.utc)))
    except lane.LaneStateError as exc:
        return False, f"two_setup_state_unreadable:{str(exc)[:80]}"
    try:
        four_hr = lane.four_hr_exposures(base)
    except lane.LaneStateError:
        four_hr = []
    stepped: list[dict[str, Any]] = []
    complete = True
    for key, row in list(lane.live_orders(state).items()):
        if str(row["market"]).upper() != lane.FOUR_HR_MARKET:
            continue
        if (str(row["direction"]).upper() == "LONG") == want_long:
            continue
        prior = row["status"]
        try:
            _yield_one(cfg, base, state, settings, four_hr, adapter, key, row)
        except Exception as exc:  # noqa: BLE001 — never assume the step-aside worked
            logger.exception("two-setup yield to 4HR failed for %s", key)
            _mark_reconcile(cfg, base, state, settings, key, row,
                            f"yield_error:{type(exc).__name__}")
        if row["status"] in lane.EXPOSURE_STATUSES:
            complete = False
        event = _base_row(settings, YIELD_REASON, candidate_key=key, market=row["market"],
                          strategy=row["strategy"], setup=row["setup"], direction=row["direction"],
                          prior_status=prior, result_status=row["status"],
                          four_hr_direction="LONG" if want_long else "SHORT",
                          valid_outcome=False, **_metrics_fields(state, four_hr))
        _append_event(base, state["trading_date"], event)
        stepped.append(row)
    lane.update_peaks(state, four_hr)
    lane.save_state(base, state)
    _write_daily_metrics(base, state, settings)
    if stepped:
        lines = []
        for row in stepped:
            side = "Buy" if str(row["direction"]).upper() == "LONG" else "Sell"
            done = {lane.CLOSED: "closed", lane.CANCELLED: "cancelled before it filled",
                    lane.OPEN: "NOT closed yet — its stop is still working; retried next time"}.get(
                row["status"], "NOT confirmed — needs a manual check")
            lines.append(f"{side} 1 MNQ ({row['setup']}): {done}")
        _alert(cfg, "ℹ️ Demo two-setup MNQ trade stepped aside for 4HR\n"
                    + "\n".join(lines) + "\n"
                    "Why: the 4HR demo setup signalled the other way on MNQ, and the demo account "
                    "holds only one direction per market\n"
                    "These trades are marked as closed for 4HR, not counted as normal wins or losses\n"
                    "-# details: TWO_SETUP_DEMO_YIELDED_TO_4HR")
    return (True, "two_setup_yielded") if complete else (False, "two_setup_yield_unconfirmed")


def four_hr_should_resolve_by_ids(base_log_dir) -> bool:
    """True when the lane touched MNQ on its current state day (its fills could
    be mistaken for 4HR exits by the contract-flat price-match resolver)."""
    try:
        own = lane.ownership_snapshot(base_log_dir)
    except lane.LaneStateError:
        return True
    return bool(own and lane.FOUR_HR_MARKET in own["markets_today"])


def resolve_four_hr_by_child_ids(broker, position: dict[str, Any]):
    """Resolve the 4HR position from ITS OWN stop/target ids. None = still open/unknown."""
    from execution.broker_interface import Fill

    ids = position.get("broker_order_ids")
    if not isinstance(ids, dict) or not ids.get("target") or not ids.get("stop"):
        # Restart-recovered 4HR position: no child ids to scope by, so keep
        # the original resolver rather than never seeing its exit.
        return broker.resolve_position()
    adapter = TradovateLaneAdapter(broker)
    for role, reason in (("target", "TARGET_HIT"), ("stop", "STOP_HIT")):
        if adapter.order_status(ids[role]) != "filled":
            continue
        price = adapter.fill_price(ids[role], lane.FOUR_HR_MARKET)
        if price is None:
            return None
        entry = float(position.get("entry") or position["planned_entry"])
        contracts = max(1, int(position.get("contracts") or 1))
        ticks, gross = lane.pnl_usd(lane.FOUR_HR_MARKET, str(position["direction"]), entry, price,
                                    contracts)
        return Fill(
            instrument=str(position["instrument"]), direction=str(position["direction"]),
            contracts=contracts, entry_price=entry, exit_price=float(price), exit_reason=reason,
            result="WIN" if gross > 0 else "LOSS" if gross < 0 else "BREAKEVEN",
            pnl_ticks=ticks, pnl_dollars=gross,
            execution_audit={"resolved_by": "two_setup_coexistence_child_ids", "child": role},
        )
    return None
