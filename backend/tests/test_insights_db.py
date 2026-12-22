"""R3 tests for the isolated v4 insights library, DDL verification, restore, and revocation."""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from app.db import (
    INSIGHTS_SCHEMA_VERSION,
    SCHEMA_VERSION,
    Database,
    validate_restore_snapshot,
)
from app.errors import ApiError
from app.services.backup import DatabaseInUseError, create_backup, database_lock, restore_backup
from app.settings import Settings


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_v3_db(data_dir: Path) -> Database:
    settings = Settings(data_dir=data_dir, insights_enabled=False)
    db = Database(data_dir / "bookmarkflow.db", settings)
    db.init_schema()
    return db


def _make_v4_db(data_dir: Path) -> Database:
    settings = Settings(data_dir=data_dir, insights_enabled=True)
    db = Database(data_dir / "bookmarkflow.db", settings)
    db.init_schema()
    return db


def _seed_resource_and_target(
    db: Database, url: str = "https://example.com/news"
) -> tuple[int, int, int, int]:
    """Insert a resource, page_target (shared=1), page_snapshot, and active monitor_task."""
    with db.transaction() as conn:
        now = "2026-12-16T00:00:00Z"
        cur = conn.execute(
            "INSERT INTO resources (url, url_norm, title, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (url, url, "News", now, now),
        )
        res_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO page_targets (resource_id, url, shared, request_seq) VALUES (?, ?, 1, 3)",
            (res_id, url),
        )
        target_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO page_snapshots (target_id, digest, url, title, body, links, captured_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (target_id, "a" * 64, url, "News", "Body text", "[]", 1_700_000_000),
        )
        snap_id = int(cur.lastrowid)
        conn.execute("UPDATE page_targets SET snapshot_id = ? WHERE id = ?", (snap_id, target_id))
        cur = conn.execute(
            "INSERT INTO monitor_tasks (target_id, keyword, interval_seconds, paused, generation, "
            "next_run, baseline_id) VALUES (?, ?, ?, 0, 2, ?, ?)",
            (target_id, "release", 300, 1_700_000_300, snap_id),
        )
        task_id = int(cur.lastrowid)
    return res_id, target_id, snap_id, task_id


def test_v4_creates_and_reopens_isolated_library(tmp_path: Path) -> None:
    db = _make_v4_db(tmp_path / "v4")
    assert db.schema_version == INSIGHTS_SCHEMA_VERSION
    with db.read_snapshot() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == INSIGHTS_SCHEMA_VERSION
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'items_resource_source'"
        ).fetchone() is not None
        tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert {
            "page_targets",
            "page_snapshots",
            "monitor_tasks",
            "monitor_runs",
            "monitor_events",
            "knowledge_cards",
        } <= tables
    # Reopening an intact v4 library must succeed idempotently.
    db.init_schema()


def test_v4_reopen_repairs_missing_performance_index(tmp_path: Path) -> None:
    db = _make_v4_db(tmp_path / "v4")
    with db.transaction() as conn:
        conn.execute("DROP INDEX items_resource_source")
    db.init_schema()
    with db.read_snapshot() as conn:
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'items_resource_source'"
        ).fetchone() is not None


def test_bidirectional_cross_version_open_is_refused(tmp_path: Path) -> None:
    v3_dir = tmp_path / "v3"
    v4_dir = tmp_path / "v4"
    _make_v3_db(v3_dir)
    _make_v4_db(v4_dir)

    # Opening v3 library in v4 mode must fail (no auto-migration).
    v4_over_v3 = Database(
        v3_dir / "bookmarkflow.db", Settings(data_dir=v3_dir, insights_enabled=True)
    )
    with pytest.raises(ApiError) as exc_v4:
        v4_over_v3.init_schema()
    assert exc_v4.value.code == "unsupported_schema_version"

    # Opening v4 library in default v3 mode must fail.
    v3_over_v4 = Database(
        v4_dir / "bookmarkflow.db", Settings(data_dir=v4_dir, insights_enabled=False)
    )
    with pytest.raises(ApiError) as exc_v3:
        v3_over_v4.init_schema()
    assert exc_v3.value.code == "unsupported_schema_version"


def test_v4_startup_verifies_complete_ddl(tmp_path: Path) -> None:
    v4_dir = tmp_path / "v4"
    db = _make_v4_db(v4_dir)
    # Tamper with a trigger required for atomic revocation.
    with closing(sqlite3.connect(db.path)) as conn:
        conn.execute("DROP TRIGGER revoke_delete")
        conn.commit()
    with pytest.raises(ApiError) as exc:
        db.init_schema()
    assert exc.value.code == "invalid_schema"
    assert "revoke_delete" in exc.value.message


