"""Connection lifetime tests for the SQLite-backed authorization and batch stores.

Every connection opened by WriteAuthorizationManager and BatchQueueRunner must be
closed deterministically (success, body error, and setup error). Unclosed handles
keep the database and its -wal/-shm sidecars locked on Windows, which breaks
temporary-directory cleanup.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from workpaper_engine.document_intelligence import DocumentIntelligenceError
from workpaper_engine.document_intelligence.authorization import WriteAuthorizationManager
from workpaper_engine.document_intelligence.batch_runner import BatchQueueRunner


class _ConnectionTracker:
    """Records every sqlite3 connection opened while installed and can inject SQL failures."""

    def __init__(self) -> None:
        self.connections: list[sqlite3.Connection] = []
        self.fail_sql: str | None = None
        tracker = self

        class TrackedConnection(sqlite3.Connection):
            def __init__(self, *args, **kwargs) -> None:
                super().__init__(*args, **kwargs)
                self.close_calls = 0
                self.released = False
                tracker.connections.append(self)

            def close(self) -> None:
                self.close_calls += 1
                super().close()
                self.released = True

            def execute(self, sql, *args):
                if tracker.fail_sql is not None and tracker.fail_sql in sql:
                    raise sqlite3.OperationalError(f"injected failure on: {tracker.fail_sql}")
                return super().execute(sql, *args)

        self.factory = TrackedConnection

    def open_connections(self) -> list[sqlite3.Connection]:
        return [c for c in self.connections if not c.released]

    def assert_all_closed(self, *, expect_at_least: int = 1) -> None:
        assert len(self.connections) >= expect_at_least, "expected the store to open tracked connections"
        leaked = self.open_connections()
        assert not leaked, f"{len(leaked)} of {len(self.connections)} SQLite connections were left open"


@pytest.fixture
def tracker(monkeypatch: pytest.MonkeyPatch) -> _ConnectionTracker:
    t = _ConnectionTracker()
    real_connect = sqlite3.connect

    def _tracked_connect(*args, **kwargs):
        kwargs.setdefault("factory", t.factory)
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", _tracked_connect)
    return t


def _assert_store_released(db: Path) -> None:
    """With every handle closed, SQLite removes the WAL sidecars and the file can be moved and deleted."""
    assert not Path(f"{db}-wal").exists(), "WAL sidecar still present; a connection was left open"
    assert not Path(f"{db}-shm").exists(), "shared-memory sidecar still present; a connection was left open"
    moved = db.with_name(db.name + ".moved")
    os.replace(db, moved)
    moved.unlink()
    assert not moved.exists()


def _make_input(tmp_path: Path) -> Path:
    src = tmp_path / "input.bin"
    src.write_bytes(b"connection lifetime fixture")
    return src


def _grant_kwargs(src: Path, out: Path) -> dict:
    return {
        "operation": "export_excel",
        "input_paths": [src],
        "output_path": out,
        "output_format": "xlsx",
        "overwrite": False,
        "config": {"profile": "editable_accounting"},
    }


# ---------------------------------------------------------------------------
# BatchQueueRunner
# ---------------------------------------------------------------------------


def test_batch_runner_closes_every_connection_across_full_lifecycle(tracker: _ConnectionTracker, tmp_path: Path) -> None:
    db = tmp_path / "ckpt.sqlite"
    a = tmp_path / "a.bin"
    b = tmp_path / "b.bin"
    a.write_bytes(b"alpha")
    b.write_bytes(b"beta")

    runner = BatchQueueRunner(db, max_workers=2, max_retries=0)
    assert runner.enqueue([a, b]) == 2

    def _worker(p: Path) -> dict:
        if p.name == "b.bin":
            raise RuntimeError("worker failure must not leak a connection")
        return {"ok": p.name}

    summary = runner.run(_worker, deduplicate=False)
    assert summary["counts"].get("completed") == 1
    assert summary["counts"].get("failed") == 1

    tracker.assert_all_closed(expect_at_least=5)
    assert all(c.close_calls == 1 for c in tracker.connections)
    _assert_store_released(db)


def test_batch_runner_body_error_rolls_back_and_closes(tracker: _ConnectionTracker, tmp_path: Path) -> None:
    db = tmp_path / "ckpt.sqlite"
    src = _make_input(tmp_path)
    runner = BatchQueueRunner(db, max_workers=1, max_retries=0)
    runner.enqueue([src])
    before = len(tracker.connections)

    with pytest.raises(RuntimeError, match="boom"):
        with runner._connect() as conn:
            conn.execute("UPDATE batch_items SET status = 'completed'")
            raise RuntimeError("boom")

    failing_conn = tracker.connections[before]
    assert failing_conn.released

    # Transaction boundary preserved: the uncommitted update was rolled back.
    assert runner.summary()["counts"] == {"pending": 1}
    tracker.assert_all_closed()
    _assert_store_released(db)


def test_batch_runner_closes_connection_when_setup_fails(tracker: _ConnectionTracker, tmp_path: Path) -> None:
    db = tmp_path / "ckpt.sqlite"
    tracker.fail_sql = "PRAGMA journal_mode"

    with pytest.raises(sqlite3.OperationalError, match="injected failure"):
        BatchQueueRunner(db, max_workers=1)

    tracker.assert_all_closed()
    assert len(tracker.connections) == 1
    assert not Path(f"{db}-wal").exists()


def test_batch_runner_enqueue_failure_closes_connection_and_releases_lock(tracker: _ConnectionTracker, tmp_path: Path) -> None:
    db = tmp_path / "ckpt.sqlite"
    src = _make_input(tmp_path)
    runner = BatchQueueRunner(db, max_workers=1)

    tracker.fail_sql = "INSERT INTO batch_items"
    with pytest.raises(sqlite3.OperationalError, match="injected failure"):
        runner.enqueue([src])

    tracker.assert_all_closed()
    assert runner._lock.acquire(blocking=False), "runner lock must be released after a failed enqueue"
    runner._lock.release()

    tracker.fail_sql = None
    assert runner.summary()["total"] == 0
    assert runner.enqueue([src]) == 1
    tracker.assert_all_closed()
    _assert_store_released(db)


# ---------------------------------------------------------------------------
# WriteAuthorizationManager
# ---------------------------------------------------------------------------


def test_authorization_closes_every_connection_across_issue_consume_and_replay(tracker: _ConnectionTracker, tmp_path: Path) -> None:
    db = tmp_path / "auth.sqlite"
    src = _make_input(tmp_path)
    kwargs = _grant_kwargs(src, tmp_path / "out.xlsx")

    issuer = WriteAuthorizationManager(state_file=db)
    grant = issuer.issue_preview_grant(**kwargs)

    # A fresh manager (new process stand-in) must load the grant from SQLite and consume it.
    consumer = WriteAuthorizationManager(state_file=db)
    consumed = consumer.validate_and_consume(grant.token, **kwargs)
    assert consumed.consumed

    replay = WriteAuthorizationManager(state_file=db)
    with pytest.raises(DocumentIntelligenceError) as exc:
        replay.validate_and_consume(grant.token, **kwargs)
    assert exc.value.code == "CONFIRM_TOKEN_REPLAYED"

    tracker.assert_all_closed(expect_at_least=4)
    assert all(c.close_calls == 1 for c in tracker.connections)
    _assert_store_released(db)


def test_authorization_closes_connection_when_schema_setup_fails(tracker: _ConnectionTracker, tmp_path: Path) -> None:
    db = tmp_path / "auth.sqlite"
    src = _make_input(tmp_path)
    mgr = WriteAuthorizationManager(state_file=db)

    tracker.fail_sql = "CREATE TABLE IF NOT EXISTS write_grants"
    with pytest.raises(sqlite3.OperationalError, match="injected failure"):
        mgr.issue_preview_grant(**_grant_kwargs(src, tmp_path / "out.xlsx"))

    tracker.assert_all_closed()
    assert mgr._lock.acquire(blocking=False), "manager lock must be released after a failed setup"
    mgr._lock.release()
    _assert_store_released(db)


def test_authorization_closes_connection_when_persisting_grant_fails(tracker: _ConnectionTracker, tmp_path: Path) -> None:
    db = tmp_path / "auth.sqlite"
    src = _make_input(tmp_path)
    mgr = WriteAuthorizationManager(state_file=db)

    tracker.fail_sql = "INSERT OR REPLACE INTO write_grants"
    with pytest.raises(sqlite3.OperationalError, match="injected failure"):
        mgr.issue_preview_grant(**_grant_kwargs(src, tmp_path / "out.xlsx"))

    tracker.assert_all_closed()
    _assert_store_released(db)


def test_authorization_consume_failure_closes_connection_and_keeps_token_single_use(tracker: _ConnectionTracker, tmp_path: Path) -> None:
    db = tmp_path / "auth.sqlite"
    src = _make_input(tmp_path)
    kwargs = _grant_kwargs(src, tmp_path / "out.xlsx")
    mgr = WriteAuthorizationManager(state_file=db)
    grant = mgr.issue_preview_grant(**kwargs)

    tracker.fail_sql = "UPDATE write_grants SET consumed"
    with pytest.raises(sqlite3.OperationalError, match="injected failure"):
        mgr.validate_and_consume(grant.token, **kwargs)
    tracker.assert_all_closed()

    # The failed consume committed nothing, so the token is still usable exactly once.
    tracker.fail_sql = None
    assert mgr.validate_and_consume(grant.token, **kwargs).consumed
    with pytest.raises(DocumentIntelligenceError) as exc:
        WriteAuthorizationManager(state_file=db).validate_and_consume(grant.token, **kwargs)
    assert exc.value.code == "CONFIRM_TOKEN_REPLAYED"

    tracker.assert_all_closed()
    _assert_store_released(db)
