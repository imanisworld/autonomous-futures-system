"""AFS-0861 tests: Trend R3 shadow tracker (contract picking at a roll, 17:00 ET cutoff, revision log, FOMC list, e4_fomc).

Synthetic data only. No network, no VPS, no broker, and no MNQ bars dated 2026-06-29 or later.
"""
from __future__ import annotations

import datetime
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from research.trend_r3_forward import e4_fomc as E
from research.trend_r3_forward import shadow_log as SL
from research.trend_r3_forward import trend_variants_shadow as tvs

TSH = tvs.trend_shadow
_DIR = Path(TSH.__file__).resolve().parent
ET = TSH.ET


def _bars(tk, dates, vol, base=100.0, root="MGC"):
    rows = []
    for i, d in enumerate(dates):
        c = base + i
        rows.append(dict(root=root, tk=tk, date=pd.Timestamp(d), o=c - 0.5, h=c + 2, l=c - 2, c=c, v=vol[i] if hasattr(vol, "__len__") else vol))
    return rows


def _frame(rows):
    return pd.DataFrame(rows)


def _days(start, n):
    return list(pd.bdate_range(start, periods=n))


def _roll_frame(n=8):
    """MGCZ6 is the big contract first; MGCG7 overtakes on volume from day 3. Both trade every day."""
    days = _days("2026-11-23", n)
    z = _bars("MGCZ6", days, [1000] * 3 + [10] * (n - 3), base=100.0)
    g = _bars("MGCG7", days, [100] * 3 + [5000] * (n - 3), base=130.0)
    return days, z, g


def _order_ok(S):
    o = list(S.tk.map(TSH.order))
    return all(b >= a for a, b in zip(o, o[1:]))


# ---------- finding 1 and 5: contract picking at a roll ----------
def test_cont_rolls_forward_once_and_back_adjusts():
    days, z, g = _roll_frame()
    S = TSH.cont("MGC", _frame(z + g))
    assert list(S.tk.iloc[:3]) == ["MGCZ6"] * 3
    assert _order_ok(S)
    assert int(S.roll.sum()) == 1
    r = S[S.roll].index[0]
    assert S.loc[r, "tk"] == "MGCG7"
    gap = g[2]["c"] - z[2]["c"]  # prior-day close difference, new minus old
    assert S.loc[r, "diff"] == pytest.approx(gap)
    # additive back-adjustment: earlier bars are shifted by the roll gap, the last bars are raw
    assert S.c.iloc[-1] == pytest.approx(g[-1]["c"])
    assert S.c.iloc[0] == pytest.approx(z[1]["c"] + gap)


def test_cont_never_rolls_back_when_only_an_older_contract_has_a_bar():
    """The 2026-12-04 case: current contract (G7) has no bar that day, a stray bar exists for the older contract (Z6)."""
    days, z, g = _roll_frame(10)
    stray_day = days[6]
    g_missing = [r for r in g if r["date"] != stray_day]
    S = TSH.cont("MGC", _frame(z + g_missing))
    assert stray_day not in S.index  # day skipped, not logged as an older contract
    assert _order_ok(S)
    assert int(S.roll.sum()) == 1
    assert set(S.tk.iloc[4:]) == {"MGCG7"}


def test_stale_repeat_bar_is_dropped_but_real_bars_stay():
    days, z, g = _roll_frame(8)
    stray = dict(z[-1]); stray["date"] = pd.Timestamp("2026-12-04")  # exact repeat of the previous Z6 row, new label
    df = _frame(z + g + [stray])
    out = TSH.drop_stale_repeats(df)
    assert len(out) == len(df) - 1
    assert not ((out.tk == "MGCZ6") & (out.date == pd.Timestamp("2026-12-04"))).any()
    # rows that merely share a price but differ in volume are kept
    near = dict(z[-1]); near["date"] = pd.Timestamp("2026-12-04"); near["v"] = near["v"] + 1
    assert len(TSH.drop_stale_repeats(_frame(z + g + [near]))) == len(z) + len(g) + 1
    # a different contract with identical numbers is not a repeat of this contract
    other = dict(z[-1]); other["tk"] = "MGCJ7"; other["date"] = pd.Timestamp("2026-12-04")
    assert len(TSH.drop_stale_repeats(_frame(z + g + [other]))) == len(z) + len(g) + 1
    assert TSH.drop_stale_repeats(df.iloc[0:0]).empty


def test_dec_4_stray_bar_end_to_end_cont_and_run():
    """Z6 -> G7 roll long before, then a stray Z6 copy on a day G7 is missing, then G7 again. Series must stay on G7 with no phantom day."""
    days = _days("2026-01-05", 140)
    n = len(days)
    z = _bars("MGCZ6", days[:120], [900] * 40 + [8] * 80, base=1000.0)  # thin old contract keeps printing bars after the roll
    g = _bars("MGCG7", days[:], [50] * 40 + [9000] * (n - 40), base=1030.0)
    stray_day = days[120]
    g = [r for r in g if r["date"] != stray_day]
    stray = dict(z[-1]); stray["date"] = stray_day  # stale copy of the older contract's previous bar
    frame = _frame(z + g + [stray])
    S = TSH.cont("MGC", frame)  # monotonic rule alone (stale-repeat filter not applied)
    assert stray_day not in S.index
    assert _order_ok(S) and int(S.roll.sum()) == 1
    S2 = TSH.cont("MGC", TSH.drop_stale_repeats(frame))  # with the load-time filter the stray bar is gone before cont()
    assert stray_day not in S2.index and days[121] in S2.index and _order_ok(S2) and int(S2.roll.sum()) == 1
    assert len(S2) == len(S) + 1  # without the filter the day after the stray also has no usable prior-day volume and is skipped (fail safe)
    assert S.tk.iloc[-1] == "MGCG7"
    T, ev, st = TSH.run(S, "MGC")
    assert [e for e in ev if e["kind"] == "roll" and e["to_tk"] == "MGCZ6"] == []
    assert st["tk"] == "MGCG7" and st["last_bar"] == str(days[-1].date())
    assert st["signal_today"] in (-1, 0, 1)


def test_cont_without_frame_uses_module_data_and_is_backward_compatible_signature():
    assert TSH.cont.__defaults__ == (None,)
    assert TSH.cont("MGC", _frame(_bars("MGCG7", _days("2026-11-02", 5), 100))).tk.nunique() == 1


# ---------- finding 4: 17:00 ET cutoff ----------
@pytest.mark.parametrize(
    "now,expected",
    [
        (datetime.datetime(2026, 12, 11, 16, 59, 59, tzinfo=ET), "2026-12-10"),  # EST, 1 s before the close
        (datetime.datetime(2026, 12, 11, 17, 0, 0, tzinfo=ET), "2026-12-11"),
        (datetime.datetime(2026, 12, 11, 17, 30, tzinfo=ET), "2026-12-11"),
        (datetime.datetime(2026, 12, 11, 0, 5, tzinfo=ET), "2026-12-10"),
        (datetime.datetime(2026, 12, 11, 22, 0, tzinfo=datetime.timezone.utc), "2026-12-11"),  # 17:00 EST given in UTC
        (datetime.datetime(2026, 12, 11, 21, 59, 59, tzinfo=datetime.timezone.utc), "2026-12-10"),
        (datetime.datetime(2026, 7, 10, 16, 59, tzinfo=ET), "2026-07-09"),  # EDT
        (datetime.datetime(2026, 7, 10, 21, 0, tzinfo=datetime.timezone.utc), "2026-07-10"),  # 17:00 EDT
    ],
)
def test_bar_cutoff_is_the_1700_et_close(now, expected):
    assert TSH.bar_cutoff(now) == pd.Timestamp(expected)


def test_complete_bars_before_and_after_the_close():
    df = pd.DataFrame({"date": pd.to_datetime(["2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"])})
    before = datetime.datetime(2026, 12, 11, 10, 0, tzinfo=ET)  # session labeled 12-10 closes today 17:00: still live
    after = datetime.datetime(2026, 12, 11, 17, 30, tzinfo=ET)
    assert list(TSH.complete_bars(df, before).date.dt.strftime("%Y-%m-%d")) == ["2026-12-08", "2026-12-09"]
    assert list(TSH.complete_bars(df, after).date.dt.strftime("%Y-%m-%d")) == ["2026-12-08", "2026-12-09", "2026-12-10"]


