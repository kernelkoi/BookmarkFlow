"""SQLite access: connections, transactions, schema creation and version checks."""

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from app.errors import ApiError
from app.services.backup import create_fixed_backup
from app.services.insights_schema import INSIGHTS_STATEMENTS
from app.settings import Settings

SCHEMA_VERSION = 3
INSIGHTS_SCHEMA_VERSION = 4
LEGACY_MIGRATABLE_VERSION = 2
DATABASE_FILENAME = "bookmarkflow.db"

PERFORMANCE_INDEX_STATEMENTS: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS items_resource_source ON items(resource_id, source_id)",
)

# Same SQL as design section 3 (with IF NOT EXISTS added); change both together.
SCHEMA_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS sources (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    kind         TEXT    NOT NULL CHECK (kind IN ('chrome','edge','brave','chromium','html_file')),
    name         TEXT    NOT NULL, -- 显示名，如 "Chrome · 个人资料 1"
    location     TEXT    NOT NULL, -- 浏览器：User Data 绝对路径；HTML：原始文件名
    profile      TEXT    NOT NULL DEFAULT '', -- 浏览器配置目录名，如 Default
    imported_at  TEXT    NOT NULL,
    item_count   INTEGER NOT NULL DEFAULT 0,
    order_origin TEXT    NOT NULL DEFAULT 'input' -- input = 本次输入；legacy = 旧库投影
        CHECK (order_origin IN ('legacy', 'input')),
    revision     INTEGER, -- 快照修订号；新导入从 1 起，旧库投影保持 NULL
    UNIQUE (kind, location, profile)
)""",
    """CREATE TABLE IF NOT EXISTS folders ( -- 镜像目录
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id     INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    parent_id     INTEGER NOT NULL DEFAULT 0, -- 0 = 该来源的根
    name          TEXT    NOT NULL,
    position      INTEGER NOT NULL DEFAULT 0,
    added_at      TEXT, -- 浏览器记录的添加时间
    external_id   TEXT    NOT NULL DEFAULT '',
    root_kind     TEXT, -- bookmark_bar / other / synced，仅可识别的永久根
    external_guid TEXT -- 原生稳定身份，仅在有效且唯一时使用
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
    position       INTEGER NOT NULL DEFAULT 0,
    original_url   TEXT, -- 输入中的原地址；未知为 NULL，不用资源当前地址冒充
    external_id    TEXT, -- 原生数字 ID，仅作诊断；不作为匹配依据
    external_guid  TEXT -- 原生稳定身份，仅在有效且唯一时使用
)""",
    "CREATE INDEX IF NOT EXISTS items_source   ON items(source_id)",
    "CREATE INDEX IF NOT EXISTS items_folder   ON items(folder_id)",
    "CREATE INDEX IF NOT EXISTS items_resource ON items(resource_id)",
    *PERFORMANCE_INDEX_STATEMENTS,
    "CREATE INDEX IF NOT EXISTS items_source_folder_position "
    "ON items(source_id, folder_id, position)",
    "CREATE INDEX IF NOT EXISTS folders_source_parent_position "
    "ON folders(source_id, parent_id, position)",
    """CREATE TABLE IF NOT EXISTS ws_folders ( -- 工作区目录
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    parent_id  INTEGER NOT NULL DEFAULT 0,
    name       TEXT    NOT NULL,
    position   INTEGER NOT NULL DEFAULT 0,
    created_at TEXT    NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS ws_items (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    folder_id      INTEGER NOT NULL DEFAULT 0, -- 0 = 工作区根（未整理）
    resource_id    INTEGER NOT NULL REFERENCES resources(id) ON DELETE CASCADE,
    added_at       TEXT,
    position       INTEGER NOT NULL DEFAULT 0,
    original_title TEXT, -- 结构复制时保存的标题快照；普通资源项为 NULL
    original_url   TEXT -- 结构复制时保存的地址快照；普通资源项为 NULL
)""",
    "CREATE INDEX IF NOT EXISTS ws_items_folder_resource ON ws_items(folder_id, resource_id)",
    "CREATE INDEX IF NOT EXISTS ws_items_folder   ON ws_items(folder_id)",
    "CREATE INDEX IF NOT EXISTS ws_items_resource ON ws_items(resource_id)",
    "CREATE INDEX IF NOT EXISTS ws_items_folder_position ON ws_items(folder_id, position)",
    "CREATE INDEX IF NOT EXISTS ws_folders_parent_position ON ws_folders(parent_id, position)",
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


MIGRATION_V2_STATEMENTS: tuple[str, ...] = (
    "ALTER TABLE sources ADD COLUMN order_origin TEXT NOT NULL DEFAULT 'input' "
    "CHECK (order_origin IN ('legacy', 'input'))",
    "ALTER TABLE sources ADD COLUMN revision INTEGER",
    "ALTER TABLE folders ADD COLUMN root_kind TEXT",
    "ALTER TABLE folders ADD COLUMN external_guid TEXT",
    "ALTER TABLE items ADD COLUMN original_url TEXT",
    "ALTER TABLE items ADD COLUMN external_id TEXT",
    "ALTER TABLE items ADD COLUMN external_guid TEXT",
    "ALTER TABLE ws_items ADD COLUMN original_title TEXT",
    "ALTER TABLE ws_items ADD COLUMN original_url TEXT",
    # One resource may now sit in a folder more than once (a faithful copy); the ordinary
    # add and merge paths check for it inside their transaction instead.
    "DROP INDEX IF EXISTS ws_items_unique",
    *PERFORMANCE_INDEX_STATEMENTS,
    "CREATE INDEX IF NOT EXISTS ws_items_folder_resource ON ws_items(folder_id, resource_id)",
    "CREATE INDEX IF NOT EXISTS items_source_folder_position "
    "ON items(source_id, folder_id, position)",
    "CREATE INDEX IF NOT EXISTS folders_source_parent_position "
    "ON folders(source_id, parent_id, position)",
    "CREATE INDEX IF NOT EXISTS ws_items_folder_position ON ws_items(folder_id, position)",
    "CREATE INDEX IF NOT EXISTS ws_folders_parent_position ON ws_folders(parent_id, position)",
)


def schema_statements_for(version: int) -> tuple[str, ...]:
    """Return the full DDL statements for a supported schema version."""
    if version == SCHEMA_VERSION:
        return SCHEMA_STATEMENTS
    if version == INSIGHTS_SCHEMA_VERSION:
        return SCHEMA_STATEMENTS + INSIGHTS_STATEMENTS
    raise ValueError(f"不支持的数据库结构版本：{version}")


def _verify_catalog(conn: sqlite3.Connection, expected_version: int) -> str | None:
    """Return the first mismatched ``kind name`` against ``expected_version`` DDL, or ``None``."""
    with closing(sqlite3.connect(":memory:")) as expected:
        for statement in schema_statements_for(expected_version):
            expected.execute(statement)
        actual, required = _catalog(conn), _catalog(expected)
    for entry in sorted(actual.keys() | required.keys()):
        if actual.get(entry) != required.get(entry):
            kind, name = entry
            return f"{kind} {name}"
    return None


def _invalid_insights_relation(conn: sqlite3.Connection) -> str | None:
    """Check cross-table generation integrity for the v4 insights tables."""
    problems = [
        (
            "page_targets-resource-url",
            "SELECT COUNT(*) FROM page_targets t JOIN resources r ON t.resource_id = r.id "
            "WHERE t.url <> r.url",
        ),
        (
            "page_targets-snapshot",
            "SELECT COUNT(*) FROM page_targets t JOIN page_snapshots s ON t.snapshot_id = s.id "
            "WHERE s.target_id <> t.id",
        ),
        (
            "monitor_tasks-baseline",
            "SELECT COUNT(*) FROM monitor_tasks m JOIN page_snapshots s ON m.baseline_id = s.id "
            "WHERE s.target_id <> m.target_id",
        ),
        (
            "monitor_runs-snapshot",
            "SELECT COUNT(*) FROM monitor_runs r JOIN monitor_tasks m ON r.task_id = m.id "
            "JOIN page_snapshots s ON r.snapshot_id = s.id WHERE s.target_id <> m.target_id",
        ),
        (
            "monitor_events-snapshot",
            "SELECT COUNT(*) FROM monitor_events e JOIN monitor_tasks m ON e.task_id = m.id "
            "JOIN page_snapshots s ON e.snapshot_id = s.id WHERE s.target_id <> m.target_id",
        ),
    ]
    for label, sql in problems:
        if conn.execute(sql).fetchone()[0]:
            return label
    return None


def check_compatible(conn: sqlite3.Connection, *, expected_version: int = SCHEMA_VERSION) -> None:
    """Refuse databases this build cannot open on its own: the demo schema, a v2 file or a
    version that does not match ``expected_version``.

    A real v2 file is not opened automatically: it needs the explicit ``migrate_v2`` upgrade.
    A v4 competition library is isolated: it only opens empty or v4 databases, never v3.
    """
    tables = {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    if "bookmarks" in tables and "sources" not in tables:
        raise ApiError(500, "legacy_database", "数据文件是旧 demo 版本的库，请把它移走后再启动")
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version == 0 and tables - {"sqlite_sequence"}:
        raise ApiError(
            500,
            "unsupported_schema_version",
            "数据文件不是空库，但版本号为 0，无法识别，已拒绝打开",
        )
    if expected_version == SCHEMA_VERSION and version == LEGACY_MIGRATABLE_VERSION:
        raise ApiError(
            409,
            "migration_required",
            "数据文件是第 2 版的结构，需要先运行 python -m app --migrate-v2 完成升级",
        )
    if version not in (0, expected_version):
        if expected_version == INSIGHTS_SCHEMA_VERSION:
            raise ApiError(
                500,
                "unsupported_schema_version",
                f"数据文件是第 {version} 版的结构，隔离竞赛模式仅支持新建或重开第 "
                f"{INSIGHTS_SCHEMA_VERSION} 版独立库，不自动迁移旧库",
            )
        raise ApiError(
            500,
            "unsupported_schema_version",
            f"数据文件是第 {version} 版的结构，当前程序只支持第 {expected_version} 版，"
            f"不能自动升级；可从第 {LEGACY_MIGRATABLE_VERSION} 版显式升级",
        )
    if version == INSIGHTS_SCHEMA_VERSION and expected_version == INSIGHTS_SCHEMA_VERSION:
        # Older v4 libraries predate the optional performance index. Repair it before
        # strict catalog validation so reopening remains compatible and idempotent.
        for statement in PERFORMANCE_INDEX_STATEMENTS:
            conn.execute(statement)
        mismatch = _verify_catalog(conn, INSIGHTS_SCHEMA_VERSION)
        if mismatch is not None:
            raise ApiError(
                500,
                "invalid_schema",
                f"第 {INSIGHTS_SCHEMA_VERSION} 版数据库结构或约束不完整：{mismatch}",
            )
        orphan = conn.execute("PRAGMA foreign_key_check").fetchone()
        if orphan is not None:
            raise ApiError(
                500,
                "invalid_schema",
                f"第 {INSIGHTS_SCHEMA_VERSION} 版数据库存在外键错误：{orphan[0]} 表",
            )
        problem = _invalid_insights_relation(conn)
        if problem is not None:
            raise ApiError(
                500,
                "invalid_schema",
                f"第 {INSIGHTS_SCHEMA_VERSION} 版数据库存在无效的关联关系：{problem}",
            )


def check_compatible_for_migration(conn: sqlite3.Connection) -> None:
    """Only an intact v2 database may be passed to ``migrate_v2``."""
    tables = {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    if "bookmarks" in tables and "sources" not in tables:
        raise ApiError(500, "legacy_database", "数据文件是旧 demo 版本的库，请把它移走后再启动")
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version == SCHEMA_VERSION:
        raise ApiError(409, "already_migrated", "数据库已是第 3 版，无需重复升级")
    if version != LEGACY_MIGRATABLE_VERSION:
        raise ApiError(
            500,
            "unsupported_schema_version",
            f"只能显式升级第 {LEGACY_MIGRATABLE_VERSION} 版的数据库，当前是第 {version} 版",
        )
    required = {
        "sources", "folders", "resources", "items", "ws_folders", "ws_items", "audit_log"
    }
    if not required <= tables:
        raise ApiError(500, "invalid_v2_schema", "第 2 版数据库缺少预期的表，不能升级")


def check_compatible_for_v4_migration(conn: sqlite3.Connection) -> None:
    """Only an intact v3 database may be upgraded explicitly to v4."""
    tables = {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    if "bookmarks" in tables and "sources" not in tables:
        raise ApiError(500, "legacy_database", "数据文件是旧 demo 版本的库，不能升级")
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version == INSIGHTS_SCHEMA_VERSION:
        raise ApiError(409, "already_migrated", "数据库已是第 4 版，无需重复升级")
    if version != SCHEMA_VERSION:
        raise ApiError(
            500,
            "unsupported_schema_version",
            f"只能从第 {SCHEMA_VERSION} 版显式升级到第 {INSIGHTS_SCHEMA_VERSION} 版，"
            f"当前是第 {version} 版",
        )
    mismatch = _verify_catalog(conn, SCHEMA_VERSION)
    if mismatch is not None:
        raise ApiError(
            500,
            "invalid_schema",
            f"第 {SCHEMA_VERSION} 版数据库结构不完整，拒绝升级：{mismatch}",
        )
    orphan = conn.execute("PRAGMA foreign_key_check").fetchone()
    if orphan is not None:
        raise ApiError(500, "invalid_schema", f"第 3 版数据库存在外键错误：{orphan[0]} 表")
    problem = _invalid_library_relation(conn)
    if problem is not None:
        raise ApiError(500, "invalid_schema", f"第 3 版数据库存在无效目录关系：{problem}")


def validate_restore_snapshot(
    conn: sqlite3.Connection, *, expected_version: int = SCHEMA_VERSION
) -> None:
    """Require a current-version schema and valid relationships in a staged restore copy."""
    conn.execute("PRAGMA trusted_schema = OFF")
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version != expected_version:
        migration = (
            "；第 2 版请走显式迁移流程"
            if expected_version == SCHEMA_VERSION and version == LEGACY_MIGRATABLE_VERSION
            else ""
        )
        raise sqlite3.DatabaseError(
            f"不能恢复第 {version} 版数据库；当前只接受第 {expected_version} 版{migration}"
        )

    # PRAGMA metadata alone omits CHECK and AUTOINCREMENT. Compare the complete
    # application catalog against its own DDL, ignoring comments and whitespace.
    mismatch = _verify_catalog(conn, expected_version)
    if mismatch is not None:
        raise sqlite3.DatabaseError(f"备份的结构或约束不符合第 {version} 版：{mismatch}")
    orphan = conn.execute("PRAGMA foreign_key_check").fetchone()
    if orphan is not None:
        raise sqlite3.DatabaseError(f"备份存在外键错误：{orphan[0]} 表")
    problem = _invalid_library_relation(conn)
    if problem:
        raise sqlite3.DatabaseError(f"备份存在无效的目录关系：{problem}")
    if expected_version == INSIGHTS_SCHEMA_VERSION:
        insights_problem = _invalid_insights_relation(conn)
        if insights_problem:
            raise sqlite3.DatabaseError(f"备份存在无效的智能能力关联关系：{insights_problem}")


# Keep quoted literals intact and fold only ASCII, like SQLite identifiers.
# Only application-owned DDL is part of the versioned schema.
_DDL_PARTS = re.compile(r"--[^\r\n]*|/\*.*?\*/|'(?:''|[^'])*'|\w+|[^\s]", re.DOTALL)


def _catalog(conn: sqlite3.Connection) -> dict[tuple[str, str], tuple[str, ...]]:
    return {
        (kind, name): tuple(
            token.lower() if token.isascii() and not token.startswith("'") else token
            for token in _DDL_PARTS.findall(sql)
            if not token.startswith(("--", "/*"))
        )
        for kind, name, sql in conn.execute(
            "SELECT type, name, sql FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*'"
        )
    }


def _migrate_v2_in_transaction(conn: sqlite3.Connection) -> None:
    """All v2 → v3 writes; the caller's transaction rolls back if any step fails."""
    _validate_v2_structure(conn)
    # Read every original position before any write: v2 kept two type-local sequences.
    folder_positions = {
        int(folder_id): int(position)
        for folder_id, position in conn.execute("SELECT id, position FROM folders")
    }
    item_positions = {
        int(item_id): int(position)
        for item_id, position in conn.execute("SELECT id, position FROM items")
    }
    ws_folder_positions = {
        int(folder_id): int(position)
        for folder_id, position in conn.execute("SELECT id, position FROM ws_folders")
    }
    ws_item_positions = {
        int(item_id): int(position)
        for item_id, position in conn.execute("SELECT id, position FROM ws_items")
    }
    for statement in MIGRATION_V2_STATEMENTS:
        conn.execute(statement)
    # The old mixed order is a projection of the input, never a recovered original order.
    conn.execute("UPDATE sources SET order_origin = 'legacy'")
    _assign_legacy_positions(conn, "folders", "parent_id", folder_positions)
    _assign_legacy_positions(conn, "items", "folder_id", item_positions)
    _assign_workspace_positions(conn, ws_folder_positions, ws_item_positions)
    # The v2 undo payloads describe type-local positions; they cannot be replayed on v3.
    conn.execute(
        "UPDATE audit_log SET undo_json = NULL WHERE undo_json IS NOT NULL AND undone_at IS NULL"
    )
    _set_user_version(conn, SCHEMA_VERSION)


def _set_user_version(conn: sqlite3.Connection, version: int) -> None:
    """Record the new schema version; the last step of the migration transaction."""
    conn.execute(f"PRAGMA user_version = {version}")


def _validate_v2_structure(conn: sqlite3.Connection) -> None:
    """Reject orphans, cross-scope parents and folder cycles before changing anything."""
    problem = _invalid_library_relation(conn)
    if problem:
        raise ApiError(500, "invalid_v2_structure", f"第 2 版数据的 {problem} 关系无效，不能升级")


def _invalid_library_relation(conn: sqlite3.Connection) -> str | None:
    """The versions share the same parent relations; zero denotes a root, not a foreign key."""
    problems = [
        ("items", "SELECT COUNT(*) FROM items i LEFT JOIN sources s ON i.source_id = s.id "
         "WHERE s.id IS NULL"),
        ("items", "SELECT COUNT(*) FROM items i LEFT JOIN resources r ON i.resource_id = r.id "
         "WHERE r.id IS NULL"),
        ("folders", "SELECT COUNT(*) FROM folders f LEFT JOIN sources s ON f.source_id = s.id "
         "WHERE s.id IS NULL"),
        ("ws_items", "SELECT COUNT(*) FROM ws_items w LEFT JOIN resources r "
         "ON w.resource_id = r.id WHERE r.id IS NULL"),
        ("folders-parent", "SELECT COUNT(*) FROM folders f LEFT JOIN folders p "
         "ON f.parent_id = p.id WHERE f.parent_id <> 0 "
         "AND (p.id IS NULL OR p.source_id <> f.source_id)"),
        ("items-folder", "SELECT COUNT(*) FROM items i LEFT JOIN folders f ON i.folder_id = f.id "
         "WHERE i.folder_id <> 0 AND (f.id IS NULL OR f.source_id <> i.source_id)"),
        ("ws_folders-parent", "SELECT COUNT(*) FROM ws_folders f LEFT JOIN ws_folders p "
         "ON f.parent_id = p.id WHERE f.parent_id <> 0 AND p.id IS NULL"),
        ("ws_items-folder", "SELECT COUNT(*) FROM ws_items w LEFT JOIN ws_folders f "
         "ON w.folder_id = f.id WHERE w.folder_id <> 0 AND f.id IS NULL"),
    ]
    for label, sql in problems:
        if conn.execute(sql).fetchone()[0]:
            return label
    # Having already rejected missing or cross-source parents, every folder must be
    # reachable from a root. UNION makes this bounded even for a malformed id 0.
    for table in ("folders", "ws_folders"):
        if conn.execute(f"""
            WITH RECURSIVE rooted(id) AS (
                SELECT id FROM {table} WHERE parent_id = 0
                UNION
                SELECT f.id FROM {table} f JOIN rooted p ON f.parent_id = p.id
            )
            SELECT 1 FROM {table} WHERE id <= 0 OR id NOT IN (SELECT id FROM rooted) LIMIT 1
            """).fetchone():
            return f"{table}-root"
    return None


def _assign_legacy_positions(
    conn: sqlite3.Connection,
    table: str,
    parent_column: str,
    old_positions: dict[int, int],
) -> None:
    """Bookmarks first, then folders under each parent, per source; one 0-based sequence.

    The two node tables of one source share a parent sequence, so a folder is offset by the
    number of bookmarks already under that parent in the same source.
    """
    other = "folders" if table == "items" else "items"
    other_parent = "parent_id" if other == "folders" else "folder_id"
    pairs = {
        (int(source_id), int(parent_id))
        for source_id, parent_id in conn.execute(
            f"SELECT DISTINCT source_id, {parent_column} FROM {table}"
        )
    }
    pairs |= {
        (int(source_id), int(parent_id))
        for source_id, parent_id in conn.execute(
            f"SELECT DISTINCT source_id, {other_parent} FROM {other}"
        )
    }
    for source_id, parent_id in sorted(pairs):
        ids = sorted(
            (
                row[0]
                for row in conn.execute(
                    f"SELECT id FROM {table} WHERE source_id = ? AND {parent_column} = ?",
                    (source_id, parent_id),
                )
            ),
            key=lambda row_id: (old_positions[row_id], row_id),
        )
        # Bookmarks always take the leading slots; folders follow them under the same parent.
        offset = (
            0
            if table == "items"
            else conn.execute(
                "SELECT COUNT(*) FROM items WHERE source_id = ? AND folder_id = ?",
                (source_id, parent_id),
            ).fetchone()[0]
        )
        for step, row_id in enumerate(ids):
            conn.execute(
                f"UPDATE {table} SET position = ? WHERE id = ?", (offset + step, row_id)
            )


def _assign_workspace_positions(
    conn: sqlite3.Connection,
    folder_positions: dict[int, int],
    item_positions: dict[int, int],
) -> None:
    """Resequence workspace nodes under each parent, bookmarks first, in original order."""
    parents = {row[0] for row in conn.execute("SELECT DISTINCT parent_id FROM ws_folders")}
    parents |= {row[0] for row in conn.execute("SELECT DISTINCT folder_id FROM ws_items")}
    for parent_id in sorted(parents, key=lambda value: (value is None, value)):
        folders = sorted(
            (
                row[0]
                for row in conn.execute(
                    "SELECT id FROM ws_folders WHERE parent_id = ?", (parent_id,)
                )
            ),
            key=lambda row_id: (folder_positions[row_id], row_id),
        )
        items = sorted(
            (
                row[0]
                for row in conn.execute(
                    "SELECT id FROM ws_items WHERE folder_id = ?", (parent_id,)
                ) if row[0] in item_positions
            ),
            key=lambda row_id: (item_positions[row_id], row_id),
        )
        for position, row_id in enumerate(items + folders):
            table = "ws_items" if position < len(items) else "ws_folders"
            conn.execute(f"UPDATE {table} SET position = ? WHERE id = ?", (position, row_id))


class Database:
    """One SQLite file; every call opens its own short-lived connection."""

    def __init__(self, path: Path, settings: Settings | None = None) -> None:
        self.path = Path(path)
        self.settings = settings if settings is not None else Settings(data_dir=self.path.parent)

    @property
    def schema_version(self) -> int:
        return INSIGHTS_SCHEMA_VERSION if self.settings.insights_enabled else SCHEMA_VERSION

    @property
    def backups_dir(self) -> Path:
        return self.settings.data_dir / "backups"

    @property
    def fixed_backups_dir(self) -> Path:
        """Pinned migration backups, kept outside the rotating ``backups_dir``."""
        return self.settings.data_dir / "backups-migration"

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def init_schema(self) -> None:
        """Create missing tables, record the schema version and switch to WAL."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        target_version = self.schema_version
        conn = self.connect()
        try:
            check_compatible(conn, expected_version=target_version)
            existing_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            conn.execute("PRAGMA journal_mode = WAL")
        finally:
            conn.close()
        if (
            existing_version == INSIGHTS_SCHEMA_VERSION
            and target_version == INSIGHTS_SCHEMA_VERSION
        ):
            return
        with self.transaction() as conn:
            for statement in schema_statements_for(target_version):
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {target_version}")

    def migrate_v2(self) -> Path:
        """Upgrade a v2 database in place and return its independent, pinned backup path.

        The whole run holds one ``BEGIN IMMEDIATE`` write lock: the version is re-checked, the
        backup is taken against that locked (quiescent) state, and the migration commits in the
        same transaction. No other writer can slip a commit between the backup and the upgrade.
        A failure rolls back both data and ``user_version``; the backup remains for recovery.
        """
        if self.settings.insights_enabled:
            raise ApiError(
                409,
                "unsupported_schema_version",
                "隔离竞赛模式（第 4 版）不支持迁移旧库，请使用独立数据目录新建第 4 版库",
            )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                check_compatible_for_migration(conn)
                # Fail before spending a backup on a file whose structure cannot upgrade.
                _validate_v2_structure(conn)
                backup = create_fixed_backup(self.path, self.fixed_backups_dir)
                _migrate_v2_in_transaction(conn)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        finally:
            conn.close()
        return backup

    def migrate_v3_to_v4(self) -> Path:
        """Explicitly upgrade an intact v3 database to v4 after taking a pinned backup.

        Holds a single ``BEGIN IMMEDIATE`` lock across validation, pinned backup creation,
        DDL installation, and ``user_version = 4``. Any failure rolls back atomically while
        leaving the pinned v3 backup intact for recovery.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                check_compatible_for_v4_migration(conn)
                backup = create_fixed_backup(self.path, self.fixed_backups_dir, tag="v3")
                for statement in PERFORMANCE_INDEX_STATEMENTS:
                    conn.execute(statement)
                for statement in INSIGHTS_STATEMENTS:
                    conn.execute(statement)
                _set_user_version(conn, INSIGHTS_SCHEMA_VERSION)
                mismatch = _verify_catalog(conn, INSIGHTS_SCHEMA_VERSION)
                if mismatch is not None:
                    raise ApiError(
                        500,
                        "invalid_schema",
                        f"升级后的第 4 版结构校验失败：{mismatch}",
                    )
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        finally:
            conn.close()
        return backup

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

    @contextmanager
    def read_snapshot(self) -> Iterator[sqlite3.Connection]:
        """Run several reads against one snapshot: a deferred transaction, always rolled back.

        The snapshot is fixed at the first SELECT of the block, so a commit made by another
        connection while the block runs cannot split one lookup into two versions. The
        connection is read-only by intent; callers must not write through it.
        """
        conn = self.connect()
        try:
            conn.execute("BEGIN")
            try:
                yield conn
            finally:
                conn.rollback()
        finally:
            conn.close()
