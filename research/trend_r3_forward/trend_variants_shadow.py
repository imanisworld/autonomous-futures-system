"""Paper/shadow forward tracking for CONTROL_R3_v2, V-A, V-B, and V-C.

This module logs hypothetical positions. It does not place orders, talk to a
broker, or enable a schedule. Activation is a separate operator step: leave
``VARIANTS_START`` unset and the driver writes nothing.

``VARIANTS_START`` stays None. A future start date would be the last ineligible
session, not an entry. The first signal bar is the first bar strictly after
that session, and the first eligible entry is the following open.

The frozen files ``trend_shadow.py``, ``shadow_daily.py``,
``FROZEN_RULES_R3.md``, ``va_predict.py``, and ``vc_predict.py`` are imported
or hashed only. They are not edited here. V-C uses ``trend_shadow.cont()``
for the continuous series and ``trend_shadow.run()`` as the unchanged R3
reference. MNQ dated 2026-06-29 or later is sealed against backtest, fit, and
parameter search. Tests use synthetic bars only.

Evaluation spec (documented only; no early decision is implemented):

- Primary look: 165 closed CONTROL_R3_v2 trades (about 38–46 months).
- The primary look is UNDERPOWERED up front (MDE ≈ $1,944–2,139/month
  versus a mean of $1,306).
- Test, later, not here: sign-flip permutation of monthly D_m (variant basket
  minus control basket), statistic mean(D_m), 10,000 flips.
- All three variants V-A, V-B, and V-C use two-sided alpha = 0.0167
  (0.00833 per tail).
- Falsified = p < 0.0167 AND mean < 0.
- p < 0.0167 AND mean > 0 is at most PROMISING BUT UNPROVEN. Nothing is
  validated and nothing is adopted automatically.
- Otherwise INCONCLUSIVE.
- Tally stays at 433. Interim looks are KILL stops only.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve().parent

# post-hoc, loss-motivated proposals; QA AFS-0479; do not tune
# Alpha amendment REV5 / QA AFS-0484; do not tune.
# VARIANTS_START stays None. Activation is blocked: the driver prints
# NOT_ACTIVATED and writes nothing. A future start date is the last ineligible
# session, not an entry. The first eligible entry is the following open.
VARIANTS_START = None
CAP_USD = 300.0
KILL_MAX_DD = 10_400.0
KILL_CLOSED_PNL = -3_000.0
KILL_MIN_TRADES = 20
KILL_WEEKS = 52
EVAL_PERMUTATIONS = 10_000
EVAL_PRIMARY_TRADES = 165
EVAL_ALPHA = 0.0167
EVAL_ALPHA_BY_ARM = {"V-A": 0.0167, "V-B": 0.0167, "V-C": 0.0167}

ARM_CONTROL = "CONTROL_R3_v2"
ARM_VA = "V-A"
ARM_VB = "V-B"
ARM_VC = "V-C"
ARMS = (ARM_CONTROL, ARM_VA, ARM_VB, ARM_VC)
VARIANT_ARMS = (ARM_VA, ARM_VB, ARM_VC)

FROZEN_HASHES = {
    _HERE / "trend_shadow.py": "92a666eaa2b57e148f345ae9e0b7e6dbf3c58bb4fab48852960e3c79c3d37973",
    _HERE / "shadow_daily.py": "b20d29f22a6701d1f9f27388ce431d4b6f36d62f68cd2059826aff15e265b737",
    _HERE / "FROZEN_RULES_R3.md": "5b00285c5d973c183a453092a3137b4a53229a20d2783d49ed5c1fb6b53332af",
    _HERE / "va_predict.py": "6afeac36129f887455c4b1bdf178754e7a3c79209693b82ffac10f6374264950",
    _HERE / "vc_predict.py": "a450da2bdb00e53f3ef40fb849192d48d204c7aff25af452ca212cae38df285f",
}

VARIANTS_LOG_NAME = "shadow_variants_log.jsonl"
SUMMARY_NAME = "SUMMARY_VARIANTS.md"
R3_LOG_NAME = "shadow_log.jsonl"
_ET = ZoneInfo("America/New_York")


_MISSING_CSV_SHIM_FOR_TESTS = False
_DISCOVERY_COLUMNS = ("ts", "tk", "root", "o", "h", "l", "c", "v")
_DISCOVERY_ROOTS = ("MNQ", "MES", "M2K", "MGC", "MCL")
_EQUITY_ROOTS = frozenset({"MNQ", "MES", "M2K"})
_SEAM = pd.Timestamp("2025-11-01")
_SESSION_WEEKDAYS = (6, 0, 1, 2, 3)
trend_shadow = None
cont = None
run = None


class DiscoveryError(ValueError):
    """Forward discovery data cannot be used. ``reason`` starts with a token."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def enable_missing_csv_shim_for_tests():
    """Allow empty discovery frames only for an explicit test load.

    The shim does nothing once ``trend_shadow`` has been loaded, and it is
    never enabled by import or by ``build_frames``.
    """
    global _MISSING_CSV_SHIM_FOR_TESTS
    if trend_shadow is not None:
        raise RuntimeError("missing-CSV shim must be enabled before trend_shadow is loaded")
    _MISSING_CSV_SHIM_FOR_TESTS = True


