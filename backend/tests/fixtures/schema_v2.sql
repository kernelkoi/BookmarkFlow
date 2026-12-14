-- Frozen v2 baseline DDL: the schema shipped by commit 5e5c270, before v3 columns.
-- Do not generate this file from app.db.SCHEMA_STATEMENTS.

CREATE TABLE sources (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT    NOT NULL CHECK (kind IN ('chrome','edge','brave','chromium','html_file')),
    name        TEXT    NOT NULL,
    location    TEXT    NOT NULL,
    profile     TEXT    NOT NULL DEFAULT '',
    imported_at TEXT    NOT NULL,
    item_count  INTEGER NOT NULL DEFAULT 0,
    UNIQUE (kind, location, profile)
);

CREATE TABLE folders (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id   INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    parent_id   INTEGER NOT NULL DEFAULT 0,
    name        TEXT    NOT NULL,
    position    INTEGER NOT NULL DEFAULT 0,
    added_at    TEXT,
    external_id TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE resources (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    url          TEXT    NOT NULL,
    url_norm     TEXT    NOT NULL UNIQUE,
    title        TEXT    NOT NULL DEFAULT '',
    title_locked INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT    NOT NULL,
    updated_at   TEXT    NOT NULL
);

CREATE TABLE items (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id      INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    folder_id      INTEGER NOT NULL DEFAULT 0,
    resource_id    INTEGER NOT NULL REFERENCES resources(id) ON DELETE CASCADE,
    original_title TEXT    NOT NULL DEFAULT '',
    added_at       TEXT,
    position       INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX items_source   ON items(source_id);
CREATE INDEX items_folder   ON items(folder_id);
CREATE INDEX items_resource ON items(resource_id);

CREATE TABLE ws_folders (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    parent_id  INTEGER NOT NULL DEFAULT 0,
    name       TEXT    NOT NULL,
    position   INTEGER NOT NULL DEFAULT 0,
    created_at TEXT    NOT NULL
);

CREATE TABLE ws_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    folder_id   INTEGER NOT NULL DEFAULT 0,
    resource_id INTEGER NOT NULL REFERENCES resources(id) ON DELETE CASCADE,
    added_at    TEXT,
    position    INTEGER NOT NULL DEFAULT 0
);

CREATE UNIQUE INDEX ws_items_unique ON ws_items(folder_id, resource_id);
CREATE INDEX ws_items_folder   ON ws_items(folder_id);
CREATE INDEX ws_items_resource ON ws_items(resource_id);

CREATE TABLE audit_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    actor      TEXT NOT NULL DEFAULT 'user',
    action     TEXT NOT NULL,
    label      TEXT NOT NULL DEFAULT '',
    undo_json  TEXT,
    undone_at  TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX audit_log_created ON audit_log(created_at);
