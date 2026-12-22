"""Foundation pieces: settings, error mapping, schema, version checks and transactions."""

import dataclasses
import json
import sqlite3
from pathlib import Path

import pytest

from app import __version__
from app.db import SCHEMA_STATEMENTS, SCHEMA_VERSION, Database, check_compatible
from app.errors import ApiError, conflict, invalid, not_found
from app.services.audit import record, undo_top_id
from app.settings import (
    REPO_ROOT,
    Settings,
    default_browser_base_dir,
    load_settings,
)

DESIGN_TABLES = {
    "sources",
    "folders",
    "resources",
    "items",
    "ws_folders",
    "ws_items",
    "audit_log",
}
DESIGN_INDEXES = {
    "items_source",
    "items_folder",
    "items_resource",
    "items_source_folder_position",
    "folders_source_parent_position",
    "ws_items_folder_resource",
    "ws_items_folder",
    "ws_items_resource",
    "ws_items_folder_position",
    "ws_folders_parent_position",
    "audit_log_created",
}
FIXTURE_DIR = Path(__file__).parent / "fixtures"
ENV_NAMES = ("DATA_DIR", "HOST", "PORT", "BROWSER_BASE_DIR", "MAX_UPLOAD_MB", "BACKUP_KEEP")


def objects_in(path: Path, kind: str) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        sql = "SELECT name FROM sqlite_master WHERE type = ?"
        return {row[0] for row in conn.execute(sql, (kind,))}
    finally:
        conn.close()


def pragma(path: Path, name: str):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(f"PRAGMA {name}").fetchone()[0]
    finally:
        conn.close()


def schema_signature(path: Path) -> dict:
    """Table columns, foreign keys and index definitions, independent of the DDL text."""
    conn = sqlite3.connect(path)
    try:
        tables = sorted(
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        )
        columns = {
            table: [tuple(row) for row in conn.execute(f"PRAGMA table_info({table})")]
            for table in tables
        }
        foreign_keys = {
            table: [tuple(row) for row in conn.execute(f"PRAGMA foreign_key_list({table})")]
            for table in tables
        }
        indexes: dict[str, tuple] = {}
        for name, table in conn.execute(
            "SELECT name, tbl_name FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL"
        ):
            (_, _, unique, origin, partial) = next(
                row for row in conn.execute(f"PRAGMA index_list({table})") if row[1] == name
            )
            info = [tuple(row) for row in conn.execute(f"PRAGMA index_info({name})")]
            indexes[name] = (table, unique, origin, partial, info)
        return {
            "tables": tables,
            "columns": columns,
            "foreign_keys": foreign_keys,
            "indexes": indexes,
        }
    finally:
        conn.close()


def test_version_constants() -> None:
    assert __version__ == "0.2.0"
    assert SCHEMA_VERSION == 3
    assert sum(statement.count("AUTOINCREMENT") for statement in SCHEMA_STATEMENTS) == 7