def _execute_trend_shadow(*, allow_missing_csv):
    """Load frozen ``trend_shadow`` so ``cont`` and ``run`` stay byte-identical."""
    path = _HERE / "trend_shadow.py"
    spec = importlib.util.spec_from_file_location("trend_shadow", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load frozen trend_shadow from {path}")
    module = importlib.util.module_from_spec(spec)
    real_read_csv = pd.read_csv

    def _read_csv(csv_path, *args, **kwargs):
        target = Path(csv_path)
        if (
            allow_missing_csv
            and target.name in {"daily_r3.csv", "daily_shadow.csv"}
            and not target.exists()
        ):
            return pd.DataFrame(columns=list(_DISCOVERY_COLUMNS))
        return real_read_csv(csv_path, *args, **kwargs)

    pd.read_csv = _read_csv
    sys.modules["trend_shadow"] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop("trend_shadow", None)
        raise
    finally:
        pd.read_csv = real_read_csv
    return module


def load_frozen_trend_shadow():
    """Load the frozen module. Missing CSVs raise unless a test opted in."""
    global trend_shadow, cont, run
    if trend_shadow is not None:
        return trend_shadow
    module = _execute_trend_shadow(allow_missing_csv=_MISSING_CSV_SHIM_FOR_TESTS)
    trend_shadow = module
    cont = module.cont
    run = module.run
    return module


def _ensure_trend_shadow():
    if trend_shadow is None:
        load_frozen_trend_shadow()
    return trend_shadow


def verify_frozen_hashes(expected=None):
    """Exit 2 with HASH_MISMATCH when any frozen sha256 differs."""
    mapping = FROZEN_HASHES if expected is None else expected
    bad = []
    for path, digest in mapping.items():
        file_path = Path(path)
        if not file_path.is_file():
            bad.append(str(file_path))
            continue
        got = hashlib.sha256(file_path.read_bytes()).hexdigest()
        if got != digest:
            bad.append(str(file_path))
    if bad:
        print("HASH_MISMATCH", bad)
        sys.exit(2)
    return None


def cap_points(root):
    point_value, _tick = _ensure_trend_shadow().SPEC[root]
    return CAP_USD / point_value


def prepare_frame(frame):
    out = frame.copy()
    if "roll" not in out.columns:
        out["roll"] = False
    if "tk" not in out.columns:
        out["tk"] = "TEST"
    if "adj" not in out.columns:
        out["adj"] = 0.0
    if "ro" not in out.columns:
        out["ro"] = out["o"].to_numpy()
    if "rc" not in out.columns:
        out["rc"] = out["c"].to_numpy()
    if "diff" not in out.columns:
        out["diff"] = 0.0
    return out


def stop_components(arm, side, ext, atr, entry_fill, point_value):
    """Return (stop, frozen trail, cap or giveback or None).

    V-B never loosens past cap_px. V-C never loosens past the frozen trail.
    Giveback is inactive until ext has moved through the entry fill, which
    cannot happen on the entry bar because ext is seeded with the open.
    """
    frozen = ext - side * 3.0 * atr
    if arm == ARM_VB:
        cap_px = entry_fill - side * (CAP_USD / point_value)
        if side > 0:
            return max(cap_px, frozen), frozen, cap_px
        return min(cap_px, frozen), frozen, cap_px
    if arm == ARM_VC:
        favourable = ext > entry_fill if side > 0 else ext < entry_fill
        if not favourable:
            return frozen, frozen, None
        giveback = entry_fill + 0.5 * (ext - entry_fill)
        if side > 0:
            return max(frozen, giveback), frozen, giveback
        return min(frozen, giveback), frozen, giveback
    return frozen, frozen, None


def confirmed_sign(sig, index, start):
    """Forward V-A sign. At start, c is s only when the last two bars agree.

    Otherwise c is 0 until two consecutive bars share a sign. A one-bar
    change keeps the previous c. ``start`` None treats the series as not yet
    confirmed (c stays 0 until two bars agree).
    """
    values = np.zeros(len(index), dtype=float)
    start_ts = None if start is None else pd.Timestamp(start)
    if start_ts is None:
        init_i = None
    else:
        prior = [i for i, label in enumerate(index) if pd.Timestamp(label) <= start_ts]
        init_i = prior[-1] if prior else None
    if init_i is None:
        prev_c = 0.0
        begin = 0
    else:
        if init_i >= 1 and _signs_agree(sig.iloc[init_i], sig.iloc[init_i - 1]):
            prev_c = float(sig.iloc[init_i])
        else:
            prev_c = 0.0
        values[init_i] = prev_c
        begin = init_i + 1
    for i in range(begin, len(index)):
        current = sig.iloc[i]
        previous = sig.iloc[i - 1] if i else np.nan
        if _signs_agree(current, previous):
            prev_c = float(current)
        values[i] = prev_c
    return pd.Series(values, index=index)


def _signs_agree(current, previous):
    if pd.isna(current) or pd.isna(previous):
        return False
    return float(current) == float(previous)


def _liquidation(side, px, entry_px, rolls, slippage, point_value):
    commission = trend_shadow.COM
    round_trip = commission * 2 + 2 * slippage * point_value
    return (side * (px - side * slippage - entry_px) * point_value - commission * 2) - rolls * round_trip


def run_arm(frame, root, arm, start=None):
    """One instrument, fresh start, no inherited position.

    Bar i acts at that bar's open using the active sign and ATR from bar i-1.
    When ``start`` is set, the first signal bar is the first bar strictly after
    ``start``, and the first eligible entry is the following open. The position
    begins flat. Pre-start bars warm the 100-bar sign and ATR20 only.
    """
    _ensure_trend_shadow()
    series = prepare_frame(frame)
    point_value, tick = trend_shadow.SPEC[root]
    slippage = 2 * tick
    true_range = np.maximum(
        series.h - series.l,
        np.maximum(abs(series.h - series.c.shift()), abs(series.l - series.c.shift())),
    )
    atr = true_range.rolling(20).mean().shift(1)
    raw_sign = np.sign(series.c - series.c.shift(100))
    active = confirmed_sign(raw_sign, series.index, start) if arm == ARM_VA else raw_sign
    index = list(series.index)
    start_ts = None if start is None else pd.Timestamp(start)
    pos = 0
    entry = None
    extreme = None
    stopped_sig = 0
    trades = []
    events = []
    bars = []
    stops = []

    def close(i, px, why):
        nonlocal pos
        pnl = _liquidation(pos, px, entry["px"], entry["rolls"], slippage, point_value)
        trade = dict(
            root=root,
            entry=str(entry["d"].date()),
            exit=str(index[i].date()),
            side=pos,
            net=round(pnl, 2),
            why=why,
            inherited=entry.get("inh", False),
            entry_raw=entry["raw"],
            entry_tk=entry["tk"],
            exit_raw=round(px - series.adj.iloc[i], 4),
            exit_tk=series.tk.iloc[i],
            exit_px=px,
            rolls=entry["rolls"],
        )
        trades.append(trade)
        events.append(dict(kind="exit", date=index[i], **trade))
        pos = 0

    for i in range(1, len(index)):
        label = index[i]
        row = series.iloc[i]
        sign = active.iloc[i - 1]
        atr_value = atr.iloc[i - 1]
        if np.isnan(sign) or np.isnan(atr_value):
            continue
        if start_ts is not None and pd.Timestamp(index[i - 1]) <= start_ts:
            continue
        if pos and sign == -pos:
            close(i, row.o, "flip")
        if not pos and sign != 0 and sign != stopped_sig:
            pos = int(sign)
            entry = dict(
                d=label,
                i=i,
                px=row.o + pos * slippage,
                rolls=0,
                raw=round(row.ro + pos * slippage, 4),
                tk=row.tk,
            )
            extreme = row.o
            stopped_sig = 0
            entry_event = dict(
                kind="entry",
                date=label,
                root=root,
                side=pos,
                inherited=False,
                entry_raw=entry["raw"],
                entry_tk=row.tk,
                entry_px=entry["px"],
            )
            if arm == ARM_VB:
                entry["cap_px"] = entry["px"] - pos * (CAP_USD / point_value)
                entry_event["cap_px"] = entry["cap_px"]
            events.append(entry_event)
        stopped_this_bar = False
        if pos:
            if bool(row.roll) and i != entry["i"]:
                entry["rolls"] += 1
                events.append(dict(kind="roll", date=label, root=root, to_tk=row.tk))
            stop, frozen, extra = stop_components(
                arm, pos, extreme, float(atr_value), entry["px"], point_value
            )
            stops.append(
                dict(date=label, stop=stop, frozen=frozen, extra=extra, side=pos, ext=extreme)
            )
            if (pos > 0 and row.l <= stop) or (pos < 0 and row.h >= stop):
                px = min(row.o, stop) if pos > 0 else max(row.o, stop)
                stopped_sig = pos
                close(i, px, "stop")
                stopped_this_bar = True
            else:
                extreme = max(extreme, row.c) if pos > 0 else min(extreme, row.c)
        if not stopped_this_bar and sign != stopped_sig and stopped_sig and sign != 0:
            stopped_sig = 0 if sign == -stopped_sig else stopped_sig
        mark = 0.0
        if pos:
            mark = _liquidation(pos, row.c, entry["px"], entry["rolls"], slippage, point_value)
        signal_on_bar = active.iloc[i]
        signal_today_i = None if pd.isna(signal_on_bar) else int(signal_on_bar)
        bar = dict(
            date=label,
            mark=mark,
            pos=pos,
            stopped_sig=int(stopped_sig),
            entry=None if not pos else str(entry["d"].date()),
            tk=row.tk,
            close_raw=float(row.rc),
            signal_today=signal_today_i,
        )
        if pos:
            bar["entry_raw"] = entry["raw"]
            bar["entry_tk"] = entry["tk"]
        bars.append(bar)

    last_i = len(index) - 1
    last = series.iloc[last_i]
    signal_today = active.iloc[last_i]
    state = dict(
        root=root,
        last_bar=str(index[last_i].date()),
        tk=last.tk,
        close_raw=float(last.rc),
        signal_today=None if np.isnan(signal_today) else int(signal_today),
        pos=pos,
        stopped_sig=int(stopped_sig),
        pending_next_open=None,
    )
    if pos:
        state.update(
            entry=str(entry["d"].date()),
            entry_raw=entry["raw"],
            entry_tk=entry["tk"],
            inherited=False,
            mark_net=round(float(bars[-1]["mark"]) if bars else 0.0, 2),
        )
    state["pending_next_open"] = _pending_action(pos, state["signal_today"], int(stopped_sig))
    return dict(trades=trades, events=events, bars=bars, stops=stops, state=state)


def _pending_action(pos, signal_today, stopped_sig):
    if pos and signal_today == -pos:
        return f"flip to {signal_today:+d}"
    if not pos and signal_today not in (0, None) and signal_today != stopped_sig:
        return f"enter {signal_today:+d}"
    return None


def control_fresh_trades(frame, root):
    """Frozen ``run()`` trades. A fresh series has no inherited position."""
    _ensure_trend_shadow()
    prepared = prepare_frame(frame)
    trades, _events, _state = run(prepared, root)
    return trades


def _et_today():
    return pd.Timestamp(datetime.now(_ET).date())


def discovery_csv_paths(cwd=None):
    """Paths the frozen loader reads, relative to the process working directory."""
    root = Path.cwd() if cwd is None else Path(cwd)
    return root.parent / "daily_r3.csv", root / "data" / "daily_shadow.csv"


def _nth_weekday(year, month, weekday, occurrence):
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (occurrence - 1))


