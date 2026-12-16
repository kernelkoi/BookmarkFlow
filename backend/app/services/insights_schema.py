"""Additional objects in a separate, explicitly enabled competition library."""

import sqlite3

# A target id is a generation. An orphaned generation stays detached even when
# an undo restores the same resource id and address. Evidence remains local.
_REVOKE = """
    UPDATE monitor_tasks SET paused=1, generation=generation+1
      WHERE target_id IN (SELECT id FROM page_targets WHERE resource_id=OLD.id);
    UPDATE page_targets SET resource_id=NULL, shared=0, request_seq=request_seq+1
      WHERE resource_id=OLD.id;
"""

INSIGHTS_STATEMENTS = (
    """CREATE TABLE page_targets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        resource_id INTEGER UNIQUE REFERENCES resources(id),
        url TEXT NOT NULL,
        shared INTEGER NOT NULL DEFAULT 0 CHECK(shared IN (0,1)),
        request_seq INTEGER NOT NULL DEFAULT 0,
        snapshot_id INTEGER REFERENCES page_snapshots(id),
        etag TEXT,
        modified TEXT,
        checked_at INTEGER,
        success_at INTEGER,
        retry_at INTEGER,
        failures INTEGER NOT NULL DEFAULT 0,
        missing_count INTEGER NOT NULL DEFAULT 0,
        status INTEGER,
        error TEXT
    )""",
    """CREATE TABLE page_snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        target_id INTEGER NOT NULL REFERENCES page_targets(id),
        digest TEXT NOT NULL,
        url TEXT NOT NULL,
        title TEXT NOT NULL,
        body TEXT NOT NULL,
        links TEXT NOT NULL,
        captured_at INTEGER NOT NULL,
        UNIQUE(target_id, digest)
    )""",
    """CREATE TABLE monitor_tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        target_id INTEGER NOT NULL UNIQUE REFERENCES page_targets(id),
        keyword TEXT NOT NULL,
        interval_seconds INTEGER NOT NULL CHECK(interval_seconds >= 60),
        paused INTEGER NOT NULL DEFAULT 0 CHECK(paused IN (0,1)),
        generation INTEGER NOT NULL DEFAULT 0,
        next_run INTEGER NOT NULL,
        baseline_id INTEGER REFERENCES page_snapshots(id),
        failures INTEGER NOT NULL DEFAULT 0,
        last_error TEXT,
        last_run INTEGER
    )""",
    "CREATE INDEX monitor_due ON monitor_tasks(paused,next_run)",
    """CREATE TABLE monitor_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id INTEGER NOT NULL REFERENCES monitor_tasks(id),
        checked_at INTEGER NOT NULL,
        snapshot_id INTEGER REFERENCES page_snapshots(id),
        error TEXT,
        added INTEGER NOT NULL
    )""",
    "CREATE INDEX monitor_history ON monitor_runs(task_id,id)",
    """CREATE TABLE monitor_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id INTEGER NOT NULL REFERENCES monitor_tasks(id),
        snapshot_id INTEGER NOT NULL REFERENCES page_snapshots(id),
        created_at INTEGER NOT NULL,
        title TEXT NOT NULL,
        url TEXT NOT NULL,
        UNIQUE(task_id,url)
    )""",
    """CREATE TABLE knowledge_cards (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        snapshot_id INTEGER NOT NULL REFERENCES page_snapshots(id),
        method TEXT NOT NULL,
        version TEXT NOT NULL,
        summary TEXT NOT NULL,
        tags TEXT NOT NULL,
        evidence TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        UNIQUE(snapshot_id,method,version)
    )""",
    f"CREATE TRIGGER revoke_delete BEFORE DELETE ON resources BEGIN {_REVOKE} END",
    f"""CREATE TRIGGER revoke_change BEFORE UPDATE OF url ON resources
        WHEN NEW.url <> OLD.url BEGIN {_REVOKE} END""",
)


def reset_permissions(conn: sqlite3.Connection) -> None:
    """A restored archive cannot authorize publication or scheduled network IO."""
    conn.execute("UPDATE monitor_tasks SET paused=1,generation=generation+1")
    conn.execute("UPDATE page_targets SET shared=0,request_seq=request_seq+1")
