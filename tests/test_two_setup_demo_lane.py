"""Two-setup Tradovate DEMO lane (strat_22_continuation + ema_pullback_trend, MES/MNQ).

Covers every limit in the build spec with a test: one contract per order, the
lane's own 3-per-market cap (4HR counts toward it, 4HR keeps cap 1), the MNQ
slot kept free for 4HR during 09:30-11:00 ET, the $200 stop-risk skip, the
$1,000 lane daily loss budget (exact / just over / open-risk only /
realized-loss only), fail-closed settings, demo-only routing, evidence
separation, per-trade/per-day metrics, and the 4HR coexistence hooks.
"""
from __future__ import annotations

import ast
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from context import two_setup_demo_lane as lane
from context import two_setup_demo_runtime as runtime

EPOCH = "2026-11-17T14:30:00+00:00"
DAY = date(2026, 11, 17)  # Tuesday; EST = UTC-5


def _utc(hh: int, mm: int) -> datetime:
    """ET wall clock on DAY -> aware UTC (EST)."""
    return datetime(2026, 11, 17, hh + 5, mm, tzinfo=timezone.utc)


def _env(**over) -> dict:
    env = {
        "BROKER": "tradovate",
        "TRADOVATE_ENV": "demo",
        "LIVE_TRADING_ENABLED": "false",
        "TRADOVATE_EXPECTED_ACCOUNT_ID": "12345",
        "MAX_CONTRACTS_HARD_CAP": "1",
        lane.ENABLED_ENV: "true",
        lane.ENABLED_PIN_ENV: "true",
        lane.MAX_OPEN_ENV: "3",
        lane.MAX_STOP_RISK_ENV: "200",
        lane.DAILY_LOSS_ENV: "1000",
        lane.EPOCH_ENV: EPOCH,
    }
    for key, value in over.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return env


def _settings(**over) -> lane.LaneSettings:
    return lane.load_settings(_env(**over))


def _exp(market, n, lane_name="two_setup", direction="LONG", risk=100.0, status="open"):
    return [lane.Exposure(lane_name, market, direction, risk, status) for _ in range(n)]


def _admit(settings=None, *, market="MNQ", direction="LONG", entry=20_000.0, stop=19_950.0,
           target=20_100.0, now=None, exposures=(), realized=0.0,
           strategy="strat_22_continuation_observed"):
    return lane.evaluate_admission(
        settings or _settings(), strategy=strategy, market=market, direction=direction,
        entry=entry, stop=stop, target=target, now=now or _utc(12, 0),
        exposures=list(exposures), realized_net_pnl_today=realized,
    )


# ─────────────────────────────── settings ───────────────────────────────────


def test_lane_disabled_by_default_and_needs_no_settings():
    s = lane.load_settings({})
    assert s.enabled is False and s.active is False and s.errors == ()


@pytest.mark.parametrize("over,error", [
    ({lane.ENABLED_PIN_ENV: None}, "enabled_not_proof_pinned"),
    ({lane.MAX_OPEN_ENV: None}, "two_setup_demo_max_open_per_market_missing"),
    ({lane.MAX_OPEN_ENV: "4"}, "two_setup_demo_max_open_per_market_out_of_range"),
    ({lane.MAX_OPEN_ENV: "0"}, "two_setup_demo_max_open_per_market_out_of_range"),
    ({lane.MAX_OPEN_ENV: "3.0"}, "two_setup_demo_max_open_per_market_unparseable"),
    ({lane.MAX_STOP_RISK_ENV: None}, "two_setup_demo_max_stop_risk_usd_missing"),
    ({lane.MAX_STOP_RISK_ENV: "200.01"}, "two_setup_demo_max_stop_risk_usd_out_of_range"),
    ({lane.MAX_STOP_RISK_ENV: "nan"}, "two_setup_demo_max_stop_risk_usd_unparseable"),
    ({lane.MAX_STOP_RISK_ENV: "abc"}, "two_setup_demo_max_stop_risk_usd_unparseable"),
    ({lane.DAILY_LOSS_ENV: None}, "two_setup_demo_daily_loss_limit_usd_missing"),
    ({lane.DAILY_LOSS_ENV: "1000.01"}, "two_setup_demo_daily_loss_limit_usd_out_of_range"),
    ({lane.DAILY_LOSS_ENV: "-5"}, "two_setup_demo_daily_loss_limit_usd_out_of_range"),
    ({lane.EPOCH_ENV: None}, "two_setup_demo_epoch_start_missing"),
    ({lane.EPOCH_ENV: "2026-11-17T09:30:00"}, "two_setup_demo_epoch_start_not_offset_aware"),
    ({lane.ENABLED_ENV: "yes please"}, "two_setup_demo_enabled_unparseable"),
    ({"LIVE_TRADING_ENABLED": "true"}, "live_trading_enabled_not_false"),
    ({"LIVE_TRADING_ENABLED": "1"}, "live_trading_enabled_not_false"),
    ({"TRADOVATE_ENV": "live"}, "tradovate_env_not_demo"),
    ({"TRADOVATE_ENV": None}, "tradovate_env_not_demo"),
    ({"BROKER": "paper"}, "broker_not_tradovate"),
    ({"TRADOVATE_EXPECTED_ACCOUNT_ID": None}, "tradovate_expected_account_id_missing_or_invalid"),
    ({"MAX_CONTRACTS_HARD_CAP": "2"}, "max_contracts_hard_cap_not_exactly_1"),
    ({"MAX_CONTRACTS_HARD_CAP": None}, "max_contracts_hard_cap_invalid"),
    ({"MAX_CONTRACTS_HARD_CAP": "one"}, "max_contracts_hard_cap_invalid"),
])
def test_settings_fail_closed(over, error):
    s = _settings(**over)
    assert error in s.errors
    assert s.active is False
    assert _admit(s).allowed is False


def test_valid_settings_are_active():
    s = _settings()
    assert s.active and s.max_open_per_market == 3
    assert s.max_stop_risk_usd == 200.0 and s.daily_loss_limit_usd == 1000.0


def test_one_contract_per_order_and_hard_cap_is_not_raised():
    assert lane.CONTRACTS_PER_ORDER == 1
    # The lane refuses to run if anyone raises the global cap.
    assert "max_contracts_hard_cap_not_exactly_1" in _settings(MAX_CONTRACTS_HARD_CAP="3").errors


# ─────────────────────────────── admission ──────────────────────────────────


def test_only_the_two_setups_and_two_markets_are_admitted():
    assert set(lane.SETUPS) == {"strat_22_continuation_observed", "ema_pullback_trend"}
    assert _admit(strategy="strat_4hr_retrigger").reason == "strategy_not_in_lane"
    assert _admit(strategy="strat_322_first_live").reason == "strategy_not_in_lane"
    assert _admit(market="MGC", entry=2000, stop=1999, target=2002).reason == "market_not_in_lane"
    assert _admit(strategy="ema_pullback_trend").allowed


def test_market_cap_three_counts_four_hr_and_skips_when_full():
    assert _admit(market="MES", entry=6000, stop=5990, target=6020,
                  exposures=_exp("MES", 2)).allowed
    full = _admit(market="MES", entry=6000, stop=5990, target=6020, exposures=_exp("MES", 3))
    assert (full.allowed, full.reason) == (False, "market_cap_full")
    # Outside the 4HR window: 2 lane MNQ + 1 open 4HR = 3 -> full.
    mixed = _exp("MNQ", 2) + _exp("MNQ", 1, lane_name="4hr", status="position")
    res = _admit(exposures=mixed, now=_utc(12, 0))
    assert (res.allowed, res.reason) == (False, "market_cap_full")
    assert res.detail["four_hr_open"] == 1 and res.detail["market_total"] == 3
    # Markets are independent.
    assert _admit(exposures=_exp("MES", 3)).allowed


def test_cap_setting_lower_than_three_is_respected():
    s = _settings(**{lane.MAX_OPEN_ENV: "1"})
    assert _admit(s, exposures=_exp("MNQ", 1)).reason == "market_cap_full"


def test_four_hr_window_keeps_one_mnq_slot_free():
    in_window = _utc(10, 0)
    assert _admit(exposures=_exp("MNQ", 1), now=in_window).allowed
    res = _admit(exposures=_exp("MNQ", 2), now=in_window)
    assert (res.allowed, res.reason) == (False, "mnq_slot_reserved_for_4hr")
    # Window edges: 09:30 inclusive, 11:00 exclusive.
    assert _admit(exposures=_exp("MNQ", 2), now=_utc(9, 30)).reason == "mnq_slot_reserved_for_4hr"
    assert _admit(exposures=_exp("MNQ", 2), now=_utc(11, 0)).allowed
    # MES is not touched by the 4HR reservation.
    assert _admit(market="MES", entry=6000, stop=5990, target=6020,
                  exposures=_exp("MES", 2), now=in_window).allowed