def _last_weekday(year, month, weekday):
    if month == 12:
        cursor = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        cursor = date(year, month + 1, 1) - timedelta(days=1)
    return cursor - timedelta(days=(cursor.weekday() - weekday) % 7)


def _observed_fixed_holiday(year, month, day):
    holiday = date(year, month, day)
    if holiday.weekday() == 5:
        return holiday - timedelta(days=1)
    if holiday.weekday() == 6:
        return holiday + timedelta(days=1)
    return holiday


def _easter_sunday(year):
    year_mod = year % 19
    century, century_mod = divmod(year, 100)
    century_quad, century_quad_mod = divmod(century, 4)
    leap_correction = (century + 8) // 25
    lunar_correction = (century - leap_correction + 1) // 3
    paschal = (year_mod * 19 + century - century_quad - lunar_correction + 15) % 30
    century_leap, century_leap_mod = divmod(century_mod, 4)
    weekday_shift = (32 + 2 * century_quad_mod + 2 * century_leap - paschal - century_leap_mod) % 7
    correction = (year_mod + 11 * paschal + 22 * weekday_shift) // 451
    month, day_of_month = divmod(paschal + weekday_shift - 7 * correction + 114, 31)
    return date(year, month, day_of_month + 1)


def _closure_sets(year):
    """CME full closes and early-halt civil dates for one year.

    Full closes match the equity-index holiday set. Early halts are the Monday
    holidays plus Juneteenth. This is the session calendar for discovery labels,
    not a change to frozen R3 rules.
    """
    full = {
        _observed_fixed_holiday(year, 1, 1),
        _easter_sunday(year) - timedelta(days=2),
        _nth_weekday(year, 11, 3, 4),
        _observed_fixed_holiday(year, 7, 4),
        _observed_fixed_holiday(year, 12, 25),
    }
    early = {
        _nth_weekday(year, 1, 0, 3),
        _nth_weekday(year, 2, 0, 3),
        _last_weekday(year, 5, 0),
        _nth_weekday(year, 9, 0, 1),
        _nth_weekday(year, 11, 3, 4) + timedelta(days=1),
        _observed_fixed_holiday(year, 6, 19),
    }
    return full, early


