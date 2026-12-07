from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from ops.push_relay.app import (
    Event,
    SubscriptionStore,
    daily_due,
    daily_summary,
    diff_events,
    VapidKeyError,
    load_or_create_vapid,
    signature,
)

ET = ZoneInfo("America/New_York")


def today(**over):
    base = {
        "date": "2026-09-21",
        "has_open_position": False,
        "open_position": None,
        "trade_count": 0,
        "wins": 0,
        "losses": 0,
        "today_pnl_dollars": 0.0,
        # /status/today's legacy field is CUMULATIVE account P&L; nonzero here so a
        # test fails if anything reports it as the day's P&L.
        "realized_pnl_dollars": -59.75,
        "cumulative_realized_pnl_dollars": -59.75,
        "consecutive_losses": 0,
        "max_consecutive_losses": 9999,
    }
    base.update(over)
    return base


def test_first_observation_emits_nothing():
    assert diff_events(None, signature(today())) == []
    assert diff_events({}, signature(today())) == []


def test_position_open_then_close_with_outcome():
    a = signature(today())
    b = signature(today(has_open_position=True, open_position={"instrument": "MNQ", "direction": "LONG", "entry_price": 30100.25}))
    ev = diff_events(a, b)
    assert [e.title for e in ev] == ["Position opened"]
    assert "MNQ LONG @ 30100.25" in ev[0].body
    assert ev[0].url == "/futures"

    c = signature(today(trade_count=1, wins=1, today_pnl_dollars=42.5))
    ev = diff_events(b, c)
    assert len(ev) == 1
    assert ev[0].title == "Position closed · WIN"
    assert "+$42.50" in ev[0].body
    assert ev[0].tag == "position"


def test_resolved_without_seeing_open_position():
    a = signature(today())
    b = signature(today(trade_count=1, losses=1, today_pnl_dollars=-113.0))
    ev = diff_events(a, b)
    assert [e.title for e in ev] == ["Trade resolved"]
    assert "+0W / +1L" in ev[0].body
    assert "-$113.00" in ev[0].body


def test_daily_lock_fires_once_at_threshold():
    a = signature(today(consecutive_losses=2, max_consecutive_losses=3))
    b = signature(today(consecutive_losses=3, max_consecutive_losses=3, losses=3, trade_count=3))
    titles = [e.title for e in diff_events(a, b)]
    assert "Daily lock" in titles
    # already locked → no repeat
    assert "Daily lock" not in [e.title for e in diff_events(b, b)]
    # sentinel 9999 never locks
    x = signature(today(consecutive_losses=3, losses=3, trade_count=3))
    assert "Daily lock" not in [e.title for e in diff_events(signature(today()), x)]


def test_new_trading_day_resets_quietly():
    a = signature(today(trade_count=3, wins=2, losses=1))
    b = signature(today(date="2026-09-22"))
    assert diff_events(a, b) == []


def test_no_change_no_events():
    a = signature(today(trade_count=1, wins=1))
    assert diff_events(a, dict(a)) == []


def test_store_validates_persists_and_caps(tmp_path: Path):
    store = SubscriptionStore(tmp_path / "subs.json")
    good = {"endpoint": "https://push.example/abc", "keys": {"p256dh": "P", "auth": "A"}}
    assert store.add(good, ua="Safari") is True
    assert store.add({"endpoint": "http://insecure", "keys": {"p256dh": "P", "auth": "A"}}) is False
    assert store.add({"endpoint": "https://x", "keys": {}}) is False
    assert len(store) == 1
    assert store.get("https://push.example/abc") == good
    # persisted + reloadable
    again = SubscriptionStore(tmp_path / "subs.json")
    assert again.all() == [good]
    assert json.loads((tmp_path / "subs.json").read_text())["https://push.example/abc"]["ua"] == "Safari"
    assert again.remove("https://push.example/abc") is True
    assert again.remove("https://push.example/abc") is False
    assert len(again) == 0


def test_relay_never_imports_bot_or_broker_code():
    src = Path("ops/push_relay/app.py").read_text()
    for forbidden in ("from webhook", "import webhook", "from execution", "from risk", "from strategy", "tradovate", "webull"):
        assert forbidden not in src.lower(), forbidden


def test_event_is_frozen_and_defaults_url():
    e = Event(title="t", body="b", tag="x")
    assert e.url == "/"


def test_daily_summary_lines():
    e = daily_summary(today(trade_count=3, wins=2, losses=1, today_pnl_dollars=94.0))
    assert e.title == "Close · 2026-09-21"
    assert e.body == "3 trades · 2W-1L · P&L +$94.00"
    assert e.tag == "daily" and e.url == "/journal"

    quiet = daily_summary(today(top_no_trade_reasons=[{"reason": "Market condition is RANGE_BOUND, not TRENDING.", "count": 5}]))
    assert quiet.body.startswith("0 trades · P&L $0.00 · top block: Market condition is RANGE_BOUND")

    held = daily_summary(today(trade_count=1, has_open_position=True, open_position={"instrument": "MNQ", "direction": "LONG"}))
    assert held.body.endswith("open MNQ LONG")


def test_day_pnl_ignores_cumulative_legacy_field():
    # 2026-10-02: 0 trades today, cumulative account P&L -59.75 -> the day is $0.00.
    e = daily_summary(today())
    assert e.body == "0 trades · P&L $0.00"
    assert signature(today())["realized"] == 0.0

    b = signature(today(trade_count=1, losses=1, today_pnl_dollars=-20.0, realized_pnl_dollars=-79.75))
    ev = diff_events(signature(today()), b)
    assert "day -$20.00" in ev[0].body
    assert "79.75" not in ev[0].body