def test_mnq_total_never_exceeds_three_in_the_window():
    """Simulate a busy window: lane fills what it may, then 4HR enters."""
    exposures: list = []
    now = _utc(9, 45)
    for _ in range(5):
        if _admit(exposures=exposures, now=now).allowed:
            exposures += _exp("MNQ", 1)
    assert len(exposures) == 2  # one slot left for 4HR
    # 4HR (its own lane, cap 1) takes the reserved slot.
    exposures += _exp("MNQ", 1, lane_name="4hr", status="position")
    for _ in range(3):
        res = _admit(exposures=exposures, now=now)
        assert res.allowed is False
    assert len([e for e in exposures if e.market == "MNQ"]) == 3


def test_stop_risk_cap_200_per_contract():
    # MNQ $0.50/tick: 400 ticks = 100 points = $200 -> allowed; one more tick -> skip.
    assert lane.stop_risk_usd("MNQ", 20_000, 19_900) == 200.0
    assert _admit(entry=20_000, stop=19_900, target=20_200).allowed
    res = _admit(entry=20_000, stop=19_899.75, target=20_200)
    assert (res.allowed, res.reason) == (False, "stop_risk_exceeds_cap")
    assert res.detail["stop_risk_usd"] == 200.5
    # MES $1.25/tick: 160 ticks = 40 points = $200.
    assert lane.stop_risk_usd("MES", 6000, 5960) == 200.0
    assert _admit(market="MES", entry=6000, stop=5960, target=6080).allowed
    assert _admit(market="MES", entry=6000, stop=5959.75, target=6080).reason == "stop_risk_exceeds_cap"


def test_daily_budget_exactly_at_limit_is_allowed():
    # 4 open at $200 + new $200 = $1,000 exactly.
    exposures = _exp("MES", 2, risk=200.0) + _exp("MNQ", 2, risk=200.0)
    res = _admit(entry=20_000, stop=19_900, target=20_200, exposures=exposures)
    assert res.allowed, res
    assert res.detail["projected_loss_at_stops_usd"] == 1000.0


def test_daily_budget_just_over_is_blocked():
    exposures = _exp("MES", 2, risk=200.0) + _exp("MNQ", 2, risk=200.0)
    res = _admit(entry=20_000, stop=19_900, target=20_200, exposures=exposures, realized=-0.01)
    assert (res.allowed, res.reason) == (False, "daily_loss_budget")
    assert res.detail["projected_loss_at_stops_usd"] == 1000.01


def test_daily_budget_open_risk_only():
    exposures = _exp("MES", 3, risk=200.0) + _exp("MNQ", 2, risk=150.0)  # $900 open
    ok = _admit(entry=20_000, stop=19_950, target=20_100, exposures=exposures)  # $100
    assert ok.allowed and ok.detail["open_risk_usd"] == 900.0
    over = _admit(entry=20_000, stop=19_949.75, target=20_100, exposures=exposures)  # $100.50
    assert (over.allowed, over.reason) == (False, "daily_loss_budget")
    assert over.detail["realized_loss_today_usd"] == 0.0


def test_daily_budget_realized_loss_only():
    ok = _admit(entry=20_000, stop=19_950, target=20_100, realized=-900.0)  # +$100 = $1,000
    assert ok.allowed and ok.detail["open_risk_usd"] == 0.0
    over = _admit(entry=20_000, stop=19_950, target=20_100, realized=-900.01)
    assert (over.allowed, over.reason) == (False, "daily_loss_budget")
    # A net winning day does not create extra budget beyond the limit.
    assert _admit(entry=20_000, stop=19_950, target=20_100, realized=500.0).detail[
        "realized_loss_today_usd"] == 0.0


def test_four_hr_risk_does_not_consume_lane_budget():
    exposures = _exp("MNQ", 1, lane_name="4hr", risk=200.0, status="position")
    res = _admit(exposures=exposures, realized=-900.0)
    assert res.allowed and res.detail["open_risk_usd"] == 0.0


def test_opposite_direction_on_same_market_is_blocked():
    res = _admit(direction="SHORT", entry=20_000, stop=20_050, target=19_900,
                 exposures=_exp("MNQ", 1, lane_name="4hr", status="position"))
    assert res.reason == "opposite_direction_open_same_market"


def test_entry_window_and_weekend():
    assert _admit(now=_utc(9, 29)).reason == "outside_entry_window"
    assert _admit(now=_utc(15, 45)).reason == "outside_entry_window"
    assert _admit(now=_utc(15, 44)).allowed
    saturday = datetime(2026, 11, 21, 17, 0, tzinfo=timezone.utc)
    assert _admit(now=saturday).reason == "outside_entry_window"


def test_trading_day_is_new_york_calendar_date():
    late_utc = datetime(2026, 11, 18, 3, 0, tzinfo=timezone.utc)  # 22:00 ET on 11-17
    assert lane.trading_day(late_utc) == DAY


def test_invalid_geometry_is_skipped():
    assert _admit(entry=20_000, stop=20_050, target=20_100).reason == "invalid_geometry"


# ─────────────────────────────── 4HR untouched ──────────────────────────────


def test_four_hr_and_other_lanes_keep_their_own_caps():
    from context import wide_stop_demo_state as four_hr_state
    from context import wide_stop_ledger_paper as ledger

    four_hr = ledger.LEDGERS["wide_stop_4k"]
    assert four_hr.fill_eligible == ("strat_4hr_retrigger",)
    assert four_hr.max_stop_ticks == 400.0 and four_hr.daily_loss_limit == 400.0
    assert ledger.CONTRACTS == 1
    assert four_hr_state.MAX_FILLS_PER_DAY == 3
    assert four_hr_state.MAX_COMBINED_OPEN_RISK_DOLLARS == 450.0
    # The 3-per-market cap exists only in the lane modules.
    root = Path(__file__).resolve().parents[1]
    offenders = []
    allowed = {
        "context/two_setup_demo_lane.py", "context/two_setup_demo_runtime.py",
        "context/wide_stop_demo_runtime_core.py", "context/five_min_feed.py",
        "webhook/runner.py", "scripts/wide_stop_demo_eod_fallback.py",
    }
    for path in list(root.glob("context/*.py")) + list(root.glob("execution/*.py")) + \
            list(root.glob("strategy/*.py")) + list(root.glob("risk/*.py")) + \
            list(root.glob("webhook/*.py")) + list(root.glob("scripts/*.py")):
        rel = path.relative_to(root).as_posix()
        if rel in allowed:
            continue
        if "two_setup_demo" in path.read_text():
            offenders.append(rel)
    assert offenders == []


def test_four_hr_demo_state_path_matches_four_hr_module(tmp_path):
    from context import wide_stop_demo_runtime as four_hr_runtime
    from context import wide_stop_demo_runtime_core as core
    from context import wide_stop_demo_state as four_hr_state

    assert lane.four_hr_state_path(tmp_path) == four_hr_state.state_path(
        four_hr_runtime.isolated_log_dir(tmp_path))
    assert core._ISOLATED_DEMO_SUBDIR == four_hr_runtime.DEMO_LOG_SUBDIR


# ─────────────────────────────── fake account ───────────────────────────────


class FakeAccount:
    """A netting demo account: orders by id, net qty per root."""

    def __init__(self):
        self.orders: dict = {}
        self.net: dict = {}
        self.next_id = 100
        self.submits: list = []
        self.closes: list = []
        self.cancels: list = []
        self.submit_result = None
        self.close_price = None
        self.foreign_orders: set = set()
        self.preflight_refusal = None  # e.g. "TRADOVATE_AUTH_FAILED"
        self.close_result = None  # override close_at_market's answer
        self.stop_result = None  # override place_protective_stop's answer
        self.restored_stops: list = []

    def _id(self):
        self.next_id += 1
        return self.next_id

    def fill_entry(self, oid, price):
        o = self.orders[oid]
        o.update(status="filled", fill=price)
        sign = 1 if o["direction"] == "LONG" else -1
        self.net[o["market"]] = self.net.get(o["market"], 0) + sign
        for child in o["children"]:
            self.orders[child]["status"] = "working"

    def fill_child(self, oid, price):
        o = self.orders[oid]
        o.update(status="filled", fill=price)
        parent = self.orders[o["parent"]]
        sign = 1 if parent["direction"] == "LONG" else -1
        self.net[parent["market"]] -= sign
        for child in parent["children"]:
            if child != oid:
                self.orders[child]["status"] = "canceled"