def _as_date(day):
    if isinstance(day, pd.Timestamp):
        return day.date()
    if isinstance(day, datetime):
        return day.date()
    if isinstance(day, date):
        return day
    return pd.Timestamp(day).date()


def _session_unopened(root, day):
    """True when ``root`` is not expected to print a bar labelled ``day``.

    The label is the calendar date of the 18:00 ET open. Christmas Day and New
    Year's Day stay expected: that evening session reopens. Equity index roots
    also skip MLK, Presidents Day, and the Sunday after Juneteenth. Metals and
    energy keep those sessions. A bar that does show up on an unopened label is
    still accepted.
    """
    civil = _as_date(day)
    if civil.weekday() not in _SESSION_WEEKDAYS:
        return False
    full, early = _closure_sets(civil.year)
    christmas = _observed_fixed_holiday(civil.year, 12, 25)
    new_year = _observed_fixed_holiday(civil.year, 1, 1)
    if civil in full and civil not in {christmas, new_year}:
        return True
    nxt = civil + timedelta(days=1)
    nxt_full, _ = _closure_sets(nxt.year)
    if nxt in nxt_full and nxt.month != 11 and not (nxt.month == 7 and nxt.day in (3, 4)):
        return True
    if civil.weekday() == 6:
        friday = civil - timedelta(days=2)
        if friday == _observed_fixed_holiday(friday.year, 7, 4):
            return True
        if root in _EQUITY_ROOTS and friday == _observed_fixed_holiday(friday.year, 6, 19):
            return True
    if civil.weekday() == 0 and civil in early:
        if civil.month in (5, 9):
            return True
        if root in _EQUITY_ROOTS and civil.month in (1, 2):
            return True
    return False


