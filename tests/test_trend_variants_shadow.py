"""Synthetic-bar tests for paper/shadow CONTROL_R3_v2, V-A, V-B, and V-C.

No network, no broker, and no MNQ bars dated 2026-06-29 or later.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from research.trend_r3_forward import trend_variants_shadow as mod

mod.enable_missing_csv_shim_for_tests()
mod.load_frozen_trend_shadow()

EXPECTED_HASHES = {
    "trend_shadow.py": "92a666eaa2b57e148f345ae9e0b7e6dbf3c58bb4fab48852960e3c79c3d37973",
    "shadow_daily.py": "b20d29f22a6701d1f9f27388ce431d4b6f36d62f68cd2059826aff15e265b737",
    "FROZEN_RULES_R3.md": "5b00285c5d973c183a453092a3137b4a53229a20d2783d49ed5c1fb6b53332af",
    "va_predict.py": "6afeac36129f887455c4b1bdf178754e7a3c79209693b82ffac10f6374264950",
    "vc_predict.py": "a450da2bdb00e53f3ef40fb849192d48d204c7aff25af452ca212cae38df285f",
}
_FROZEN_DIR = Path(mod.__file__).resolve().parent


def _frame(close, start="2026-10-13", half=8.0, low=None, high=None, open_=None, roll_at=()):
    close = np.asarray(close, dtype=float)
    n = len(close)
    index = pd.date_range(start, periods=n, freq="D")
    if open_ is None:
        open_ = np.r_[close[0], close[:-1]]
    else:
        open_ = np.asarray(open_, dtype=float)
    if high is None:
        high = np.maximum(open_, close) + half
    else:
        high = np.asarray(high, dtype=float)
    if low is None:
        low = np.minimum(open_, close) - half
    else:
        low = np.asarray(low, dtype=float)
    roll = np.zeros(n, dtype=bool)
    for i in roll_at:
        roll[i] = True
    return pd.DataFrame(
        {
            "o": open_,
            "h": high,
            "l": low,
            "c": close,
            "roll": roll,
            "tk": "MNQZ6",
            "adj": 0.0,
            "ro": open_,
            "rc": close,
            "diff": 0.0,
        },
        index=index,
    )


def _closes_for_signs(signs, base=100.0, step=10.0):
    close = np.full(len(signs), base, dtype=float)
    for i, sign in enumerate(signs):
        if i < 100 or sign is None:
            continue
        ref = close[i - 100]
        if sign > 0:
            close[i] = ref + step
        elif sign < 0:
            close[i] = ref - step
        else:
            close[i] = ref
    return close


def _date(start, i):
    return pd.date_range(start, periods=i + 1, freq="D")[i]


def _trade_core(trade):
    keys = (
        "root",
        "entry",
        "exit",
        "side",
        "net",
        "why",
        "inherited",
        "entry_raw",
        "entry_tk",
        "exit_raw",
        "exit_tk",
        "rolls",
    )
    return tuple(trade[key] for key in keys)


def test_frozen_hashes():
    for name, digest in EXPECTED_HASHES.items():
        path = _FROZEN_DIR / name
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    assert mod.verify_frozen_hashes() is None
    assert tuple(mod.trend_shadow.SPEC) == mod._DISCOVERY_ROOTS
    for path, digest in mod.FROZEN_HASHES.items():
        assert path.name in EXPECTED_HASHES
        assert digest == EXPECTED_HASHES[path.name]


def test_hash_mismatch_exits_2(tmp_path, capsys):
    bad = tmp_path / "trend_shadow.py"
    bad.write_bytes(b"not-the-frozen-file")
    with pytest.raises(SystemExit) as exc:
        mod.verify_frozen_hashes({bad: "0" * 64})
    assert exc.value.code == 2
    assert "HASH_MISMATCH" in capsys.readouterr().out


def test_alpha_is_0167_for_each_variant():
    assert mod.EVAL_ALPHA == 0.0167
    for arm in ("V-A", "V-B", "V-C"):
        assert mod.EVAL_ALPHA_BY_ARM[arm] == 0.0167
    assert mod.EVAL_PERMUTATIONS == 10_000
    assert "0.0167" in mod.__doc__
    assert "0.025" not in mod.__doc__
    assert "UNDERPOWERED" in mod.__doc__
    assert "PROMISING BUT UNPROVEN" in mod.__doc__
    assert "INCONCLUSIVE" in mod.__doc__
    assert "433" in mod.__doc__


def test_driver_is_not_activated_and_does_not_touch_r3_log(tmp_path, monkeypatch, capsys):
    assert mod.VARIANTS_START is None
    monkeypatch.chdir(tmp_path)
    (tmp_path / "shadow_log.jsonl").write_text("ORIGINAL\n")
    assert mod.main() == 0
    assert "NOT_ACTIVATED" in capsys.readouterr().out
    assert not (tmp_path / "shadow_variants_log.jsonl").exists()
    assert (tmp_path / "shadow_log.jsonl").read_text() == "ORIGINAL\n"
    assert mod.cont is mod.trend_shadow.cont
    assert mod.run is mod.trend_shadow.run


def test_va_single_bar_change_does_not_flip_two_bars_do_and_init_is_flat():
    start = "2026-01-01"
    signs = [None] * 100
    signs += [1] * 8  # 100-107 confirm and hold long
    signs += [-1]  # 108 single-bar change
    signs += [1] * 4  # 109-112 back to +1, c stays long
    signs += [-1, -1]  # 113-114 confirmed flip
    signs += [1]
    close = _closes_for_signs(signs)
    frame = _frame(close, start=start, half=5.0)
    campaign_start = _date(start, 99)
    # Bars 108 and 109 disagree, so forward init is flat until the next bar confirms.
    signs_b = [None] * 100 + [1] * 9 + [-1] + [-1] + [0]
    # indices: 100-108 +1, 109 -1, 110 -1
    close_b = _closes_for_signs(signs_b)
    frame_b = _frame(close_b, start=start, half=5.0)
    init_start = _date(start, 109)
    result_b = mod.run_arm(frame_b, "MNQ", mod.ARM_VA, start=init_start)
    entries_b = [event for event in result_b["events"] if event["kind"] == "entry"]
    assert entries_b
    assert entries_b[0]["side"] == -1
    assert pd.Timestamp(entries_b[0]["date"]) == _date(start, 111)
    assert all(pd.Timestamp(event["date"]) >= _date(start, 111) for event in entries_b)

    result = mod.run_arm(frame, "MNQ", mod.ARM_VA, start=campaign_start)
    exits_before_confirm = [
        trade
        for trade in result["trades"]
        if trade["why"] == "flip" and pd.Timestamp(trade["exit"]) <= _date(start, 114)
    ]
    assert exits_before_confirm == []
    flip = next(trade for trade in result["trades"] if trade["why"] == "flip")
    assert pd.Timestamp(flip["exit"]) == _date(start, 115)
    assert flip["side"] == 1
    # The lone +1 after that flip does not undo the confirmed short.
    assert result["state"]["pos"] == -1


def test_va_init_uses_agreed_sign():
    start = "2026-01-01"
    signs = [None] * 100 + [1] * 12
    frame = _frame(_closes_for_signs(signs), start=start, half=5.0)
    result = mod.run_arm(frame, "MNQ", mod.ARM_VA, start=_date(start, 109))
    entries = [event for event in result["events"] if event["kind"] == "entry"]
    assert entries[0]["side"] == 1
    assert pd.Timestamp(entries[0]["date"]) == _date(start, 111)


def test_va_stopped_flat_until_c_flips():
    start = "2026-01-01"
    signs = [None] * 100 + [1] * 12 + [-1, -1, -1]
    close = _closes_for_signs(signs, base=200.0, step=10.0)
    low = np.minimum(np.r_[close[0], close[:-1]], close) - 5.0
    low[106] = 0.0  # crash while c is still +1
    frame = _frame(close, start=start, half=5.0, low=low)
    result = mod.run_arm(frame, "MNQ", mod.ARM_VA, start=_date(start, 99))
    assert result["trades"][0]["why"] == "stop"
    assert result["trades"][0]["side"] == 1
    stop_day = pd.Timestamp(result["trades"][0]["exit"])
    later_longs = [
        event
        for event in result["events"]
        if event["kind"] == "entry" and event["side"] == 1 and pd.Timestamp(event["date"]) > stop_day
    ]
    assert later_longs == []
    shorts = [event for event in result["events"] if event["kind"] == "entry" and event["side"] == -1]
    assert shorts
    assert pd.Timestamp(shorts[0]["date"]) == _date(start, 114)


def test_vb_cap_binds_then_trail_and_atr_cannot_loosen_past_cap():
    point_value = 2.0
    fill = 100.5
    wide, frozen_wide, cap = mod.stop_components(mod.ARM_VB, 1, 100.0, 100.0, fill, point_value)
    assert frozen_wide < cap
    assert wide == pytest.approx(cap)
    assert cap == pytest.approx(fill - 150.0)
    short_stop, short_frozen, short_cap = mod.stop_components(
        mod.ARM_VB, -1, 100.0, 100.0, 99.5, point_value
    )
    assert short_frozen > short_cap
    assert short_stop == pytest.approx(short_cap)
    trail, frozen_tight, cap_again = mod.stop_components(
        mod.ARM_VB, 1, 400.0, 100.0, fill, point_value
    )
    assert trail == pytest.approx(frozen_tight)
    assert trail > cap_again
    loosened, frozen_loose, cap_floor = mod.stop_components(
        mod.ARM_VB, 1, 400.0, 200.0, fill, point_value
    )
    assert frozen_loose < cap_floor
    assert loosened == pytest.approx(cap_floor)
    for root, points in (("MNQ", 150.0), ("MES", 60.0), ("M2K", 60.0), ("MGC", 30.0), ("MCL", 3.0)):
        assert mod.cap_points(root) == pytest.approx(points)


def test_vb_entry_stop_gap_worst_loss_and_roll_shift():
    start = "2026-10-13"
    n = 130
    close = np.full(n, 200.0)
    close[100:] = 210.0
    open_ = np.r_[close[0], close[:-1]]
    low = np.minimum(open_, close) - 80.0
    high = np.maximum(open_, close) + 80.0
    # No-gap entry-bar stop at the cap. Open stays above the cap.
    low = low.copy()
    low[101] = 60.5
    frame = _frame(close, start=start, low=low, high=high, open_=open_)
    stopped = mod.run_arm(frame, "MNQ", mod.ARM_VB, start=_date(start, 99))
    assert stopped["trades"][0]["why"] == "stop"
    assert stopped["trades"][0]["exit_px"] == pytest.approx(60.5)
    assert stopped["trades"][0]["net"] == pytest.approx(-303.96)
    assert abs(stopped["trades"][0]["net"] + 304) < 1

    low_hold = np.minimum(open_, close) - 10.0
    high_hold = np.maximum(open_, close) + 80.0
    open_gap = open_.copy()
    open_gap[102] = 40.0
    low_gap = low_hold.copy()
    low_gap[102] = 30.0
    high_gap = high_hold.copy()
    high_gap[102] = 45.0
    gapped = mod.run_arm(
        _frame(close, start=start, low=low_gap, high=high_gap, open_=open_gap),
        "MNQ",
        mod.ARM_VB,
        start=_date(start, 99),
    )
    assert gapped["trades"][0]["why"] == "stop"
    assert gapped["trades"][0]["exit_px"] == pytest.approx(40.0)

    # Cap is stored on the adjusted fill, so a +50 roll adjustment shifts it by 50.
    diff = 50.0
    raw_open = open_.copy()
    adj_open = raw_open.copy()
    adj_open[:102] += diff
    adj_close = close.copy()
    adj_close[:102] += diff
    held = mod.run_arm(
        _frame(adj_close, start=start, low=low_hold + diff, high=high_hold + diff, open_=adj_open, roll_at=(102,)),
        "MNQ",
        mod.ARM_VB,
        start=_date(start, 99),
    )
    entry = next(event for event in held["events"] if event["kind"] == "entry")
    raw_fill = raw_open[101] + 0.5
    assert entry["cap_px"] == pytest.approx((raw_fill + diff) - 150.0)
    assert entry["cap_px"] - (raw_fill - 150.0) == pytest.approx(diff)
    assert any(event["kind"] == "roll" for event in held["events"])
    assert held["stops"][0]["stop"] == pytest.approx(entry["cap_px"])


def test_control_matches_frozen_run_on_a_fresh_start():
    start = "2026-10-13"
    n = 160
    close = np.full(n, 100.0)
    close[100:130] = 120.0
    close[130:] = 80.0
    low = np.minimum(np.r_[close[0], close[:-1]], close) - 8.0
    low = low.copy()
    low[120] = 0.0
    frame = _frame(close, start=start, low=low, roll_at=(110,))
    frozen = mod.control_fresh_trades(frame, "MNQ")
    ours = mod.run_arm(frame, "MNQ", mod.ARM_CONTROL, start=None)
    assert frozen
    assert all(not trade["inherited"] for trade in frozen)
    assert all(pd.Timestamp(trade["entry"]) >= pd.Timestamp("2026-10-12") for trade in frozen)
    assert [_trade_core(trade) for trade in ours["trades"]] == [_trade_core(trade) for trade in frozen]


def test_logging_dedup_leaves_shadow_log_untouched(tmp_path):
    shadow = tmp_path / "shadow_log.jsonl"
    shadow.write_text("ORIGINAL\n")
    variants = tmp_path / "shadow_variants_log.jsonl"
    record = {
        "key": "V-A|entry|MNQ|2026-11-06",
        "rule": "V-A",
        "type": "entry",
        "instrument": "MNQ",
    }
    other = dict(record, key="V-C|entry|MNQ|2026-11-06", rule="V-C")
    assert len(mod.append_log(variants, [record, other])) == 2
    assert mod.append_log(variants, [record]) == []
    lines = [line for line in variants.read_text().splitlines() if line]
    assert len(lines) == 2
    assert shadow.read_text() == "ORIGINAL\n"
    with pytest.raises(RuntimeError):
        mod.append_log(shadow, [record])
    assert shadow.read_text() == "ORIGINAL\n"


def test_monthly_keeps_zeros_uses_partial_baseline_and_roll_month():
    start = pd.Timestamp("2026-11-15")
    marks = {
        pd.Period("2026-11", freq="M"): -10.0,
        pd.Period("2026-12", freq="M"): -14.96,
        pd.Period("2027-02", freq="M"): 0.0,
    }
    closed = {pd.Period("2027-02", freq="M"): -4.0}
    monthly = mod.monthly_instrument_pnl(start, marks, closed)
    assert pd.Period("2026-11", freq="M") not in monthly
    assert monthly[pd.Period("2026-12", freq="M")] == pytest.approx(-4.96)
    assert monthly[pd.Period("2027-01", freq="M")] == pytest.approx(0.0)
    assert monthly[pd.Period("2027-02", freq="M")] == pytest.approx(-4.0 + (0.0 - (-14.96)))

    # Engine: flat adjusted prices, one roll in December, so that month carries the roll cost.
    series_start = "2026-07-24"
    n = 220
    close = np.full(n, 100.0)
    close[100:] = 110.0
    index = pd.date_range(series_start, periods=n, freq="D")
    december = np.where((index.month == 12) & (index.year == 2026))[0]
    roll_at = int(december[10])
    frame = _frame(close, start=series_start, half=80.0, roll_at=(roll_at,))
    campaign_start = pd.Timestamp("2026-11-01")
    result = mod.run_arm(frame, "MNQ", mod.ARM_CONTROL, start=campaign_start)
    assert result["state"]["pos"] == 1
    monthly_engine = mod.monthly_instrument_pnl(
        campaign_start, mod.month_end_marks(result["bars"]), mod.closed_by_month(result["trades"])
    )
    point_value, tick = mod.trend_shadow.SPEC["MNQ"]
    roll_cost = mod.trend_shadow.COM * 2 + 2 * (2 * tick) * point_value
    assert monthly_engine[pd.Period("2026-12", freq="M")] == pytest.approx(-roll_cost)
    assert monthly_engine[pd.Period("2027-01", freq="M")] == pytest.approx(0.0)
    variant = dict(monthly_engine)
    control = {month: 0.0 for month in monthly_engine}
    diff = mod.monthly_difference(variant, control)
    assert diff[pd.Period("2026-12", freq="M")] == pytest.approx(-roll_cost)


def test_kill_stops_on_synthetic_losses_do_not_stop_control():
    start = pd.Timestamp("2026-11-06")
    days = [start + pd.Timedelta(days=i) for i in range(20)]
    trades = {"MNQ": [{"exit": day, "net": -150.0, "entry": day} for day in days]}
    bars = {"MNQ": [{"date": day, "mark": 0.0} for day in days]}
    kill_day, reason = mod.scan_kills(bars, trades, start)
    assert reason == "closed_pnl"
    assert kill_day == days[-1]

    dd_day, dd_reason = mod.scan_kills(
        {"MNQ": [{"date": start, "mark": 0.0}]},
        {"MNQ": [{"exit": start, "net": -10_400.01, "entry": start}]},
        start,
    )
    assert dd_reason == "max_dd"
    assert dd_day == start

    horizon = start + pd.Timedelta(weeks=52)
    week_day, week_reason = mod.scan_kills(
        {"MNQ": [{"date": start, "mark": 0.0}, {"date": horizon, "mark": 0.0}]},
        {"MNQ": []},
        start,
    )
    assert week_reason == "weeks_52"
    assert week_day == horizon

    off_bar_exit = start + pd.Timedelta(days=1)
    assert mod.scan_kills(
        {"MNQ": [{"date": start, "mark": 0.0}, {"date": start + pd.Timedelta(days=3), "mark": 0.0}]},
        {"MNQ": [{"exit": off_bar_exit, "net": -10_400.01, "entry": start}]},
        start,
    ) == (None, None)

    series_start = "2026-10-13"
    n = 140
    close = np.full(n, 200.0)
    close[100:104] = 210.0
    close[104:] = 190.0
    open_ = np.r_[close[0], close[:-1]].copy()
    open_[102] = 200.0 - 8_000.0
    low = np.minimum(open_, close) - 5.0
    high = np.maximum(open_, close) + 5.0
    frame = _frame(close, start=series_start, low=low, high=high, open_=open_)
    campaign = mod.run_campaign({"MNQ": frame}, start=_date(series_start, 99))
    assert "V-C" in campaign["kills"]
    assert "max_dd" in campaign["kills"]["V-C"]["reason"]
    assert mod.ARM_CONTROL not in campaign["kills"]
    control_entries = [
        event["date"]
        for event in campaign["arms"][mod.ARM_CONTROL]["MNQ"]["events"]
        if event["kind"] == "entry"
    ]
    variant_entries = [
        event["date"]
        for event in campaign["arms"][mod.ARM_VC]["MNQ"]["events"]
        if event["kind"] == "entry"
    ]
    assert len(control_entries) >= 2
    assert variant_entries == [control_entries[0]]
    summary = mod.render_summary(campaign, "2026-11-05T12:00:00-05:00")
    for arm in mod.ARMS:
        assert arm in summary
    assert "killed" in summary
    assert "not edge evidence" in summary


def test_vc_never_loosens_and_giveback_timing_gap_and_flat_until_flip():
    point_value = 2.0
    for side, ext, fill, atr in (
        (1, 100.0, 100.5, 10.0),
        (1, 130.0, 100.5, 50.0),
        (1, 90.0, 100.5, 5.0),
        (-1, 100.0, 99.5, 10.0),
        (-1, 70.0, 99.5, 40.0),
        (-1, 120.0, 99.5, 8.0),
    ):
        stop, frozen, _extra = mod.stop_components(mod.ARM_VC, side, ext, atr, fill, point_value)
        if side > 0:
            assert stop >= frozen - 1e-9
        else:
            assert stop <= frozen + 1e-9
        favourable = ext > fill if side > 0 else ext < fill
        if favourable:
            giveback = fill + 0.5 * (ext - fill)
            expected = max(frozen, giveback) if side > 0 else min(frozen, giveback)
        else:
            expected = frozen
        assert stop == pytest.approx(expected)

    start = "2026-10-13"
    n = 130
    close = np.full(n, 200.0)
    close[100:] = 210.0
    open_ = np.r_[close[0], close[:-1]].copy()
    low = np.minimum(open_, close) - 80.0
    high = np.maximum(open_, close) + 80.0
    # Entry bar 101. Favourable close on 102 must not stop even if its low
    # would hit a giveback computed from that same close. Bar 103 hits giveback.
    close = close.copy()
    close[102] = 230.0
    open_[102] = 210.0
    low = low.copy()
    low[101] = 200.0
    low[102] = 180.0
    low[103] = 200.0
    open_[103] = 230.0
    high = high.copy()
    high[103] = 235.0
    long_frame = _frame(close, start=start, low=low, high=high, open_=open_)
    long_result = mod.run_arm(long_frame, "MNQ", mod.ARM_VC, start=_date(start, 99))
    assert long_result["trades"][0]["why"] == "stop"
    assert str(pd.Timestamp(long_result["trades"][0]["exit"]).date()) == str(_date(start, 103).date())
    entry_fill = open_[101] + 0.5
    giveback = entry_fill + 0.5 * (230.0 - entry_fill)
    assert long_result["trades"][0]["exit_px"] == pytest.approx(giveback)
    assert all(row["stop"] + 1e-9 >= row["frozen"] for row in long_result["stops"] if row["side"] > 0)

    open_gap = open_.copy()
    open_gap[103] = giveback - 15.0
    low_gap = low.copy()
    low_gap[103] = giveback - 20.0
    gap = mod.run_arm(
        _frame(close, start=start, low=low_gap, high=high, open_=open_gap),
        "MNQ",
        mod.ARM_VC,
        start=_date(start, 99),
    )
    assert gap["trades"][0]["exit_px"] == pytest.approx(open_gap[103])

    # After the stop, the same sign does not re-enter; the opposite sign does.
    close_flat = close.copy()
    close_flat[104:] = 190.0
    flat = mod.run_arm(
        _frame(close_flat, start=start, low=low, high=high, open_=open_),
        "MNQ",
        mod.ARM_VC,
        start=_date(start, 99),
    )
    stop_day = pd.Timestamp(flat["trades"][0]["exit"])
    follow = [
        event
        for event in flat["events"]
        if event["kind"] == "entry" and pd.Timestamp(event["date"]) > stop_day
    ]
    assert follow
    assert follow[0]["side"] == -1
    assert not any(event["side"] == 1 for event in follow)


_REPO = Path(__file__).resolve().parents[1]
_SESSION_WEEKDAYS = (6, 0, 1, 2, 3)
_DISCOVERY_ROOTS = ("MNQ", "MES", "M2K", "MGC", "MCL")


def _session_labels(start, end):
    day = pd.Timestamp(start)
    last = pd.Timestamp(end)
    labels = []
    while day <= last:
        if day.weekday() in _SESSION_WEEKDAYS:
            labels.append(day)
        day += pd.Timedelta(days=1)
    return labels


def _csv_text(rows):
    lines = ["ts,tk,root,o,h,l,c,v"]
    for row in rows:
        close = "" if row["c"] is None else row["c"]
        lines.append(
            f"{row['ts']},{row['tk']},{row['root']},{row['o']},{row['h']},{row['l']},{close},{row['v']}"
        )
    return "\n".join(lines) + "\n"


def _price_rows(root, sessions, *, close=100.0, null_close=False):
    rows = []
    for day in sessions:
        rows.append(
            {
                "ts": int(pd.Timestamp(day).value),
                "tk": f"{root}Z5",
                "root": root,
                "o": close,
                "h": close + 1.0,
                "l": close - 1.0,
                "c": None if null_close and root == "MNQ" and day == sessions[-1] else close,
                "v": 10,
            }
        )
    return rows


def _write_discovery(tmp_path, run_date="2025-11-06", **defect):
    """Historical seam plus a short forward curve. One defect can be injected."""
    work = tmp_path / "forward"
    (work / "data").mkdir(parents=True)
    run_ts = pd.Timestamp(run_date)
    historical_days = _session_labels("2025-10-30", "2025-10-30")
    forward_days = _session_labels("2025-11-02", run_ts - pd.Timedelta(days=1))
    if defect.get("stale"):
        forward_days = forward_days[:-1]
    if defect.get("hole"):
        forward_days = [day for day in forward_days if day != pd.Timestamp("2025-11-04")]
    historical_rows = []
    forward_rows = []
    for root in _DISCOVERY_ROOTS:
        historical_rows.extend(_price_rows(root, historical_days))
        days = list(forward_days)
        if defect.get("diverge") and root == "MNQ" and days:
            days = days[:-1]
        forward_rows.extend(_price_rows(root, days, null_close=defect.get("null_close", False)))
    if defect.get("historical_after_seam"):
        historical_rows.extend(_price_rows("MNQ", [pd.Timestamp("2025-11-02")], close=111.0))
    if defect.get("duplicate") and forward_rows:
        forward_rows.append(dict(forward_rows[0], c=999.0))
    (tmp_path / "daily_r3.csv").write_text(_csv_text(historical_rows))
    if not defect.get("omit_forward"):
        (work / "data" / "daily_shadow.csv").write_text(_csv_text(forward_rows))
    return work


def _expect_no_data(capsys, work, monkeypatch, run_date, token):
    monkeypatch.chdir(work)
    with pytest.raises(SystemExit) as exc:
        mod.build_frames(run_date=run_date)
    assert exc.value.code == 1
    assert token in capsys.readouterr().out


def test_missing_csv_shim_is_inactive_outside_tests(tmp_path):
    script = textwrap.dedent(
        """
        from research.trend_r3_forward import trend_variants_shadow as mod
        try:
            mod.load_frozen_trend_shadow()
        except FileNotFoundError:
            print("MISSING_CSV_UNSHIMMED")
        else:
            print("LOADED")
        """
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(_REPO)
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert "MISSING_CSV_UNSHIMMED" in proc.stdout
    assert "LOADED" not in proc.stdout


def test_missing_forward_csv_when_only_historical_exists(tmp_path, monkeypatch, capsys):
    work = _write_discovery(tmp_path, omit_forward=True)
    assert (tmp_path / "daily_r3.csv").is_file()
    assert not (work / "data" / "daily_shadow.csv").exists()
    _expect_no_data(capsys, work, monkeypatch, "2025-11-06", "MISSING_FORWARD")


def test_forward_discovery_rejects_stale_without_a_freshness_gap(tmp_path, monkeypatch, capsys):
    work = _write_discovery(tmp_path, stale=True)
    _expect_no_data(capsys, work, monkeypatch, "2025-11-06", "STALE")


def test_forward_discovery_rejects_inconsistent_roots(tmp_path, monkeypatch, capsys):
    work = _write_discovery(tmp_path, diverge=True)
    _expect_no_data(capsys, work, monkeypatch, "2025-11-06", "STALE")


def test_forward_discovery_rejects_incomplete_sessions(tmp_path, monkeypatch, capsys):
    work = _write_discovery(tmp_path, hole=True)
    _expect_no_data(capsys, work, monkeypatch, "2025-11-06", "INCOMPLETE")


def test_forward_discovery_rejects_null_and_duplicate_and_seam_rows(tmp_path, monkeypatch, capsys):
    _expect_no_data(
        capsys,
        _write_discovery(tmp_path / "null", null_close=True),
        monkeypatch,
        "2025-11-06",
        "INCOMPLETE",
    )
    _expect_no_data(
        capsys,
        _write_discovery(tmp_path / "dup", duplicate=True),
        monkeypatch,
        "2025-11-06",
        "INCONSISTENT",
    )
    work = _write_discovery(tmp_path / "seam", historical_after_seam=True)
    monkeypatch.chdir(work)
    frames = mod.build_frames(run_date="2025-11-06")
    assert set(frames) == set(_DISCOVERY_ROOTS)


def test_equity_unopened_labels_match_the_discovery_holiday_gaps():
    expected = [
        "2025-11-27",
        "2025-12-24",
        "2025-12-31",
        "2026-01-19",
        "2026-02-16",
        "2026-04-02",
        "2026-05-25",
        "2026-06-21",
        "2026-07-05",
        "2026-09-07",
    ]
    got = []
    day = pd.Timestamp("2025-11-02")
    end = pd.Timestamp("2026-11-09")
    while day <= end:
        if day.weekday() in _SESSION_WEEKDAYS and mod._session_unopened("MNQ", day):
            got.append(str(day.date()))
        day += pd.Timedelta(days=1)
    assert got == expected
    assert not mod._session_unopened("MGC", pd.Timestamp("2026-01-19"))
    assert not mod._session_unopened("MCL", pd.Timestamp("2026-06-21"))
    assert mod._session_unopened("MGC", pd.Timestamp("2025-11-27"))
    assert mod._session_unopened("MCL", pd.Timestamp("2026-05-25"))


def test_forward_discovery_allows_holiday_gaps_per_root(tmp_path):
    for run_date in ("2025-11-28", "2025-12-01", "2026-01-05", "2026-11-10"):
        run_ts = pd.Timestamp(run_date)
        sessions = _session_labels("2025-11-02", run_ts - pd.Timedelta(days=1))
        historical_rows = []
        forward_rows = []
        for root in _DISCOVERY_ROOTS:
            historical_rows.extend(_price_rows(root, [pd.Timestamp("2025-10-30")]))
            historical_rows.extend(_price_rows(root, [pd.Timestamp("2025-11-03")], close=111.0))
            kept = [day for day in sessions if not mod._session_unopened(root, day)]
            forward_rows.extend(_price_rows(root, kept))
        work = tmp_path / run_date / "forward"
        (work / "data").mkdir(parents=True)
        historical = tmp_path / run_date / "daily_r3.csv"
        forward = work / "data" / "daily_shadow.csv"
        historical.write_text(_csv_text(historical_rows))
        forward.write_text(_csv_text(forward_rows))
        assert mod.validate_forward_discovery(historical, forward, run_date) is None


def test_forward_discovery_still_rejects_a_regular_session_hole(tmp_path):
    sessions = [
        day
        for day in _session_labels("2025-11-02", "2025-11-05")
        if day != pd.Timestamp("2025-11-04")
    ]
    historical_rows = []
    forward_rows = []
    for root in _DISCOVERY_ROOTS:
        historical_rows.extend(_price_rows(root, [pd.Timestamp("2025-10-30")]))
        forward_rows.extend(_price_rows(root, sessions))
    work = tmp_path / "forward"
    (work / "data").mkdir(parents=True)
    historical = tmp_path / "daily_r3.csv"
    forward = work / "data" / "daily_shadow.csv"
    historical.write_text(_csv_text(historical_rows))
    forward.write_text(_csv_text(forward_rows))
    with pytest.raises(mod.DiscoveryError) as exc:
        mod.validate_forward_discovery(historical, forward, "2025-11-06")
    assert exc.value.reason.startswith("INCOMPLETE")


def test_fresh_complete_forward_discovery_builds_frames(tmp_path, monkeypatch):
    work = _write_discovery(tmp_path)
    monkeypatch.chdir(work)
    frames = mod.build_frames(run_date="2025-11-06")
    assert set(frames) == set(_DISCOVERY_ROOTS)
    assert all(len(series) > 0 for series in frames.values())


def test_killed_arm_drops_post_kill_state_and_reconciles_mark():
    series_start = "2026-10-13"
    n = 140
    close = np.full(n, 200.0)
    close[100:120] = 220.0
    close[120:] = 160.0
    open_ = np.r_[close[0], close[:-1]].copy()
    low = np.minimum(open_, close) - 2.0
    high = np.maximum(open_, close) + 2.0
    frame = _frame(close, start=series_start, low=low, high=high, open_=open_)
    arm = mod.run_arm(frame, "MNQ", mod.ARM_CONTROL, start=_date(series_start, 99))
    kill = pd.Timestamp("2027-01-22")
    kill_bar = [bar for bar in arm["bars"] if pd.Timestamp(bar["date"]) == kill][-1]
    truncated = mod._truncate(arm, kill)
    assert truncated["state"]["pos"] == 1
    assert truncated["state"]["last_bar"] == "2027-01-22"
    assert truncated["state"]["close_raw"] == pytest.approx(220.0)
    assert truncated["state"]["signal_today"] == 1
    assert truncated["state"]["entry"] == "2027-01-22"
    assert truncated["state"]["entry_raw"] == pytest.approx(arm["events"][0]["entry_raw"])
    assert truncated["state"]["tk"] == "MNQZ6"
    assert truncated["state"]["pending_next_open"] is None
    assert truncated["trades"] == []
    assert all(pd.Timestamp(event["date"]) <= kill for event in truncated["events"])
    mark = round(float(kill_bar["mark"]), 2)
    assert truncated["state"]["mark_net"] == pytest.approx(mark)
    assert sum(trade["net"] for trade in truncated["trades"]) + truncated["state"]["mark_net"] == pytest.approx(mark)
    assert all(pd.Timestamp(trade["exit"]) > kill for trade in arm["trades"])

    exit_day = pd.Timestamp("2027-02-10")
    flat = mod._truncate(arm, exit_day)
    assert flat["state"]["pos"] == 0
    assert "entry" not in flat["state"]
    assert "entry_raw" not in flat["state"]
    assert flat["state"]["pending_next_open"] is None
    assert flat["state"]["close_raw"] == pytest.approx(float(frame.loc[exit_day, "rc"]))
    assert flat["state"].get("mark_net") in (None, 0, 0.0)
    assert len(flat["trades"]) == 1
    assert flat["trades"][0]["exit"] == "2027-02-10"
    assert flat["trades"][0]["net"] == arm["trades"][0]["net"]
    equity = sum(trade["net"] for trade in flat["trades"]) + float(flat["state"].get("mark_net") or 0.0)
    assert equity == pytest.approx(arm["trades"][0]["net"])
    assert not any(pd.Timestamp(trade["exit"]) > exit_day for trade in flat["trades"])

    kept = {
        "date": pd.Timestamp("2026-11-06"),
        "pos": 1,
        "mark": -25.0,
        "stopped_sig": 0,
        "entry": "2026-11-02",
        "entry_raw": 101.0,
        "entry_tk": "MNQZ6",
        "tk": "MNQZ6",
        "close_raw": 100.0,
        "signal_today": 1,
    }
    later = dict(
        kept,
        date=pd.Timestamp("2026-11-12"),
        pos=-1,
        mark=-5.0,
        entry="2026-11-12",
        entry_raw=90.0,
        entry_tk="MNQH7",
        tk="MNQH7",
        close_raw=80.0,
        signal_today=-1,
    )
    crafted = {
        "trades": [{"entry": "2026-11-02", "exit": "2026-11-20", "net": -40.0, "side": 1}],
        "events": [
            {"kind": "entry", "date": pd.Timestamp("2026-11-02"), "side": 1},
            {"kind": "entry", "date": pd.Timestamp("2026-11-12"), "side": -1},
        ],
        "bars": [kept, later],
        "stops": [{"date": pd.Timestamp("2026-11-12"), "stop": 1.0}],
        "state": {
            "root": "MNQ",
            "last_bar": "2026-11-12",
            "tk": "MNQH7",
            "close_raw": 80.0,
            "signal_today": -1,
            "pos": -1,
            "stopped_sig": 0,
            "pending_next_open": "enter +1",
            "entry": "2026-11-12",
            "entry_raw": 90.0,
            "entry_tk": "MNQH7",
            "mark_net": -5.0,
        },
    }
    killed = mod._truncate(crafted, "2026-11-06")
    assert killed["state"]["pending_next_open"] is None
    assert killed["state"]["signal_today"] == 1
    assert killed["state"]["close_raw"] == pytest.approx(100.0)
    assert killed["state"]["tk"] == "MNQZ6"
    assert killed["state"]["entry"] == "2026-11-02"
    assert killed["state"]["entry_raw"] == pytest.approx(101.0)
    assert killed["state"]["mark_net"] == pytest.approx(-25.0)
    assert killed["trades"] == []
    assert [pd.Timestamp(event["date"]).date() for event in killed["events"]] == [pd.Timestamp("2026-11-02").date()]
    assert killed["stops"] == []
    assert killed["killed"] is True


def test_activation_documentation_and_first_eligible_entry(tmp_path, monkeypatch, capsys):
    assert mod.VARIANTS_START is None
    source = Path(mod.__file__).read_text()
    assert "first eligible entry is the following open" in source
    assert "VARIANTS_START = None" in source
    monkeypatch.chdir(tmp_path)
    assert mod.main() == 0
    assert "NOT_ACTIVATED" in capsys.readouterr().out
    start = "2026-10-13"
    signs = [None] * 100 + [1] * 8
    frame = _frame(_closes_for_signs(signs, step=10.0), start=start, half=1.0)
    anchor = _date(start, 100)
    result = mod.run_arm(frame, "MNQ", mod.ARM_CONTROL, start=anchor)
    entries = [event for event in result["events"] if event["kind"] == "entry"]
    assert entries
    assert pd.Timestamp(entries[0]["date"]) == _date(start, 102)
    assert all(pd.Timestamp(event["date"]) > anchor for event in result["events"] if event["kind"] == "entry")


def test_malformed_jsonl_does_not_duplicate_evidence(tmp_path):
    path = tmp_path / "shadow_variants_log.jsonl"
    path.write_text("{not-json\n")
    before = path.read_bytes()
    record = {"key": "V-A|entry|MNQ|2026-11-06", "rule": "V-A", "type": "entry"}
    with pytest.raises(ValueError, match="malformed JSONL"):
        mod.append_log(path, [record])
    assert path.read_bytes() == before

    line = '{"key": "V-A|entry|MNQ|2026-11-06", "rule": "V-A"}\n'
    path.write_text(line + line)
    before = path.read_bytes()
    with pytest.raises(ValueError, match="duplicate evidence"):
        mod.append_log(path, [{"key": "V-B|entry|MNQ|2026-11-07", "rule": "V-B"}])
    assert path.read_bytes() == before


def _contract_order(tk):
    month_codes = "FGHJKMNQUVXZ"
    return (int(tk[-1]), month_codes.index(tk[-2]))


def _select_contracts(rows, *, same_day_availability):
    frame = pd.DataFrame(rows)
    pivot = frame.pivot_table(index="date", columns="tk", values=["o", "h", "l", "c", "v"])
    current = None
    chosen = []
    for i, label in enumerate(pivot.index):
        if i == 0:
            continue
        volume = pivot["v"].iloc[i - 1].dropna()
        avail_at = i if same_day_availability else i - 1
        available = pivot["c"].iloc[avail_at].dropna().index
        candidates = [tk for tk in volume.sort_values(ascending=False).index if tk in available]
        if not candidates:
            chosen.append({"date": label, "selected": None, "open": None, "rolled": False})
            continue
        best = candidates[0]
        if current is None or _contract_order(best) > _contract_order(current):
            new = best
        else:
            new = current if current in available else best
        rolled = current is not None and new != current
        open_px = pivot["o"][new].iloc[i] if new in pivot["o"].columns else np.nan
        chosen.append(
            {
                "date": label,
                "selected": new,
                "open": None if pd.isna(open_px) else float(open_px),
                "rolled": rolled,
            }
        )
        current = new
    return chosen


def _lookahead_rows():
    # Outside the R3 holdout window (2026-01-01..2026-06-26) and before the MNQ seal.
    panels = {
        "2024-03-04": [("MNQH6", 100.0, 100), ("MNQM6", 200.0, 40)],
        "2024-03-05": [("MNQH6", 101.0, 100), ("MNQM6", 201.0, 40)],
        "2024-03-06": [("MNQH6", 102.0, 80), ("MNQM6", 202.0, 50)],
        "2024-03-07": [("MNQM6", 210.0, 90)],
        "2024-03-08": [("MNQH6", 103.0, 10), ("MNQM6", 211.0, 70)],
        "2024-04-01": [("MNQH6", 100.0, 20), ("MNQM6", 300.0, 100)],
        "2024-04-02": [("MNQH6", 101.0, 20), ("MNQM6", 301.0, 100)],
        "2024-04-03": [("MNQH6", 110.0, 25)],
    }
    rows = []
    for label, items in panels.items():
        for tk, price, volume in items:
            rows.append(
                {
                    "date": pd.Timestamp(label),
                    "tk": tk,
                    "o": price,
                    "h": price + 1.0,
                    "l": price - 1.0,
                    "c": price,
                    "v": volume,
                }
            )
    return rows


def test_same_day_contract_availability_lookahead_is_quantified():
    frozen = (_FROZEN_DIR / "trend_shadow.py").read_text().splitlines()
    assert frozen[20] == "        pv=P['v'].iloc[i-1].dropna(); avail=P['c'].iloc[i].dropna().index"
    assert "92a666eaa2b57e148f345ae9e0b7e6dbf3c58bb4fab48852960e3c79c3d37973" in EXPECTED_HASHES["trend_shadow.py"]
    rows = _lookahead_rows()
    march = [row for row in rows if row["date"] < pd.Timestamp("2024-04-01")]
    april = [row for row in rows if row["date"] >= pd.Timestamp("2024-04-01")]
    same = _select_contracts(march, same_day_availability=True) + _select_contracts(april, same_day_availability=True)
    prior = _select_contracts(march, same_day_availability=False) + _select_contracts(april, same_day_availability=False)
    assert len(same) == 6
    changed = [
        (left, right)
        for left, right in zip(same, prior)
        if left["selected"] != right["selected"] or left["open"] != right["open"]
    ]
    assert len(changed) == 2
    assert [(row["date"].date(), row["selected"], row["open"]) for row, _prior in changed] == [
        (pd.Timestamp("2024-03-07").date(), "MNQM6", 210.0),
        (pd.Timestamp("2024-04-03").date(), "MNQH6", 110.0),
    ]
    assert [prior_row["open"] for _same, prior_row in changed] == [None, None]
    assert all(row["rolled"] for row, _prior in changed)
    assert all(not prior_row["rolled"] for _same, prior_row in changed)
    unchanged = 6 - len(changed)
    assert unchanged == 4