class FakeAdapter:
    def __init__(self, broker):
        self.acct = broker

    def submit_resting_bracket(self, **kw):
        a = self.acct
        a.submits.append(kw)
        if a.submit_result is not None:
            return a.submit_result
        entry, target, stop = a._id(), a._id(), a._id()
        a.orders[entry] = {"status": "working", "market": kw["market"], "direction": kw["direction"],
                           "children": [target, stop]}
        a.orders[target] = {"status": "suspended", "parent": entry}
        a.orders[stop] = {"status": "suspended", "parent": entry}
        return {"result": "RESTING", "order_ids": {"entry": entry, "target": target, "stop": stop}}

    def order_status(self, oid):
        st = (self.acct.orders.get(oid) or {}).get("status")
        return {"filled": "filled", "canceled": "dead", "working": "working",
                "suspended": "working"}.get(st)

    def fill_price(self, oid, market):
        return self.acct.orders[oid].get("fill")

    def cancel_confirmed(self, *oids):
        out = {}
        for oid in oids:
            if oid is None:
                continue
            self.acct.cancels.append(oid)
            o = self.acct.orders[oid]
            if o["status"] == "filled":
                out[oid] = "filled"
            else:
                o["status"] = "canceled"
                out[oid] = "dead"
        return out

    def close_preflight(self, market):
        return self.acct.preflight_refusal

    def close_at_market(self, *, market, direction, client_order_id):
        if self.acct.close_result is not None:
            return self.acct.close_result
        self.acct.closes.append((market, direction))
        self.acct.net[market] -= 1 if direction == "LONG" else -1
        oid = self.acct._id()
        return {"status": "filled", "order_id": oid, "fill_price": self.acct.close_price}

    def place_protective_stop(self, *, market, direction, stop, client_order_id):
        self.acct.restored_stops.append((market, direction, stop, client_order_id))
        if self.acct.stop_result is not None:
            return self.acct.stop_result
        oid = self.acct._id()
        self.acct.orders[oid] = {"status": "working"}
        return {"status": "working", "order_id": oid}

    def account_state(self):
        working = {oid for oid, o in self.acct.orders.items()
                   if o["status"] in {"working", "suspended"}} | set(self.acct.foreign_orders)
        return {k: v for k, v in self.acct.net.items() if v}, working

    def note_closed(self, cid):
        pass


@pytest.fixture
def rig(tmp_path, monkeypatch):
    acct = FakeAccount()
    alerts: list = []
    monkeypatch.setattr(runtime, "TradovateLaneAdapter", FakeAdapter)
    monkeypatch.setattr(runtime, "_alert", lambda cfg, text: alerts.append(text))
    for key, value in _env().items():
        monkeypatch.setenv(key, value)
    cfg = SimpleNamespace(paper_eligible_sessions=["new_york"], demo_execution_hold_sessions=[])
    return SimpleNamespace(acct=acct, alerts=alerts, cfg=cfg, base=tmp_path)


def _bar(rig, et_hh, et_mm, cands=None, market="MNQ", close=20_000.0, tf=15, env=None):
    start = _utc(et_hh, et_mm)
    return runtime.process_bar(
        cfg=rig.cfg, log_dir=rig.base, instrument=market, bar_ts=start.isoformat(),
        bar_close=close, timeframe_minutes=tf, shadow_candidates=cands,
        broker_factory=lambda: rig.acct, now=start + timedelta(minutes=tf, seconds=30), env=env,
    )


def _s22(entry=20_000.25, stop=19_950.0, direction="LONG"):
    risk = abs(entry - stop)
    target = entry + 2 * risk if direction == "LONG" else entry - 2 * risk
    return {"strategy": "strat_22_continuation_observed", "direction": direction,
            "entry": entry, "stop": stop, "target": target, "rr_ratio": 2.0}


def _events(rig):
    path = lane.lane_dir(rig.base) / f"events_{DAY.isoformat()}.jsonl"
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def _state(rig):
    return json.loads(lane.state_path(rig.base).read_text())


# ─────────────────────────────── runtime ────────────────────────────────────


def test_disabled_lane_does_no_io(tmp_path, monkeypatch):
    for key in (lane.ENABLED_ENV, lane.ENABLED_PIN_ENV):
        monkeypatch.delenv(key, raising=False)
    calls = []
    out = runtime.process_bar(
        cfg=None, log_dir=tmp_path, instrument="MNQ", bar_ts=_utc(10, 0).isoformat(),
        bar_close=20_000.0, timeframe_minutes=15, shadow_candidates=[_s22()],
        broker_factory=lambda: calls.append(1), env={},
    )
    assert out is None and calls == []
    assert list(tmp_path.iterdir()) == []


def test_admit_places_one_resting_stop_limit_with_bracket(rig):
    _bar(rig, 12, 0, [_s22()], close=19_990.0)
    assert len(rig.acct.submits) == 1
    sub = rig.acct.submits[0]
    assert sub["entry_order_type"] == runtime.ENTRY_STOP_LIMIT  # entry above close: no chasing
    assert (sub["market"], sub["direction"], sub["entry"], sub["stop"]) == ("MNQ", "LONG", 20_000.25, 19_950.0)
    [event] = _events(rig)
    assert event["event"] == "ORDER_SUBMITTED"
    assert event["evidence_lane"] == lane.LANE_ID and event["pooled_with"] == []
    assert event["broker_environment"] == "demo" and event["live_trading_authorized"] is False
    assert event["contracts"] == 1 and event["margin_used"] == "not available"
    assert _state(rig)["orders"][event["candidate_key"]]["status"] == lane.RESTING


def test_entry_at_or_behind_close_uses_limit():
    assert runtime.entry_order_type("LONG", 100.0, 101.0) == runtime.ENTRY_LIMIT
    assert runtime.entry_order_type("LONG", 100.0, 100.0) == runtime.ENTRY_LIMIT
    assert runtime.entry_order_type("SHORT", 100.0, 99.0) == runtime.ENTRY_LIMIT
    assert runtime.entry_order_type("SHORT", 99.0, 100.0) == runtime.ENTRY_STOP_LIMIT


def test_geometry_rounds_stop_away_from_entry():
    entry, stop, target = runtime.round_geometry("MNQ", "LONG", 20_000.0, 19_950.1, 20_110.1)
    assert (entry, stop, target) == (20_000.0, 19_950.0, 20_110.0)
    entry, stop, target = runtime.round_geometry("MES", "SHORT", 6000.0, 6010.1, 5978.0)
    assert stop == 6010.25


def test_same_geometry_on_next_bar_is_not_resubmitted(rig):
    _bar(rig, 12, 0, [_s22()])
    _bar(rig, 12, 15, [_s22()])
    assert len(rig.acct.submits) == 1


def test_cap_full_skips_and_journals_reason(rig):
    cands = [_s22(entry=20_000.25 + i) for i in range(4)]
    _bar(rig, 12, 0, cands)
    assert len(rig.acct.submits) == 3
    skips = [e for e in _events(rig) if e["event"] == "SKIP"]
    assert [s["skip_reason"] for s in skips] == ["market_cap_full"]


def test_window_rule_end_to_end(rig):
    cands = [_s22(entry=20_000.25 + i) for i in range(3)]
    _bar(rig, 9, 45, cands)  # decision at 10:00 ET
    assert len(rig.acct.submits) == 2
    skip = [e for e in _events(rig) if e["event"] == "SKIP"][0]
    assert skip["skip_reason"] == "mnq_slot_reserved_for_4hr"


def test_four_hr_position_counts_toward_market_cap(rig):
    path = lane.four_hr_state_path(rig.base)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        "trading_date": DAY.isoformat(), "slots": {}, "pending": None, "seen": [],
        "position": {"direction": "LONG", "entry": 20_000.0, "planned_entry": 20_000.0,
                     "stop": 19_900.0, "broker_order_ids": {"entry": 1, "target": 2, "stop": 3}},
    }))
    rig.acct.net["MNQ"] = 1
    rig.acct.foreign_orders = {2, 3}
    _bar(rig, 12, 0, [_s22(entry=20_000.25 + i) for i in range(3)])
    assert len(rig.acct.submits) == 2
    assert [e["skip_reason"] for e in _events(rig) if e["event"] == "SKIP"] == ["market_cap_full"]


def test_unexplained_account_state_blocks_entry(rig):
    rig.acct.net["MES"] = 1  # someone else's position
    _bar(rig, 12, 0, [_s22()])
    assert rig.acct.submits == []
    assert _events(rig)[0]["skip_reason"] == "account_not_explained"


def test_unreadable_four_hr_state_blocks_entry(rig):
    path = lane.four_hr_state_path(rig.base)
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    _bar(rig, 12, 0, [_s22()])
    assert rig.acct.submits == []
    assert _events(rig)[0]["skip_reason"] == "four_hr_state_unreadable"