def _previous_session(day):
    cursor = pd.Timestamp(day).normalize() - pd.Timedelta(days=1)
    while cursor.weekday() not in _SESSION_WEEKDAYS:
        cursor -= pd.Timedelta(days=1)
    return cursor


def _next_session(day):
    cursor = pd.Timestamp(day).normalize() + pd.Timedelta(days=1)
    while cursor.weekday() not in _SESSION_WEEKDAYS:
        cursor += pd.Timedelta(days=1)
    return cursor


def _previous_open_session(root, day):
    cursor = _previous_session(day)
    while _session_unopened(root, cursor):
        cursor = _previous_session(cursor)
    return cursor


def _next_open_session(root, day):
    cursor = _next_session(day)
    while _session_unopened(root, cursor):
        cursor = _next_session(cursor)
    return cursor


def _read_discovery_csv(path):
    try:
        frame = pd.read_csv(path)
    except Exception as exc:
        raise DiscoveryError(f"INCOMPLETE unreadable {path.name}") from exc
    missing = [column for column in _DISCOVERY_COLUMNS if column not in frame.columns]
    if missing or frame.empty:
        raise DiscoveryError(f"INCOMPLETE {path.name}")
    if frame.loc[:, list(_DISCOVERY_COLUMNS)].isna().any().any():
        raise DiscoveryError(f"INCOMPLETE null field {path.name}")
    try:
        dates = pd.to_datetime(frame["ts"], unit="ns").dt.normalize()
    except Exception as exc:
        raise DiscoveryError(f"INCOMPLETE bad timestamps {path.name}") from exc
    out = frame.copy()
    out["date"] = dates
    keys = list(zip(out["tk"].astype(str), out["date"]))
    if len(keys) != len(set(keys)):
        raise DiscoveryError(f"INCONSISTENT duplicate tk/date {path.name}")
    return out


def validate_forward_discovery(historical, forward, run_date):
    """Reject missing, stale, inconsistent, or incomplete forward discovery data.

    Rows on the wrong side of the 2025-11-01 seam are dropped, matching the
    frozen loader. Each root is checked on its own calendar. An exchange
    session that does not open may be absent. A regular session may not.
    The newest required session must be the previous open session before
    ``run_date``. A bar labeled ``run_date`` is the incomplete session the
    frozen loader drops. Friday and Saturday are not session labels.
    """
    historical_path = Path(historical)
    forward_path = Path(forward)
    if not forward_path.is_file():
        raise DiscoveryError("MISSING_FORWARD")
    if not historical_path.is_file():
        raise DiscoveryError("MISSING_HISTORICAL")
    old = _read_discovery_csv(historical_path)
    new = _read_discovery_csv(forward_path)
    old = old[old["date"] < _SEAM]
    new = new[new["date"] >= _SEAM]
    if old.empty:
        raise DiscoveryError("INCOMPLETE historical rows before 2025-11-01")
    if new.empty:
        raise DiscoveryError("INCOMPLETE forward rows on or after 2025-11-01")
    run_ts = pd.Timestamp(run_date).normalize()
    if (new["date"] > run_ts).any():
        raise DiscoveryError("INCONSISTENT forward row after run date")
    retained = new[new["date"] < run_ts]
    last_historical = pd.Timestamp(old["date"].max())
    for root in _DISCOVERY_ROOTS:
        dates = sorted(pd.Timestamp(stamp) for stamp in set(retained.loc[retained["root"] == root, "date"]))
        if not dates:
            raise DiscoveryError(f"INCOMPLETE no forward rows {root}")
        expected_last = _previous_open_session(root, run_ts)
        newest = dates[-1]
        if newest < expected_last or expected_last not in dates:
            raise DiscoveryError(
                f"STALE newest {newest.date()} expected {expected_last.date()} {root}"
            )
        for stamp in dates:
            if stamp > expected_last and not _session_unopened(root, stamp):
                raise DiscoveryError(f"INCONSISTENT forward row after last open session {root}")
        expected_first = _next_open_session(root, last_historical)
        if dates[0] != expected_first:
            raise DiscoveryError("INCOMPLETE seam gap between historical and forward")
        required = []
        cursor = dates[0]
        while cursor <= expected_last:
            if cursor.weekday() in _SESSION_WEEKDAYS and not _session_unopened(root, cursor):
                required.append(cursor)
            cursor += pd.Timedelta(days=1)
        present = [stamp for stamp in dates if stamp <= expected_last and not _session_unopened(root, stamp)]
        if present != required:
            raise DiscoveryError(f"INCOMPLETE forward session gap {root}")
    return None


