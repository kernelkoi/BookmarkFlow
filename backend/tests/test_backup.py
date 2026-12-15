"""Database backups: content, naming, ordering and retention."""

import os
import re
import shutil
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.db import Database
from app.services.audit import record
from app.services.backup import BackupInfo, create_backup, list_backups, restore_backup
from tests.app_helpers import running_client

NAME_RE = re.compile(r"bookmarkflow-\d{8}-\d{6}-[A-Za-z0-9_-]+\.db\Z")
ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
BACKEND_DIR = Path(__file__).resolve().parents[1]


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


def _live_db_with_backup(make_db) -> tuple[Database, Path]:
    db = make_db()
    add_note(db, "live")
    return db, create_backup(db.path, db.backups_dir, "prior")


def _source_library(path: Path, label: str = "from source") -> None:
    """A valid v3 library, for tests that then break one thing about it."""
    db = Database(path)
    db.init_schema()
    add_note(db, label)


def _execute(path: Path, *statements: str) -> None:
    conn = sqlite3.connect(path, isolation_level=None)
    try:
        for statement in statements:
            conn.execute(statement)
    finally:
        conn.close()


def _strip_foreign_keys(path: Path) -> None:
    """Keep every table and column but rewrite the stored schema without REFERENCES clauses."""
    references = re.compile(r"\s+REFERENCES\s+\w+\s*\([^)]*\)(?:\s+ON\s+DELETE\s+CASCADE)?")
    conn = sqlite3.connect(path, isolation_level=None)
    try:
        version = conn.execute("PRAGMA schema_version").fetchone()[0]
        conn.execute("PRAGMA writable_schema = ON")
        rows = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'table' AND sql IS NOT NULL"
        ).fetchall()
        for name, sql in rows:
            stripped = references.sub("", sql)
            if stripped != sql:
                conn.execute("UPDATE sqlite_master SET sql = ? WHERE name = ?", (stripped, name))
        conn.execute(f"PRAGMA schema_version = {version + 1}")
    finally:
        conn.close()


def _add_orphan_item(path: Path) -> None:
    conn = sqlite3.connect(path)  # foreign keys are off by default on a plain connection
    try:
        conn.execute(
            "INSERT INTO resources (url, url_norm, title, created_at, updated_at) "
            "VALUES ('https://example.com/orphan', 'https://example.com/orphan', '', "
            "'2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
        )
        conn.execute("INSERT INTO items (source_id, resource_id) VALUES (999, 1)")
        conn.commit()
    finally:
        conn.close()


def _add_item_with_missing_folder(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "INSERT INTO sources (kind, name, location, imported_at) "
            "VALUES ('html_file', 'synthetic', 'bookmarks.html', '2026-01-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO resources (url, url_norm, title, created_at, updated_at) "
            "VALUES ('https://example.com/no-folder', 'https://example.com/no-folder', '', "
            "'2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
        )
        conn.execute("INSERT INTO items (source_id, folder_id, resource_id) VALUES (1, 999, 1)")
        conn.commit()
    finally:
        conn.close()


def _add_folder_cycle(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "INSERT INTO sources (kind, name, location, imported_at) "
            "VALUES ('html_file', 'synthetic', 'bookmarks.html', '2026-01-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO folders (id, source_id, parent_id, name) "
            "VALUES (1, 1, 2, 'a'), (2, 1, 1, 'b')"
        )
        conn.commit()
    finally:
        conn.close()


def _assert_no_staging_left(db: Database) -> None:
    """Neither success nor refusal may leave a unique restore staging directory."""
    assert not list(db.path.parent.glob(".restoring-*"))


def _assert_restore_refused(db: Database, source: Path, prior: Path) -> None:
    """A refused source costs neither the live rows, the source nor any backup."""
    source_bytes = source.read_bytes()
    backups_before = {path.name: path.read_bytes() for path in db.backups_dir.iterdir()}
    with pytest.raises(sqlite3.DatabaseError):
        restore_backup(db.path, db.backups_dir, source)
    assert labels_in(db.path) == ["live"]
    assert source.read_bytes() == source_bytes
    assert prior.read_bytes() == backups_before[prior.name]
    assert {path.name: path.read_bytes() for path in db.backups_dir.iterdir()} == backups_before
    live_files = {path.name for path in db.path.parent.glob(db.path.name + "*")}
    assert live_files <= {
        db.path.name,
        db.path.name + "-wal",
        db.path.name + "-shm",
        db.path.name + ".lock",
    }
    _assert_no_staging_left(db)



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


