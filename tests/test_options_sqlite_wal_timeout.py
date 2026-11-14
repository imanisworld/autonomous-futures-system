"""WAL and busy_timeout for companion and Signa stores (parity with #1255)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from alert_ranker.signa_context_store import SignaContextStore
from options_companion.store import OptionsCompanionStore
from sources.signa_snapshot_store import SignaSnapshotStore

_BUSY_TIMEOUT_MS = 30_000


def _journal_mode(path: Path) -> str:
    conn = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    try:
        return str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    finally:
        conn.close()


def _make_companion(path: Path) -> OptionsCompanionStore:
    return OptionsCompanionStore(path)


def _write_companion(store: OptionsCompanionStore, tag: str) -> int:
    return store.record(
        futures_instrument="MES",
        futures_direction="LONG",
        underlying="QQQ",
        status="REJECTED",
        risk_failed_rule=tag,
    )


def _make_context(path: Path) -> SignaContextStore:
    return SignaContextStore(path)


def _write_context(store: SignaContextStore, tag: str) -> int:
    return store.record(
        {
            "ticker": "SPY",
            "source": "scan",
            "status": "SIGNA_CONTEXT",
            "candidate_key": tag,
        }
    )


def _make_snapshot(path: Path) -> SignaSnapshotStore:
    return SignaSnapshotStore(path)


def _write_snapshot(store: SignaSnapshotStore, tag: str):
    return store.record_snapshot(
        endpoint="/api/v1/action-card",
        symbol="SPY",
        payload={"tag": tag},
        snapshot_bucket=tag,
        retrieved_at="2026-11-14T20:00:00Z",
    )


STORES = (
    pytest.param("companion", _make_companion, _write_companion, id="companion"),
    pytest.param("context", _make_context, _write_context, id="signa_context"),
    pytest.param("snapshot", _make_snapshot, _write_snapshot, id="signa_snapshot"),
)


@pytest.mark.parametrize("label, factory, write", STORES)
def test_store_sets_wal_and_busy_timeout(tmp_path, label, factory, write):
    path = tmp_path / f"{label}.sqlite"
    store = factory(path)
    write(store, "seed")
    assert _journal_mode(path) == "wal"
    with store._connect() as conn:
        busy = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    assert int(busy) == _BUSY_TIMEOUT_MS


@pytest.mark.parametrize("label, factory, write", STORES)
def test_store_reopens_an_already_wal_database(tmp_path, label, factory, write):
    path = tmp_path / f"{label}.sqlite"
    first = factory(path)
    write(first, "first")
    assert _journal_mode(path) == "wal"
    second = factory(path)
    write(second, "second")
    assert _journal_mode(path) == "wal"


@pytest.mark.parametrize("label, factory, write", STORES)
def test_writer_succeeds_while_reader_holds_a_snapshot(tmp_path, label, factory, write):
    path = tmp_path / f"{label}.sqlite"
    store = factory(path)
    write(store, "seed")
    reader = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True, timeout=30)
    try:
        reader.execute("BEGIN")
        reader.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        write(store, "during-snapshot")
    finally:
        reader.execute("COMMIT")
        reader.close()
    assert _journal_mode(path) == "wal"