def test_default_settings(monkeypatch, tmp_path) -> None:
    settings = Settings()
    assert settings == Settings(
        data_dir=REPO_ROOT / "data",
        host="127.0.0.1",
        port=8000,
        browser_base_dir=Path.home() / "AppData" / "Local",
        max_upload_mb=50,
        backup_keep=20,
    )
    assert REPO_ROOT == Path(__file__).resolve().parents[2]
    with pytest.raises(dataclasses.FrozenInstanceError):
        settings.port = 1

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert default_browser_base_dir() == Path(tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", "   ")
    assert default_browser_base_dir() == Path.home() / "AppData" / "Local"
    monkeypatch.delenv("LOCALAPPDATA")
    assert default_browser_base_dir() == Path.home() / "AppData" / "Local"


def test_load_settings_reads_the_environment(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("BOOKMARKFLOW_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BOOKMARKFLOW_HOST", " 0.0.0.0 ")
    monkeypatch.setenv("BOOKMARKFLOW_PORT", "9000")
    monkeypatch.setenv("BOOKMARKFLOW_BROWSER_BASE_DIR", str(tmp_path / "browsers"))
    monkeypatch.setenv("BOOKMARKFLOW_MAX_UPLOAD_MB", "5")
    monkeypatch.setenv("BOOKMARKFLOW_BACKUP_KEEP", "3")
    assert load_settings() == Settings(
        data_dir=Path(tmp_path / "data"),
        host="0.0.0.0",
        port=9000,
        browser_base_dir=Path(tmp_path / "browsers"),
        max_upload_mb=5,
        backup_keep=3,
    )


def test_load_settings_keeps_defaults_for_unset_or_blank_values(monkeypatch) -> None:
    for name in ENV_NAMES:
        monkeypatch.delenv(f"BOOKMARKFLOW_{name}", raising=False)
    monkeypatch.setenv("BOOKMARKFLOW_HOST", "  ")
    monkeypatch.setenv("BOOKMARKFLOW_PORT", "")
    assert load_settings() == Settings()


@pytest.mark.parametrize("name", ["PORT", "MAX_UPLOAD_MB", "BACKUP_KEEP"])
def test_load_settings_rejects_non_integers(monkeypatch, name: str) -> None:
    monkeypatch.setenv(f"BOOKMARKFLOW_{name}", "many")
    with pytest.raises(ValueError, match=f"BOOKMARKFLOW_{name}"):
        load_settings()


def test_error_helpers_map_to_status_and_code() -> None:
    missing = not_found("来源不存在")
    assert (missing.status_code, missing.code, missing.message) == (404, "not_found", "来源不存在")
    assert str(missing) == "来源不存在"
    assert not_found("来源不存在", code="source_not_found").code == "source_not_found"
    assert conflict("browser_busy", "书签文件被占用").detail() == {
        "code": "browser_busy",
        "message": "书签文件被占用",
    }
    assert invalid("duplicate_filename", "重复的文件名").detail() == {
        "code": "duplicate_filename",
        "message": "重复的文件名",
    }
    server = ApiError(500, "legacy_database", "旧库")
    assert (server.status_code, server.detail()) == (
        500,
        {"code": "legacy_database", "message": "旧库"},
    )
    assert ApiError(409, "url_exists", "地址已存在", {"id": 7}).detail() == {
        "code": "url_exists",
        "message": "地址已存在",
        "id": 7,
    }
    assert isinstance(missing, Exception)


def test_database_defaults(tmp_path) -> None:
    path = tmp_path / "data" / "bookmarkflow.db"
    db = Database(path)
    assert db.path == path
    assert db.settings == Settings(data_dir=path.parent)
    assert db.backups_dir == path.parent / "backups"
    settings = Settings(data_dir=tmp_path / "elsewhere")
    assert Database(path, settings).settings is settings
    assert Database(path, settings).backups_dir == tmp_path / "elsewhere" / "backups"


def test_init_schema_creates_the_design_tables_in_a_new_directory(tmp_path) -> None:
    path = tmp_path / "nested" / "data" / "bookmarkflow.db"
    Database(path).init_schema()
    assert path.is_file()
    assert objects_in(path, "table") == DESIGN_TABLES | {"sqlite_sequence"}
    assert objects_in(path, "index") >= DESIGN_INDEXES
    assert pragma(path, "user_version") == 3
    assert pragma(path, "journal_mode") == "wal"


def test_connect_yields_independent_configured_connections(make_db) -> None:
    db = make_db()
    first, second = db.connect(), db.connect()
    try:
        assert first is not second
        for conn in (first, second):
            assert conn.row_factory is sqlite3.Row
            assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert first.execute("SELECT 41 + 1 AS answer").fetchone()["answer"] == 42
    finally:
        first.close()
        second.close()


def test_init_schema_is_idempotent_and_keeps_data(make_db) -> None:
    db = make_db()
    with db.transaction() as conn:
        record(conn, action="note", label="kept")
    tables = objects_in(db.path, "table")
    db.init_schema()
    db.init_schema()
    assert objects_in(db.path, "table") == tables
    assert pragma(db.path, "user_version") == 3
    conn = db.connect()
    try:
        assert [row["label"] for row in conn.execute("SELECT label FROM audit_log")] == ["kept"]
    finally:
        conn.close()


def test_init_schema_repairs_missing_performance_index(make_db) -> None:
    db = make_db()
    with db.transaction() as conn:
        conn.execute("DROP INDEX items_resource_source")
    db.init_schema()
    with db.read_snapshot() as conn:
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'items_resource_source'"
        ).fetchone() is not None


def test_transaction_commits_on_success_and_rolls_back_on_error(make_db) -> None:
    db = make_db()
    with pytest.raises(RuntimeError, match="boom"):
        with db.transaction() as rolled_back:
            rolled_back.execute("INSERT INTO ws_folders (name, created_at) VALUES ('lost', 'x')")
            assert rolled_back.in_transaction is True
            raise RuntimeError("boom")
    with db.transaction() as committed:
        assert committed.in_transaction is True
        committed.execute("INSERT INTO ws_folders (name, created_at) VALUES ('kept', 'x')")
    conn = db.connect()
    try:
        assert [row["name"] for row in conn.execute("SELECT name FROM ws_folders")] == ["kept"]
    finally:
        conn.close()
    for used in (rolled_back, committed):
        with pytest.raises(sqlite3.ProgrammingError):
            used.execute("SELECT 1")  # the connection is closed when the block ends


def test_transaction_rolls_back_on_keyboard_interrupt(make_db) -> None:
    db = make_db()
    with pytest.raises(KeyboardInterrupt):
        with db.transaction() as conn:
            conn.execute("INSERT INTO ws_folders (name, created_at) VALUES ('lost', 'x')")
            raise KeyboardInterrupt
    conn = db.connect()
    try:
        assert conn.execute("SELECT COUNT(*) FROM ws_folders").fetchone()[0] == 0
    finally:
        conn.close()


def test_foreign_keys_are_enforced(make_db) -> None:
    db = make_db()
    with pytest.raises(sqlite3.IntegrityError), db.transaction() as conn:
        conn.execute("INSERT INTO items (source_id, resource_id) VALUES (1, 1)")


def _legacy_database(path: Path) -> None:
    path.parent.mkdir(parents=True)
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE bookmarks (id INTEGER PRIMARY KEY, url TEXT NOT NULL UNIQUE);"
        "CREATE TABLE folders (id INTEGER PRIMARY KEY, path TEXT NOT NULL);"
        "INSERT INTO bookmarks (url) VALUES ('https://example.com/demo');"
    )
    conn.commit()
    conn.close()