def test_stop_risk_skip_is_journaled(rig):
    _bar(rig, 12, 0, [_s22(entry=20_000.0, stop=19_899.75)])
    assert rig.acct.submits == []
    assert _events(rig)[0]["skip_reason"] == "stop_risk_exceeds_cap"


def test_fill_then_target_records_outcome_and_metrics(rig):
    _bar(rig, 12, 0, [_s22()])
    ids = rig.acct.submits and _state(rig)["orders"]
    row = next(iter(ids.values()))
    rig.acct.fill_entry(row["order_ids"]["entry"], 20_000.25)
    _bar(rig, 12, 15)
    rig.acct.fill_child(row["order_ids"]["target"], row["target"])
    _bar(rig, 12, 30)
    events = _events(rig)
    fill = [e for e in events if e["event"] == "FILL"][0]
    assert fill["concurrent_now"]["lane_positions"] == {"MES": 0, "MNQ": 1, "total": 1}
    assert fill["peaks_today"]["open_risk_usd"] >= 100.0
    outcome = [e for e in events if e["event"] == "OUTCOME"][0]
    assert outcome["exit_reason"] == "TARGET_HIT" and outcome["valid_outcome"] is True
    assert outcome["gross_pnl_usd"] == 201.0  # 2R = 100.5 pts = 402 ticks x $0.50
    assert outcome["net_pnl_usd"] == round(201.0 - lane.COMMISSION_ROUND_TRIP, 2)
    assert _state(rig)["realized_net_pnl"] == outcome["net_pnl_usd"]
    daily = json.loads((lane.lane_dir(rig.base) / f"daily_metrics_{DAY.isoformat()}.json").read_text())
    assert daily["margin_used"] == "not available"
    assert daily["peak_concurrent_positions"]["lane_positions"]["MNQ"] == 1
    assert daily["closed_trades"] == 1


def test_stop_loss_counts_toward_daily_budget(rig):
    _bar(rig, 12, 0, [_s22()])
    row = next(iter(_state(rig)["orders"].values()))
    rig.acct.fill_entry(row["order_ids"]["entry"], 20_000.25)
    rig.acct.fill_child(row["order_ids"]["stop"], 19_950.0)
    _bar(rig, 12, 15)
    # 50.25 pts = 201 ticks x $0.50 = $100.50, plus commission.
    assert _state(rig)["realized_net_pnl"] == round(-100.50 - lane.COMMISSION_ROUND_TRIP, 2)


def test_eod_cancels_resting_and_closes_only_own_positions(rig):
    _bar(rig, 12, 0, [_s22(), _s22(entry=20_001.25)])
    orders = list(_state(rig)["orders"].values())
    rig.acct.fill_entry(orders[0]["order_ids"]["entry"], 20_000.25)
    rig.acct.close_price = 20_010.0
    _bar(rig, 15, 40, tf=5)  # ends 15:45 ET
    st = _state(rig)
    statuses = sorted(r["status"] for r in st["orders"].values())
    assert statuses == [lane.CANCELLED, lane.CLOSED]
    assert rig.acct.closes == [("MNQ", "LONG")]  # one 1-lot close, never a liquidation
    assert rig.acct.net["MNQ"] == 0
    reasons = {e.get("exit_reason") or e.get("reason") for e in _events(rig)
               if e["event"] in {"OUTCOME", "NO_FILL"}}
    assert reasons == {"EOD_CLOSE", "EOD_UNFILLED"}


def _filled_lane_long(rig):
    _bar(rig, 12, 0, [_s22()])
    row = next(iter(_state(rig)["orders"].values()))
    rig.acct.fill_entry(row["order_ids"]["entry"], 20_000.25)
    return row


def _row(rig):
    return next(iter(_state(rig)["orders"].values()))


def test_eod_close_that_cannot_be_sent_keeps_the_bracket_and_retries(rig):
    row = _filled_lane_long(rig)
    ids = row["order_ids"]
    rig.acct.preflight_refusal = "TRADOVATE_AUTH_FAILED"
    _bar(rig, 15, 40, tf=5)
    # Nothing was cancelled: the stop and target are still working.
    assert _row(rig)["status"] == lane.OPEN
    assert rig.acct.cancels == [] and rig.acct.closes == []
    assert rig.acct.orders[ids["stop"]]["status"] == "working"
    assert rig.acct.orders[ids["target"]]["status"] == "working"
    assert "CLOSE_DEFERRED" in [e["event"] for e in _events(rig)]
    _bar(rig, 15, 45, tf=5)
    assert sum("not closed yet" in a for a in rig.alerts) == 1  # one alert per trade
    rig.acct.preflight_refusal = None
    rig.acct.close_price = 20_010.0
    _bar(rig, 15, 50, tf=5)
    assert _row(rig)["status"] == lane.CLOSED and _row(rig)["exit_reason"] == "EOD_CLOSE"
    assert rig.acct.net["MNQ"] == 0


def test_refused_close_puts_the_stop_back_then_closes_next_bar(rig):
    row = _filled_lane_long(rig)
    old = dict(row["order_ids"])
    rig.acct.close_result = {"status": "refused", "reason": "rejected:risk"}
    _bar(rig, 15, 40, tf=5)
    after = _row(rig)
    assert after["status"] == lane.OPEN
    new_stop = after["order_ids"]["stop"]
    assert new_stop not in (old["stop"], old["target"]) and after["order_ids"]["target"] is None
    assert rig.acct.restored_stops == [("MNQ", "LONG", 19_950.0, row["client_order_id"] + "-rs1")]
    assert rig.acct.orders[new_stop]["status"] == "working"
    assert "CLOSE_REFUSED_STOP_RESTORED" in [e["event"] for e in _events(rig)]
    assert any("put the trade's stop back at 19950.0" in a for a in rig.alerts)
    # The restored stop is the lane's own: the account is still explained.
    net, working = FakeAdapter(rig.acct).account_state()
    assert runtime.account_explained(net, working, own=runtime._own_snapshot(_state(rig)),
                                     four_hr_net={}, four_hr_ids=set())[0] is True
    rig.acct.close_result = None
    rig.acct.close_price = 20_010.0
    _bar(rig, 15, 45, tf=5)
    assert _row(rig)["status"] == lane.CLOSED
    assert rig.acct.cancels[-1] == new_stop and rig.acct.net["MNQ"] == 0


def test_refused_close_with_stop_not_restored_needs_a_manual_check(rig):
    _filled_lane_long(rig)
    rig.acct.close_result = {"status": "refused", "reason": "rejected:risk"}
    rig.acct.stop_result = {"status": "refused", "reason": "rejected:price"}
    _bar(rig, 15, 40, tf=5)
    after = _row(rig)
    assert after["status"] == lane.RECONCILE_REQUIRED
    assert "stop_not_restored" in after["reconcile_reason"]
    assert any("manual check" in a for a in rig.alerts)


def test_lane_waits_for_four_hr_lock_at_most_once_per_bar(rig, monkeypatch):
    calls = []

    def busy(base):
        calls.append(base)
        raise runtime.LockBusy("held")

    monkeypatch.setattr(runtime, "_four_hr_lock", busy)
    _bar(rig, 12, 0, [_s22(), _s22(entry=20_001.25), _s22(entry=20_002.25),
                      _s22(entry=20_003.25)])
    assert len(calls) == 1 and rig.acct.submits == []
    skips = [e for e in _events(rig) if e["event"] == "SKIP"]
    assert [e["skip_reason"] for e in skips] == ["four_hr_lock_busy"] * 4


def test_ambiguous_submit_blocks_further_lane_entries(rig):
    rig.acct.submit_result = {"result": "AMBIGUOUS", "reason": "TRADOVATE_ORDER_ERROR"}
    _bar(rig, 12, 0, [_s22()])
    rig.acct.submit_result = None
    _bar(rig, 12, 15, [_s22(entry=20_005.0)])
    assert len(rig.acct.submits) == 1
    assert _events(rig)[-1]["skip_reason"] == "lane_submission_unresolved"
    assert any("manual check" in a for a in rig.alerts)


def test_disabled_lane_still_manages_open_orders(rig, monkeypatch):
    _bar(rig, 12, 0, [_s22()])
    row = next(iter(_state(rig)["orders"].values()))
    rig.acct.fill_entry(row["order_ids"]["entry"], 20_000.25)
    rig.acct.fill_child(row["order_ids"]["stop"], 19_950.0)
    off = _env(**{lane.ENABLED_ENV: "false"})
    _bar(rig, 12, 15, [_s22(entry=20_003.0)], env=off)
    assert _state(rig)["closed_trades"] == 1
    assert len(rig.acct.submits) == 1
    assert _events(rig)[-1]["skip_reason"] == "lane_disabled"