def test_restoring_the_oldest_default_backup_keeps_it_and_can_be_rolled_back(make_db) -> None:
    db = make_db()
    add_note(db, "base")
    oldest = create_backup(db.path, db.backups_dir, "manual")
    latest = oldest
    for step in range(19):
        add_note(db, f"step-{step}")
        latest = create_backup(db.path, db.backups_dir, "manual")
    add_note(db, "after")
    assert len(list_backups(db.backups_dir)) == 20

    oldest_bytes = oldest.read_bytes()
    latest_bytes = latest.read_bytes()
    safety = restore_backup(db.path, db.backups_dir, oldest)

    # The restore source is the oldest member of a full rotation: taking the safety copy must
    # neither delete it nor change its bytes.
    assert oldest.is_file() and oldest.read_bytes() == oldest_bytes
    assert latest.is_file() and latest.read_bytes() == latest_bytes
    assert labels_in(db.path) == ["base"]
    assert safety is not None and safety.is_file()
    assert safety.name.endswith("-before-restore.db")
    full_state = ["base", *(f"step-{step}" for step in range(19)), "after"]
    assert labels_in(safety) == full_state

    # The safety copy is itself restorable, so the restore can be rolled back; it survives as
    # the source of that second restore.
    safety_bytes = safety.read_bytes()
    rolled_back = restore_backup(db.path, db.backups_dir, safety)
    assert labels_in(db.path) == full_state
    assert safety.is_file() and safety.read_bytes() == safety_bytes
    assert rolled_back is not None and labels_in(rolled_back) == ["base"]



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


@pytest.mark.parametrize(
    "break_source",
    [
        pytest.param(lambda path: _execute(path, "PRAGMA user_version = 99"), id="unknown-version"),
        pytest.param(lambda path: _execute(path, "PRAGMA user_version = 2"), id="legacy-v2"),
    ],
)
def test_restore_refuses_a_schema_version_it_does_not_serve(
    make_db, tmp_path, break_source
) -> None:
    db, prior = _live_db_with_backup(make_db)
    source = tmp_path / "bad-version.db"
    _source_library(source)
    break_source(source)
    _assert_restore_refused(db, source, prior)


@pytest.mark.parametrize(
    "break_source",
    [
        pytest.param(lambda path: _execute(path, "DROP TABLE audit_log"), id="missing-audit-log"),
        pytest.param(
            lambda path: _execute(path, "ALTER TABLE items DROP COLUMN external_guid"),
            id="missing-column",
        ),
    ],
)
def test_restore_refuses_a_library_missing_tables_or_columns(
    make_db, tmp_path, break_source
) -> None:
    db, prior = _live_db_with_backup(make_db)
    source = tmp_path / "bad-structure.db"
    _source_library(source)
    break_source(source)
    _assert_restore_refused(db, source, prior)


def test_restore_refuses_matching_columns_without_foreign_key_constraints(
    make_db, tmp_path
) -> None:
    db, prior = _live_db_with_backup(make_db)
    source = tmp_path / "no-foreign-keys.db"
    _source_library(source)
    _strip_foreign_keys(source)
    assert rows_in(source, "PRAGMA foreign_key_list(items)") == []
    assert rows_in(source, "PRAGMA user_version") == [(3,)]
    _assert_restore_refused(db, source, prior)


def test_restore_refuses_foreign_key_orphans(make_db, tmp_path) -> None:
    db, prior = _live_db_with_backup(make_db)
    source = tmp_path / "orphan.db"
    _source_library(source)
    _add_orphan_item(source)
    assert rows_in(source, "PRAGMA foreign_key_check") != []
    _assert_restore_refused(db, source, prior)


@pytest.mark.parametrize(
    "break_source",
    [
        pytest.param(_add_item_with_missing_folder, id="missing-folder-parent"),
        pytest.param(_add_folder_cycle, id="folder-cycle"),
    ],
)
def test_restore_refuses_invalid_parent_trees(make_db, tmp_path, break_source) -> None:
    db, prior = _live_db_with_backup(make_db)
    source = tmp_path / "bad-tree.db"
    _source_library(source)
    break_source(source)
    # These parents are outside SQLite's own foreign keys; the application has to check them.
    assert rows_in(source, "PRAGMA foreign_key_check") == []
    _assert_restore_refused(db, source, prior)