def test_legacy_demo_database_is_refused_and_left_alone(tmp_path) -> None:
    path = tmp_path / "data" / "bookmarkflow.db"
    _legacy_database(path)
    with pytest.raises(ApiError) as exc_info:
        Database(path).init_schema()
    assert (exc_info.value.status_code, exc_info.value.code) == (500, "legacy_database")
    assert "旧 demo" in exc_info.value.message and "移走" in exc_info.value.message
    # No migration happened: the old tables and their rows are untouched.
    assert objects_in(path, "table") == {"bookmarks", "folders"}
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("SELECT url FROM bookmarks").fetchall() == [("https://example.com/demo",)]
    finally:
        conn.close()


@pytest.mark.parametrize("version", [1, 4, 99])
def test_unknown_schema_version_is_refused(tmp_path, version: int) -> None:
    path = tmp_path / "data" / "bookmarkflow.db"
    path.parent.mkdir(parents=True)
    sqlite3.connect(path).close()
    assert pragma(path, "user_version") == 0
    conn = sqlite3.connect(path)
    conn.execute(f"PRAGMA user_version = {version}")
    conn.close()
    with pytest.raises(ApiError) as exc_info:
        Database(path).init_schema()
    assert (exc_info.value.status_code, exc_info.value.code) == (
        500,
        "unsupported_schema_version",
    )
    assert str(version) in exc_info.value.message and "3" in exc_info.value.message
    assert objects_in(path, "table") == set()  # nothing was created on top of it


def test_check_compatible_accepts_the_current_version(make_db) -> None:
    db = make_db()
    conn = db.connect()
    try:
        check_compatible(conn)  # must not raise
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert pragma(db.path, "user_version") == 3
    finally:
        conn.close()


# ---------------------------------------------------------- v2 → v3 explicit migration