def test_config_error_journals_skip_without_broker(rig):
    bad = _env(LIVE_TRADING_ENABLED="true")
    lane.save_state(rig.base, lane.empty_state(DAY))
    called = []
    runtime.process_bar(
        cfg=rig.cfg, log_dir=rig.base, instrument="MNQ", bar_ts=_utc(12, 0).isoformat(),
        bar_close=20_000.0, timeframe_minutes=15, shadow_candidates=[_s22()],
        broker_factory=lambda: called.append(1), now=_utc(12, 16), env=bad,
    )
    assert called == []
    skip = _events(rig)[0]
    assert skip["skip_reason"] == "lane_config_error"
    assert "live_trading_enabled_not_false" in skip["detail"]["errors"]


def test_stale_signal_is_not_placed(rig):
    start = _utc(12, 0)
    runtime.process_bar(
        cfg=rig.cfg, log_dir=rig.base, instrument="MNQ", bar_ts=start.isoformat(),
        bar_close=20_000.0, timeframe_minutes=15, shadow_candidates=[_s22()],
        broker_factory=lambda: rig.acct, now=start + timedelta(minutes=40),
    )
    assert rig.acct.submits == []
    assert _events(rig)[0]["skip_reason"] == "stale_signal"


def test_evidence_is_isolated_from_four_hr_shadow_and_paper(rig):
    _bar(rig, 12, 0, [_s22()])
    files = {p.relative_to(rig.base).as_posix() for p in rig.base.rglob("*") if p.is_file()}
    assert files and all(f.startswith("two_setup_demo/") for f in files)
    assert not (rig.base / "hypothetical_ledger").exists()
    assert not (rig.base / "tradovate_demo_evidence").exists()


def test_malformed_lane_state_raises(rig):
    path = lane.state_path(rig.base)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"version": 1, "lane": lane.LANE_ID, "orders": "x"}))
    with pytest.raises(lane.LaneStateError):
        _bar(rig, 12, 0, [_s22()])


# ─────────────────────────────── 4HR coexistence ────────────────────────────


class _GateBroker:
    is_live = False

    def __init__(self, positions, orders):
        self.positions, self.orders = positions, orders
        self.config = SimpleNamespace(env="demo")

    def _get(self, path):
        return list(self.positions if path == "/position/list" else self.orders)

    def _contract_id_to_name(self, cid):
        return {7: "MNQ", 8: "MES"}.get(cid)


def _lane_state_with(base, *, direction="LONG", status=lane.OPEN, market="MNQ"):
    st = lane.empty_state(DAY)
    st["orders"]["k"] = {
        "candidate_key": "k", "strategy": "ema_pullback_trend", "setup": "ema_pullback_trend",
        "market": market, "direction": direction, "entry": 20_000.0, "stop": 19_950.0,
        "target": 20_110.0, "risk_usd": 100.0, "status": status, "client_order_id": "t2-x",
        "order_ids": {"entry": 501, "target": 502, "stop": 503},
    }
    lane.save_state(base, st)


def test_four_hr_gate_tolerates_exactly_the_lane_position(tmp_path):
    _lane_state_with(tmp_path)
    broker = _GateBroker([{"netPos": 1, "contractId": 7}],
                         [{"id": 502, "ordStatus": "Working"}, {"id": 503, "ordStatus": "Working"}])
    assert runtime.four_hr_entry_gate(broker, tmp_path, "LONG")[0] is True
    assert runtime.four_hr_entry_gate(broker, tmp_path, "SHORT", allow_yield=False) == (
        False, "two_setup_opposite_direction_open")
    foreign = _GateBroker([{"netPos": 1, "contractId": 7}],
                          [{"id": 502, "ordStatus": "Working"}, {"id": 999, "ordStatus": "Working"}])
    assert runtime.four_hr_entry_gate(foreign, tmp_path, "LONG")[0] is False
    extra = _GateBroker([{"netPos": 2, "contractId": 7}], [])
    assert runtime.four_hr_entry_gate(extra, tmp_path, "LONG")[0] is False


def test_four_hr_gate_tolerates_an_unpolled_resting_fill(tmp_path):
    """A resting lane entry that filled since the lane's last poll must not
    block 4HR; a resting lane entry the other way still must."""
    _lane_state_with(tmp_path, status=lane.RESTING)
    unpolled_fill = _GateBroker([{"netPos": 1, "contractId": 7}],
                                [{"id": 502, "ordStatus": "Working"}, {"id": 503, "ordStatus": "Working"}])
    assert runtime.four_hr_entry_gate(unpolled_fill, tmp_path, "LONG")[0] is True
    still_resting = _GateBroker([], [{"id": 501, "ordStatus": "Working"}])
    assert runtime.four_hr_entry_gate(still_resting, tmp_path, "LONG")[0] is True
    assert runtime.four_hr_entry_gate(still_resting, tmp_path, "SHORT", allow_yield=False) == (
        False, "two_setup_opposite_direction_open")
    too_many = _GateBroker([{"netPos": 2, "contractId": 7}], [])
    assert runtime.four_hr_entry_gate(too_many, tmp_path, "LONG")[0] is False


def test_four_hr_gate_blocks_on_unresolved_lane_submission(tmp_path):
    _lane_state_with(tmp_path, status=lane.RECONCILE_REQUIRED)
    broker = _GateBroker([], [])
    assert runtime.four_hr_entry_gate(broker, tmp_path, "LONG") == (
        False, "two_setup_submission_unresolved")


def test_four_hr_core_gate_unchanged_without_lane_state(tmp_path):
    from context import wide_stop_demo_runtime_core as core

    isolated = tmp_path / core._ISOLATED_DEMO_SUBDIR
    busy = _GateBroker([{"netPos": 1, "contractId": 7}], [])
    assert core._account_entry_gate(busy, log_dir=isolated, direction="LONG") == (
        False, "broker_account_not_flat")
    assert core._account_entry_gate(busy) == (False, "broker_account_not_flat")
    # With lane state, the same account is explained by the lane's MNQ long.
    _lane_state_with(tmp_path)
    explained = _GateBroker([{"netPos": 1, "contractId": 7}],
                            [{"id": 502, "ordStatus": "Working"}, {"id": 503, "ordStatus": "Working"}])
    assert core._account_entry_gate(explained, log_dir=isolated, direction="LONG")[0] is True
    # Outside the isolated layout the lane is never consulted.
    assert core._account_entry_gate(explained, log_dir=tmp_path, direction="LONG") == (
        False, "broker_account_not_flat")


# ───────────────────── 4HR priority: the lane steps aside ───────────────────


def _lane_mnq(rig, *, direction="LONG", fill=True, poll=True):
    stop = 19_950.0 if direction == "LONG" else 20_050.0
    _bar(rig, 12, 0, [_s22(direction=direction, stop=stop)])
    row = next(iter(_state(rig)["orders"].values()))
    if fill:
        rig.acct.fill_entry(row["order_ids"]["entry"], row["entry"])
        if poll:
            _bar(rig, 12, 15)
            assert next(iter(_state(rig)["orders"].values()))["status"] == lane.OPEN
    return row


def _gate(rig, direction="SHORT", **kw):
    return runtime.four_hr_entry_gate(rig.acct, rig.base, direction, cfg=rig.cfg,
                                      lane_broker_factory=lambda: rig.acct, env=_env(), **kw)


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr(runtime, "_sleep", lambda s: None)


def test_four_hr_short_makes_open_lane_long_close_first(rig, no_sleep):
    row = _lane_mnq(rig)
    rig.acct.close_price = 20_010.0
    assert _gate(rig, "SHORT") == (True, "broker_account_explained_after_two_setup_yield")
    ids = row["order_ids"]
    # Its own stop + target are cancelled, then ONE 1-lot close: account flat on MNQ.
    assert {ids["target"], ids["stop"]} <= set(rig.acct.cancels)
    assert rig.acct.closes == [("MNQ", "LONG")]
    assert rig.acct.net["MNQ"] == 0
    after = next(iter(_state(rig)["orders"].values()))
    assert after["status"] == lane.CLOSED
    assert after["exit_reason"] == runtime.YIELD_REASON
    assert after["valid_outcome"] is False  # not a normal win/loss
    events = _events(rig)
    outcome = [e for e in events if e["event"] == "OUTCOME"][-1]
    assert outcome["exit_reason"] == runtime.YIELD_REASON and outcome["valid_outcome"] is False
    yielded = [e for e in events if e["event"] == runtime.YIELD_REASON]
    assert yielded and yielded[-1]["four_hr_direction"] == "SHORT"
    assert yielded[-1]["evidence_class"] == lane.EVIDENCE_CLASS
    # Realized P&L still counts toward the lane's own daily loss budget.
    assert _state(rig)["realized_net_pnl"] == outcome["net_pnl_usd"]
    alert = rig.alerts[-1]
    assert "stepped aside for 4HR" in alert and "Buy 1 MNQ" in alert
    assert "LONG" not in alert and "SHORT" not in alert


