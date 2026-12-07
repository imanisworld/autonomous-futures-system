"""X-Forwarded-For must not be a client-controlled allowlist or rate-limit key.

The live default stays `legacy` until the proxy topology is verified. The
safe modes are what these tests lock. A default flip that ignores forwarded
headers could drop valid TradingView alerts and is not approved here.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


class _Peer:
    def __init__(self, host: str) -> None:
        self.host = host


class _Request:
    def __init__(self, host: str, forwarded: str | None) -> None:
        self.client = _Peer(host)
        self.headers = {} if forwarded is None else {"x-forwarded-for": forwarded}


def _client(monkeypatch, *, mode: str | None, peer: tuple[str, int]):
    monkeypatch.setenv("WEBHOOK_SECRET", "s3cret")
    monkeypatch.setenv("PUBLIC_DEMO_MODE", "false")
    if mode is None:
        monkeypatch.delenv("WEBHOOK_FORWARDED_FOR_MODE", raising=False)
    else:
        monkeypatch.setenv("WEBHOOK_FORWARDED_FOR_MODE", mode)
    import webhook.app as app_module

    app_module._RATE_BUCKETS.clear()
    return TestClient(app_module.app, client=peer), app_module


def test_forwarded_for_default_stays_legacy(monkeypatch):
    import webhook.app as app_module

    monkeypatch.delenv("WEBHOOK_FORWARDED_FOR_MODE", raising=False)
    assert app_module._forwarded_for_mode() == "legacy"
    request = _Request("203.0.113.8", "198.51.100.9, 203.0.113.8")
    assert app_module._client_ip(request) == "198.51.100.9"


def test_direct_mode_ignores_spoofed_forwarded_for(monkeypatch):
    import webhook.app as app_module

    monkeypatch.setenv("WEBHOOK_FORWARDED_FOR_MODE", "direct")
    request = _Request("203.0.113.8", "198.51.100.9")
    assert app_module._client_ip(request) == "203.0.113.8"


def test_trusted_proxy_uses_rightmost_untrusted_hop(monkeypatch):
    import webhook.app as app_module

    monkeypatch.setenv("WEBHOOK_FORWARDED_FOR_MODE", "trusted-proxy")
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "127.0.0.1")
    request = _Request("127.0.0.1", "198.51.100.9, 203.0.113.8")
    assert app_module._client_ip(request) == "203.0.113.8"
    # A direct peer is not a trusted proxy, so its X-Forwarded-For is ignored.
    direct = _Request("203.0.113.8", "198.51.100.9")
    assert app_module._client_ip(direct) == "203.0.113.8"


def test_spoofed_forwarded_for_cannot_satisfy_the_allowlist(monkeypatch):
    monkeypatch.setenv("TRADINGVIEW_ALLOWED_IPS", "198.51.100.9")
    client, _ = _client(monkeypatch, mode="direct", peer=("203.0.113.8", 50000))
    resp = client.post(
        "/webhook/alert",
        json={"ticker": "AAPL", "timestamp": "2026-05-23T14:30:00Z", "open": 1, "high": 1, "low": 1, "close": 1},
        headers={"X-Forwarded-For": "198.51.100.9", "X-Webhook-Secret": "s3cret"},
    )
    assert resp.status_code == 403


def test_real_peer_on_the_allowlist_is_accepted_despite_forwarded_for(monkeypatch):
    monkeypatch.setenv("TRADINGVIEW_ALLOWED_IPS", "203.0.113.8")
    client, _ = _client(monkeypatch, mode="direct", peer=("203.0.113.8", 50000))
    resp = client.post(
        "/webhook/alert",
        json={"ticker": "AAPL", "timestamp": "2026-05-23T14:30:00Z", "open": 1, "high": 1, "low": 1, "close": 1},
        headers={"X-Forwarded-For": "198.51.100.9", "X-Webhook-Secret": "s3cret"},
    )
    assert resp.status_code == 200


def test_trusted_proxy_allowlist_uses_the_appended_client_not_the_spoofed_left_hop(monkeypatch):
    monkeypatch.setenv("TRADINGVIEW_ALLOWED_IPS", "203.0.113.8")
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "127.0.0.1")
    client, _ = _client(monkeypatch, mode="trusted-proxy", peer=("127.0.0.1", 50000))
    body = {"ticker": "AAPL", "timestamp": "2026-05-23T14:30:00Z", "open": 1, "high": 1, "low": 1, "close": 1}
    spoofed = client.post(
        "/webhook/alert",
        json=body,
        headers={"X-Forwarded-For": "203.0.113.8, 198.51.100.9", "X-Webhook-Secret": "s3cret"},
    )
    assert spoofed.status_code == 403
    real = client.post(
        "/webhook/alert",
        json=body,
        headers={"X-Forwarded-For": "198.51.100.9, 203.0.113.8", "X-Webhook-Secret": "s3cret"},
    )
    assert real.status_code == 200


def test_rotating_forwarded_for_cannot_bypass_the_rate_limit(monkeypatch):
    client, app_module = _client(monkeypatch, mode="direct", peer=("203.0.113.8", 50000))
    monkeypatch.setattr(app_module, "_WEBHOOK_RATE_LIMIT", 2)
    body = {"ticker": "AAPL", "timestamp": "2026-05-23T14:30:00Z", "open": 1, "high": 1, "low": 1, "close": 1}
    codes = []
    for hop in ("198.51.100.1", "198.51.100.2", "198.51.100.3"):
        resp = client.post(
            "/webhook/alert",
            json=body,
            headers={"X-Forwarded-For": hop, "X-Webhook-Secret": "s3cret"},
        )
        codes.append(resp.status_code)
    assert codes == [200, 200, 429]


def test_unknown_forwarded_for_mode_fails_closed_to_the_peer(monkeypatch):
    import webhook.app as app_module

    monkeypatch.setenv("WEBHOOK_FORWARDED_FOR_MODE", "trust-everyone")
    request = _Request("203.0.113.8", "198.51.100.9")
    assert app_module._client_ip(request) == "203.0.113.8"
