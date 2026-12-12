"""SQLite access: connections, transactions, schema creation and version checks."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app.errors import ApiError
from app.settings import Settings

SCHEMA_VERSION = 2
DATABASE_FILENAME = "bookmarkflow.db"

# Same SQL as design section 3 (with IF NOT EXISTS added); change both together.
SCHEMA_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS sources (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT    NOT NULL CHECK (kind IN ('chrome','edge','brave','chromium','html_file')),
    name        TEXT    NOT NULL, -- 显示名，如 "Chrome · 个人资料 1"
    location    TEXT    NOT NULL, -- 浏览器：User Data 绝对路径；HTML：原始文件名
    profile     TEXT    NOT NULL DEFAULT '', -- 浏览器配置目录名，如 Default
    imported_at TEXT    NOT NULL,
    item_count  INTEGER NOT NULL DEFAULT 0,
    UNIQUE (kind, location, profile)
)""",
    """CREATE TABLE IF NOT EXISTS folders ( -- 镜像目录
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id   INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    parent_id   INTEGER NOT NULL DEFAULT 0, -- 0 = 该来源的根
    name        TEXT    NOT NULL,
    position    INTEGER NOT NULL DEFAULT 0,
    added_at    TEXT, -- 浏览器记录的添加时间
    external_id TEXT    NOT NULL DEFAULT ''
)""",
    """CREATE TABLE IF NOT EXISTS resources (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    url          TEXT    NOT NULL, -- 原样保存
    url_norm     TEXT    NOT NULL UNIQUE, -- 规范化 URL，归并依据
    title        TEXT    NOT NULL DEFAULT '', -- 显示标题；空串表示未命名
    title_locked INTEGER NOT NULL DEFAULT 0, -- 1 = 用户改过，导入和提取不再覆盖
    created_at   TEXT    NOT NULL,
    updated_at   TEXT    NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS items ( -- 资源在来源中的一次出现
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id      INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    folder_id      INTEGER NOT NULL DEFAULT 0, -- 0 = 来源根；不用外键，0 是合法值
    resource_id    INTEGER NOT NULL REFERENCES resources(id) ON DELETE CASCADE,
    original_title TEXT    NOT NULL DEFAULT '',
    added_at       TEXT,
    position       INTEGER NOT NULL DEFAULT 0
)""",
    "CREATE INDEX IF NOT EXISTS items_source   ON items(source_id)",
    "CREATE INDEX IF NOT EXISTS items_folder   ON items(folder_id)",
    "CREATE INDEX IF NOT EXISTS items_resource ON items(resource_id)",
    """CREATE TABLE IF NOT EXISTS ws_folders ( -- 工作区目录
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    parent_id  INTEGER NOT NULL DEFAULT 0,
    name       TEXT    NOT NULL,
    position   INTEGER NOT NULL DEFAULT 0,
    created_at TEXT    NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS ws_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    folder_id   INTEGER NOT NULL DEFAULT 0, -- 0 = 工作区根（未整理）
    resource_id INTEGER NOT NULL REFERENCES resources(id) ON DELETE CASCADE,
    added_at    TEXT,
    position    INTEGER NOT NULL DEFAULT 0
)""",
    "CREATE UNIQUE INDEX IF NOT EXISTS ws_items_unique ON ws_items(folder_id, resource_id)",
    "CREATE INDEX IF NOT EXISTS ws_items_folder   ON ws_items(folder_id)",
    "CREATE INDEX IF NOT EXISTS ws_items_resource ON ws_items(resource_id)",
    """CREATE TABLE IF NOT EXISTS audit_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    actor      TEXT NOT NULL DEFAULT 'user', -- user | agent | system
    action     TEXT NOT NULL,
    label      TEXT NOT NULL DEFAULT '', -- 给人看的摘要
    undo_json  TEXT, -- NULL = 不可撤销
    undone_at  TEXT,
    created_at TEXT NOT NULL
)""",
    "CREATE INDEX IF NOT EXISTS audit_log_created ON audit_log(created_at)",
)


def check_compatible(conn: sqlite3.Connection) -> None:
    """Refuse databases this build cannot open: the demo schema or an unknown version."""
    tables = {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    if "bookmarks" in tables and "sources" not in tables:
        raise ApiError(500, "legacy_database", "数据文件是旧 demo 版本的库，请把它移走后再启动")
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version not in (0, SCHEMA_VERSION):
        raise ApiError(
            500,
            "unsupported_schema_version",
            f"数据文件是第 {version} 版的结构，当前程序支持第 {SCHEMA_VERSION} 版，无法打开",
        )


class Database:
    """One SQLite file; every call opens its own short-lived connection."""

    def __init__(self, path: Path, settings: Settings | None = None) -> None:
        self.path = Path(path)
        self.settings = settings if settings is not None else Settings(data_dir=self.path.parent)

    @property
    def backups_dir(self) -> Path:
        return self.settings.data_dir / "backups"

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def init_schema(self) -> None:
        """Create missing tables, record the schema version and switch to WAL."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = self.connect()
        try:
            check_compatible(conn)
            conn.execute("PRAGMA journal_mode = WAL")
        finally:
            conn.close()
        with self.transaction() as conn:
            for statement in SCHEMA_STATEMENTS:
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run a write operation: BEGIN IMMEDIATE, commit on success, roll back on error."""
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.rollback()
                raise
            conn.commit()
        finally:
            conn.close()