def test_four_hr_cancels_resting_lane_entry_without_a_market_close(rig, no_sleep):
    _lane_mnq(rig, fill=False)
    assert _gate(rig, "SHORT")[0] is True
    after = next(iter(_state(rig)["orders"].values()))
    assert after["status"] == lane.CANCELLED
    assert after["cancel_reason"] == runtime.YIELD_REASON
    assert rig.acct.closes == []
    assert [e["reason"] for e in _events(rig) if e["event"] == "NO_FILL"] == [runtime.YIELD_REASON]


def test_four_hr_closes_a_resting_entry_that_filled_since_the_last_poll(rig, no_sleep):
    _lane_mnq(rig, poll=False)
    rig.acct.close_price = 19_990.0
    assert _gate(rig, "SHORT")[0] is True
    assert rig.acct.closes == [("MNQ", "LONG")]
    after = next(iter(_state(rig)["orders"].values()))
    assert after["status"] == lane.CLOSED and after["exit_reason"] == runtime.YIELD_REASON
    assert [e["event"] for e in _events(rig)].count("FILL") == 1


def test_lane_stop_already_hit_is_recorded_as_stop_not_as_yield(rig, no_sleep):
    row = _lane_mnq(rig)
    rig.acct.fill_child(row["order_ids"]["stop"], 19_950.0)  # not yet polled by the lane
    assert _gate(rig, "SHORT")[0] is True
    after = next(iter(_state(rig)["orders"].values()))
    assert after["exit_reason"] == "STOP_HIT" and after["valid_outcome"] is True
    assert rig.acct.closes == []


def test_unconfirmed_close_blocks_four_hr_and_asks_for_a_manual_check(rig, no_sleep, monkeypatch):
    _lane_mnq(rig)
    monkeypatch.setattr(FakeAdapter, "close_at_market",
                        lambda self, **kw: {"status": "unknown", "reason": "close_fill_unconfirmed"})
    assert _gate(rig, "SHORT") == (False, "two_setup_yield_unconfirmed")
    after = next(iter(_state(rig)["orders"].values()))
    assert after["status"] == lane.RECONCILE_REQUIRED
    assert any("manual check" in a for a in rig.alerts)
    # Still unresolved on the next 4HR attempt: blocked, nothing else sent.
    assert _gate(rig, "SHORT") == (False, "two_setup_submission_unresolved")


def test_step_aside_that_cannot_send_its_close_keeps_the_stop_and_blocks_four_hr(rig, no_sleep):
    row = _lane_mnq(rig)
    rig.acct.preflight_refusal = "CONTRACT_IDENTITY_UNRESOLVED"
    assert _gate(rig, "SHORT") == (False, "two_setup_yield_unconfirmed")
    after = _row(rig)
    assert after["status"] == lane.OPEN and rig.acct.cancels == []
    assert rig.acct.orders[row["order_ids"]["stop"]]["status"] == "working"
    assert any("its stop is still working" in a for a in rig.alerts)
    # Not a manual-check state: the next 4HR attempt steps aside normally.
    rig.acct.preflight_refusal = None
    rig.acct.close_price = 20_010.0
    assert _gate(rig, "SHORT") == (True, "broker_account_explained_after_two_setup_yield")
    assert _row(rig)["status"] == lane.CLOSED


def test_account_not_flat_after_step_aside_still_blocks_four_hr(rig, no_sleep):
    _lane_mnq(rig)
    rig.acct.close_price = 20_010.0
    rig.acct.foreign_orders = {999}
    ok, why = _gate(rig, "SHORT")
    assert ok is False and why.startswith("two_setup_yield_account_unconfirmed:")


def test_same_direction_and_other_market_are_left_alone(rig, no_sleep):
    _lane_mnq(rig)
    assert _gate(rig, "LONG") == (True, "broker_account_explained_by_two_setup_lane")
    assert rig.acct.closes == []
    assert next(iter(_state(rig)["orders"].values()))["status"] == lane.OPEN


def test_mes_position_is_never_closed_for_four_hr(rig, no_sleep):
    _bar(rig, 12, 0, [_s22(entry=6_000.25, stop=5_990.0, direction="LONG")], market="MES",
         close=6_000.0)
    row = next(iter(_state(rig)["orders"].values()))
    rig.acct.fill_entry(row["order_ids"]["entry"], 6_000.25)
    assert _gate(rig, "SHORT") == (True, "broker_account_explained_by_two_setup_lane")
    assert rig.acct.closes == []


def test_no_step_aside_when_four_hr_would_be_refused_anyway(rig, no_sleep):
    _lane_mnq(rig)
    assert _gate(rig, "SHORT", allow_yield=False) == (False, "two_setup_opposite_direction_open")
    assert rig.acct.closes == [] and rig.acct.cancels == []


def test_four_hr_gate_gives_up_when_lane_lock_is_held(tmp_path, monkeypatch):
    _lane_state_with(tmp_path)
    monkeypatch.setattr(runtime, "FOUR_HR_WAITS_FOR_LANE_SECONDS", 0.2)
    broker = _GateBroker([{"netPos": 1, "contractId": 7}],
                         [{"id": 502, "ordStatus": "Working"}, {"id": 503, "ordStatus": "Working"}])
    with runtime._lane_lock(tmp_path):
        assert runtime.four_hr_entry_gate(broker, tmp_path, "LONG") == (False, "two_setup_lane_busy")
    assert runtime.four_hr_entry_gate(broker, tmp_path, "LONG")[0] is True


def test_lane_gives_up_its_entry_when_four_hr_holds_the_collector_lock(rig, monkeypatch):
    import fcntl

    from context import wide_stop_forward_collector as collector
    from context import wide_stop_ledger_paper as ledger
    from context.wide_stop_demo_runtime import isolated_log_dir

    isolated = isolated_log_dir(rig.base)
    (isolated / ledger.JOURNAL_ROOT).mkdir(parents=True)
    monkeypatch.setattr(runtime, "LANE_WAITS_FOR_4HR_SECONDS", 0.2)
    # Hold ONLY the file lock the collector uses (pins the path, not just the
    # in-process lock).
    path = isolated / collector.contract.JOURNAL_ROOT / ".forward_collector.lock"
    with path.open("a") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            _bar(rig, 12, 0, [_s22()])
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    assert rig.acct.submits == []
    assert _events(rig)[-1]["skip_reason"] == "four_hr_lock_busy"
    _bar(rig, 12, 15, [_s22(entry=20_003.0)])
    assert len(rig.acct.submits) == 1
    # And the collector's own context manager is honoured (in-process lock too).
    with collector._collector_lock(isolated):
        _bar(rig, 12, 30, [_s22(entry=20_006.0)])
    assert len(rig.acct.submits) == 1


def test_four_hr_core_asks_lane_to_step_aside_only_when_its_slot_is_free(tmp_path, monkeypatch):
    from context import wide_stop_demo_state as demo_state
    import context.wide_stop_demo_runtime as demo
    from tests import test_wide_stop_demo_runtime as fourhr

    fourhr._demo_env(monkeypatch)
    fourhr._patch_candidate(monkeypatch, fourhr.FOUR_HR)
    seen = []

    def fake_gate(broker, base, direction, **kw):
        seen.append((Path(base), direction, kw.get("allow_yield"), kw.get("cfg") is not None))
        return False, "test_gate"

    monkeypatch.setattr(runtime, "four_hr_entry_gate", fake_gate)
    for name, slots_full in (("free", False), ("full", True)):
        base = tmp_path / name
        lane.save_state(base, lane.empty_state(DAY))
        if slots_full:
            root = fourhr._root(base)
            st = demo_state.load_state(root, fourhr.DAY)
            for i in range(demo_state.MAX_FILLS_PER_DAY):
                demo_state.reserve_slot(st, f"c-{i}", fourhr.FOUR_HR)
                demo_state.confirm_slot(st, f"c-{i}", fourhr.FOUR_HR)
            demo_state.save_state(root, st)
        broker = fourhr._FakeBroker()
        demo.process_demo_five_min_bar(
            payload=fourhr._payload(), cfg=fourhr._cfg(), bars_5m=[], log_dir=base,
            for_date=fourhr.DAY, broker_factory=lambda: broker,
        )
        assert broker.execute_calls == 0
    # Slots full: 4HR is refused BEFORE the account gate, so the lane is never
    # asked to step aside for an entry that cannot happen.
    assert seen == [(tmp_path / "free", "LONG", True, True)]