def build_frames(run_date=None):
    """Continuous series via frozen ``cont()``. Bad forward data fails closed.

    The missing-CSV test shim is not used here. A missing forward file is
    rejected even when historical rows exist.
    """
    historical, forward = discovery_csv_paths()
    when = _et_today() if run_date is None else pd.Timestamp(run_date).normalize()
    try:
        validate_forward_discovery(historical, forward, when)
    except DiscoveryError as exc:
        print(f"NO_DATA {exc.reason}")
        sys.exit(1)
    previous = sys.modules.get("trend_shadow")
    try:
        module = _execute_trend_shadow(allow_missing_csv=False)
    except FileNotFoundError:
        print("NO_DATA MISSING_FORWARD")
        sys.exit(1)
    try:
        frames = {}
        for root in module.SPEC:
            try:
                series = module.cont(root)
            except Exception as exc:
                print(f"NO_DATA {root} {exc}")
                sys.exit(1)
            if series is None or len(series) == 0:
                print(f"NO_DATA {root}")
                sys.exit(1)
            frames[root] = series
        return frames
    finally:
        if previous is not None:
            sys.modules["trend_shadow"] = previous


def marked_equity(bars_by_root, trades_by_root, on_date):
    """Closed-trade net plus open marks as of ``on_date``.

    A trade counts only when both its entry and its exit are on or before
    ``on_date``. The mark is the open liquidation on the latest bar on or
    before ``on_date``. An open position is not given a closing fill, and a
    closed trade is not also left in the mark: the engine records a zero mark
    on the bar that closes it.
    """
    limit = pd.Timestamp(on_date)
    closed = 0.0
    n_closed = 0
    for rows in trades_by_root.values():
        for trade in rows:
            if pd.Timestamp(trade["exit"]) <= limit and pd.Timestamp(trade["entry"]) <= limit:
                closed += float(trade["net"])
                n_closed += 1
    latest = {root: 0.0 for root in bars_by_root}
    for root, rows in bars_by_root.items():
        chosen = None
        for bar in rows:
            stamp = pd.Timestamp(bar["date"])
            if stamp <= limit and (chosen is None or stamp >= chosen):
                chosen = stamp
                latest[root] = float(bar["mark"])
    return closed, n_closed, closed + sum(latest.values())


def scan_kills(bars_by_root, trades_by_root, start):
    """First session a variant arm trips a risk stop. Control is not scanned."""
    dates = sorted(
        {
            pd.Timestamp(bar["date"])
            for rows in bars_by_root.values()
            for bar in rows
        }
    )
    peak = 0.0
    max_dd = 0.0
    start_ts = None if start is None else pd.Timestamp(start)
    horizon = None if start_ts is None else start_ts + pd.Timedelta(weeks=KILL_WEEKS)
    for label in dates:
        cumulative, n_closed, equity = marked_equity(bars_by_root, trades_by_root, label)
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
        reasons = []
        if max_dd > KILL_MAX_DD:
            reasons.append("max_dd")
        if n_closed >= KILL_MIN_TRADES and cumulative <= KILL_CLOSED_PNL:
            reasons.append("closed_pnl")
        if horizon is not None and label >= horizon and cumulative <= 0:
            reasons.append("weeks_52")
        if reasons:
            return label, "+".join(reasons)
    return None, None


def _state_at_bar(root, bar):
    """Kill-day book. Pending actions are cleared; no later fill is invented."""
    state = dict(
        root=root,
        last_bar=str(pd.Timestamp(bar["date"]).date()),
        tk=bar["tk"],
        close_raw=float(bar["close_raw"]),
        signal_today=bar["signal_today"],
        pos=int(bar["pos"]),
        stopped_sig=int(bar["stopped_sig"]),
        pending_next_open=None,
    )
    if bar["pos"]:
        state.update(
            entry=bar["entry"],
            entry_raw=bar["entry_raw"],
            entry_tk=bar["entry_tk"],
            inherited=False,
            mark_net=round(float(bar["mark"]), 2),
        )
    return state


def _truncate(result, kill_date):
    limit = pd.Timestamp(kill_date)

    def kept(value):
        return pd.Timestamp(value) <= limit

    trades = [
        trade
        for trade in result["trades"]
        if kept(trade["exit"]) and kept(trade["entry"])
    ]
    events = [event for event in result["events"] if kept(event["date"])]
    bars = [bar for bar in result["bars"] if kept(bar["date"])]
    stops = [row for row in result["stops"] if kept(row["date"])]
    root = result["state"].get("root")
    if bars:
        last = max(bars, key=lambda bar: pd.Timestamp(bar["date"]))
        state = _state_at_bar(root, last)
    else:
        state = dict(
            root=root,
            last_bar=None,
            tk=None,
            close_raw=None,
            signal_today=None,
            pos=0,
            stopped_sig=0,
            pending_next_open=None,
        )
    return dict(trades=trades, events=events, bars=bars, stops=stops, state=state, killed=True)