def test_restore_refuses_an_open_database_whose_wal_is_empty(make_db) -> None:
    db = make_db()
    add_note(db, "snapshot")
    snapshot = create_backup(db.path, db.backups_dir, "snap")
    add_note(db, "last commit")
    keeper = sqlite3.connect(db.path, isolation_level=None)
    try:
        # A real, idle connection: the WAL exists but is already truncated to zero bytes, so its
        # size alone must not be read as "nothing is using this database".
        assert keeper.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        keeper.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        wal = db.path.with_name(db.path.name + "-wal")
        assert wal.is_file() and wal.stat().st_size == 0
        backups_before = {info.filename for info in list_backups(db.backups_dir)}
        snapshot_bytes = snapshot.read_bytes()

        with pytest.raises(RuntimeError):
            restore_backup(db.path, db.backups_dir, snapshot)

        assert [row[0] for row in keeper.execute("SELECT label FROM audit_log ORDER BY id")] == [
            "snapshot",
            "last commit",
        ]
        assert labels_in(db.path) == ["snapshot", "last commit"]
        assert snapshot.read_bytes() == snapshot_bytes
        assert {info.filename for info in list_backups(db.backups_dir)} == backups_before
        _assert_no_staging_left(db)
    finally:
        keeper.close()

    safety = restore_backup(db.path, db.backups_dir, snapshot)
    assert labels_in(db.path) == ["snapshot"]
    assert safety is not None and labels_in(safety) == ["snapshot", "last commit"]
    _assert_no_staging_left(db)


def test_restore_refuses_a_source_that_does_not_exist(tmp_path) -> None:
    db_path = tmp_path / "missing-parent" / "bookmarkflow.db"
    backups = tmp_path / "backups"
    with pytest.raises(FileNotFoundError):
        restore_backup(db_path, backups, tmp_path / "nope.db")
    assert not backups.exists()
    assert not db_path.parent.exists()


def _cli_restore(backup: Path, cwd: Path) -> list[str]:
    return [
        sys.executable,
        "-X",
        "utf8",
        "-m",
        "app",
        "--restore",
        os.path.relpath(backup, cwd),
    ]


def test_cli_restore_refuses_a_running_service_then_succeeds_and_rolls_back(tmp_path) -> None:
    data_dir = tmp_path / "data"
    db = Database(data_dir / "bookmarkflow.db")
    db.init_schema()
    add_note(db, "before snapshot")
    snapshot = create_backup(db.path, db.backups_dir, "cli-snapshot")
    add_note(db, "last commit")
    backups_before = {info.filename for info in list_backups(db.backups_dir)}
    env = os.environ | {
        "BOOKMARKFLOW_DATA_DIR": str(data_dir),
        "BOOKMARKFLOW_BROWSER_BASE_DIR": str(tmp_path / "browsers"),
    }
    cwd = BACKEND_DIR
    try:
        os.path.relpath(snapshot, cwd)
    except ValueError:
        # Windows cannot express a relative path across drives. Run from the data directory and
        # let PYTHONPATH find the package, still passing the backup as a relative path.
        cwd = data_dir
        env["PYTHONPATH"] = str(BACKEND_DIR)

    def run_restore(backup: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            _cli_restore(backup, cwd),
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )

    with running_client(tmp_path):
        refused = run_restore(snapshot)
        assert refused.returncode == 1, refused.stdout + refused.stderr
        assert "恢复失败" in refused.stderr
        assert labels_in(db.path) == ["before snapshot", "last commit"]
        assert {info.filename for info in list_backups(db.backups_dir)} == backups_before
        _assert_no_staging_left(db)

    restored = run_restore(snapshot)
    assert restored.returncode == 0, restored.stdout + restored.stderr
    assert labels_in(db.path) == ["before snapshot"]
    safety = next(
        path for path in db.backups_dir.iterdir() if path.name.endswith("-before-restore.db")
    )
    assert labels_in(safety) == ["before snapshot", "last commit"]
    _assert_no_staging_left(db)

    rolled_back = run_restore(safety)
    assert rolled_back.returncode == 0, rolled_back.stdout + rolled_back.stderr
    assert labels_in(db.path) == ["before snapshot", "last commit"]
    assert snapshot.is_file()
    _assert_no_staging_left(db)