class _ResolveBroker(_GateBroker):
    def __init__(self, statuses, fills):
        super().__init__([], [])
        self.statuses, self.fills = statuses, fills
        self.resolve_calls = 0

    def _get(self, path):
        if path.startswith("/order/item?id="):
            return {"ordStatus": self.statuses.get(int(path.split("=")[1]), "")}
        return []

    def _entry_fill_price(self, oid, market):
        return self.fills.get(oid)

    def resolve_position(self):
        self.resolve_calls += 1
        return None


def _four_hr_position():
    return {"instrument": "MNQ", "direction": "LONG", "entry": 20_000.0, "planned_entry": 20_000.0,
            "stop": 19_900.0, "target": 20_150.0, "contracts": 1, "strategy": "strat_4hr_retrigger",
            "broker_order_ids": {"entry": 11, "target": 12, "stop": 13}}


def test_four_hr_child_id_resolution():
    broker = _ResolveBroker({12: "Filled", 13: "Canceled"}, {12: 20_150.0})
    fill = runtime.resolve_four_hr_by_child_ids(broker, _four_hr_position())
    assert (fill.exit_reason, fill.exit_price, fill.pnl_dollars) == ("TARGET_HIT", 20_150.0, 300.0)
    open_broker = _ResolveBroker({12: "Working", 13: "Working"}, {})
    assert runtime.resolve_four_hr_by_child_ids(open_broker, _four_hr_position()) is None
    assert open_broker.resolve_calls == 0
    recovered = dict(_four_hr_position(), broker_order_ids=None)
    assert runtime.resolve_four_hr_by_child_ids(open_broker, recovered) is None
    assert open_broker.resolve_calls == 1  # falls back to the original resolver


def test_four_hr_resolver_switches_only_when_lane_touched_mnq(tmp_path, monkeypatch):
    from context import wide_stop_demo_runtime_core as core
    from context import wide_stop_forward_collector as collector

    isolated = tmp_path / core._ISOLATED_DEMO_SUBDIR
    monkeypatch.setattr(collector, "_journal", lambda *a, **k: None)
    monkeypatch.setattr(core, "_record_outcome", lambda **kw: {"exit_reason": kw["fill"].exit_reason})
    payload = SimpleNamespace(timestamp=_utc(12, 0).isoformat())

    def run(broker):
        state = {"position": _four_hr_position()}
        return core._resolve_position(cfg=None, log_dir=isolated, for_date=DAY, state=state,
                                      payload=payload, broker_factory=lambda: broker)

    monkeypatch.setattr(core.demo_state, "save_state", lambda *a, **k: None)
    plain = _ResolveBroker({12: "Filled"}, {12: 20_150.0})
    assert run(plain) is None and plain.resolve_calls == 1  # original path
    _lane_state_with(tmp_path, market="MES")
    mes_only = _ResolveBroker({12: "Filled"}, {12: 20_150.0})
    assert run(mes_only) is None and mes_only.resolve_calls == 1
    _lane_state_with(tmp_path, market="MNQ")
    shared = _ResolveBroker({12: "Filled"}, {12: 20_150.0})
    assert run(shared) == {"exit_reason": "TARGET_HIT"} and shared.resolve_calls == 0


# ─────────────────────────────── real adapter ───────────────────────────────


def _real_broker(monkeypatch, tmp_path, posts):
    from execution.order_submission_store import OrderSubmissionStore
    from execution.tradovate_broker import TradovateBroker, TradovateConfig
    from tests.contract_stub import bind_exact_contract

    broker = TradovateBroker(config=TradovateConfig(expected_account_id=555))
    broker._account_id = 555
    broker._submission_store = OrderSubmissionStore(tmp_path / "lane_store")
    monkeypatch.setattr(broker, "_authenticate", lambda: True)
    monkeypatch.setattr(broker, "_verify_account_for_order", lambda: None)
    monkeypatch.setattr(broker, "_find_contract_id", bind_exact_contract(broker, 4242))
    monkeypatch.setattr("execution.tradovate_supervisor.tradovate_order_ready", lambda *a, **k: True)

    def _post(path, body, **kw):
        posts.append((path, body))
        n = len(posts)
        return {"orderId": 1000 + n, "oso1Id": 2000 + n, "oso2Id": 3000 + n}

    monkeypatch.setattr(broker, "_post", _post)
    return broker


def test_real_adapter_sends_one_lot_resting_oso_and_never_blocks_next(monkeypatch, tmp_path):
    monkeypatch.setenv("MAX_CONTRACTS_HARD_CAP", "1")
    posts: list = []
    broker = _real_broker(monkeypatch, tmp_path, posts)
    adapter = runtime.TradovateLaneAdapter(broker)
    res = adapter.submit_resting_bracket(
        market="MNQ", direction="LONG", entry=20_000.25, stop=19_950.0, target=20_100.75,
        entry_order_type=runtime.ENTRY_STOP_LIMIT, client_order_id="t2-a", strategy="s",
    )
    assert res["result"] == "RESTING", res
    path, body = posts[0]
    assert path == "/order/placeOSO"
    assert body["orderQty"] == 1 and body["action"] == "Buy"
    assert (body["orderType"], body["stopPrice"], body["price"]) == ("StopLimit", 20_000.25, 20_000.25)
    assert body["timeInForce"] == "Day"
    assert body["bracket1"]["orderType"] == "Limit" and body["bracket1"]["timeInForce"] == "GTC"
    assert body["bracket2"]["orderType"] == "Stop" and body["bracket2"]["stopPrice"] == 19_950.0
    # The resting order is tracked as OPEN in the lane's own store: not blocking.
    assert broker._submission_store.entry_block() is None
    res2 = adapter.submit_resting_bracket(
        market="MES", direction="SHORT", entry=6000.0, stop=6010.0, target=5980.0,
        entry_order_type=runtime.ENTRY_LIMIT, client_order_id="t2-b", strategy="s",
    )
    assert res2["result"] == "RESTING"
    assert posts[1][1]["orderType"] == "Limit" and posts[1][1]["action"] == "Sell"


def test_real_adapter_refuses_without_hard_cap_and_live(monkeypatch, tmp_path):
    from execution.tradovate_broker import TradovateBroker, TradovateConfig

    posts: list = []
    broker = _real_broker(monkeypatch, tmp_path, posts)
    monkeypatch.setenv("MAX_CONTRACTS_HARD_CAP", "0")
    res = runtime.TradovateLaneAdapter(broker).submit_resting_bracket(
        market="MNQ", direction="LONG", entry=20_000.25, stop=19_950.0, target=20_100.75,
        entry_order_type=runtime.ENTRY_LIMIT, client_order_id="t2-c", strategy="s",
    )
    assert res == {"result": "REFUSED", "reason": "MAX_CONTRACTS_HARD_CAP"} and posts == []
    with pytest.raises(ValueError):
        runtime.TradovateLaneAdapter(TradovateBroker(config=TradovateConfig(env="live")))


def test_real_adapter_close_is_one_lot_market_on_the_pinned_account(monkeypatch, tmp_path):
    posts: list = []
    broker = _real_broker(monkeypatch, tmp_path, posts)
    monkeypatch.setattr(broker, "_entry_fill_price", lambda oid, market: 20_010.0)
    adapter = runtime.TradovateLaneAdapter(broker)
    assert adapter.close_preflight("MNQ") is None
    res = adapter.close_at_market(market="MNQ", direction="LONG", client_order_id="t2-a-x")
    assert res == {"status": "filled", "order_id": 1001, "fill_price": 20_010.0}
    path, body = posts[0]
    assert path == "/order/placeorder"
    assert (body["action"], body["orderQty"], body["orderType"]) == ("Sell", 1, "Market")
    assert body["accountId"] == 555


@pytest.mark.parametrize("breakage, reason", [
    ("account_block", "ACCOUNT_MISMATCH"),
    ("account_unresolved", "ACCOUNT_UNRESOLVED"),
    ("not_ready", "BROKER_NOT_READY"),
    ("auth", "TRADOVATE_AUTH_FAILED"),
])
def test_real_adapter_exit_orders_take_the_entry_account_checks(monkeypatch, tmp_path, breakage,
                                                               reason):
    posts: list = []
    broker = _real_broker(monkeypatch, tmp_path, posts)
    if breakage == "account_block":
        monkeypatch.setattr(broker, "_verify_account_for_order", lambda: "ACCOUNT_MISMATCH")
    elif breakage == "account_unresolved":
        broker._account_id = None
    elif breakage == "not_ready":
        monkeypatch.setattr("execution.tradovate_supervisor.tradovate_order_ready",
                            lambda *a, **k: False)
    else:
        monkeypatch.setattr(broker, "_authenticate", lambda: False)
    adapter = runtime.TradovateLaneAdapter(broker)
    assert adapter.close_preflight("MNQ") == reason
    assert adapter.close_at_market(market="MNQ", direction="LONG", client_order_id="c") == {
        "status": "refused", "reason": reason}
    assert adapter.place_protective_stop(market="MNQ", direction="LONG", stop=19_950.0,
                                         client_order_id="c-rs1") == {
        "status": "refused", "reason": reason}
    assert posts == []