def make_v2_db(tmp_path: Path, name: str = "old") -> Database:
    """Build a real v2 database from the frozen baseline DDL, with mixed sibling order."""
    data_dir = tmp_path / name
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "bookmarkflow.db"
    conn = sqlite3.connect(path)
    try:
        conn.executescript((FIXTURE_DIR / "schema_v2.sql").read_text(encoding="utf-8"))
        conn.execute("PRAGMA user_version = 2")
        conn.executemany(
            "INSERT INTO sources (id, kind, name, location, imported_at) "
            "VALUES (?, 'html_file', ?, ?, '2026-01-01T00:00:00Z')",
            [(1, "sample", "sample.html"), (7, "other", "other.html")],
        )
        conn.executemany(
            "INSERT INTO resources (id, url, url_norm, title, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            [
                (10, "https://a.example", "a.example", "A"),
                (11, "https://b.example", "b.example", "B"),
            ],
        )
        # Source 1 root: two bookmarks whose stored position order is the reverse of their id
        # order (id 8 at position 1, id 4 at position 9), then folder F1 at position 3.
        # Migration must follow the stored order, not the id order.
        conn.executemany(
            "INSERT INTO items (id, source_id, folder_id, resource_id, original_title, position) "
            "VALUES (?, 1, 0, ?, ?, ?)",
            [(4, 10, "A", 9), (8, 11, "B", 1)],
        )
        conn.execute(
            "INSERT INTO folders (id, source_id, parent_id, name, position) "
            "VALUES (5, 1, 0, 'F1', 3)"
        )
        conn.execute(
            "INSERT INTO items (id, source_id, folder_id, resource_id, original_title, position) "
            "VALUES (9, 7, 0, 11, 'B in other', 0)"
        )
        # Workspace root: folders and items each had their own 0-based sequence; both must be
        # remapped into one continuous per-parent sequence, bookmarks first.
        conn.executemany(
            "INSERT INTO ws_folders (id, parent_id, name, position, created_at) "
            "VALUES (?, 0, ?, ?, '2026-01-01T00:00:00Z')",
            [(2, "W1", 1), (6, "W2", 0)],
        )
        conn.executemany(
            "INSERT INTO ws_items (id, folder_id, resource_id, position) VALUES (?, 0, ?, ?)",
            [(3, 10, 1), (12, 11, 0)],
        )
        conn.executemany(
            "INSERT INTO audit_log (id, action, label, undo_json, created_at) "
            "VALUES (?, ?, ?, ?, '2026-01-01T00:00:00Z')",
            [
                (1, "import", "old import", json.dumps({"source_id": 1})),
                (2, "note", "old note", None),
            ],
        )
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
    finally:
        conn.close()
    settings = Settings(data_dir=data_dir, browser_base_dir=data_dir / "browsers")
    db = Database(path, settings)
    conn = db.connect()
    try:
        conn.execute("PRAGMA journal_mode = WAL").fetchone()
    finally:
        conn.close()
    return db


def rows_in(path: Path, sql: str) -> list[tuple]:
    conn = sqlite3.connect(path)
    try:
        return [tuple(row) for row in conn.execute(sql)]
    finally:
        conn.close()


def rows(db: Database, sql: str) -> list[tuple]:
    return rows_in(db.path, sql)


def test_v2_requires_explicit_migration_on_ordinary_start(tmp_path: Path) -> None:
    db = make_v2_db(tmp_path)
    with pytest.raises(ApiError) as failure:
        db.init_schema()
    assert (failure.value.status_code, failure.value.code) == (409, "migration_required")
    assert rows(db, "PRAGMA user_version") == [(2,)]
    assert "order_origin" not in {row[1] for row in rows(db, "PRAGMA table_info(sources)")}
    assert list(db.fixed_backups_dir.glob("*.db")) == []


