"""Cross-cutting regressions: a refused restore changes nothing, and WAL readers keep a snapshot."""

import sqlite3
from pathlib import Path

import pytest

from app.services.audit import record
from app.services.backup import create_backup, list_backups, restore_backup
from app.services.library.resources import create_resource, update_resource

URL = "https://example.com/regression"


def rows_in(path: Path, sql: str) -> list[tuple]:
    conn = sqlite3.connect(path)
    try:
        return [tuple(row) for row in conn.execute(sql)]
    finally:
        conn.close()


def test_a_corrupted_backup_is_refused_and_the_library_stays_untouched(make_db, tmp_path) -> None:
    """A damaged snapshot must not cost the live rows, the integrity or the backups already kept."""
    db = make_db()
    detail, _ = create_resource(db, URL, "kept title")
    with db.transaction() as conn:
        record(conn, action="note", label="kept note")

    healthy = create_backup(db.path, db.backups_dir, "healthy")
    healthy_bytes = healthy.read_bytes()
    backups_before = {path.name: path.read_bytes() for path in db.backups_dir.iterdir()}

    corrupted = tmp_path / "corrupted-copy.db"
    corrupted.write_bytes(healthy_bytes[: len(healthy_bytes) // 2])

    live_rows = rows_in(db.path, "SELECT id, url, title FROM resources ORDER BY id")
    assert live_rows == [(detail.id, URL, "kept title")]
    assert rows_in(db.path, "PRAGMA integrity_check") == [("ok",)]

    with pytest.raises(sqlite3.DatabaseError):
        restore_backup(db.path, db.backups_dir, corrupted)

    # The live library is exactly as it was.
    assert rows_in(db.path, "SELECT id, url, title FROM resources ORDER BY id") == live_rows
    assert rows_in(db.path, "PRAGMA integrity_check") == [("ok",)]
    assert rows_in(db.path, "SELECT label FROM audit_log WHERE action = 'note'") == [("kept note",)]
    assert rows_in(db.path, "SELECT COUNT(*) FROM audit_log") == [(2,)]
    # No safety copy was started, the healthy backup is byte-for-byte unchanged, and no staged
    # file was left next to the live database.
    assert {path.name: path.read_bytes() for path in db.backups_dir.iterdir()} == backups_before
    assert [info.filename for info in list_backups(db.backups_dir)] == [healthy.name]
    assert list(db.path.parent.glob("*.restoring")) == []


def test_a_wal_read_transaction_keeps_its_snapshot_while_a_writer_commits(make_db) -> None:
    """A reader opened before the write keeps reading the old value after the writer commits."""
    db = make_db()
    detail, _ = create_resource(db, URL, "before")

    reader = db.connect()
    try:
        assert reader.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        reader.execute("BEGIN")
        # This SELECT fixes the snapshot the open read transaction keeps for its whole life.
        assert [row["title"] for row in reader.execute("SELECT title FROM resources")] == ["before"]

        changed, _ = update_resource(db, detail.id, title="after")
        assert changed.title == "after"  # the separate write transaction committed

        # The open read transaction still sees its old snapshot after the commit.
        assert [row["title"] for row in reader.execute("SELECT title FROM resources")] == ["before"]

        # A connection opened after the commit sees the new value.
        fresh = db.connect()
        try:
            assert [row["title"] for row in fresh.execute("SELECT title FROM resources")] == [
                "after"
            ]
        finally:
            fresh.close()

        # Ending the old read transaction moves it on to the committed value too.
        reader.execute("COMMIT")
        assert [row["title"] for row in reader.execute("SELECT title FROM resources")] == ["after"]
    finally:
        reader.close()