# ---------- finding 3: append-only log with revisions ----------
def _read(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_revision_log_first_version_then_revision_then_noop(tmp_path):
    p = tmp_path / "log.jsonl"
    log = SL.RevisionLog(str(p), "T1")
    assert log.add("k|1", revisable=True, type="signal", close_raw=1.0)
    assert not log.add("k|1", revisable=True, type="signal", close_raw=1.0)  # same value: nothing written
    log.flush()
    first = p.read_text()
    log2 = SL.RevisionLog(str(p), "T2")
    assert not log2.add("k|1", revisable=True, type="signal", close_raw=1.0)
    assert not log2.add("k|1", revisable=True, type="signal", close_raw=2.5)  # price change, label not allow-listed: held, not applied
    assert not log2.add("k|1", revisable=True, type="signal", close_raw=1.0, signal=-1)  # any change on an existing key is held (QA AFS-0867)
    assert log2.add("k|2", type="status", x=1)  # new key still written
    assert not log2.add("k|2", type="status", x=2)  # non-revisable: first wins
    log2.flush()
    text = p.read_text()
    assert text.startswith(first)  # append-only: earlier bytes untouched
    rows = _read(p)
    assert [r["key"] for r in rows] == ["k|1", "held|k|1", "held|k|1", "k|2"]
    assert rows[1]["type"] == "revision_held" and rows[1]["changed"]["close_raw"] == {"logged": 1.0, "recomputed": 2.5}
    assert rows[2]["type"] == "revision_held" and rows[2]["changed"]["signal"] == {"logged": None, "recomputed": -1} and rows[2]["revision"] == 1
    assert "revision" not in rows[0] and rows[0]["close_raw"] == 1.0
    assert SL.latest_by_key(str(p))["k|1"]["close_raw"] == 1.0 and "signal" not in SL.latest_by_key(str(p))["k|1"]  # logged value kept
    assert "held|k|1" not in SL.latest_by_key(str(p))
    log3 = SL.RevisionLog(str(p), "T3")
    assert not log3.add("k|1", revisable=True, type="signal", close_raw=1.0, signal=1)
    assert len(log3.new) == 1 and log3.new[0]["type"] == "revision_held"


def test_revision_log_void_and_tolerates_bad_lines(tmp_path):
    p = tmp_path / "log.jsonl"
    p.write_text('not json\n{"ts_et":"T0","key":"a","type":"signal","bar_label":"2026-12-04","rule":"R","instrument":"MGC"}\n')
    log = SL.RevisionLog(str(p), "T1")
    assert not log.void("a", "gone") and log.void_blocked == ["a"]  # not on ACCEPT_VOID_KEYS: nothing written
    ok = "trend_daily_v1_R3|signal|MGC|2026-12-04"
    _logged(p, ok, rule="trend_daily_v1_R3", type="signal", instrument="MGC", bar_label="2026-12-04")
    log = SL.RevisionLog(str(p), "T1b")
    assert log.void(ok, "gone") and not log.void(ok, "again") and not log.void("missing", "x")
    log.flush()
    rows = [json.loads(x) for x in p.read_text().splitlines()[1:]]
    assert [r["key"] for r in rows] == ["a", ok, ok]
    assert rows[2]["type"] == "revision_void" and rows[2]["voids_type"] == "signal" and rows[2]["label"] == "2026-12-04"
    assert ok not in SL.latest_by_key(str(p)) and "a" in SL.latest_by_key(str(p))
    # a value that comes back after a void is held, not reinstated
    log2 = SL.RevisionLog(str(p), "T2")
    assert not log2.add(ok, revisable=True, type="signal", bar_label="2026-12-04", rule="trend_daily_v1_R3", instrument="MGC")
    assert log2.new[0]["type"] == "revision_held" and "reinstatement" in log2.new[0]["reason"]
    assert ok not in SL.latest_by_key(str(p))


def _fake_run(values, pos=0):
    """run_fn stand-in: state is a function of the last bar only (no strategy logic)."""
    def run(S, r):
        d = S.index[-1]
        st = dict(root=r, last_bar=str(d.date()), tk=S.tk.iloc[-1], close_raw=float(values.get(str(d.date()), S.c.iloc[-1])), signal_today=1,
                  pos=pos, stopped_sig=0, pending_next_open=None)
        return [], [], st
    return run


def _series(labels, tk="MGCG7"):
    idx = pd.to_datetime(labels)
    return pd.DataFrame({"c": np.arange(len(idx), dtype=float) + 100, "tk": tk}, index=idx)


def test_log_trend_backfills_missing_bar_revises_changed_bar_and_voids_phantom(tmp_path):
    p = tmp_path / "log.jsonl"
    SD = pd.Timestamp("2026-12-01")
    # first run: the old tracker saw 12-02, 12-03 and a phantom 12-04 (and missed the real 12-06 session)
    s1 = {"MGC": _series(["2026-12-02", "2026-12-03", "2026-12-04"], tk="MGCZ6")}
    log = SL.RevisionLog(str(p), "RUN1"); n1, pr1 = [], []
    SL.log_trend(log, n1, pr1, s1, _fake_run({}), SD); log.flush()
    assert {r["bar_label"] for r in _read(p)} == {"2026-12-02", "2026-12-03", "2026-12-04"}
    before = p.read_text()
    # second run: corrected series has 12-02, 12-03 (value changed), 12-06; no 12-04
    s2 = {"MGC": _series(["2026-12-02", "2026-12-03", "2026-12-06"])}
    log = SL.RevisionLog(str(p), "RUN2"); n2, pr2 = [], []
    SL.log_trend(log, n2, pr2, s2, _fake_run({"2026-12-03": 999.0}), SD); log.flush()
    assert p.read_text().startswith(before)  # nothing rewritten
    rows = _read(p)[len(before.splitlines()):]
    kinds = {(r["key"].split("|")[-1], r["type"]): r for r in rows}
    assert ("2026-12-06", "signal") in kinds and "revision" not in kinds[("2026-12-06", "signal")]  # filled in
    assert kinds[("2026-12-06", "signal")].get("backfill") is None  # it is the newest bar, not a backfill
    assert kinds[("2026-12-04", "revision_void")]["voids_type"] == "signal"
    assert ("2026-12-02", "signal") not in kinds  # contract change is a change on an existing key: held
    assert ("2026-12-03", "signal") not in kinds  # price change is held, not applied (label not allow-listed)
    assert kinds[("2026-12-03", "revision_held")]["changed"]["close_raw"]["recomputed"] == 999.0
    assert SL.latest_by_key(str(p))["trend_daily_v1_R3|signal|MGC|2026-12-03"]["close_raw"] != 999.0
    cur = SL.latest_by_key(str(p))
    assert "trend_daily_v1_R3|signal|MGC|2026-12-04" not in cur
    assert any("corrections" in n for n in n2) and len(pr2) == 2 and all(x.startswith("HELD ") for x in pr2)
    # third run with the same data is a no-op
    log = SL.RevisionLog(str(p), "RUN3"); SL.log_trend(log, [], [], s2, _fake_run({"2026-12-03": 999.0}), SD)
    assert log.new == []  # the same held revision is not written again


def test_log_trend_backfills_old_unlogged_label_and_flags_it(tmp_path):
    p = tmp_path / "log.jsonl"
    SD = pd.Timestamp("2026-12-01")
    s = {"MGC": _series(["2026-12-02", "2026-12-03", "2026-12-06"])}
    log = SL.RevisionLog(str(p), "R1")
    SL.log_trend(log, [], [], s, _fake_run({}), SD)
    flags = {r["bar_label"]: r.get("backfill") for r in log.new}
    assert flags == {"2026-12-02": True, "2026-12-03": True, "2026-12-06": None}


def test_log_trend_does_not_void_outside_the_data_range_and_caps_mass_voids(tmp_path):
    p = tmp_path / "log.jsonl"
    SD = pd.Timestamp("2026-12-01")
    labels = [str(d.date()) for d in pd.bdate_range("2026-12-01", periods=30)]
    log = SL.RevisionLog(str(p), "R1"); SL.log_trend(log, [], [], {"MGC": _series(labels)}, _fake_run({}), SD); log.flush()
    # data feed truncated: only the first 3 bars come back; later labels are outside the covered range and are kept
    log = SL.RevisionLog(str(p), "R2"); pr = []
    SL.log_trend(log, [], pr, {"MGC": _series(labels[:3])}, _fake_run({}), SD)
    assert log.voided == 0 and not pr
    # a series that lost 25 interior labels is NOT voided automatically (cap), it raises a problem instead
    sparse = _series([labels[0]] + [labels[-1]])
    log = SL.RevisionLog(str(p), "R3"); pr = []
    SL.log_trend(log, [], pr, {"MGC": sparse}, _fake_run({}), SD)
    assert log.voided == 1 and any(x.startswith("NOT VOIDED") for x in pr)  # only the allow-listed MGC 12-04 phantom may be voided


def test_log_trend_notifies_first_entry_and_exit_only_once(tmp_path):
    p = tmp_path / "log.jsonl"
    SD = pd.Timestamp("2026-12-01")
    S = _series(["2026-12-02", "2026-12-03"])
    ev = [dict(kind="entry", date=pd.Timestamp("2026-12-02"), root="MGC", side=1, inherited=False, entry_raw=100.5, entry_tk="MGCG7"),
          dict(kind="exit", date=pd.Timestamp("2026-12-03"), root="MGC", side=1, inherited=False, entry="2026-12-02", exit_raw=101.0,
               exit_tk="MGCG7", net=-12.5, why="stop", rolls=0)]
    base = _fake_run({})

    def run(S_, r):
        t, _, st = base(S_, r)
        return t, ev, st

    _logged(p, "trend_daily_v1_R3|signal|MGC|2026-12-01", rule="trend_daily_v1_R3", type="signal", instrument="MGC", bar_label="2026-12-01", close_raw=99.0)
    log = SL.RevisionLog(str(p), "R1"); notes = []
    SL.log_trend(log, notes, [], {"MGC": S}, run, SD); log.flush()
    assert len(notes) == 2 and "opened long MGC" in notes[0] and "-$12.50" in notes[1]
    log = SL.RevisionLog(str(p), "R2"); notes = []
    SL.log_trend(log, notes, [], {"MGC": S}, run, SD)
    assert notes == []


# ---------- finding 2: FOMC list ----------
PUBLISHED_DECISION_DAYS = [
    "2026-10-28", "2026-12-09",
    "2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09", "2027-07-28", "2027-09-15", "2027-10-27", "2027-11-17",
    "2028-01-26",
]


def test_fomc_days_are_the_published_fed_dates_sorted_and_on_weekdays():
    assert SL.FOMC_DAYS == PUBLISHED_DECISION_DAYS  # federalreserve.gov/monetarypolicy/fomccalendars.htm, page updated 2026-12-09
    assert SL.FOMC_DAYS == sorted(set(SL.FOMC_DAYS))
    for d in SL.FOMC_DAYS:
        assert datetime.date.fromisoformat(d).weekday() in (1, 2)  # Tue/Wed decision days


def test_next_fomc_and_exhausted_list_fail_safe():
    days = SL.FOMC_DAYS
    assert SL.next_fomc(days, "2027-03-17") == "2027-03-17"
    assert SL.next_fomc(days, "2027-03-18") == "2027-04-28"  # old list ended here and crashed with StopIteration
    assert SL.next_fomc(days, "2028-01-27") is None
    nxt, problem = SL.fomc_status(days, "2028-02-01")
    assert nxt is None and "exhausted" in problem and "2028-01-26" in problem
    nxt, problem = SL.fomc_status(days, "2026-12-13")
    assert nxt == "2027-01-27" and problem is None


def test_shadow_daily_has_no_unguarded_next_over_the_fomc_list():
    src = (_DIR / "shadow_daily.py").read_text()
    assert "next(d for d in FOMC" not in src
    assert "fomc_status" in src and "latest_by_key" in src and "log_trend" in src


# ---------- finding 5: e4_fomc is in the repo and importable ----------
def test_e4_fomc_module_is_in_repo_and_sits_beside_shadow_daily():
    assert (_DIR / "e4_fomc.py").is_file() and (_DIR / "shadow_log.py").is_file()
    text = (_DIR / "e4_fomc.py").read_text()
    assert "POLYGON_API_KEY" in text and "environ[" in text  # key read from the environment only, no literal
    # byte-identical to the running copy that was hash-reviewed on 2026-12-13
    assert hashlib.sha256((_DIR / "e4_fomc.py").read_bytes()).hexdigest() == "aa522f4b259555c1341c22317a55d27866727370cd592844888420354362179a"


def _synth_e4(day, up=True, crash=False):
    rows = []
    for d in pd.bdate_range(end=pd.Timestamp(day), periods=15):
        for k in range(0, 24 * 12):
            t = d + pd.Timedelta(minutes=5 * k)
            hm = t.hour * 60 + t.minute
            base = 1000.0
            if d < pd.Timestamp(day):
                o = base; h = base + (20 if 570 <= hm < 960 else 1); low = base - (20 if 570 <= hm < 960 else 1); c = base
            else:
                o = base if hm <= 840 else (base + (10 if up else -10)); h = o + 1; low = o - 1; c = o
                if crash and hm == 900:
                    o = base + 10; low = base - 30; c = base - 25; h = o
                if crash and hm > 900:
                    o = c = base - 25; h = o + 1; low = o - 1
            rows.append([t, o, h, low, c])
    return pd.DataFrame(rows, columns=["t", "o", "h", "l", "c"])


def _collect():
    recs, notify, probs = [], [], []

    def add(k, **kw):
        recs.append(dict(key=k, **kw))
        return True
    return recs, notify, probs, add


def test_e4_long_close_exit_stop_exit_and_short():
    x = E.e4(_synth_e4("2026-10-28"), "MNQ", "2026-10-28")
    assert (x["side"], x["atr"], x["fill"], x["exit_px"], x["net_after_costs"], x["why"]) == (1, 40, 1010.75, 1009.25, -5.96, "close_15:55")
    x = E.e4(_synth_e4("2026-10-28", up=True, crash=True), "MNQ", "2026-10-28")
    assert x["why"] == "stop@15:00" and x["exit_px"] == 990.0 and x["net_after_costs"] == -44.46
    x = E.e4(_synth_e4("2026-10-28", up=False), "MES", "2026-10-28")
    assert x["side"] == -1 and x["fill"] == 989.25


def test_e4_run_day_paths():
    recs, nt, pr, add = _collect(); called = []

    def fake(r, d):
        called.append(r)
        return _synth_e4(d), "synthetic", []
    E.run_day("2026-10-28", ["2026-10-28"], add, nt, pr, fetch=fake, now=datetime.datetime(2026, 10, 28, 17, 27))
    assert sorted(r["key"] for r in recs) == sorted(f"E4_fomc_follow|{t}|{r}|2026-10-28" for t in ("entry", "exit") for r in E.ROOTS)
    assert not pr and len(nt) == 3
    recs, nt, pr, add = _collect(); called.clear()
    E.run_day("2026-10-29", ["2026-10-28"], add, nt, pr, fetch=fake, now=datetime.datetime(2026, 10, 29, 17, 27))
    assert len(recs) == 1 and recs[0]["reason"] == "not an FOMC day" and not called and not pr and not nt
    recs, nt, pr, add = _collect()
    E.run_day("2026-10-28", ["2026-10-28"], add, nt, pr, fetch=fake, now=datetime.datetime(2026, 10, 28, 15, 0))
    assert not recs and len(pr) == 1
    recs, nt, pr, add = _collect()
    E.run_day("2026-10-28", ["2026-10-28"], add, nt, pr, fetch=lambda r, d: (None, None, ["a", "b"]), now=datetime.datetime(2026, 10, 28, 17, 0))
    assert len(pr) == 3 and not recs
    # exhausted FOMC list: every day is a clean non-FOMC skip, no exception
    recs, nt, pr, add = _collect()
    E.run_day("2028-02-01", SL.FOMC_DAYS, add, nt, pr, fetch=fake, now=datetime.datetime(2028, 2, 1, 17, 27))
    assert len(recs) == 1 and recs[0]["type"] == "skip" and not pr


def test_e4_front_contract():
    assert E.front("2026-10-28") == "Z6" and E.front("2026-12-09") == "Z6" and E.front("2026-12-10") == "H7" and E.front("2027-03-17") == "M7"


# ---------- Claude review of 4acdf6bb: skip-then-roll must not produce a silent unadjusted roll ----------
def _skip_then_roll_frame(g7_last_close=111.0):
    """G7 is current, then G7 stops printing while the older Z6 has volume (days skipped), then J7 takes over."""
    days = pd.bdate_range("2026-11-02", periods=7)
    rows = []

    def add(tk, k, c, v):
        rows.append(dict(root="MGC", tk=tk, date=days[k], o=c, h=c + 1, l=c - 1, c=c, v=v))

    for k in range(7):
        add("MGCZ6", k, 100 + k, 10 if k < 2 else 3000)
        if k <= 2:
            add("MGCG7", k, g7_last_close - (2 - k) * 0.5, 5000 if k < 2 else 100)
        if k >= 4:
            add("MGCJ7", k, 122 + k * 0.1, 8000)
    return pd.DataFrame(rows)


def test_skip_then_roll_adjusts_from_last_valid_close_of_current_contract():
    TSH.CONT_PROBLEMS.clear()
    S = TSH.cont("MGC", _skip_then_roll_frame())
    assert list(S.tk) == ["MGCG7", "MGCG7", "MGCJ7", "MGCJ7"]
    roll = S[S.roll]
    assert len(roll) == 1 and roll.tk.iloc[0] == "MGCJ7"
    assert not np.isnan(roll["diff"].iloc[0])
    # J7 has no bar on G7's last day, so the gap is J7 open on the roll day minus G7's last valid close (111.0)
    expected = 122.5 - 111.0
    assert roll["diff"].iloc[0] == pytest.approx(expected)
    assert S.adj.iloc[0] == pytest.approx(expected) and S.adj.iloc[1] == pytest.approx(expected)
    assert S.adj.iloc[-1] == pytest.approx(0.0)
    assert not S["diff"].isna().any() and not S.adj.isna().any()
    assert TSH.CONT_PROBLEMS == []
    # the adjusted series is continuous across the roll: no unadjusted 11.5 point jump in the adjusted closes
    assert S.c.iloc[1] == pytest.approx(111.0 + expected)


def test_skip_then_roll_uses_new_contract_close_on_the_same_day_when_it_exists():
    frame = _skip_then_roll_frame()
    days = pd.bdate_range("2026-11-02", periods=7)
    extra = pd.DataFrame([dict(root="MGC", tk="MGCJ7", date=days[2], o=121.0, h=122.0, l=120.0, c=121.5, v=5)])
    S = TSH.cont("MGC", pd.concat([frame, extra], ignore_index=True))
    roll = S[S.roll]
    assert len(roll) == 1 and roll["diff"].iloc[0] == pytest.approx(121.5 - 111.0)


def test_last_valid_before_helper():
    col = pd.Series([np.nan, np.nan, 5.0, np.nan])
    assert TSH._last_valid_before(col, 2) is None
    assert TSH._last_valid_before(col, 3) == 5.0
    assert TSH._last_valid_before(col, 4) == 5.0


def test_nan_roll_adjustment_never_becomes_zero_silently(monkeypatch):
    """If a NaN diff ever reaches the adjustment step, cont() raises instead of filling 0."""
    frame = _skip_then_roll_frame()
    real = TSH._last_valid_before
    monkeypatch.setattr(TSH, "_last_valid_before", lambda col, i: None)
    # with no usable prior close the roll is refused (fail closed), so no NaN and a problem is recorded
    TSH.CONT_PROBLEMS.clear()
    S = TSH.cont("MGC", frame)
    assert not S["diff"].isna().any()
    assert TSH.CONT_PROBLEMS and "refused" in TSH.CONT_PROBLEMS[0]
    assert "MGCJ7" not in set(S.tk)
    monkeypatch.setattr(TSH, "_last_valid_before", real)


# ---------- QA AFS-0865: held price revisions and holiday-aware cutoff ----------
def _logged(p, key, **kw):
    with open(p, "a") as f:
        f.write(json.dumps(dict(ts_et="LOGGED", key=key, **kw)) + "\n")


def test_price_revision_is_held_not_applied_and_recorded(tmp_path):
    p = tmp_path / "log.jsonl"
    k = "trend_daily_v1_R3|signal|MNQ|2026-11-10"
    _logged(p, k, rule="trend_daily_v1_R3", type="signal", instrument="MNQ", bar_label="2026-11-10", close_raw=28445.0)
    before = p.read_text()
    log = SL.RevisionLog(str(p), "RUN")
    assert not log.add(k, revisable=True, rule="trend_daily_v1_R3", type="signal", instrument="MNQ", bar_label="2026-11-10", close_raw=28552.0)
    log.flush()
    assert p.read_text().startswith(before)
    rows = _read(p)
    assert rows[-1]["type"] == "revision_held" and rows[-1]["key"] == "held|" + k
    assert rows[-1]["changed"]["close_raw"] == {"logged": 28445.0, "recomputed": 28552.0}
    assert SL.latest_by_key(str(p))[k]["close_raw"] == 28445.0  # logged value stays current
    # same held revision again: not repeated
    log2 = SL.RevisionLog(str(p), "RUN2")
    log2.add(k, revisable=True, rule="trend_daily_v1_R3", type="signal", instrument="MNQ", bar_label="2026-11-10", close_raw=28552.0)
    assert log2.new == []
    # a different recomputed value is recorded as a new held revision
    log3 = SL.RevisionLog(str(p), "RUN3")
    log3.add(k, revisable=True, rule="trend_daily_v1_R3", type="signal", instrument="MNQ", bar_label="2026-11-10", close_raw=28500.0)
    assert len(log3.new) == 1 and log3.new[0]["revision"] == 1


def test_allowlisted_1125_price_revision_is_applied(tmp_path):
    p = tmp_path / "log.jsonl"
    k = "trend_daily_v1_R3|signal|MNQ|2026-11-25"
    _logged(p, k, rule="trend_daily_v1_R3", type="signal", instrument="MNQ", bar_label="2026-11-25", close_raw=26228.75)
    log = SL.RevisionLog(str(p), "RUN")
    assert log.add(k, revisable=True, rule="trend_daily_v1_R3", type="signal", instrument="MNQ", bar_label="2026-11-25", close_raw=26753.0)
    log.flush()
    assert SL.latest_by_key(str(p))[k]["close_raw"] == 26753.0
    assert _read(p)[-1]["revision"] == 1 and log.held == []
    assert SL.ACCEPT_REVISION_LABELS == {"2026-11-25"}


def test_non_price_revision_is_held_and_backfill_is_not(tmp_path):
    p = tmp_path / "log.jsonl"
    k = "trend_daily_v1_R3|signal|MGC|2026-12-02"
    _logged(p, k, rule="trend_daily_v1_R3", type="signal", instrument="MGC", bar_label="2026-12-02", close_raw=10.0, contract="MGCZ6")
    log = SL.RevisionLog(str(p), "RUN")
    assert not log.add(k, revisable=True, rule="trend_daily_v1_R3", type="signal", instrument="MGC", bar_label="2026-12-02", close_raw=10.0, contract="MGCG7")
    assert len(log.held) == 1 and SL.latest_by_key(str(p)).get(k, {"contract": "MGCZ6"})["contract"] == "MGCZ6"
    # a never-logged label is a first write (backfill), even with prices
    assert log.add("trend_daily_v1_R3|signal|MGC|2026-12-06", revisable=True, backfill=True, rule="trend_daily_v1_R3", type="signal",
                   instrument="MGC", bar_label="2026-12-06", close_raw=3805.7)
    assert log.new[-1]["backfill"] is True and len(log.held) == 1


def _cluster_run(values_by_label, tk="MNQZ6"):
    def run(S, r):
        d = str(S.index[-1].date())
        v = values_by_label.get(d, {})
        st = dict(root=r, last_bar=d, tk=tk, close_raw=float(v.get("close", S.c.iloc[-1])), signal_today=-1, pos=-1, stopped_sig=0,
                  pending_next_open=None, entry=str(S.index[0].date()), entry_raw=100.0, mark_net=v.get("mark", 0.0),
                  stop_next_raw=v.get("stop", 1.0))
        return [], [], st
    return run


def test_clusters_b_and_c_are_held_and_1125_applied_through_log_trend(tmp_path):
    p = tmp_path / "log.jsonl"
    SD = pd.Timestamp("2026-10-12")
    labels = ["2026-11-06", "2026-11-08", "2026-11-09", "2026-11-10", "2026-11-11", "2026-11-12", "2026-11-25", "2026-11-29"]
    logged = {"2026-11-08": dict(stop=28856.9875), "2026-11-10": dict(close=28445.0), "2026-11-11": dict(close=28000.0),
              "2026-11-25": dict(close=26228.75)}
    recomputed = {"2026-11-08": dict(stop=28872.9625), "2026-11-10": dict(close=28552.0), "2026-11-11": dict(close=28100.0),
                  "2026-11-25": dict(close=26753.0)}
    S = _series(labels)
    log = SL.RevisionLog(str(p), "R1"); SL.log_trend(log, [], [], {"MNQ": S}, _cluster_run(logged), SD); log.flush()
    log = SL.RevisionLog(str(p), "R2"); probs = []
    SL.log_trend(log, [], probs, {"MNQ": S}, _cluster_run(recomputed), SD); log.flush()
    cur = SL.latest_by_key(str(p))
    g = lambda lab, t="signal": cur[f"trend_daily_v1_R3|{t}|MNQ|{lab}"]
    assert g("2026-11-10")["close_raw"] == 28445.0  # cluster B: logged value kept
    assert g("2026-11-11")["close_raw"] == 28000.0
    assert g("2026-11-08")["stop_next_session_raw"] == 28856.9875  # cluster C: logged stop kept
    assert g("2026-11-25")["close_raw"] == 26753.0  # cluster A: allow-listed, applied
    held = {h["label"] for h in log.held}
    assert {"2026-11-08", "2026-11-10", "2026-11-11"} <= held and "2026-11-25" not in held
    assert sum(1 for x in probs if x.startswith("HELD ")) == len(log.held)


def test_mes_1111_exit_net_stays_logged(tmp_path):
    p = tmp_path / "log.jsonl"
    SD = pd.Timestamp("2026-10-12")
    k = "trend_daily_v1_R3|exit|MES|2026-11-11"
    _logged(p, k, rule="trend_daily_v1_R3", type="exit", instrument="MES", session_label="2026-11-11", fill_raw=7616.5, net_after_costs=-315.46)
    S = _series(["2026-11-10", "2026-11-11", "2026-11-12"])
    ev = [dict(kind="exit", date=pd.Timestamp("2026-11-11"), root="MES", side=-1, inherited=False, entry="2026-11-10", exit_raw=7604.75,
               exit_tk="MESZ6", net=-256.71, why="flip", rolls=0)]
    base = _cluster_run({})

    def run(S_, r):
        t, _, st = base(S_, r)
        return t, ev, st
    log = SL.RevisionLog(str(p), "R2"); SL.log_trend(log, [], [], {"MES": S}, run, SD); log.flush()
    assert SL.latest_by_key(str(p))[k]["net_after_costs"] == -315.46
    assert any(h["held_key"] == k for h in log.held)


@pytest.mark.parametrize(
    "now,expected",
    [
        ((2026, 11, 26, 17, 33), "2026-11-25"),  # Thanksgiving Thursday evening: 11-25 bar still running (trade date Fri 11-27)
        ((2026, 11, 27, 12, 0), "2026-11-25"),
        ((2026, 11, 27, 16, 59), "2026-11-25"),
        ((2026, 11, 27, 17, 0), "2026-11-27"),
        ((2026, 12, 24, 12, 0), "2026-12-23"),  # Christmas Eve early close day: 12-23 bar held until 17:00
        ((2026, 12, 24, 17, 0), "2026-12-24"),
        ((2026, 12, 25, 18, 0), "2026-12-25"),
        ((2026, 12, 31, 12, 0), "2026-12-30"),  # New Year's Eve
        ((2026, 12, 31, 17, 0), "2026-12-31"),
        ((2027, 1, 1, 18, 0), "2027-01-01"),
        ((2027, 1, 18, 18, 0), "2027-01-17"),  # MLK Monday: Sunday 1-17 label booked to Tue 1-19
        ((2027, 1, 19, 16, 0), "2027-01-17"),
        ((2027, 1, 19, 17, 0), "2027-01-19"),
        ((2027, 11, 25, 18, 0), "2027-11-24"),  # Thanksgiving 2027
        ((2027, 11, 26, 17, 0), "2027-11-26"),
        ((2027, 12, 23, 18, 0), "2027-12-23"),  # Christmas 2027 trade date Thu 12-23 closes 17:00 -> complete
        ((2026, 12, 14, 10, 0), "2026-12-11"),  # normal Monday morning: Sunday label not complete until Monday 17:00
        ((2026, 12, 14, 17, 30), "2026-12-14"),
    ],
)
def test_holiday_aware_cutoff(now, expected):
    assert TSH.bar_cutoff(datetime.datetime(*now, tzinfo=ET)) == pd.Timestamp(expected)


def test_cutoff_past_calendar_end_fails_safe_and_logs_problem():
    TSH.HOLIDAY_PROBLEMS.clear()
    c = TSH.bar_cutoff(datetime.datetime(2028, 1, 4, 18, 0, tzinfo=ET))
    assert c == pd.Timestamp("2028-01-03")  # newest label (1-03, closed 1-04 17:00) held back
    assert TSH.HOLIDAY_PROBLEMS and "verified only through 2027-12-31" in TSH.HOLIDAY_PROBLEMS[0]
    TSH.HOLIDAY_PROBLEMS.clear()


def test_closed_trade_date_bars_are_dropped_and_reported():
    TSH.HOLIDAY_PROBLEMS.clear()
    df = pd.DataFrame({"date": pd.to_datetime(["2027-03-25", "2027-03-26", "2027-03-28", "2027-12-23", "2027-12-24"])})
    out = TSH.drop_closed_trade_dates(df)
    assert list(out.date.dt.strftime("%Y-%m-%d")) == ["2027-03-25", "2027-03-28", "2027-12-23"]
    assert len(TSH.HOLIDAY_PROBLEMS) == 2
    TSH.HOLIDAY_PROBLEMS.clear()
    assert TSH.drop_closed_trade_dates(df.iloc[0:0]).empty


def test_holiday_calendar_constants_are_ordered_and_within_verified_range():
    for lab, end in TSH.HOLIDAY_SESSIONS.items():
        assert pd.Timestamp(lab) < pd.Timestamp(end) <= TSH.HOLIDAY_CALENDAR_VERIFIED_THROUGH
    for d in ("2026-11-25", "2026-12-23", "2026-12-30"):
        assert d in TSH.HOLIDAY_SESSIONS


# ---------- QA AFS-0867: hold any change, hold new historical events, void allow-list ----------
def test_decision_only_change_is_held(tmp_path):
    p = tmp_path / "log.jsonl"
    k = "trend_daily_v1_R3|signal|MNQ|2026-11-10"
    _logged(p, k, rule="trend_daily_v1_R3", type="signal", instrument="MNQ", bar_label="2026-11-10", close_raw=1.0, rule_position=-1, signal=-1)
    log = SL.RevisionLog(str(p), "RUN")
    assert not log.add(k, revisable=True, rule="trend_daily_v1_R3", type="signal", instrument="MNQ", bar_label="2026-11-10", close_raw=1.0, rule_position=0, signal=-1)
    log.flush()
    assert log.held[0]["changed"] == {"rule_position": {"logged": -1, "recomputed": 0}}
    assert SL.latest_by_key(str(p))[k]["rule_position"] == -1


def test_allowlisted_label_lifts_hold_only_for_price_fields(tmp_path):
    p = tmp_path / "log.jsonl"
    k = "trend_daily_v1_R3|signal|MNQ|2026-11-25"
    _logged(p, k, rule="trend_daily_v1_R3", type="signal", instrument="MNQ", bar_label="2026-11-25", close_raw=26228.75, rule_position=-1)
    log = SL.RevisionLog(str(p), "RUN")
    # price-only change on the allow-listed label: applied
    assert log.add(k, revisable=True, rule="trend_daily_v1_R3", type="signal", instrument="MNQ", bar_label="2026-11-25", close_raw=26753.0, rule_position=-1)
    log.flush()
    # price change together with a decision field change: held
    assert not log.add(k, revisable=True, rule="trend_daily_v1_R3", type="signal", instrument="MNQ", bar_label="2026-11-25", close_raw=26753.0, rule_position=0)
    log.flush()
    cur = SL.latest_by_key(str(p))[k]
    assert cur["close_raw"] == 26753.0 and cur["rule_position"] == -1


def test_unknown_new_field_change_is_held(tmp_path):
    p = tmp_path / "log.jsonl"
    k = "trend_daily_v1_R3|signal|MNQ|2026-11-25"
    _logged(p, k, rule="trend_daily_v1_R3", type="signal", instrument="MNQ", bar_label="2026-11-25", close_raw=1.0)
    log = SL.RevisionLog(str(p), "RUN")
    assert not log.add(k, revisable=True, rule="trend_daily_v1_R3", type="signal", instrument="MNQ", bar_label="2026-11-25", close_raw=1.0, pnl=5.0)
    assert len(log.held) == 1


def test_allow_list_given_as_bare_string_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(SL, "ACCEPT_REVISION_LABELS", "2026-11-25")
    p = tmp_path / "log.jsonl"
    k = "trend_daily_v1_R3|signal|MNQ|2026-11-25"
    _logged(p, k, rule="trend_daily_v1_R3", type="signal", instrument="MNQ", bar_label="2026-11-25", close_raw=1.0)
    log = SL.RevisionLog(str(p), "RUN")
    assert not log.add(k, revisable=True, rule="trend_daily_v1_R3", type="signal", instrument="MNQ", bar_label="2026-11-25", close_raw=2.0)


def test_reinstatement_of_voided_key_is_held(tmp_path):
    p = tmp_path / "log.jsonl"
    k = "trend_daily_v1_R3|signal|MGC|2026-12-04"
    _logged(p, k, rule="trend_daily_v1_R3", type="signal", instrument="MGC", bar_label="2026-12-04", close_raw=3751.8)
    log = SL.RevisionLog(str(p), "R1"); assert log.void(k, "phantom"); log.flush()
    log = SL.RevisionLog(str(p), "R2")
    assert not log.add(k, revisable=True, rule="trend_daily_v1_R3", type="signal", instrument="MGC", bar_label="2026-12-04", close_raw=3751.8)
    log.flush()
    assert k not in SL.latest_by_key(str(p)) and log.held[0]["reason"].startswith("reinstatement")


def _exit_ev(label, net=1.0, why="stop"):
    return dict(kind="exit", date=pd.Timestamp(label), root="MNQ", side=-1, inherited=False, entry="2026-10-29", exit_raw=1.0,
                exit_tk="MNQZ6", net=net, why=why, rolls=0)


def _events_run(ev):
    base = _cluster_run({})

    def run(S_, r):
        t, _, st = base(S_, r)
        return t, ev, st
    return run


def _seed_signals(p, labels, root="MNQ"):
    for lab in labels:
        _logged(p, f"trend_daily_v1_R3|signal|{root}|{lab}", rule="trend_daily_v1_R3", type="signal", instrument=root, bar_label=lab, close_raw=1.0)


def test_new_historical_exit_is_held_and_not_notified(tmp_path):
    p = tmp_path / "log.jsonl"
    SD = pd.Timestamp("2026-10-12")
    S = _series(["2026-11-23", "2026-11-24", "2026-11-25", "2026-12-10"])
    log = SL.RevisionLog(str(p), "R1"); SL.log_trend(log, [], [], {"MNQ": S}, _cluster_run({}), SD); log.flush()
    log = SL.RevisionLog(str(p), "R2"); notes, probs = [], []
    SL.log_trend(log, notes, probs, {"MNQ": S}, _events_run([_exit_ev("2026-11-24", 1677.89), _exit_ev("2026-12-10", 2362.57)]), SD); log.flush()
    cur = SL.latest_by_key(str(p))
    assert "trend_daily_v1_R3|exit|MNQ|2026-11-24" not in cur  # older than the newest logged label: held
    assert "trend_daily_v1_R3|exit|MNQ|2026-12-10" not in cur  # AT the newest logged label: held too
    assert not any("closed MNQ" in n for n in notes)
    held = {h["held_key"] for h in log.held}
    assert {"trend_daily_v1_R3|exit|MNQ|2026-11-24", "trend_daily_v1_R3|exit|MNQ|2026-12-10"} <= held
    assert sum("not after the newest label" in x for x in probs) == 2


def test_new_event_at_boundary_label_is_held_for_entry_exit_and_roll(tmp_path):
    p = tmp_path / "log.jsonl"
    SD = pd.Timestamp("2026-10-12")
    S = _series(["2026-12-08", "2026-12-09", "2026-12-10"])
    log = SL.RevisionLog(str(p), "R1"); SL.log_trend(log, [], [], {"MNQ": S}, _cluster_run({}), SD); log.flush()
    ev = [dict(kind="entry", date=pd.Timestamp("2026-12-10"), root="MNQ", side=1, inherited=False, entry_raw=1.0, entry_tk="MNQZ6"),
          _exit_ev("2026-12-10"),
          dict(kind="roll", date=pd.Timestamp("2026-12-09"), root="MNQ", to_tk="MNQH7")]
    log = SL.RevisionLog(str(p), "R2"); notes = []
    SL.log_trend(log, notes, [], {"MNQ": S}, _events_run(ev), SD); log.flush()
    cur = SL.latest_by_key(str(p))
    for k in ("entry|MNQ|2026-12-10", "exit|MNQ|2026-12-10", "roll|MNQ|2026-12-09"):
        assert "trend_daily_v1_R3|" + k not in cur
    assert len(log.held) == 3 and not any("MNQ" in n and "corrections" not in n for n in notes)


def test_new_event_with_no_prior_log_is_held_and_not_notified(tmp_path):
    p = tmp_path / "log.jsonl"
    SD = pd.Timestamp("2026-10-12")
    S = _series(["2026-12-08", "2026-12-09", "2026-12-10"])
    log = SL.RevisionLog(str(p), "R1"); notes, probs = [], []
    SL.log_trend(log, notes, probs, {"MNQ": S}, _events_run([_exit_ev("2026-12-10")]), SD); log.flush()
    assert "trend_daily_v1_R3|exit|MNQ|2026-12-10" not in SL.latest_by_key(str(p))
    assert not any("closed MNQ" in n for n in notes) and any("no prior logged record" in x for x in probs)
    # signals are still written on a first run (only entry/exit/roll events are held)
    assert "trend_daily_v1_R3|signal|MNQ|2026-12-10" in SL.latest_by_key(str(p))


def test_run_day_legitimate_entry_and_exit_above_snapshot_go_through_and_notify(tmp_path):
    p = tmp_path / "log.jsonl"
    SD = pd.Timestamp("2026-10-12")
    S0 = _series(["2026-12-08", "2026-12-09"])
    log = SL.RevisionLog(str(p), "R1"); SL.log_trend(log, [], [], {"MNQ": S0}, _cluster_run({}), SD); log.flush()  # newest logged label before this run: 2026-12-09
    S = _series(["2026-12-08", "2026-12-09", "2026-12-10"])  # today's run sees the new 12-10 bar
    ev = [dict(kind="entry", date=pd.Timestamp("2026-12-10"), root="MNQ", side=1, inherited=False, entry_raw=1.0, entry_tk="MNQZ6"),
          _exit_ev("2026-12-10", -12.5)]
    log = SL.RevisionLog(str(p), "R2"); notes = []
    SL.log_trend(log, notes, [], {"MNQ": S}, _events_run(ev), SD); log.flush()
    cur = SL.latest_by_key(str(p))
    assert "trend_daily_v1_R3|entry|MNQ|2026-12-10" in cur and "trend_daily_v1_R3|exit|MNQ|2026-12-10" in cur
    assert any("opened long MNQ" in n for n in notes) and any("closed MNQ" in n for n in notes)
    assert log.held == []
    # a flip pair on the same new label is fine even though the entry was written earlier in this same run (snapshot is from before the run)
    log = SL.RevisionLog(str(p), "R3"); notes = []
    SL.log_trend(log, notes, [], {"MNQ": S}, _events_run(ev), SD)
    assert notes == [] and log.new == []


def test_snapshot_is_taken_before_this_runs_writes(tmp_path):
    p = tmp_path / "log.jsonl"
    _seed_signals(p, ["2026-12-09"])
    log = SL.RevisionLog(str(p), "R1")
    assert log.snap[("trend_daily_v1_R3", "MNQ")] == "2026-12-09"
    log.add("trend_daily_v1_R3|signal|MNQ|2026-12-10", revisable=True, rule="trend_daily_v1_R3", type="signal", instrument="MNQ", bar_label="2026-12-10", close_raw=1.0)
    assert log.snap[("trend_daily_v1_R3", "MNQ")] == "2026-12-09"
    assert log.add("trend_daily_v1_R3|exit|MNQ|2026-12-10", revisable=True, rule="trend_daily_v1_R3", type="exit", instrument="MNQ", session_label="2026-12-10")


def test_void_of_mark_is_reported_not_written(tmp_path):
    p = tmp_path / "log.jsonl"
    SD = pd.Timestamp("2026-10-12")
    S = _series(["2026-11-23", "2026-11-24", "2026-11-25"])
    k = "trend_daily_v1_R3|mark|MNQ|2026-11-24"
    _logged(p, k, rule="trend_daily_v1_R3", type="mark", instrument="MNQ", bar_label="2026-11-24", close_raw=1.0)
    before = p.read_text()
    log = SL.RevisionLog(str(p), "R2"); probs = []
    SL.log_trend(log, [], probs, {"MNQ": S}, _corrupt_high_run(True), SD); log.flush()  # position flat: the logged mark is no longer produced
    assert p.read_text().startswith(before)
    assert k in SL.latest_by_key(str(p)) and log.voided == 0
    assert any(x.startswith("NOT VOIDED " + k) for x in probs)


def _corrupt_high_run(corrupt):
    """Small stand-in for run(): a huge high on 11-24 makes a phantom stop exit, drops the marks after it and flips 11-25 rule_position."""
    def run(S, r):
        labels = [str(d.date()) for d in S.index]
        last = labels[-1]
        stopped = corrupt and last >= "2026-11-24"
        pos = 0 if stopped else -1
        st = dict(root=r, last_bar=last, tk="MNQZ6", close_raw=float(S.c.iloc[-1]), signal_today=-1, pos=pos, stopped_sig=-1 if stopped else 0,
                  pending_next_open=None, entry="2026-10-29", entry_raw=100.0, mark_net=5.0, stop_next_raw=None if stopped else 28528.55)
        ev = [dict(kind="exit", date=pd.Timestamp("2026-11-24"), root=r, side=-1, inherited=False, entry="2026-10-29", exit_raw=1.0,
                   exit_tk="MNQZ6", net=1677.89, why="stop", rolls=0)] if stopped else []
        return [], ev, st
    return run


def test_qa_corrupted_1124_high_scenario_is_fully_held(tmp_path):
    p = tmp_path / "log.jsonl"
    SD = pd.Timestamp("2026-10-12")
    S = _series(["2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26", "2026-11-29"])
    log = SL.RevisionLog(str(p), "R1"); SL.log_trend(log, [], [], {"MNQ": S}, _corrupt_high_run(False), SD); log.flush()
    before = p.read_text()
    logged = SL.latest_by_key(str(p))
    marks_before = sorted(k for k in logged if "|mark|" in k)
    assert marks_before
    log = SL.RevisionLog(str(p), "R2"); notes, probs = [], []
    SL.log_trend(log, notes, probs, {"MNQ": S}, _corrupt_high_run(True), SD); log.flush()
    assert p.read_text().startswith(before)
    cur = SL.latest_by_key(str(p))
    assert "trend_daily_v1_R3|exit|MNQ|2026-11-24" not in cur  # phantom stop exit not written
    assert not any("closed" in n for n in notes)  # not notified as a normal close
    assert sorted(k for k in cur if "|mark|" in k) == marks_before  # no mark voided
    assert log.voided == 0
    sig = cur["trend_daily_v1_R3|signal|MNQ|2026-11-25"]
    assert sig["rule_position"] == -1  # allow-listed label does not lift a decision-field change
    assert any(h["held_key"] == "trend_daily_v1_R3|exit|MNQ|2026-11-24" for h in log.held)
    assert any(x.startswith("NOT VOIDED") for x in probs)


def test_summary_reports_standing_held_count(tmp_path):
    p = tmp_path / "log.jsonl"
    k = "trend_daily_v1_R3|signal|MNQ|2026-11-10"
    _logged(p, k, rule="trend_daily_v1_R3", type="signal", instrument="MNQ", bar_label="2026-11-10", close_raw=1.0)
    assert SL.held_pending(str(p)) == []
    log = SL.RevisionLog(str(p), "RUN"); log.add(k, revisable=True, rule="trend_daily_v1_R3", type="signal", instrument="MNQ", bar_label="2026-11-10", close_raw=2.0); log.flush()
    assert len(SL.held_pending(str(p))) == 1
    from pathlib import Path
    src = (Path(SL.__file__).resolve().parent / "shadow_daily.py").read_text()
    assert "held_pending" in src and "Held revisions pending review" in src


def test_event_without_rule_field_is_still_checked_against_snapshot(tmp_path):
    p = tmp_path / "log.jsonl"
    _logged(p, "trend_daily_v1_R3|signal|MNQ|2026-12-10", rule="trend_daily_v1_R3", type="signal", instrument="MNQ", bar_label="2026-12-10")
    log = SL.RevisionLog(str(p), "R2")
    assert log.add("trend_daily_v1_R3|exit|MNQ|2026-12-10", revisable=True, type="exit", instrument="MNQ", session_label="2026-12-10") is False
    assert "trend_daily_v1_R3|exit|MNQ|2026-12-10" not in log.latest


def test_unreadable_log_line_holds_new_events(tmp_path):
    p = tmp_path / "log.jsonl"
    _logged(p, "trend_daily_v1_R3|signal|MNQ|2026-12-09", rule="trend_daily_v1_R3", type="signal", instrument="MNQ", bar_label="2026-12-09")
    with open(p, "a") as f:
        f.write("{damaged line\n")
    log = SL.RevisionLog(str(p), "R2")
    assert log.unreadable == 1
    assert log.add("trend_daily_v1_R3|exit|MNQ|2026-12-10", revisable=True, rule="trend_daily_v1_R3", type="exit", instrument="MNQ", session_label="2026-12-10") is False
    assert any("could not be read" in h["reason"] for h in log.held)


def test_e4_does_not_notify_a_trade_that_was_not_written(tmp_path):
    import datetime
    e4_fomc = E
    p = tmp_path / "log.jsonl"
    day = "2026-12-09"
    for r in e4_fomc.ROOTS:
        for t in ("entry", "exit"):
            _logged(p, f"E4_fomc_follow|{t}|{r}|{day}", rule="E4_fomc_follow", type=t, instrument=r, date=day)
    log = SL.RevisionLog(str(p), "R2")
    notes = []
    orig_fetch, orig_e4 = e4_fomc.get_bars, e4_fomc.e4
    try:
        e4_fomc.get_bars = lambda r, d: (object(), "test", [])
        e4_fomc.e4 = lambda b, r, d: dict(side=1, fill=1.0, stop=0.5, atr=1.0, exit_px=2.0, why="close_15:55", net_after_costs=5.0, risk=1.0)
        e4_fomc.run_day(day, [day], lambda key, **kw: log.add(key, **kw), notes, [], now=datetime.datetime(2026, 12, 9, 17, 0))
    finally:
        e4_fomc.get_bars, e4_fomc.e4 = orig_fetch, orig_e4
    assert notes == [] and log.new == [] and log.held == []


# ---------- QA AFS-0871: unterminated last line, unreadable lines reported every run ----------
def _recs(p):
    out = []
    for l in open(p):
        try:
            out.append(json.loads(l))
        except Exception:
            out.append(None)
    return out


def test_flush_after_valid_last_line_without_newline_keeps_both_readable(tmp_path):
    p = tmp_path / "log.jsonl"
    first = dict(ts_et="R0", key="a", type="status")
    p.write_text(json.dumps(first))  # valid record, no trailing newline
    log = SL.RevisionLog(str(p), "R1")
    assert log.unreadable == 0
    log.add("b", type="status")
    log.flush()
    recs = _recs(p)
    assert None not in recs and [r["key"] for r in recs] == ["a", "b"]
    assert set(SL.latest_by_key(str(p))) == {"a", "b"}
    assert SL.RevisionLog(str(p), "R2").unreadable == 0


def test_flush_after_truncated_last_line_keeps_first_new_record_readable(tmp_path):
    p = tmp_path / "log.jsonl"
    good = json.dumps(dict(ts_et="R0", key="a", type="status")) + "\n"
    trunc = json.dumps(dict(ts_et="R0", key="cut", type="status"))[:-12]  # no newline
    p.write_text(good + trunc)
    before = p.read_bytes()
    log = SL.RevisionLog(str(p), "R1")
    assert log.unreadable == 1
    log.add("b", type="status"); log.add("c", type="status")
    log.flush()
    after = p.read_bytes()
    assert after.startswith(before)  # nothing existing rewritten
    recs = _recs(p)
    assert [r["key"] for r in recs if r] == ["a", "b", "c"]
    assert recs.count(None) == 1


def test_flush_on_empty_or_missing_file_adds_no_leading_newline(tmp_path):
    for name in ("missing.jsonl", "empty.jsonl"):
        p = tmp_path / name
        if name.startswith("empty"):
            p.write_text("")
        log = SL.RevisionLog(str(p), "R1"); log.add("a", type="status"); log.flush()
        assert p.read_text().startswith("{")


def _synthetic_driver_dir(tmp_path):
    """Tiny synthetic daily bars for every root (no real market data), laid out like the discovery folder."""
    import shutil
    base = tmp_path / "disc"
    sh = base / "shadow"
    (sh / "data").mkdir(parents=True)
    src = Path(SL.__file__).resolve().parent
    for f in ("shadow_log.py", "trend_shadow.py", "e4_fomc.py"):
        shutil.copy(src / f, sh / f)
    # shadow_daily.py checks three frozen files at absolute discovery-folder paths that exist only on the box.
    # Point the test copy at placeholder files with matching hashes; the checked-in shadow_daily.py is not changed.
    daily = (src / "shadow_daily.py").read_text()
    frozen = {"candidates/trend_daily_v1/FROZEN_RULES_R3.md": "rules", "events/FROZEN_EVENTS.md": "events", "nonprice/FROZEN_NONPRICE.md": "nonprice"}
    for rel, text in frozen.items():
        real = "{BASE}/" + rel
        assert "BASE='/workspace/afs-shared/discovery_2026-10-09'" in daily and "f'" + real + "':'" in daily
        fake = tmp_path / "frozen" / Path(rel).name
        fake.parent.mkdir(exist_ok=True)
        fake.write_text(text)
        daily = daily.replace("f'" + real + "':'", "'" + str(fake) + "':'")
        old_hash = {"rules": "5b00285c5d973c183a453092a3137b4a53229a20d2783d49ed5c1fb6b53332af", "events": "a97f02407a6c2df2135d4170fb96c3d4ab94d101c0196a07479424616aee1ae4",
                    "nonprice": "0829a8dfee63f3d7bdd2da33f5b460a3a7955cdaf7e0fa354800a9b6adfad2c0"}[text]
        assert old_hash in daily
        daily = daily.replace(old_hash, hashlib.sha256(text.encode()).hexdigest())
    assert "{BASE}/" not in daily
    (sh / "shadow_daily.py").write_text(daily)
    days = pd.bdate_range("2025-06-02", "2026-12-11")
    rows_old, rows_new = [], []
    for root, px in (("MNQ", 20000.0), ("MES", 6000.0), ("M2K", 2300.0), ("MGC", 3000.0), ("MCL", 65.0)):
        tk = root + "Z6"
        for i, d in enumerate(days):
            c = px * (1 + 0.05 * np.sin(i / 9.0) + 0.0004 * i)
            row = dict(root=root, tk=tk, ts=int(d.value), o=round(c * 0.999, 4), h=round(c * 1.006, 4), l=round(c * 0.994, 4), c=round(c, 4), v=1000 + i)
            (rows_old if d < pd.Timestamp("2025-11-01") else rows_new).append(row)
    pd.DataFrame(rows_old).to_csv(base / "daily_r3.csv", index=False)
    pd.DataFrame(rows_new).to_csv(sh / "data" / "daily_shadow.csv", index=False)
    vd = pd.bdate_range("2026-06-01", "2026-12-11")
    pd.DataFrame({"Date": vd.strftime("%Y-%m-%d"), "^VIX": 16 + np.sin(np.arange(len(vd)) / 5.0), "^VIX3M": 18.0}).to_csv(sh / "data" / "vix_recent.csv", index=False)
    return sh


def _run_driver(sh, day, hour):
    import subprocess, sys
    clock = (
        "import sys,runpy,os,types,pandas,numpy,zoneinfo,datetime as _dt\n"
        "y,m,d,hh=map(int,sys.argv[1:5]); sys.argv=['shadow_daily.py']\n"
        "REAL=_dt.datetime\n"
        "class FD(REAL):\n"
        "    @classmethod\n"
        "    def now(cls,tz=None):\n"
        "        x=REAL(y,m,d,hh,0,0); return x.replace(tzinfo=tz) if tz else x\n"
        "shim=types.ModuleType('datetime'); shim.__dict__.update({k:v for k,v in _dt.__dict__.items() if not k.startswith('__')}); shim.datetime=FD\n"
        "sys.modules['datetime']=shim\n"
        "sys.path.insert(0,os.getcwd())\n"
        "runpy.run_path('shadow_daily.py',run_name='__main__')\n"
    )
    res = subprocess.run([sys.executable, "-B", "-c", clock, "2026", "12", str(day), str(hour)], cwd=sh, capture_output=True, text=True,
                         env={"PATH": "/usr/bin:/bin", "HOME": str(sh)})
    assert res.returncode == 0, res.stdout + res.stderr
    return res.stdout


def test_unreadable_line_is_reported_on_every_run_and_in_summary(tmp_path):
    sh = _synthetic_driver_dir(tmp_path)
    log = sh / "shadow_log.jsonl"
    _run_driver(sh, 13, 20)  # first run writes the log
    assert "UNREADABLE" not in (sh / "SUMMARY.md").read_text()
    with open(log, "a") as f:
        f.write("{damaged line\n")
    bad_no = len(log.read_text().splitlines())
    out1 = _run_driver(sh, 13, 21)
    out2 = _run_driver(sh, 13, 22)  # second consecutive run, same day
    for out in (out1, out2):
        assert "UNREADABLE LOG LINES: 1 line(s)" in out and f"first at line {bad_no}" in out
        assert "new entry/exit/roll events are HELD" in out
    summ = (sh / "SUMMARY.md").read_text()
    assert "UNREADABLE LOG LINES: 1" in summ and "HELD" in summ
    written = [r for r in _recs(log) if r and r.get("type") == "problem" and "UNREADABLE LOG LINES" in r.get("detail", "")]
    assert len(written) == 2  # one log line per run, not deduped