def test_v2_migration_keeps_ids_and_archives_legacy_undo(tmp_path: Path) -> None:
    db = make_v2_db(tmp_path)
    before_ids = {
        name: rows(db, f"SELECT id FROM {name} ORDER BY id")
        for name in ("resources", "folders", "items", "ws_folders", "ws_items")
    }
    backup = db.migrate_v2()

    after_ids = {
        name: rows(db, f"SELECT id FROM {name} ORDER BY id")
        for name in ("resources", "folders", "items", "ws_folders", "ws_items")
    }
    assert before_ids == after_ids
    # Mixed siblings: two bookmarks first, then the folder, in one continuous sequence.
    assert rows(
        db,
        "SELECT kind, position FROM ("
        "SELECT 'bookmark' AS kind, position FROM items WHERE source_id = 1 AND folder_id = 0 "
        "UNION ALL "
        "SELECT 'folder' AS kind, position FROM folders WHERE source_id = 1 AND parent_id = 0) "
        "ORDER BY position",
    ) == [("bookmark", 0), ("bookmark", 1), ("folder", 2)]

    columns = {name: {row[1] for row in rows(db, f"PRAGMA table_info({name})")} for name in
               ("sources", "folders", "items", "ws_items")}
    assert "order_origin" in columns["sources"] and "revision" in columns["sources"]
    assert {"root_kind", "external_guid"} <= columns["folders"]
    assert {"original_url", "external_id", "external_guid"} <= columns["items"]
    assert {"original_title", "original_url"} <= columns["ws_items"]
    assert rows(db, "SELECT DISTINCT order_origin, revision FROM sources") == [("legacy", None)]
    assert rows(db, "SELECT original_url FROM items WHERE source_id = 1") == [(None,), (None,)]
    assert rows(db, "SELECT original_title, original_url FROM ws_items ORDER BY id") == [
        (None, None), (None, None)
    ]
    assert rows(db, "SELECT root_kind, external_guid FROM folders") == [(None, None)]

    historical_audit_ids = rows(db, "SELECT id FROM audit_log ORDER BY id")
    assert historical_audit_ids == [(1,), (2,)]
    assert rows(db, "SELECT label FROM audit_log ORDER BY id") == [("old import",), ("old note",)]
    archived_audit_ids = rows_in(backup, "SELECT id FROM audit_log ORDER BY id")
    assert historical_audit_ids == archived_audit_ids
    assert rows_in(backup, "SELECT undo_json FROM audit_log WHERE id = 1") == [
        (json.dumps({"source_id": 1}),)
    ]
    assert undo_top_id(db) is None

    assert backup.parent == db.fixed_backups_dir
    assert rows_in(backup, "PRAGMA user_version") == [(2,)]
    assert rows_in(backup, "PRAGMA integrity_check") == [("ok",)]
    assert db.init_schema() is None  # v3 is idempotently openable
    assert rows(db, "PRAGMA user_version") == [(3,)]
    # The uniqueness of one resource per folder is no longer a constraint: 409s are checked
    # in the transaction, and a faithful copy may repeat a resource.
    assert "ws_items_unique" not in objects_in(db.path, "index")
    assert "ws_items_folder_resource" in objects_in(db.path, "index")


def test_v2_migration_rolls_back_wal_data_and_schema_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.db as db_module

    db = make_v2_db(tmp_path)
    # Commit a sentinel through WAL and hold a reader open so it is not checkpointed away.
    keeper = db.connect()
    keeper.execute("BEGIN")
    keeper.execute("SELECT COUNT(*) FROM sqlite_schema").fetchone()
    try:
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO audit_log (action, label, undo_json, created_at) "
                "VALUES ('note', 'wal-sentinel', '{\"source_id\": 1}', "
                "'2026-01-02T00:00:00Z')"
            )
        wal = db.path.with_name(db.path.name + "-wal")
        assert wal.is_file() and wal.stat().st_size > 0

        def fail_before_version(conn: sqlite3.Connection, version: int) -> None:
            raise RuntimeError("injected after DDL and resequencing, before user_version")

        monkeypatch.setattr(db_module, "_set_user_version", fail_before_version)
        with pytest.raises(RuntimeError, match="injected"):
            db.migrate_v2()
    finally:
        keeper.close()

    assert rows(db, "PRAGMA user_version") == [(2,)]
    assert "order_origin" not in {row[1] for row in rows(db, "PRAGMA table_info(sources)")}
    # The rollback must restore the original stored positions, not a canonical id order:
    # item 8 was at 1 and item 4 at 9 before the migration ran.
    assert rows(db, "SELECT id, position FROM items WHERE source_id = 1 ORDER BY position, id") == [
        (8, 1), (4, 9)
    ]
    assert rows(db, "SELECT id, position FROM folders WHERE source_id = 1") == [(5, 3)]
    assert rows(db, "SELECT id, position FROM ws_folders ORDER BY position, id") == [
        (6, 0), (2, 1)
    ]
    assert rows(db, "SELECT id, position FROM ws_items ORDER BY position, id") == [
        (12, 0), (3, 1)
    ]
    assert "ws_items_unique" in objects_in(db.path, "index")
    assert "items_source_folder_position" not in objects_in(db.path, "index")
    assert rows(db, "SELECT undo_json FROM audit_log WHERE id = 1") == [
        (json.dumps({"source_id": 1}),)
    ]
    assert undo_top_id(db) == 3
    backups = list(db.fixed_backups_dir.glob("*.db"))
    assert len(backups) == 1
    backup = backups[0]
    assert rows_in(backup, "PRAGMA user_version") == [(2,)]
    assert rows_in(backup, "PRAGMA integrity_check") == [("ok",)]
    assert rows_in(backup, "SELECT label FROM audit_log ORDER BY id") == [
        ("old import",), ("old note",), ("wal-sentinel",)
    ]
    assert rows_in(backup, "SELECT undo_json FROM audit_log WHERE id = 3") == [
        ('{"source_id": 1}',)
    ]