def run_campaign(frames, start, arms=ARMS):
    """Run every arm from a shared fresh start. Kill stops do not touch control."""
    prepared = {root: prepare_frame(frame) for root, frame in frames.items()}
    by_arm = {}
    for arm in arms:
        by_arm[arm] = {
            root: run_arm(frame, root, arm, start=start) for root, frame in prepared.items()
        }
    kills = {}
    if start is not None:
        for arm in arms:
            if arm == ARM_CONTROL:
                continue
            kill_date, reason = scan_kills(
                {root: result["bars"] for root, result in by_arm[arm].items()},
                {root: result["trades"] for root, result in by_arm[arm].items()},
                start,
            )
            if kill_date is None:
                continue
            kills[arm] = {"date": kill_date, "reason": reason}
            for root in by_arm[arm]:
                by_arm[arm][root] = _truncate(by_arm[arm][root], kill_date)
    return {"arms": by_arm, "kills": kills}


def month_end_marks(bars):
    last = {}
    for bar in bars:
        period = pd.Period(pd.Timestamp(bar["date"]), freq="M")
        last[period] = float(bar["mark"])
    return last


def closed_by_month(trades):
    totals = {}
    for trade in trades:
        period = pd.Period(pd.Timestamp(trade["exit"]), freq="M")
        totals[period] = totals.get(period, 0.0) + float(trade["net"])
    return totals


def monthly_instrument_pnl(start, month_end_marks_map, closed_map):
    """Instrument calendar-month P&L.

    Monthly P&L is closed P&L plus the change in the month-end mark. The mark
    is the liquidation value at the last bar labelled in the month, so the
    round-trip cost sits in the entry month and each roll cost sits in the
    roll month. The first partial month is excluded; its closing mark is the
    baseline for the first full month. Months in the span with zero P&L stay.
    """
    start_ts = pd.Timestamp(start)
    start_month = pd.Period(start_ts, freq="M")
    marks = {pd.Period(key, freq="M"): float(value) for key, value in month_end_marks_map.items()}
    closed = {pd.Period(key, freq="M"): float(value) for key, value in closed_map.items()}
    if not marks and not closed:
        return {}
    last = max(set(marks) | set(closed))
    partial = start_ts.day != 1
    previous = float(marks.get(start_month, 0.0)) if partial else 0.0
    month = start_month + 1 if partial else start_month
    if month > last:
        return {}
    out = {}
    while month <= last:
        end_mark = float(marks[month]) if month in marks else previous
        out[month] = float(closed.get(month, 0.0)) + (end_mark - previous)
        previous = end_mark
        month += 1
    return out


def attribution_from_arm(arm_results, start):
    per_root = {}
    for root, result in arm_results.items():
        per_root[root] = monthly_instrument_pnl(
            start, month_end_marks(result["bars"]), closed_by_month(result["trades"])
        )
    months = set()
    for series in per_root.values():
        months |= set(series)
    basket = {
        month: sum(series.get(month, 0.0) for series in per_root.values())
        for month in sorted(months, key=lambda period: (period.year, period.month))
    }
    return {"instruments": per_root, "basket": basket}


def monthly_difference(variant_basket, control_basket):
    months = sorted(
        set(variant_basket) | set(control_basket),
        key=lambda period: (period.year, period.month),
    )
    return {
        month: float(variant_basket.get(month, 0.0)) - float(control_basket.get(month, 0.0))
        for month in months
    }


def _session(label):
    return f"session opening {pd.Timestamp(label).date()} 18:00 ET"


def _date_text(label):
    return str(pd.Timestamp(label).date())


def records_for_instrument(arm, root, result):
    records = []
    for event in result["events"]:
        label = _date_text(event["date"])
        kind = event["kind"]
        if kind == "entry":
            records.append(
                dict(
                    key=f"{arm}|entry|{root}|{label}",
                    rule=arm,
                    type="entry",
                    instrument=root,
                    session_label=label,
                    session=_session(label),
                    side=event["side"],
                    inherited=event["inherited"],
                    fill_raw=event["entry_raw"],
                    contract=event["entry_tk"],
                )
            )
        elif kind == "exit":
            records.append(
                dict(
                    key=f"{arm}|exit|{root}|{label}",
                    rule=arm,
                    type="exit",
                    instrument=root,
                    session_label=label,
                    session=_session(label),
                    side=event["side"],
                    why=event["why"],
                    entry_label=event["entry"],
                    fill_raw=event["exit_raw"],
                    contract=event["exit_tk"],
                    net_after_costs=event["net"],
                    rolls=event["rolls"],
                )
            )
        elif kind == "roll":
            records.append(
                dict(
                    key=f"{arm}|roll|{root}|{label}",
                    rule=arm,
                    type="roll",
                    instrument=root,
                    session_label=label,
                    to_contract=event["to_tk"],
                )
            )
    state = result["state"]
    last = state["last_bar"]
    records.append(
        dict(
            key=f"{arm}|signal|{root}|{last}",
            rule=arm,
            type="signal",
            instrument=root,
            bar_label=last,
            bar=f"session opened {last} 18:00 ET (completed)",
            contract=state["tk"],
            close_raw=state["close_raw"],
            signal=state["signal_today"],
            rule_position=state["pos"],
            stopped_flat_until_flip=state["stopped_sig"] or None,
            pending_next_open=state["pending_next_open"],
        )
    )
    if state["pos"]:
        records.append(
            dict(
                key=f"{arm}|mark|{root}|{last}",
                rule=arm,
                type="mark",
                instrument=root,
                bar_label=last,
                side=state["pos"],
                entry_raw=state.get("entry_raw"),
                close_raw=state["close_raw"],
                mark_net_after_costs=state.get("mark_net"),
            )
        )
    return records