def test_daily_due_once_per_weekday_after_time():
    mon_early = datetime(2026, 9, 21, 16, 0, tzinfo=ET)
    mon_late = datetime(2026, 9, 21, 16, 15, tzinfo=ET)
    mon_later = datetime(2026, 9, 21, 22, 0, tzinfo=ET)
    sat = datetime(2026, 9, 26, 17, 0, tzinfo=ET)
    assert daily_due(mon_early, None, "16:15") is False
    assert daily_due(mon_late, None, "16:15") is True
    assert daily_due(mon_later, "2026-09-21", "16:15") is False   # already sent today
    assert daily_due(mon_later, "2026-09-18", "16:15") is True    # relay was down at 16:15 → catch up
    assert daily_due(sat, None, "16:15") is False
    assert daily_due(mon_late, None, "") is False
    assert daily_due(mon_late, None, "bad") is False


def _blocked_today():
    return today(order_submissions={
        "entries_blocked": True,
        "recovery_required": True,
        "store_trusted": True,
        "error": None,
        "unresolved": [{
            "client_order_id": "AFS-1",
            "state": "RECONCILE_REQUIRED",
            "instrument": "MNQ",
            "last_error": "identity_not_corroborated",
        }],
    })


def test_entries_blocked_is_an_operator_notice():
    """Status flag only. The notice must not say execution was authorized."""
    before = signature(today())
    blocked = signature(_blocked_today())
    assert blocked["entries_blocked"] is True
    assert "RECONCILE_REQUIRED" in " ".join(blocked["blocking_reasons"])
    assert "AFS-1" in " ".join(blocked["blocking_reasons"])
    events = diff_events(before, blocked)
    notice = next(event for event in events if event.tag == "entries_blocked")
    assert notice.title == "Entries blocked"
    assert "RECONCILE_REQUIRED" in notice.body
    assert "MNQ" in notice.body
    assert "AFS-1" in notice.body
    assert "identity_not_corroborated" in notice.body
    assert "authorized" not in notice.body.lower()
    assert diff_events(blocked, blocked) == []
    cleared = diff_events(blocked, signature(today()))
    assert len(cleared) == 1
    assert cleared[0].tag == "entries_blocked"
    assert "entries_blocked false" in cleared[0].body
    assert "execution controls unchanged" in cleared[0].body


def test_entries_blocked_string_is_not_a_block_notice():
    before = signature(today())
    fuzzy = signature(today(order_submissions={"entries_blocked": "true", "unresolved": []}))
    assert fuzzy["entries_blocked"] is False
    assert diff_events(before, fuzzy) == []


def test_malformed_submission_status_does_not_crash_relay_notices():
    before = signature(today(order_submissions="nope"))
    assert before["entries_blocked"] is False
    blocked = signature(today(order_submissions={"entries_blocked": True, "unresolved": "bad"}))
    events = diff_events(before, blocked)
    assert [event.title for event in events] == ["Entries blocked"]
    assert "authorized" not in events[0].body.lower()


def test_daily_summary_includes_entries_blocked_reason():
    event = daily_summary(_blocked_today())
    assert "entries blocked" in event.body
    assert "RECONCILE_REQUIRED" in event.body
    assert "AFS-1" in event.body
    quiet = daily_summary(today())
    assert quiet.body == "0 trades · P&L $0.00"


def test_malformed_vapid_file_is_not_regenerated(tmp_path: Path):
    """Stored key material that cannot be read must stay on disk.

    Regenerating replaces the key the existing subscriptions were created
    with. subscriptions.json must be left untouched as well.
    """
    original = b'{"private_pem": "KEEP-ME"}'
    path = tmp_path / "vapid.json"
    path.write_bytes(original)
    subscriptions = tmp_path / "subscriptions.json"
    subscription_body = b'{"https://push.example/abc": {"subscription": {"endpoint": "https://push.example/abc"}}}\n'
    subscriptions.write_bytes(subscription_body)
    with pytest.raises(VapidKeyError):
        load_or_create_vapid(tmp_path)
    assert path.read_bytes() == original
    assert subscriptions.read_bytes() == subscription_body


def test_invalid_vapid_json_is_not_replaced(tmp_path: Path):
    original = b"{not-json"
    path = tmp_path / "vapid.json"
    path.write_bytes(original)
    with pytest.raises(VapidKeyError):
        load_or_create_vapid(tmp_path)
    assert path.read_bytes() == original


def test_stored_vapid_pair_is_reused_without_rewrite(tmp_path: Path):
    private = "-----BEGIN PRIVATE KEY-----\nKEEP\n-----END PRIVATE KEY-----\n"
    public = "cHVi"
    path = tmp_path / "vapid.json"
    path.write_text(json.dumps({"private_pem": private, "public_b64": public}), encoding="utf-8")
    before = path.read_bytes()
    assert load_or_create_vapid(tmp_path) == (private, public)
    assert path.read_bytes() == before


def test_poll_reuses_one_http_client():
    """A new AsyncClient per poll leaked ~0.7 MB/poll on the box (SSL context)."""
    import asyncio

    from ops.push_relay import app as relay

    relay._http_client = None
    first = relay._client()
    assert relay._client() is first
    asyncio.run(relay._shutdown())
    assert relay._http_client is None and first.is_closed
    second = relay._client()
    assert second is not first
    asyncio.run(relay._shutdown())