def test_second_v2_migration_rejects_without_rewriting_backup(tmp_path: Path) -> None:
    db = make_v2_db(tmp_path)
    first = db.migrate_v2()
    with pytest.raises(ApiError) as failure:
        db.migrate_v2()
    assert (failure.value.status_code, failure.value.code) == (409, "already_migrated")
    assert [path for path in db.fixed_backups_dir.iterdir()] == [first]
    assert rows(db, "PRAGMA user_version") == [(3,)]


def test_migration_backup_names_never_overwrite(tmp_path: Path) -> None:
    from app.services.backup import create_fixed_backup

    db = make_v2_db(tmp_path, "names")
    first = create_fixed_backup(db.path, db.fixed_backups_dir)
    second = create_fixed_backup(db.path, db.fixed_backups_dir)
    assert first != second and first.is_file() and second.is_file()
    assert sorted(path.name for path in db.fixed_backups_dir.iterdir()) == sorted(
        [first.name, second.name]
    )


def test_v2_migration_refuses_a_folder_cycle_and_leaves_the_file_alone(tmp_path: Path) -> None:
    db = make_v2_db(tmp_path)
    with db.transaction() as conn:
        conn.execute("UPDATE folders SET parent_id = 5 WHERE id = 5")  # self-cycle
    with pytest.raises(ApiError) as failure:
        db.migrate_v2()
    assert failure.value.code == "invalid_v2_structure"
    assert rows(db, "PRAGMA user_version") == [(2,)]
    assert list(db.fixed_backups_dir.glob("*.db")) == []


def test_nonempty_zero_version_database_is_refused_before_any_write(tmp_path: Path) -> None:
    path = tmp_path / "data" / "bookmarkflow.db"
    path.parent.mkdir(parents=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE mystery (id INTEGER PRIMARY KEY)")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(ApiError) as failure:
        Database(path, Settings(data_dir=path.parent)).init_schema()
    assert (failure.value.status_code, failure.value.code) == (
        500,
        "unsupported_schema_version",
    )
    assert objects_in(path, "table") == {"mystery"}
    assert pragma(path, "user_version") == 0
    assert pragma(path, "journal_mode") != "wal"  # checked before the WAL switch


def test_v2_migration_refuses_an_orphan_workspace_folder(tmp_path: Path) -> None:
    db = make_v2_db(tmp_path)
    with db.transaction() as conn:
        conn.execute("UPDATE ws_folders SET parent_id = 99 WHERE id = 2")
    with pytest.raises(ApiError) as failure:
        db.migrate_v2()
    assert failure.value.code == "invalid_v2_structure"
    assert rows(db, "PRAGMA user_version") == [(2,)]
    assert list(db.fixed_backups_dir.glob("*.db")) == []


def test_migration_holds_the_write_lock_around_the_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.db as db_module

    db = make_v2_db(tmp_path)
    real_create = db_module.create_fixed_backup

    def create_under_lock(db_path: Path, fixed_dir: Path) -> Path:
        # A second writer must not be able to commit between backup and migration.
        other = sqlite3.connect(db_path, timeout=0.1, isolation_level=None)
        try:
            with pytest.raises(sqlite3.OperationalError):
                other.execute("BEGIN IMMEDIATE")
        finally:
            other.close()
        return real_create(db_path, fixed_dir)

    monkeypatch.setattr(db_module, "create_fixed_backup", create_under_lock)
    backup = db.migrate_v2()
    assert backup.is_file()
    assert rows(db, "PRAGMA user_version") == [(3,)]


def test_fresh_v3_and_migrated_v2_have_the_same_schema(tmp_path: Path) -> None:
    fresh = Database(tmp_path / "fresh" / "bookmarkflow.db")
    fresh.init_schema()
    migrated = make_v2_db(tmp_path)
    migrated.migrate_v2()
    assert schema_signature(fresh.path) == schema_signature(migrated.path)
    assert "ws_items_unique" not in objects_in(fresh.path, "index")
    assert "ws_items_unique" not in objects_in(migrated.path, "index")
    assert pragma(fresh.path, "user_version") == pragma(migrated.path, "user_version") == 3
