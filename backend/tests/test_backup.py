"""Database backups: content, naming, ordering and retention."""

import re
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.db import Database
from app.services.audit import record
from app.services.backup import BackupInfo, create_backup, list_backups, restore_backup

NAME_RE = re.compile(r"bookmarkflow-\d{8}-\d{6}-[A-Za-z0-9_-]+\.db\Z")
ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")


def add_note(db: Database, label: str) -> None:
    with db.transaction() as conn:
        record(conn, action="note", label=label)


def rows_in(path: Path, sql: str) -> list[tuple]:
    conn = sqlite3.connect(path)
    try:
        return [tuple(row) for row in conn.execute(sql)]
    finally:
        conn.close()


def labels_in(path: Path) -> list[str]:
    return [row[0] for row in rows_in(path, "SELECT label FROM audit_log ORDER BY id")]


def test_backup_is_an_openable_database_with_the_latest_data(make_db) -> None:
    db = make_db()
    add_note(db, "first")
    first = create_backup(db.path, db.backups_dir, "manual")
    add_note(db, "second")
    second = create_backup(db.path, db.backups_dir, "manual")

    assert first.parent == db.backups_dir
    assert labels_in(first) == ["first"]
    assert labels_in(second) == ["first", "second"]
    assert rows_in(second, "PRAGMA integrity_check") == [("ok",)]
    assert rows_in(second, "PRAGMA user_version") == [(3,)]
    tables = {
        row[0] for row in rows_in(second, "SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert tables == {
        "sources",
        "folders",
        "resources",
        "items",
        "ws_folders",
        "ws_items",
        "audit_log",
        "sqlite_sequence",
    }
    # Nothing but the backup files is left behind in the directory.
    assert {path.name for path in db.backups_dir.iterdir()} == {first.name, second.name}


def test_backup_captures_data_that_is_still_only_in_the_write_ahead_log(make_db, tmp_path) -> None:
    db = make_db()
    keeper = db.connect()
    keeper.execute("BEGIN")  # holds a read lock, so the WAL cannot be checkpointed meanwhile
    keeper.execute("SELECT COUNT(*) FROM sqlite_schema").fetchone()
    try:
        add_note(db, "only in the WAL")
        wal = db.path.with_name(db.path.name + "-wal")
        assert wal.is_file() and wal.stat().st_size > 0

        naive_copy = tmp_path / "naive-copy.db"
        shutil.copyfile(db.path, naive_copy)
        assert labels_in(naive_copy) == []  # copying the main file alone loses the row

        backup = create_backup(db.path, db.backups_dir, "wal")
        assert labels_in(backup) == ["only in the WAL"]
    finally:
        keeper.close()


def test_names_listing_and_order(make_db) -> None:
    db = make_db()
    paths = [
        create_backup(db.path, db.backups_dir, tag)
        for tag in ("before-reimport", "before-remove-source", "manual")
    ]
    for path in paths:
        assert NAME_RE.match(path.name), path.name
        assert path.is_file() and path.stat().st_size > 0

    listing = list_backups(db.backups_dir)
    assert type(listing[0]) is BackupInfo
    assert [(info.filename, info.size_bytes) for info in listing] == [
        (path.name, path.stat().st_size) for path in reversed(paths)
    ]
    # The time comes from the file name: bookmarkflow-YYYYmmdd-HHMMSS-tag.db, in UTC.
    for info, path in zip(listing, reversed(paths), strict=True):
        stamp = path.name.removeprefix("bookmarkflow-")[:15]
        assert info.created_at == (
            f"{stamp[0:4]}-{stamp[4:6]}-{stamp[6:8]}"
            f"T{stamp[9:11]}:{stamp[11:13]}:{stamp[13:15]}Z"
        )
        assert ISO_RE.match(info.created_at), info.created_at
    assert listing[0].created_at >= listing[-1].created_at  # newest first


def test_only_the_newest_backups_are_kept(make_db) -> None:
    db = make_db()
    created = [create_backup(db.path, db.backups_dir, f"step-{n}", keep=3) for n in range(5)]
    assert [info.filename for info in list_backups(db.backups_dir)] == [
        path.name for path in reversed(created[-3:])
    ]
    for path in created[:2]:
        assert not path.exists()

    created = [create_backup(db.path, db.backups_dir, f"default-{n}") for n in range(21)]
    assert len(list_backups(db.backups_dir)) == 20  # the default keeps 20
    assert not created[0].exists()


def test_two_backups_within_one_second_get_distinct_names(make_db) -> None:
    db = make_db()
    first = create_backup(db.path, db.backups_dir, "same-tag")
    add_note(db, "written between the two backups")
    second = create_backup(db.path, db.backups_dir, "same-tag")
    assert first != second
    assert labels_in(first) == []
    assert labels_in(second) == ["written between the two backups"]
    assert [info.filename for info in list_backups(db.backups_dir)] == [second.name, first.name]


def test_list_backups_ignores_foreign_files_and_tolerates_a_missing_dir(tmp_path) -> None:
    assert list_backups(tmp_path / "missing") == []
    backups = tmp_path / "backups"
    backups.mkdir()
    (backups / "notes.txt").write_text("not a backup", encoding="utf-8")
    (backups / "bookmarkflow-20240101-000000-old.db-wal").write_bytes(b"x")
    (backups / "other-20240101-000000-a.db").write_bytes(b"x")
    (backups / "bookmarkflow-20240101-000000-dir.db").mkdir()
    assert list_backups(backups) == []


def test_missing_database_raises_and_creates_nothing(tmp_path) -> None:
    db_path = tmp_path / "nowhere" / "bookmarkflow.db"
    backups_dir = tmp_path / "backups"
    with pytest.raises(FileNotFoundError):
        create_backup(db_path, backups_dir, "manual")
    assert not backups_dir.exists()
    assert not db_path.parent.exists()


def test_a_failed_copy_leaves_no_half_written_backup_behind(make_db, monkeypatch) -> None:
    db = make_db()
    add_note(db, "first")
    good = create_backup(db.path, db.backups_dir, "manual")

    class BrokenSource:
        def backup(self, target: sqlite3.Connection) -> None:
            raise OSError(28, "No space left on the device")

        def close(self) -> None:
            pass

    real_connect = sqlite3.connect

    def connect(source: object, *args: object, **kwargs: object) -> object:
        if Path(source) == db.path:
            return BrokenSource()  # the copy fails as soon as it starts
        return real_connect(source, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)
    with pytest.raises(OSError, match="No space left"):
        create_backup(db.path, db.backups_dir, "manual")
    assert [path.name for path in db.backups_dir.iterdir()] == [good.name]
    assert labels_in(good) == ["first"]  # the earlier backup is untouched


def test_tag_is_reduced_to_safe_characters(make_db) -> None:
    db = make_db()
    assert create_backup(db.path, db.backups_dir, "before reimport/../x").name.endswith(
        "-before-reimport-x.db"
    )
    assert create_backup(db.path, db.backups_dir, "").name.endswith("-backup.db")
    assert create_backup(db.path, db.path.parent, "same-dir").parent == db.path.parent


def test_pruning_removes_sidecar_files_too(make_db) -> None:
    db = make_db()
    old = create_backup(db.path, db.backups_dir, "old")
    old.with_name(old.name + "-wal").write_bytes(b"stale")
    old.with_name(old.name + "-shm").write_bytes(b"stale")
    new = create_backup(db.path, db.backups_dir, "new", keep=1)
    assert [path.name for path in db.backups_dir.iterdir()] == [new.name]


def test_backups_dir_follows_the_settings(make_db, tmp_path) -> None:
    db = make_db()
    assert db.backups_dir == db.settings.data_dir / "backups"
    other = Database(tmp_path / "other" / "bookmarkflow.db")
    assert other.backups_dir == tmp_path / "other" / "backups"


def test_fixed_backup_reserves_a_unique_name_and_keeps_an_existing_file(
    make_db, monkeypatch
) -> None:
    import app.services.backup as backup

    db = make_db()
    fixed = db.path.parent / "fixed"
    fixed.mkdir()
    frozen = datetime(2030, 1, 1, 0, 0, 0, tzinfo=UTC)
    monkeypatch.setattr(backup, "_utcnow", lambda: frozen)
    precious = fixed / "bookmarkflow-20300101-000000-v2.db"
    precious.write_bytes(b"pre-existing backup")

    target = backup.create_fixed_backup(db.path, fixed)
    assert target.name != precious.name
    assert precious.read_bytes() == b"pre-existing backup"
    second = backup.create_fixed_backup(db.path, fixed)
    assert second != target
    assert precious.read_bytes() == b"pre-existing backup"


def test_failed_fixed_backup_deletes_only_its_own_file(make_db, monkeypatch) -> None:
    import app.services.backup as backup

    db = make_db()
    fixed = db.path.parent / "fixed-fail"
    fixed.mkdir()
    monkeypatch.setattr(
        backup, "_utcnow", lambda: datetime(2030, 1, 1, 0, 0, 0, tzinfo=UTC)
    )
    precious = fixed / "bookmarkflow-20300101-000000-v2.db"
    precious.write_bytes(b"keep me")

    class BrokenSource:
        def backup(self, target: sqlite3.Connection) -> None:
            raise OSError(28, "No space left on the device")

        def close(self) -> None:
            pass

    real_connect = sqlite3.connect

    def connect(source: object, *args: object, **kwargs: object) -> object:
        if Path(source) == db.path:
            return BrokenSource()
        return real_connect(source, *args, **kwargs)

    monkeypatch.setattr(backup.sqlite3, "connect", connect)
    with pytest.raises(OSError, match="No space left"):
        backup.create_fixed_backup(db.path, fixed)
    assert precious.read_bytes() == b"keep me"
    assert [path.name for path in fixed.iterdir()] == [precious.name]


def test_restore_replaces_the_database_and_keeps_the_current_copy(make_db) -> None:
    """F07: restoring a snapshot rolls the database back and first copies the current one."""
    db = make_db()
    add_note(db, "before")
    snapshot = create_backup(db.path, db.backups_dir, "snapshot")
    add_note(db, "after")
    assert labels_in(db.path) == ["before", "after"]

    safety = restore_backup(db.path, db.backups_dir, snapshot)

    assert labels_in(db.path) == ["before"]
    assert rows_in(db.path, "PRAGMA integrity_check") == [("ok",)]
    assert safety is not None and safety.is_file()
    assert labels_in(safety) == ["before", "after"]


def test_restore_refuses_a_file_that_is_not_a_library(tmp_path) -> None:
    backups = tmp_path / "backups"
    garbage = tmp_path / "garbage.db"
    garbage.write_bytes(b"not a database")
    with pytest.raises(sqlite3.DatabaseError):
        restore_backup(tmp_path / "live.db", backups, garbage)

    # A valid but empty SQLite database is missing the BookmarkFlow tables.
    empty = tmp_path / "empty.db"
    sqlite3.connect(empty).close()
    with pytest.raises(sqlite3.DatabaseError):
        restore_backup(tmp_path / "live2.db", backups, empty)


def test_restore_refuses_missing_source_and_a_live_database(make_db) -> None:
    db = make_db()
    snapshot = create_backup(db.path, db.backups_dir, "snap")
    with pytest.raises(FileNotFoundError):
        restore_backup(db.path, db.backups_dir, db.backups_dir / "nope.db")

    wal = db.path.with_name(db.path.name + "-wal")
    wal.write_bytes(b"pending")
    try:
        with pytest.raises(RuntimeError):
            restore_backup(db.path, db.backups_dir, snapshot)
    finally:
        wal.unlink(missing_ok=True)
