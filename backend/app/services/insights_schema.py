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
    """CREATE TABLE fetch_allowlist (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        url_norm TEXT NOT NULL UNIQUE,
        label TEXT NOT NULL DEFAULT '',
        enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
        created_at INTEGER NOT NULL
    )""",
    """CREATE TABLE monitor_tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        target_id INTEGER NOT NULL UNIQUE REFERENCES page_targets(id),
        name TEXT NOT NULL DEFAULT '',
        mode TEXT NOT NULL DEFAULT 'links'
            CHECK(mode IN (
                'availability','links','keyword','page_text','selector','json_api','rss'
            )),
        keyword TEXT NOT NULL,
        config_json TEXT NOT NULL DEFAULT '{}',
        interval_seconds INTEGER NOT NULL CHECK(interval_seconds >= 60),
        paused INTEGER NOT NULL DEFAULT 0 CHECK(paused IN (0,1)),
        generation INTEGER NOT NULL DEFAULT 0,
        next_run INTEGER NOT NULL,
        baseline_id INTEGER REFERENCES page_snapshots(id),
        baseline_state TEXT NOT NULL DEFAULT '',
        failures INTEGER NOT NULL DEFAULT 0,
        max_retries INTEGER NOT NULL DEFAULT 5 CHECK(max_retries >= 0),
        last_error TEXT,
        last_run INTEGER,
        created_at INTEGER NOT NULL DEFAULT 0,
        updated_at INTEGER NOT NULL DEFAULT 0
    )""",
    "CREATE INDEX monitor_due ON monitor_tasks(paused,next_run)",
    """CREATE TABLE monitor_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id INTEGER NOT NULL REFERENCES monitor_tasks(id),
        checked_at INTEGER NOT NULL,
        snapshot_id INTEGER REFERENCES page_snapshots(id),
        error TEXT,
        added INTEGER NOT NULL,
        duration_ms INTEGER NOT NULL DEFAULT 0,
        http_status INTEGER,
        summary TEXT NOT NULL DEFAULT ''
    )""",
    "CREATE INDEX monitor_history ON monitor_runs(task_id,id)",
    """CREATE TABLE monitor_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id INTEGER NOT NULL REFERENCES monitor_tasks(id),
        snapshot_id INTEGER REFERENCES page_snapshots(id),
        created_at INTEGER NOT NULL,
        title TEXT NOT NULL,
        url TEXT NOT NULL,
        event_key TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT 'new_link',
        summary TEXT NOT NULL DEFAULT '',
        before_text TEXT NOT NULL DEFAULT '',
        after_text TEXT NOT NULL DEFAULT '',
        UNIQUE(task_id,event_key)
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
    """CREATE TABLE notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id INTEGER REFERENCES monitor_tasks(id) ON DELETE SET NULL,
        event_id INTEGER REFERENCES monitor_events(id) ON DELETE SET NULL,
        dedup_key TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL DEFAULT 'monitor_change',
        severity TEXT NOT NULL DEFAULT 'info' CHECK(severity IN ('info','warning','critical')),
        title TEXT NOT NULL,
        body TEXT NOT NULL DEFAULT '',
        url TEXT NOT NULL DEFAULT '',
        before_text TEXT NOT NULL DEFAULT '',
        after_text TEXT NOT NULL DEFAULT '',
        task_name TEXT NOT NULL DEFAULT '',
        is_read INTEGER NOT NULL DEFAULT 0 CHECK(is_read IN (0,1)),
        read_at INTEGER,
        created_at INTEGER NOT NULL
    )""",
    "CREATE INDEX notifications_unread ON notifications(is_read,id)",
    """CREATE TABLE notification_rules (
        task_id INTEGER PRIMARY KEY,
        enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
        kinds_json TEXT NOT NULL DEFAULT '[]',
        keyword_filter TEXT NOT NULL DEFAULT '',
        quiet_start_hour INTEGER
            CHECK(quiet_start_hour IS NULL OR (quiet_start_hour >= 0 AND quiet_start_hour <= 23)),
        quiet_end_hour INTEGER
            CHECK(quiet_end_hour IS NULL OR (quiet_end_hour >= 0 AND quiet_end_hour <= 23)),
        updated_at INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE notification_channels (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        channel_type TEXT NOT NULL
            CHECK(channel_type IN ('in_app','windows_toast','webhook','feishu')),
        name TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0,1)),
        config_json TEXT NOT NULL DEFAULT '{}',
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL
    )""",
    f"CREATE TRIGGER revoke_delete BEFORE DELETE ON resources BEGIN {_REVOKE} END",
    f"""CREATE TRIGGER revoke_change BEFORE UPDATE OF url ON resources
        WHEN NEW.url <> OLD.url BEGIN {_REVOKE} END""",
)


def reset_permissions(conn: sqlite3.Connection) -> None:
    """A restored archive cannot authorize publication or scheduled network IO."""
    conn.execute("UPDATE monitor_tasks SET paused=1,generation=generation+1")
    conn.execute("UPDATE page_targets SET shared=0,request_seq=request_seq+1")
    conn.execute("UPDATE fetch_allowlist SET enabled=0")
    conn.execute("UPDATE notification_channels SET enabled=0 WHERE channel_type <> 'in_app'")