def test_v4_restore_resets_permissions_and_preserves_archive(tmp_path: Path) -> None:
    v4_dir = tmp_path / "v4"
    db = _make_v4_db(v4_dir)
    _, target_id, _, task_id = _seed_resource_and_target(db)

    backup = create_backup(db.path, db.backups_dir, "v4-clean")
    backup_hash = _sha256(backup)

    # Mutate live database before restoring.
    with db.transaction() as conn:
        conn.execute("UPDATE monitor_tasks SET keyword = 'changed' WHERE id = ?", (task_id,))

    safety = restore_backup(
        db.path, db.backups_dir, backup, expected_version=INSIGHTS_SCHEMA_VERSION
    )
    assert safety is not None and safety.is_file()
    assert _sha256(backup) == backup_hash  # Archive untouched.

    # Reopen and verify restored state: data restored, permissions safely reset.
    db.init_schema()
    with db.read_snapshot() as conn:
        target = conn.execute(
            "SELECT shared, request_seq FROM page_targets WHERE id = ?", (target_id,)
        ).fetchone()
        task = conn.execute(
            "SELECT keyword, paused, generation FROM monitor_tasks WHERE id = ?", (task_id,)
        ).fetchone()
        assert target["shared"] == 0
        assert target["request_seq"] == 4
        assert task["keyword"] == "release"
        assert task["paused"] == 1
        assert task["generation"] == 3


def test_cross_version_restore_is_refused_without_mutating_target(tmp_path: Path) -> None:
    v3_dir = tmp_path / "v3"
    v4_dir = tmp_path / "v4"
    v3_db = _make_v3_db(v3_dir)
    v4_db = _make_v4_db(v4_dir)
    _seed_resource_and_target(v4_db)

    v3_backup = create_backup(v3_db.path, v3_db.backups_dir, "v3")
    v4_backup = create_backup(v4_db.path, v4_db.backups_dir, "v4")

    # v3 backup cannot be restored into v4.
    with pytest.raises(sqlite3.DatabaseError, match="第 4 版"):
        restore_backup(
            v4_db.path, v4_db.backups_dir, v3_backup, expected_version=INSIGHTS_SCHEMA_VERSION
        )

    # v4 backup cannot be restored into v3.
    with pytest.raises(sqlite3.DatabaseError, match="第 3 版"):
        restore_backup(v3_db.path, v3_db.backups_dir, v4_backup, expected_version=SCHEMA_VERSION)


def test_v4_restore_rejects_lock_contention_and_corrupt_snapshot(tmp_path: Path) -> None:
    v4_dir = tmp_path / "v4"
    db = _make_v4_db(v4_dir)
    backup = create_backup(db.path, db.backups_dir, "v4-ok")

    # Lock contention must fail fast.
    with database_lock(db.path):
        with pytest.raises(DatabaseInUseError):
            restore_backup(
                db.path, db.backups_dir, backup, expected_version=INSIGHTS_SCHEMA_VERSION
            )

    # Corrupted snapshot file must fail without modifying live db.
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"not a valid sqlite database")
    with pytest.raises(sqlite3.DatabaseError):
        restore_backup(
            db.path, db.backups_dir, corrupt, expected_version=INSIGHTS_SCHEMA_VERSION
        )

    # Cross-target snapshot mismatch inside a backup must fail validation.
    with closing(sqlite3.connect(backup)) as conn:
        now = "2026-12-16T00:00:00Z"
        conn.execute("PRAGMA foreign_keys = ON")
        r1 = conn.execute(
            "INSERT INTO resources (url, url_norm, title, created_at, updated_at) "
            "VALUES (?,?,?,?,?)",
            ("https://example.com/1", "https://example.com/1", "1", now, now),
        ).lastrowid
        r2 = conn.execute(
            "INSERT INTO resources (url, url_norm, title, created_at, updated_at) "
            "VALUES (?,?,?,?,?)",
            ("https://example.com/2", "https://example.com/2", "2", now, now),
        ).lastrowid
        t1 = conn.execute(
            "INSERT INTO page_targets (resource_id, url) VALUES (?, ?)", (r1, "https://example.com/1")
        ).lastrowid
        t2 = conn.execute(
            "INSERT INTO page_targets (resource_id, url) VALUES (?, ?)", (r2, "https://example.com/2")
        ).lastrowid
        s2 = conn.execute(
            "INSERT INTO page_snapshots (target_id, digest, url, title, body, links, captured_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (t2, "b" * 64, "https://example.com/2", "2", "body", "[]", 1),
        ).lastrowid
        # Point t1.snapshot_id to a snapshot belonging to t2.
        conn.execute("UPDATE page_targets SET snapshot_id = ? WHERE id = ?", (s2, t1))
        conn.commit()
        with pytest.raises(sqlite3.DatabaseError, match="page_targets-snapshot"):
            validate_restore_snapshot(conn, expected_version=INSIGHTS_SCHEMA_VERSION)


