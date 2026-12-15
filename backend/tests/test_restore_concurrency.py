"""Test races at SQLite backup boundaries with disposable databases."""

import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

import pytest

from app.db import SCHEMA_STATEMENTS, Database
from app.services import backup
from app.services.audit import record


def note(db: Database, label: str) -> None:
    with db.transaction() as conn:
        record(conn, action="note", label=label)


def titles(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as conn:
        return [row[0] for row in conn.execute("SELECT label FROM audit_log ORDER BY id")]


def test_no_sqlite_writer_can_commit_between_safety_backup_and_promotion(make_db, monkeypatch):
    db = make_db()
    note(db, "snapshot")
    source = backup.create_backup(db.path, db.backups_dir, "snapshot")
    note(db, "last committed before restore")
    raw_connect = sqlite3.connect
    write_codes = []

    class WriteAfterSafetyCopy(sqlite3.Connection):
        def backup(self, dst: sqlite3.Connection, **kwargs) -> None:
            super().backup(dst, **kwargs)
            name = dst.execute("PRAGMA database_list").fetchone()[2]
            if name.endswith("-before-restore.db"):
                try:
                    with closing(raw_connect(db.path, timeout=0.1, isolation_level=None)) as other:
                        other.execute("UPDATE audit_log SET label = 'raced transaction' WHERE id=1")
                except sqlite3.OperationalError as exc:
                    write_codes.append(exc.sqlite_errorcode)
                else:
                    write_codes.append(sqlite3.SQLITE_OK)

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: raw_connect(
        *a, **kw, factory=WriteAfterSafetyCopy
    ))
    safety = backup.restore_backup(db.path, db.backups_dir, source)

    assert write_codes == [sqlite3.SQLITE_BUSY]
    assert safety is not None
    assert titles(safety) == ["snapshot", "last committed before restore"]
    assert titles(db.path) == ["snapshot"]


def test_a_restore_for_a_missing_library_never_clobbers_a_new_file(make_db, tmp_path, monkeypatch):
    source_db = make_db()
    note(source_db, "snapshot")
    source = backup.create_backup(source_db.path, source_db.backups_dir, "snapshot")
    target = Database(tmp_path / "new" / "bookmarkflow.db")
    original = shutil.copyfile

    def create_target_during_copy(path, dst):
        original(path, dst)
        if path == source:
            target.init_schema()
            note(target, "created by someone else")

    monkeypatch.setattr(shutil, "copyfile", create_target_during_copy)
    with pytest.raises(FileExistsError):
        backup.restore_backup(target.path, target.backups_dir, source)

    assert titles(source) == ["snapshot"]
    assert titles(target.path) == ["created by someone else"]
    assert not target.backups_dir.exists()


def test_simultaneous_regular_backups_reserve_distinct_paths(make_db, monkeypatch):
    db = make_db()
    note(db, "snapshot")
    barrier = Barrier(2)
    original = backup._next_stamp

    def next_stamp(basedir: Path) -> str:
        value = original(basedir)
        barrier.wait(timeout=5)
        return value

    monkeypatch.setattr(backup, "_next_stamp", next_stamp)
    with ThreadPoolExecutor(max_workers=2) as pool:
        calls = [
            pool.submit(backup.create_backup, db.path, db.backups_dir, "same") for _ in range(2)
        ]
        first, second = (call.result(timeout=10) for call in calls)

    assert first != second
    assert titles(first) == titles(second) == ["snapshot"]


@pytest.mark.parametrize("suffix", ["-journal", "-wal", "-shm"])
def test_missing_destination_with_leftover_sidecars_is_not_published(make_db, tmp_path, suffix):
    db = make_db()
    source = backup.create_backup(db.path, db.backups_dir, "snapshot")
    target = tmp_path / "missing.db"
    leftover = target.with_name(target.name + suffix)
    leftover.write_bytes(b"old sidecar; don't overwrite or delete it")

    with pytest.raises(RuntimeError):
        backup.restore_backup(target, tmp_path / "safety", source)

    assert not target.exists()
    assert leftover.read_bytes() == b"old sidecar; don't overwrite or delete it"


def test_archived_wal_mode_source_stays_untouched(make_db, tmp_path):
    db = make_db()
    note(db, "archived")
    source = backup.create_backup(db.path, db.backups_dir, "archived")
    contents = source.read_bytes()
    assert contents[18:20] == b"\x02\x02"  # header advertises WAL, but this is a complete backup
    restored = tmp_path / "fresh.db"

    assert backup.restore_backup(restored, tmp_path / "safety", source) is None

    assert titles(restored) == ["archived"]
    assert sorted(path.name for path in source.parent.iterdir()) == [source.name]
    assert source.read_bytes() == contents


@pytest.mark.parametrize("fault", ["check", "autoincrement", "extra_table", "unicode_column"])
def test_restore_requires_the_canonical_constraints_and_objects(make_db, tmp_path, fault):
    current = make_db()
    note(current, "kept")
    source = tmp_path / "altered.db"
    with closing(sqlite3.connect(source)) as conn:
        for ddl in SCHEMA_STATEMENTS:
            if fault == "check":
                ddl = ddl.replace("CHECK (order_origin IN ('legacy', 'input'))", "")
            elif fault == "autoincrement":
                ddl = ddl.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "INTEGER PRIMARY KEY")
            elif fault == "unicode_column":
                ddl = ddl.replace("title_locked", "title_loc\N{KELVIN SIGN}ed")
            conn.execute(ddl)
        if fault == "extra_table":
            conn.execute("CREATE TABLE unrelated(id INTEGER PRIMARY KEY)")
        conn.execute("PRAGMA user_version = 3")

    with pytest.raises(sqlite3.DatabaseError):
        backup.restore_backup(current.path, current.backups_dir, source)

    assert titles(current.path) == ["kept"]
    assert not current.backups_dir.exists()


def test_a_cleanup_error_does_not_turn_a_committed_restore_into_a_failure(make_db, monkeypatch):
    db = make_db()
    note(db, "snapshot")
    source = backup.create_backup(db.path, db.backups_dir, "snapshot")
    note(db, "keep in safety")
    original = shutil.rmtree

    def fail_staging_cleanup(path, *args, **kwargs):
        if Path(path).name.startswith(".restoring-"):
            raise PermissionError("staging directory occupied")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", fail_staging_cleanup)
    safety = backup.restore_backup(db.path, db.backups_dir, source)

    assert titles(db.path) == ["snapshot"]
    assert safety is not None
    assert titles(safety) == ["snapshot", "keep in safety"]


def test_a_v2_database_upgraded_by_bookmarkflow_is_a_valid_v3_archive(tmp_path):
    db = Database(tmp_path / "legacy.db")
    fixture = Path(__file__).with_name("fixtures") / "schema_v2.sql"
    with closing(sqlite3.connect(db.path)) as conn:
        conn.executescript(fixture.read_text(encoding="utf-8"))
        conn.execute("PRAGMA user_version = 2")
    pinned = db.migrate_v2()
    note(db, "migrated")
    source = backup.create_backup(db.path, db.backups_dir, "migrated")
    target = tmp_path / "restored.db"

    assert backup.restore_backup(target, db.backups_dir, source) is None

    assert titles(target) == ["migrated"]
    with closing(sqlite3.connect(pinned)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (2,)
