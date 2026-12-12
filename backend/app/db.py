"""SQLite connection management and schema initialization (D1)."""

import sqlite3
from pathlib import Path

DB_DIR = Path(__file__).resolve().parent.parent / "data"
DB_PATH = DB_DIR / "bookmarkflow.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS folders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    parent_id INTEGER REFERENCES folders(id) ON DELETE CASCADE,
    path TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS bookmarks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL DEFAULT '',
    folder_id INTEGER REFERENCES folders(id) ON DELETE SET NULL,
    origin TEXT NOT NULL DEFAULT 'manual',
    tags TEXT NOT NULL DEFAULT '',
    added_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    is_dead INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS extracts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bookmark_id INTEGER REFERENCES bookmarks(id) ON DELETE CASCADE,
    url TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    word_count INTEGER NOT NULL DEFAULT 0,
    fetched_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- Link health + monitoring (D16-D19)
CREATE TABLE IF NOT EXISTS link_health (
    bookmark_id INTEGER PRIMARY KEY REFERENCES bookmarks(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('ok','redirect','login_required','blocked',
                         'transient','dead','pending')),
    final_url TEXT NOT NULL DEFAULT '',
    http_status INTEGER,
    checked_at TEXT
);

CREATE TABLE IF NOT EXISTS monitors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bookmark_id INTEGER NOT NULL REFERENCES bookmarks(id) ON DELETE CASCADE,
    keyword TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS monitor_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    monitor_id INTEGER NOT NULL REFERENCES monitors(id) ON DELETE CASCADE,
    status TEXT NOT NULL
        CHECK(status IN ('keyword_found','keyword_missing','content_changed','error')),
    detail TEXT NOT NULL DEFAULT '',
    checked_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE INDEX IF NOT EXISTS idx_monitor_logs_monitor ON monitor_logs(monitor_id);

-- Vector index (D13): sqlite-vec table mirroring bookmark embeddings.
CREATE VIRTUAL TABLE IF NOT EXISTS bookmarks_vec USING vec0(
    bookmark_id INTEGER PRIMARY KEY,
    embedding FLOAT[1536]
);

CREATE INDEX IF NOT EXISTS idx_bookmarks_folder ON bookmarks(folder_id);
CREATE INDEX IF NOT EXISTS idx_folders_parent ON folders(parent_id);

-- Full-text index over extracted content (D11). Standalone FTS table,
-- maintained on extract (rowid = bookmark id); LIKE fallback covers
-- rows not yet extracted.
CREATE VIRTUAL TABLE IF NOT EXISTS bookmarks_fts USING fts5(
    title, url, content, tokenize='unicode61'
);
"""


def get_db() -> sqlite3.Connection:
    """Return a connection with row factory and WAL mode enabled.

    Loads the sqlite-vec extension so vec0 virtual tables work.
    """
    DB_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    try:
        import sqlite_vec

        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
    except Exception:
        pass  # vec features degrade gracefully
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    """Create data directory, tables and indices if missing."""
    DB_DIR.mkdir(parents=True, exist_ok=True)
    conn = get_db()
    try:
        conn.executescript(SCHEMA)
        # idempotent column addition for pre-D12 databases
        cols = {
            r[1] for r in conn.execute("PRAGMA table_info(bookmarks)").fetchall()
        }
        if "summary" not in cols:
            conn.execute("ALTER TABLE bookmarks ADD COLUMN summary TEXT NOT NULL DEFAULT ''")
        conn.commit()
    finally:
        conn.close()