def test_url_change_and_delete_atomically_revoke_and_undo_does_not_reattach(tmp_path: Path) -> None:
    db = _make_v4_db(tmp_path / "v4")
    res_id, target_id, _, task_id = _seed_resource_and_target(db, "https://example.com/old")

    # 1. URL change atomically detaches target, clears shared, increments seq/gen, pauses task.
    with db.transaction() as conn:
        conn.execute(
            "UPDATE resources SET url = ?, url_norm = ? WHERE id = ?",
            ("https://example.com/new", "https://example.com/new", res_id),
        )
    with db.read_snapshot() as conn:
        target = conn.execute(
            "SELECT resource_id, shared, request_seq FROM page_targets WHERE id = ?", (target_id,)
        ).fetchone()
        task = conn.execute(
            "SELECT paused, generation FROM monitor_tasks WHERE id = ?", (task_id,)
        ).fetchone()
        assert target["resource_id"] is None
        assert target["shared"] == 0
        assert target["request_seq"] == 4
        assert task["paused"] == 1
        assert task["generation"] == 3

    # 2. Delete resource atomically revokes; reinserting same resource_id (undo) never reattaches.
    res2, target2, _, task2 = _seed_resource_and_target(db, "https://example.com/del")
    with db.transaction() as conn:
        conn.execute("DELETE FROM resources WHERE id = ?", (res2,))
    with db.transaction() as conn:
        now = "2026-12-16T00:00:01Z"
        conn.execute(
            "INSERT INTO resources (id, url, url_norm, title, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (res2, "https://example.com/del", "https://example.com/del", "Restored", now, now),
        )
    with db.read_snapshot() as conn:
        target = conn.execute(
            "SELECT resource_id, shared, request_seq FROM page_targets WHERE id = ?", (target2,)
        ).fetchone()
        task = conn.execute(
            "SELECT paused, generation FROM monitor_tasks WHERE id = ?", (task2,)
        ).fetchone()
        assert target["resource_id"] is None
        assert target["shared"] == 0
        assert target["request_seq"] == 4
        assert task["paused"] == 1
        assert task["generation"] == 3


def test_explicit_v3_to_v4_migration_preserves_data_and_supports_rollback(tmp_path: Path) -> None:
    data_dir = tmp_path / "upgrade"
    v3_db = _make_v3_db(data_dir)
    now = "2026-12-18T00:00:00Z"
    with v3_db.transaction() as conn:
        res_id = int(
            conn.execute(
                "INSERT INTO resources (url, url_norm, title, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                ("https://example.com/keep", "https://example.com/keep", "Keep Me", now, now),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO ws_items (folder_id, resource_id, added_at, position) VALUES (0, ?, ?, 0)",
            (res_id, now),
        )

    backup = v3_db.migrate_v3_to_v4()
    assert backup.is_file()
    assert backup.name.endswith("-v3.db")
    backup_hash = _sha256(backup)

    # Upgraded database opens cleanly in v4 mode and preserves existing bookmarks.
    v4_db = Database(
        data_dir / "bookmarkflow.db", Settings(data_dir=data_dir, insights_enabled=True)
    )
    v4_db.init_schema()
    with v4_db.read_snapshot() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == INSIGHTS_SCHEMA_VERSION
        title = conn.execute("SELECT title FROM resources WHERE id = ?", (res_id,)).fetchone()[0]
        assert title == "Keep Me"
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'items_resource_source'"
        ).fetchone() is not None

    # Re-running migration on v4 fails with already_migrated.
    with pytest.raises(ApiError) as exc_dup:
        v4_db.migrate_v3_to_v4()
    assert exc_dup.value.code == "already_migrated"

    # Rollback to v3 using the pinned backup restores v3 cleanly and leaves backup untouched.
    restore_backup(v3_db.path, v3_db.backups_dir, backup, expected_version=SCHEMA_VERSION)
    assert _sha256(backup) == backup_hash
    v3_db.init_schema()
    with v3_db.read_snapshot() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        title = conn.execute("SELECT title FROM resources WHERE id = ?", (res_id,)).fetchone()[0]
        assert title == "Keep Me"
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'items_resource_source'"
        ).fetchone() is not None