def test_real_adapter_close_rejection_is_refused_and_no_fill_is_unknown(monkeypatch, tmp_path):
    posts: list = []
    broker = _real_broker(monkeypatch, tmp_path, posts)
    adapter = runtime.TradovateLaneAdapter(broker)
    monkeypatch.setattr(broker, "_post", lambda p, b, **k: {"failureReason": "RiskCheck",
                                                            "failureText": "no"})
    assert adapter.close_at_market(market="MNQ", direction="SHORT",
                                   client_order_id="c")["status"] == "refused"
    monkeypatch.setattr(broker, "_post", lambda p, b, **k: {"orderId": 77})
    monkeypatch.setattr(broker, "_entry_fill_price", lambda oid, market: None)
    assert adapter.close_at_market(market="MNQ", direction="SHORT", client_order_id="c") == {
        "status": "unknown", "reason": "close_fill_unconfirmed", "order_id": 77}

    def boom(p, b, **k):
        raise TimeoutError("x")

    monkeypatch.setattr(broker, "_post", boom)
    assert adapter.close_at_market(market="MNQ", direction="SHORT",
                                   client_order_id="c")["status"] == "unknown"


def test_real_adapter_restored_stop_is_gtc_and_confirmed_working(monkeypatch, tmp_path):
    posts: list = []
    broker = _real_broker(monkeypatch, tmp_path, posts)
    adapter = runtime.TradovateLaneAdapter(broker)
    monkeypatch.setattr(broker, "_get", lambda path: {"ordStatus": "Working"})
    res = adapter.place_protective_stop(market="MNQ", direction="SHORT", stop=20_050.0,
                                        client_order_id="t2-a-rs1")
    assert res == {"status": "working", "order_id": 1001}
    path, body = posts[0]
    assert path == "/order/placeorder"
    assert (body["action"], body["orderQty"], body["orderType"]) == ("Buy", 1, "Stop")
    assert (body["stopPrice"], body["timeInForce"], body["accountId"]) == (20_050.0, "GTC", 555)
    monkeypatch.setattr(broker, "_get", lambda path: {"ordStatus": "Rejected"})
    assert adapter.place_protective_stop(market="MNQ", direction="SHORT", stop=20_050.0,
                                         client_order_id="t2-a-rs2")["status"] == "unknown"


def test_real_adapter_cancel_confirmed_reports_each_id(monkeypatch, tmp_path):
    broker = _real_broker(monkeypatch, tmp_path, [])
    cancelled: list = []
    monkeypatch.setattr(broker, "_cancel_oso", lambda *ids: cancelled.extend(ids))
    monkeypatch.setattr(broker, "_cancel_confirmed", lambda oid: oid == 1)
    statuses = {2: "Filled", 3: "Working"}
    monkeypatch.setattr(broker, "_get",
                        lambda path: {"ordStatus": statuses.get(int(path.split("=")[1]), "")})
    out = runtime.TradovateLaneAdapter(broker).cancel_confirmed(1, None, 2, 3)
    assert cancelled == [1, 2, 3]
    assert out == {1: "dead", 2: "filled", 3: "unconfirmed"}


def test_lane_store_is_separate_from_shared_store(monkeypatch, tmp_path):
    from execution.order_submission_store import default_submission_dir

    monkeypatch.setenv("TRADOVATE_ENV", "demo")
    monkeypatch.setenv("TRADOVATE_EXPECTED_ACCOUNT_ID", "555")
    broker = runtime._broker_factory(tmp_path)
    assert broker._submission_store.directory == lane.lane_dir(tmp_path) / "order_submissions"
    assert broker._submission_store.directory != default_submission_dir()


# ─────────────────────────────── hooks ──────────────────────────────────────


def _five_min_payload(ticker, ts):
    return SimpleNamespace(ticker=ticker, timestamp=ts, timeframe="5m", open=1.0, high=1.0,
                           low=1.0, close=1.0, volume=1)


def test_five_min_hook_is_inert_without_lane_state(tmp_path, monkeypatch):
    from context import five_min_feed

    calls = []
    monkeypatch.setattr(runtime, "process_bar", lambda **kw: calls.append(kw))
    five_min_feed.record_five_min(_five_min_payload("MES1!", _utc(12, 0).isoformat()), str(tmp_path))
    assert calls == []
    assert not lane.lane_dir(tmp_path).exists()


def test_five_min_hook_manages_without_admitting(tmp_path, monkeypatch):
    from context import five_min_feed

    lane.save_state(tmp_path, lane.empty_state(DAY))
    calls = []
    monkeypatch.setattr(runtime, "process_bar", lambda **kw: calls.append(kw))
    monkeypatch.setattr("config.settings.load_config", lambda *a, **k: SimpleNamespace())
    five_min_feed.record_five_min(_five_min_payload("MES1!", _utc(12, 0).isoformat()), str(tmp_path))
    assert len(calls) == 1
    assert calls[0]["shadow_candidates"] is None and calls[0]["instrument"] == "MES"
    assert calls[0]["timeframe_minutes"] == 5


def test_eod_script_runs_lane_before_four_hr(monkeypatch):
    import scripts.wide_stop_demo_eod_fallback as script

    order = []
    monkeypatch.setattr(script, "load_config", lambda: SimpleNamespace(log_dir="/nonexistent"))
    monkeypatch.setattr(runtime, "run_eod", lambda **kw: order.append("two_setup") or {"ok": True})
    monkeypatch.setattr(script, "run_demo_eod_fallback",
                        lambda **kw: order.append("4hr") or {"ok": True})
    assert script.main() == 0
    assert order == ["two_setup", "4hr"]


def _runner_alert(ts):
    from webhook.payload import AlertPayload

    return AlertPayload(
        ticker="MNQ1!", timestamp=ts, timeframe="15",
        open=24010.0, high=24060.0, low=24005.0, close=24050.0,
        volume=4200, avg_volume=3800, vwap=23995.0,
        orb_high=23998.0, orb_low=23962.0, orb_status="above",
        market_condition="RANGE_BOUND", trend_direction="UP", trend_strength="MODERATE",
        previous_day_high=24020.0, previous_day_low=23940.0, previous_day_close=23975.0,
    )


def test_runner_hook_is_inert_when_lane_disabled(config, tmp_path, monkeypatch):
    from dataclasses import replace

    from webhook.runner import process_alert

    monkeypatch.delenv(lane.ENABLED_ENV, raising=False)
    cfg = replace(config, paper_mode=True, allowed_sessions=["asian", "london", "new_york"],
                  disabled_sessions=[])
    result = process_alert(_runner_alert("2026-11-17T17:00:00+00:00"), config=cfg,
                           log_dir=str(tmp_path), for_date=None)
    assert "two_setup_demo_lane" not in result
    assert not lane.lane_dir(tmp_path).exists()


def test_runner_hook_passes_the_15m_bar_and_candidates(config, tmp_path, monkeypatch):
    from dataclasses import replace

    from webhook.runner import process_alert

    calls = []

    def fake(**kw):
        calls.append(kw)
        return {"events": [], "settings": {"active": False}}

    monkeypatch.setattr(runtime, "process_bar", fake)
    cfg = replace(config, paper_mode=True, allowed_sessions=["asian", "london", "new_york"],
                  disabled_sessions=[])
    result = process_alert(_runner_alert("2026-11-17T17:00:00+00:00"), config=cfg,
                           log_dir=str(tmp_path), for_date=None)
    assert len(calls) == 1, result
    call = calls[0]
    assert call["instrument"] == "MNQ" and call["timeframe_minutes"] == 15
    assert call["bar_close"] == 24050.0
    assert lane.trading_day(datetime.fromisoformat(call["bar_ts"])) == DAY
    assert isinstance(call["shadow_candidates"], list)
    assert result["two_setup_demo_lane"] == {"events": [], "active": False}


def test_eod_fallback_closes_lane_after_close(rig):
    _bar(rig, 12, 0, [_s22()])
    out = runtime.run_eod(cfg=rig.cfg, log_dir=rig.base, now=_utc(16, 2),
                          broker_factory=lambda: rig.acct)
    assert out["ok"] is True and out["remaining_live_orders"] == 0
    assert runtime.run_eod(cfg=rig.cfg, log_dir=rig.base, now=_utc(15, 0))["reason"] == "BEFORE_LANE_EOD"