def kill_record(arm, kill):
    label = _date_text(kill["date"])
    return dict(
        key=f"{arm}|kill|ALL|{label}",
        rule=arm,
        type="kill",
        instrument="ALL",
        session_label=label,
        reason=kill["reason"],
        note="risk stop, not edge evidence",
    )


def log_records(campaign_result):
    records = []
    for arm, by_root in campaign_result["arms"].items():
        for root, result in by_root.items():
            records.extend(records_for_instrument(arm, root, result))
        if arm in campaign_result["kills"]:
            records.append(kill_record(arm, campaign_result["kills"][arm]))
    return records


def _jsonl_keys(path):
    """Keys already stored. Malformed lines and duplicate keys fail closed."""
    keys = []
    for lineno, line in enumerate(Path(path).read_text().splitlines(), start=1):
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"malformed JSONL {path}:{lineno}") from exc
        key = payload.get("key") if isinstance(payload, dict) else None
        if not isinstance(key, str) or not key:
            raise ValueError(f"malformed JSONL {path}:{lineno} missing key")
        keys.append(key)
    if len(keys) != len(set(keys)):
        raise ValueError(f"duplicate evidence keys in {path}")
    return set(keys)


def append_log(path, records):
    """Append new records. Duplicate keys are skipped. Never writes the R3 log.

    A malformed line or a key that is already stored twice raises, and nothing
    is appended. Skipping a bad line would hide its key and write a second copy.
    """
    target = Path(path)
    if target.name == R3_LOG_NAME:
        raise RuntimeError("refusing to write shadow_log.jsonl")
    seen = _jsonl_keys(target) if target.exists() else set()
    written = []
    with target.open("a") as handle:
        for record in records:
            if record["key"] in seen:
                continue
            handle.write(json.dumps(record, default=str) + "\n")
            seen.add(record["key"])
            written.append(record)
    return written


def render_summary(campaign_result, updated):
    lines = [
        "# Variant shadow summary (forward evidence only, nothing here is proven)\n",
        f"Updated {updated} ET. Paper/shadow only. No orders.\n",
        "Costs: $1.48/side + 2 ticks/side. Control is CONTROL_R3_v2, a fresh start with no inherited position.\n",
        "\n| Arm | Instrument | Closed trades | Net closed (after costs) | Open position | Open mark (after costs) |\n",
        "|---|---|---|---|---|---|\n",
    ]
    for arm, by_root in campaign_result["arms"].items():
        for root, result in by_root.items():
            closed = result["trades"]
            net = sum(trade["net"] for trade in closed)
            state = result["state"]
            if state["pos"]:
                side = "long" if state["pos"] > 0 else "short"
                opened = f"{side} since {state.get('entry')}"
                mark = f"${state.get('mark_net', 0.0):,.2f}"
            elif state.get("pending_next_open"):
                opened = f"pending: {state['pending_next_open']}"
                mark = "-"
            else:
                opened = "flat"
                mark = "-"
            lines.append(
                f"| {arm} | {root} | {len(closed)} | ${net:,.2f} | {opened} | {mark} |\n"
            )
    for arm, kill in campaign_result["kills"].items():
        label = _date_text(kill["date"])
        lines.append(
            f"\n{arm} killed {label} ({kill['reason']}). Risk stop only; not edge evidence. Control keeps tracking.\n"
        )
    return "".join(lines)


def write_summary(path, campaign_result, updated=None):
    stamp = updated or datetime.now(_ET).isoformat(timespec="seconds")
    Path(path).write_text(render_summary(campaign_result, stamp))


def main(argv=None):
    """Verify frozen hashes, then track only if activation has set a start."""
    del argv
    verify_frozen_hashes()
    if VARIANTS_START is None:
        print("NOT_ACTIVATED")
        return 0
    result = run_campaign(build_frames(), VARIANTS_START)
    here = Path.cwd()
    append_log(here / VARIANTS_LOG_NAME, log_records(result))
    write_summary(here / SUMMARY_NAME, result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
