"""Two-setup Tradovate DEMO lane: settings, admission policy, durable state.

Setups: ``strat_22_continuation`` (shadow name ``strat_22_continuation_observed``)
and ``ema_pullback_trend``. Markets: MES and MNQ. DEMO only.

This module is pure policy + persistence. It makes no broker call. The broker
side lives in ``context/two_setup_demo_runtime.py``.

Contract, in one place:

* Disabled by default. Arming needs ``TWO_SETUP_DEMO_ENABLED=true`` AND the
  proof pin ``EXPECTED_PROOF_TWO_SETUP_DEMO_ENABLED=true``. With the lane armed,
  every numeric limit must be set explicitly, parse, and sit inside its
  ceiling, and the broker env must be Tradovate DEMO with live trading off.
  Anything missing, unparseable or out of range is a config error and the lane
  places no new order (fail closed).
* One contract per order, always. ``MAX_CONTRACTS_HARD_CAP`` is read only to
  prove it is still exactly 1; the lane refuses to run if it is anything else.
  It is never raised and is treated as a per-order cap.
* Up to ``max_open_per_market`` (ceiling 3) lane exposures per market. A
  resting entry order, a pending submission and an open position each count
  as one exposure. Open or pending 4HR demo positions count toward the same 3.
  4HR keeps its own cap of 1 (unchanged, in ``wide_stop_demo_state``).
* Flat window [09:30:00, 11:05:00) ET (PM ruling, replaces the old MNQ slot
  reservation): the lane holds NO position and NO resting order on MES or MNQ
  while 4HR can enter. Measured on the BAR-START clock, the same basis 4HR's
  detection window uses (``wide_stop_forward_collector._in_detection_window``:
  bar start in [09:30, 11:00), so 4HR's last entry bar is the 10:55 5m bar).
  New lane entries need a bar that starts in [11:05, 15:45) ET; anything the
  lane still holds when a bar starts inside the flat window is cancelled /
  closed. Outside the window the full per-market cap applies, 4HR positions
  still counting toward it.
* A signal whose stop risk exceeds ``max_stop_risk_usd`` per contract is
  skipped and journaled. MNQ $0.50/tick, MES $1.25/tick (canonical metadata).
* Lane daily loss budget: a new entry is blocked when
  ``gross_realized_losses_today + open_risk_at_stop + new_trade_risk > daily_loss_limit``.
  ``gross_realized_losses_today`` is the SUM OF LOSING TRADES (net of
  commission); winners never offset it, so morning wins cannot let later
  losses pass the limit. Exactly at the limit is allowed. Trading day =
  America/New_York calendar date; the lane only enters 11:05-15:45 ET and
  closes everything at 15:45 ET, so no lane position spans two trading days.
* Evidence lives under ``<log_dir>/two_setup_demo/`` only, tagged
  ``evidence_lane=two_setup_demo_v1``. It is never written to the 4HR demo,
  shadow, paper or real-book journals and nothing here reads their P&L.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional
from zoneinfo import ZoneInfo

from config.futures_contracts import tick_size as _canonical_tick_size
from config.futures_contracts import tick_value as _canonical_tick_value

ET = ZoneInfo("America/New_York")

LANE_ID = "two_setup_demo_v1"
EVIDENCE_CLASS = "tradovate_demo_two_setup"
STORAGE_DIR = "two_setup_demo"
STATE_FILENAME = "state.json"
STATE_VERSION = 1

#: Shadow candidate name -> lane setup name. Nothing else is admitted.
SETUPS: Mapping[str, str] = {
    "strat_22_continuation_observed": "strat_22_continuation",
    "ema_pullback_trend": "ema_pullback_trend",
}
MARKETS = ("MES", "MNQ")
CONTRACTS_PER_ORDER = 1
#: Round-turn commission, same frozen figure as the 4HR demo ledger.
COMMISSION_ROUND_TRIP = 1.24

#: Spec values. Asserted against config/futures_contracts.py at import.
TICK_VALUE_USD: Mapping[str, float] = {"MNQ": 0.50, "MES": 1.25}
for _root, _value in TICK_VALUE_USD.items():
    if abs(_canonical_tick_value(_root) - _value) > 1e-12:  # pragma: no cover - metadata drift
        raise RuntimeError(f"tick value drift for {_root}: lane expects {_value}")

CEILING_MAX_OPEN_PER_MARKET = 3
CEILING_MAX_STOP_RISK_USD = 200.0
CEILING_DAILY_LOSS_LIMIT_USD = 1000.0

FOUR_HR_STRATEGY = "strat_4hr_retrigger"
FOUR_HR_MARKET = "MNQ"
#: Lane must be completely flat on MES and MNQ for bars STARTING in
#: [FLAT_WINDOW_START, FLAT_WINDOW_END) ET. 4HR's detection window is bar start
#: in [09:30, 11:00); its last entry bar is the 10:55 5m bar, which closes at
#: 11:00. 11:05 leaves one full 5m bar of margin after that.
FLAT_WINDOW_START = time(9, 30)
FLAT_WINDOW_END = time(11, 5)
FOUR_HR_DEMO_STATE_RELPATH = Path(
    "tradovate_demo_evidence", "hypothetical_ledger", "tradovate_demo", "demo_state.json"
)

ENTRY_WINDOW_START = FLAT_WINDOW_END
#: No new entry at/after this; resting entries are cancelled and open
#: positions closed on the first lane call at/after it.
EOD_CLOSE_ET = time(15, 45)

ENABLED_ENV = "TWO_SETUP_DEMO_ENABLED"
ENABLED_PIN_ENV = "EXPECTED_PROOF_TWO_SETUP_DEMO_ENABLED"
MAX_OPEN_ENV = "TWO_SETUP_DEMO_MAX_OPEN_PER_MARKET"
MAX_STOP_RISK_ENV = "TWO_SETUP_DEMO_MAX_STOP_RISK_USD"
DAILY_LOSS_ENV = "TWO_SETUP_DEMO_DAILY_LOSS_LIMIT_USD"
EPOCH_ENV = "TWO_SETUP_DEMO_EPOCH_START"

#: Order lifecycle. Everything in EXPOSURE_STATUSES counts toward caps/risk.
PENDING_SUBMIT = "pending_submit"
RESTING = "resting"
OPEN = "open"
RECONCILE_REQUIRED = "reconcile_required"
CLOSED = "closed"
CANCELLED = "cancelled"
REJECTED = "rejected"
EXPOSURE_STATUSES = frozenset({PENDING_SUBMIT, RESTING, OPEN, RECONCILE_REQUIRED})
TERMINAL_STATUSES = frozenset({CLOSED, CANCELLED, REJECTED})
_VALID_STATUSES = EXPOSURE_STATUSES | TERMINAL_STATUSES

MARGIN_NOT_AVAILABLE = "not available"


class LaneStateError(RuntimeError):
    """Lane state cannot be trusted. Entries stay blocked."""


# ─────────────────────────────── settings ───────────────────────────────────


@dataclass(frozen=True)
class LaneSettings:
    enabled: bool
    max_open_per_market: int
    max_stop_risk_usd: float
    daily_loss_limit_usd: float
    epoch_start: Optional[str]
    errors: tuple[str, ...] = field(default_factory=tuple)

    @property
    def active(self) -> bool:
        """True only when armed AND every setting validated."""
        return self.enabled and not self.errors

    def public(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "active": self.active,
            "max_open_per_market": self.max_open_per_market,
            "max_stop_risk_usd": self.max_stop_risk_usd,
            "daily_loss_limit_usd": self.daily_loss_limit_usd,
            "epoch_start": self.epoch_start,
            "errors": list(self.errors),
            "contracts_per_order": CONTRACTS_PER_ORDER,
            "four_hr_flat_window_et": f"{FLAT_WINDOW_START:%H:%M}-{FLAT_WINDOW_END:%H:%M} (bar start)",
        }


_TRUE = "true"
_FALSE = "false"


def _strict_bool(env: Mapping[str, str], name: str, errors: list[str]) -> bool:
    """Absent = False. Exactly 'true'/'false' (any case). Anything else = error."""
    raw = env.get(name)
    if raw is None:
        return False
    value = str(raw).strip().lower()
    if value == _TRUE:
        return True
    if value == _FALSE or value == "":
        return False
    errors.append(f"{name.lower()}_unparseable")
    return False


def _strict_int(env, name, lo, hi, errors) -> int:
    raw = env.get(name)
    if raw is None or not str(raw).strip():
        errors.append(f"{name.lower()}_missing")
        return 0
    text = str(raw).strip()
    if not text.isascii() or not text.isdigit():
        errors.append(f"{name.lower()}_unparseable")
        return 0
    value = int(text)
    if not lo <= value <= hi:
        errors.append(f"{name.lower()}_out_of_range")
        return 0
    return value


def _strict_money(env, name, ceiling, errors) -> float:
    raw = env.get(name)
    if raw is None or not str(raw).strip():
        errors.append(f"{name.lower()}_missing")
        return 0.0
    try:
        value = float(str(raw).strip())
    except ValueError:
        errors.append(f"{name.lower()}_unparseable")
        return 0.0
    if not math.isfinite(value):
        errors.append(f"{name.lower()}_unparseable")
        return 0.0
    if not 0.0 < value <= ceiling:
        errors.append(f"{name.lower()}_out_of_range")
        return 0.0
    return value


def _strict_epoch(env, errors) -> Optional[str]:
    raw = env.get(EPOCH_ENV)
    if raw is None or not str(raw).strip():
        errors.append(f"{EPOCH_ENV.lower()}_missing")
        return None
    text = str(raw).strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        errors.append(f"{EPOCH_ENV.lower()}_unparseable")
        return None
    if parsed.tzinfo is None:
        errors.append(f"{EPOCH_ENV.lower()}_not_offset_aware")
        return None
    return parsed.isoformat()


def broker_env_errors(env: Mapping[str, str]) -> list[str]:
    """Tradovate DEMO only, live off, account pinned, hard cap exactly 1."""
    errors: list[str] = []
    if str(env.get("BROKER", "")).strip().lower() != "tradovate":
        errors.append("broker_not_tradovate")
    if str(env.get("TRADOVATE_ENV", "")).strip().lower() != "demo":
        errors.append("tradovate_env_not_demo")
    live_raw = env.get("LIVE_TRADING_ENABLED")
    if live_raw is not None and str(live_raw).strip().lower() not in {"", _FALSE}:
        # 'true' is refused and so is anything unparseable.
        errors.append("live_trading_enabled_not_false")
    pin = str(env.get("TRADOVATE_EXPECTED_ACCOUNT_ID", "")).strip()
    if not pin or not pin.lstrip("-").isdigit():
        errors.append("tradovate_expected_account_id_missing_or_invalid")
    try:
        from config.settings import parse_max_contracts_hard_cap

        cap = parse_max_contracts_hard_cap(env.get("MAX_CONTRACTS_HARD_CAP"))
    except Exception:  # noqa: BLE001 — any parse failure is a refusal
        errors.append("max_contracts_hard_cap_invalid")
    else:
        if cap != CONTRACTS_PER_ORDER:
            errors.append("max_contracts_hard_cap_not_exactly_1")
    return errors


def load_settings(env: Optional[Mapping[str, str]] = None) -> LaneSettings:
    env = os.environ if env is None else env
    errors: list[str] = []
    enabled = _strict_bool(env, ENABLED_ENV, errors)
    if not enabled:
        return LaneSettings(False, 0, 0.0, 0.0, None, tuple(errors))
    if not _strict_bool(env, ENABLED_PIN_ENV, errors):
        errors.append("enabled_not_proof_pinned")
    max_open = _strict_int(env, MAX_OPEN_ENV, 1, CEILING_MAX_OPEN_PER_MARKET, errors)
    max_risk = _strict_money(env, MAX_STOP_RISK_ENV, CEILING_MAX_STOP_RISK_USD, errors)
    daily = _strict_money(env, DAILY_LOSS_ENV, CEILING_DAILY_LOSS_LIMIT_USD, errors)
    epoch = _strict_epoch(env, errors)
    errors.extend(broker_env_errors(env))
    return LaneSettings(True, max_open, max_risk, daily, epoch, tuple(errors))


# ─────────────────────────────── time ───────────────────────────────────────


def _et(ts: datetime) -> datetime:
    if ts.tzinfo is None:
        raise ValueError("two-setup lane requires timezone-aware timestamps")
    return ts.astimezone(ET)


def trading_day(ts: datetime) -> date:
    """The lane trading day: the America/New_York calendar date."""
    return _et(ts).date()


def in_flat_window(bar_start: datetime) -> bool:
    """True when a bar STARTING at ``bar_start`` lies in the 4HR flat window."""
    local = _et(bar_start).time().replace(tzinfo=None)
    return FLAT_WINDOW_START <= local < FLAT_WINDOW_END


def in_entry_window(bar_start: datetime) -> bool:
    """Weekday bar whose START is in [11:05, 15:45) ET (bar-start clock, as 4HR)."""
    local = _et(bar_start)
    if local.weekday() >= 5:
        return False
    clock = local.time().replace(tzinfo=None)
    return ENTRY_WINDOW_START <= clock < EOD_CLOSE_ET


def at_or_after_eod(ts: datetime) -> bool:
    return _et(ts).time().replace(tzinfo=None) >= EOD_CLOSE_ET


# ─────────────────────────────── money ──────────────────────────────────────


def stop_risk_usd(market: str, entry: float, stop: float, contracts: int = CONTRACTS_PER_ORDER) -> float:
    """Dollar loss at the stop for ``contracts`` contracts."""
    root = str(market).upper()
    if root not in TICK_VALUE_USD:
        raise ValueError(f"market {market!r} is not in the two-setup lane")
    ticks = abs(float(entry) - float(stop)) / _canonical_tick_size(root)
    return round(ticks * TICK_VALUE_USD[root] * int(contracts), 2)


def pnl_usd(market: str, direction: str, entry: float, exit_price: float,
            contracts: int = CONTRACTS_PER_ORDER) -> tuple[float, float]:
    """(pnl_ticks, gross_pnl_usd)."""
    root = str(market).upper()
    tick = _canonical_tick_size(root)
    move = (float(exit_price) - float(entry)) if str(direction).upper() == "LONG" else (
        float(entry) - float(exit_price)
    )
    ticks = round(move / tick, 4)
    return ticks, round(ticks * TICK_VALUE_USD[root] * int(contracts), 2)


# ─────────────────────────────── admission ──────────────────────────────────


@dataclass(frozen=True)
class Exposure:
    """One slot-consuming item: a lane order/position or a 4HR demo position."""

    lane: str          # "two_setup" | "4hr"
    market: str
    direction: str
    risk_usd: float
    status: str


@dataclass(frozen=True)
class Admission:
    allowed: bool
    reason: str
    detail: dict[str, Any]


def _count(exposures: Iterable[Exposure], market: str, lane: Optional[str] = None) -> int:
    return sum(
        1 for e in exposures
        if e.market == market and (lane is None or e.lane == lane)
    )


def evaluate_admission(
    settings: LaneSettings,
    *,
    strategy: str,
    market: str,
    direction: str,
    entry: float,
    stop: float,
    target: float,
    bar_start: datetime,
    exposures: list[Exposure],
    realized_gross_loss_today: float,
) -> Admission:
    """Every lane entry limit, in one ordered place. First failure wins.

    ``bar_start`` is the signal bar's START time (the 4HR window's basis).
    ``realized_gross_loss_today`` is the sum of today's losing trades (>= 0).
    """
    market = str(market).upper()
    direction = str(direction).upper()
    detail: dict[str, Any] = {"market": market, "strategy": strategy, "direction": direction}

    def deny(reason: str, **extra) -> Admission:
        detail.update(extra)
        return Admission(False, reason, detail)

    if not settings.enabled:
        return deny("lane_disabled")
    if settings.errors:
        return deny("lane_config_error", errors=list(settings.errors))
    if strategy not in SETUPS:
        return deny("strategy_not_in_lane")
    if market not in MARKETS:
        return deny("market_not_in_lane")
    if in_flat_window(bar_start):
        return deny("four_hr_flat_window")
    if not in_entry_window(bar_start):
        return deny("outside_entry_window")
    if direction not in {"LONG", "SHORT"}:
        return deny("invalid_geometry", why="direction")
    long = direction == "LONG"
    if not (
        all(math.isfinite(float(x)) for x in (entry, stop, target))
        and ((stop < entry < target) if long else (target < entry < stop))
    ):
        return deny("invalid_geometry", why="prices")

    risk = stop_risk_usd(market, entry, stop)
    detail["stop_risk_usd"] = risk
    if risk > settings.max_stop_risk_usd + 1e-9:
        return deny("stop_risk_exceeds_cap", cap_usd=settings.max_stop_risk_usd)

    same_market = [e for e in exposures if e.market == market]
    if any(e.direction != direction for e in same_market):
        # Tradovate nets by contract: an opposite position would offset and
        # orphan both brackets.
        return deny("opposite_direction_open_same_market")

    own = _count(exposures, market, "two_setup")
    four_hr = _count(exposures, market, "4hr")
    total = own + four_hr
    detail.update(own_open=own, four_hr_open=four_hr, market_total=total,
                  market_cap=settings.max_open_per_market)
    if total >= settings.max_open_per_market:
        return deny("market_cap_full")

    realized_loss = round(max(0.0, float(realized_gross_loss_today)), 2)
    open_risk = round(sum(e.risk_usd for e in exposures if e.lane == "two_setup"), 2)
    projected = round(realized_loss + open_risk + risk, 2)
    detail.update(gross_realized_loss_today_usd=realized_loss, open_risk_usd=open_risk,
                  projected_loss_at_stops_usd=projected,
                  daily_loss_limit_usd=settings.daily_loss_limit_usd)
    if projected > settings.daily_loss_limit_usd + 1e-9:
        return deny("daily_loss_budget")
    return Admission(True, "admitted", detail)


# ─────────────────────────────── state ──────────────────────────────────────


def lane_dir(base_log_dir: str | Path) -> Path:
    return Path(base_log_dir) / STORAGE_DIR


def state_path(base_log_dir: str | Path) -> Path:
    return lane_dir(base_log_dir) / STATE_FILENAME


def empty_state(day: date) -> dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "lane": LANE_ID,
        "trading_date": day.isoformat(),
        "orders": {},
        "realized_net_pnl": 0.0,
        "closed_trades": 0,
        "seen": [],
        "peaks": empty_peaks(),
    }


def empty_peaks() -> dict[str, Any]:
    return {
        "lane_positions": {"MES": 0, "MNQ": 0, "total": 0},
        "combined_with_4hr_positions": {"MES": 0, "MNQ": 0, "total": 0},
        "lane_exposures": {"MES": 0, "MNQ": 0, "total": 0},
        "open_risk_usd": 0.0,
    }


_ORDER_REQUIRED = ("candidate_key", "strategy", "setup", "market", "direction",
                   "entry", "stop", "target", "risk_usd", "status", "client_order_id")


def _validate_order(key: str, row: Any) -> dict[str, Any]:
    if not isinstance(row, dict):
        raise LaneStateError(f"order {key!r} malformed")
    missing = [f for f in _ORDER_REQUIRED if f not in row]
    if missing:
        raise LaneStateError(f"order {key!r} missing {missing}")
    if row["status"] not in _VALID_STATUSES:
        raise LaneStateError(f"order {key!r} has invalid status {row['status']!r}")
    if str(row["market"]).upper() not in MARKETS:
        raise LaneStateError(f"order {key!r} has market outside the lane")
    if str(row["direction"]).upper() not in {"LONG", "SHORT"}:
        raise LaneStateError(f"order {key!r} has invalid direction")
    ids = row.get("order_ids")
    if ids is not None and not isinstance(ids, dict):
        raise LaneStateError(f"order {key!r} order_ids malformed")
    return row


def _read_raw(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError) as exc:
        raise LaneStateError(f"two-setup state unreadable: {exc}") from exc
    if not isinstance(raw, dict):
        raise LaneStateError("two-setup state must be a JSON object")
    if raw.get("version") != STATE_VERSION or raw.get("lane") != LANE_ID:
        raise LaneStateError("two-setup state version/lane mismatch")
    orders = raw.get("orders")
    if not isinstance(orders, dict):
        raise LaneStateError("two-setup orders malformed")
    for key, row in orders.items():
        _validate_order(key, row)
    if not isinstance(raw.get("seen"), list):
        raise LaneStateError("two-setup seen malformed")
    if not isinstance(raw.get("peaks"), dict):
        raise LaneStateError("two-setup peaks malformed")
    try:
        float(raw.get("realized_net_pnl"))
        date.fromisoformat(str(raw.get("trading_date")))
    except (TypeError, ValueError) as exc:
        raise LaneStateError(f"two-setup scalar malformed: {exc}") from exc
    return raw


def realized_gross_loss(state: dict[str, Any]) -> float:
    """Sum of today's LOSING trades (net of commission), as a positive number.
    Winning trades never reduce it."""
    total = 0.0
    for row in state["orders"].values():
        if row.get("status") != CLOSED:
            continue
        try:
            net = float(row.get("net_pnl_usd"))
        except (TypeError, ValueError):
            continue
        if net < 0:
            total += -net
    return round(total, 2)


def live_orders(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {k: v for k, v in state["orders"].items() if v["status"] in EXPOSURE_STATUSES}


def load_state(base_log_dir: str | Path, day: date) -> dict[str, Any]:
    """Load; roll to an empty day only when nothing is live.

    A day roll with a live order keeps the old state (the order still has to
    be managed) and ``rollover_blocked`` stops new entries.
    """
    path = state_path(base_log_dir)
    if not path.exists():
        return empty_state(day)
    raw = _read_raw(path)
    if raw["trading_date"] == day.isoformat():
        raw["rollover_blocked"] = False
        return raw
    # A bar from an earlier trading day must not roll the file backward.
    # Doing so wiped today's closed history and, when anything was still
    # live, set rollover_blocked and forced an EOD flatten.
    if day < date.fromisoformat(raw["trading_date"]):
        raw["rollover_blocked"] = False
        return raw
    if live_orders(raw):
        raw["rollover_blocked"] = True
        return raw
    fresh = empty_state(day)
    fresh["rollover_blocked"] = False
    return fresh


def save_state(base_log_dir: str | Path, state: dict[str, Any]) -> None:
    path = state_path(base_log_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {k: v for k, v in state.items() if k != "rollover_blocked"}
    payload["seen"] = [str(x) for x in payload.get("seen", [])][-1000:]
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(payload, handle, sort_keys=True, default=str)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def lane_exposures(state: dict[str, Any]) -> list[Exposure]:
    out = []
    for row in live_orders(state).values():
        risk = float(row.get("open_risk_usd") or row["risk_usd"])
        out.append(Exposure("two_setup", str(row["market"]).upper(),
                            str(row["direction"]).upper(), risk, row["status"]))
    return out


def four_hr_state_path(base_log_dir: str | Path) -> Path:
    return Path(base_log_dir) / FOUR_HR_DEMO_STATE_RELPATH


def four_hr_exposures(base_log_dir: str | Path) -> list[Exposure]:
    """Read-only view of the 4HR demo lane's open/pending position.

    Missing file = no 4HR exposure. Unreadable/malformed = LaneStateError
    (the caller blocks every new lane entry). Never writes the 4HR file.
    """
    path = four_hr_state_path(base_log_dir)
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError) as exc:
        raise LaneStateError(f"4HR demo state unreadable: {exc}") from exc
    if not isinstance(raw, dict):
        raise LaneStateError("4HR demo state is not an object")
    out = []
    for field_name in ("position", "pending"):
        row = raw.get(field_name)
        if row is None:
            continue
        if not isinstance(row, dict):
            raise LaneStateError(f"4HR demo {field_name} malformed")
        direction = str(row.get("direction") or "").upper()
        if direction not in {"LONG", "SHORT"}:
            raise LaneStateError(f"4HR demo {field_name} direction unknown")
        try:
            risk = stop_risk_usd(FOUR_HR_MARKET, float(row.get("entry") or row["planned_entry"]),
                                 float(row["stop"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise LaneStateError(f"4HR demo {field_name} prices malformed") from exc
        out.append(Exposure("4hr", FOUR_HR_MARKET, direction, risk, field_name))
    return out


def four_hr_owned_order_ids(base_log_dir: str | Path) -> tuple[set, bool]:
    """(order ids the 4HR position owns, attributable). Read-only."""
    path = four_hr_state_path(base_log_dir)
    if not path.exists():
        return set(), True
    try:
        raw = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError) as exc:
        raise LaneStateError(f"4HR demo state unreadable: {exc}") from exc
    if not isinstance(raw, dict):
        raise LaneStateError("4HR demo state is not an object")
    if isinstance(raw.get("pending"), dict):
        # An ambiguous 4HR submission has no provable order ids.
        return set(), False
    position = raw.get("position")
    if not isinstance(position, dict):
        return set(), True
    ids = position.get("broker_order_ids")
    if isinstance(ids, dict) and ids:
        return {v for k, v in ids.items() if k in {"entry", "target", "stop"} and v is not None}, True
    recovered = position.get("recovered_working_order_ids")
    if isinstance(recovered, list):
        return set(recovered), True
    return set(), False


def ownership_snapshot(base_log_dir: str | Path) -> Optional[dict[str, Any]]:
    """What the two-setup lane owns on the shared demo account.

    ``None`` when the lane has never written state (4HR behaves exactly as it
    did before this lane existed). Raises LaneStateError on unreadable state.
    """
    path = state_path(base_log_dir)
    if not path.exists():
        return None
    raw = _read_raw(path)
    snapshot = _ownership(raw["orders"].values())
    snapshot["trading_date"] = raw["trading_date"]
    return snapshot


def _ownership(rows) -> dict[str, Any]:
    """Shared by the 4HR gate and the lane's own account check.

    ``net_qty``: signed contracts of OPEN lane positions per root.
    ``resting_qty``: signed contracts of lane entries still resting — any of
    them may have filled since the lane last polled, so the account may carry
    up to that many more contracts in the same direction.
    """
    order_ids: set = set()
    net: dict[str, int] = {}
    resting: dict[str, int] = {}
    markets_today: set[str] = set()
    unresolved = False
    for row in rows:
        market = str(row["market"]).upper()
        if row["status"] != REJECTED:
            # Any order that may have reached the book on the state's day.
            markets_today.add(market)
        if row["status"] not in EXPOSURE_STATUSES:
            continue
        if row["status"] in {PENDING_SUBMIT, RECONCILE_REQUIRED}:
            unresolved = True
        for role in ("entry", "target", "stop", "close"):
            oid = (row.get("order_ids") or {}).get(role)
            if oid is not None:
                order_ids.add(oid)
        sign = 1 if str(row["direction"]).upper() == "LONG" else -1
        if row["status"] == OPEN:
            net[market] = net.get(market, 0) + sign * CONTRACTS_PER_ORDER
        elif row["status"] == RESTING:
            resting[market] = resting.get(market, 0) + sign * CONTRACTS_PER_ORDER
    return {
        "order_ids": order_ids,
        "net_qty": net,
        "resting_qty": resting,
        "unresolved": unresolved,
        "markets_today": markets_today,
    }


def mark_seen(state: dict[str, Any], key: str) -> None:
    if key not in state["seen"]:
        state["seen"].append(key)
        state["seen"] = state["seen"][-1000:]


def update_peaks(state: dict[str, Any], four_hr: list[Exposure]) -> dict[str, Any]:
    """Fold the current concurrency/open-risk into today's peaks."""
    exposures = lane_exposures(state)
    rows = live_orders(state).values()
    current = {
        "lane_positions": {m: sum(1 for r in rows if r["status"] == OPEN and r["market"] == m)
                           for m in MARKETS},
        "lane_exposures": {m: _count(exposures, m, "two_setup") for m in MARKETS},
    }
    current["combined_with_4hr_positions"] = {
        m: current["lane_positions"][m] + sum(
            1 for e in four_hr if e.market == m and e.status == "position"
        )
        for m in MARKETS
    }
    for bucket in current.values():
        bucket["total"] = sum(bucket[m] for m in MARKETS)
    current["open_risk_usd"] = round(sum(e.risk_usd for e in exposures), 2)
    peaks = state.setdefault("peaks", empty_peaks())
    for name in ("lane_positions", "combined_with_4hr_positions", "lane_exposures"):
        target = peaks.setdefault(name, {"MES": 0, "MNQ": 0, "total": 0})
        for key, value in current[name].items():
            target[key] = max(int(target.get(key, 0)), int(value))
    peaks["open_risk_usd"] = max(float(peaks.get("open_risk_usd", 0.0)), current["open_risk_usd"])
    return current
