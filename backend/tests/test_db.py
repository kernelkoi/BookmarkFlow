"""Foundation pieces: settings, error mapping, schema, version checks and transactions."""

import dataclasses
import sqlite3
from pathlib import Path

import pytest

from app import __version__
from app.db import SCHEMA_STATEMENTS, SCHEMA_VERSION, Database, check_compatible
from app.errors import ApiError, conflict, invalid, not_found
from app.services.audit import record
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
    "ws_items_unique",
    "ws_items_folder",
    "ws_items_resource",
    "audit_log_created",
}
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


def test_version_constants() -> None:
    assert __version__ == "0.2.0"
    assert SCHEMA_VERSION == 2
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
    assert pragma(path, "user_version") == 2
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
    assert pragma(db.path, "user_version") == 2
    conn = db.connect()
    try:
        assert [row["label"] for row in conn.execute("SELECT label FROM audit_log")] == ["kept"]
    finally:
        conn.close()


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


@pytest.mark.parametrize("version", [1, 3, 99])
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
    assert str(version) in exc_info.value.message and "2" in exc_info.value.message
    assert objects_in(path, "table") == set()  # nothing was created on top of it


def test_check_compatible_accepts_the_current_version(make_db) -> None:
    conn = make_db().connect()
    try:
        check_compatible(conn)  # must not raise
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    finally:
        conn.close()
