"""Audit log: one row per write operation, carrying the data needed to undo it."""

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.db import Database
from app.errors import conflict, not_found

# Workspace write payloads carry this number, so a future format change can be refused
# instead of replayed against the wrong rows.
UNDO_VERSION = 1

_NOW = "strftime('%Y-%m-%dT%H:%M:%SZ', 'now')"
_TOP_SQL = "SELECT MAX(id) FROM audit_log WHERE undo_json IS NOT NULL AND undone_at IS NULL"
_ENTRY_SQL = """
SELECT id, action, label, actor, undone_at, created_at,
       undo_json IS NOT NULL AND undone_at IS NULL AS undoable
FROM audit_log
"""


def record(
    conn: sqlite3.Connection,
    *,
    action: str,
    label: str,
    actor: str = "user",
    undo: dict | None = None,
) -> int:
    """Append an entry inside the caller's transaction and return its id.

    ``undo`` is stored as JSON; None marks an operation that cannot be undone.
    """
    undo_json = None if undo is None else json.dumps(undo, ensure_ascii=False)
    cursor = conn.execute(
        "INSERT INTO audit_log (actor, action, label, undo_json, created_at) "
        "VALUES (?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))",
        (actor, action, label, undo_json),
    )
    return int(cursor.lastrowid)


def clear_undo_stack(conn: sqlite3.Connection) -> None:
    """Make every entry that was not undone yet non-undoable; the history stays readable."""
    conn.execute(
        "UPDATE audit_log SET undo_json = NULL "
        "WHERE undone_at IS NULL AND undo_json IS NOT NULL"
    )


@dataclass
class AuditEntry:
    """One line of the history."""

    id: int
    action: str
    label: str
    actor: str
    undoable: bool
    undone_at: str | None
    created_at: str


@dataclass
class UndoResult:
    """Outcome of undoing one history entry."""

    ok: bool
    undone_action: str
    label: str


def list_history(db: Database, limit: int = 50) -> list[AuditEntry]:
    """The newest ``limit`` entries first; ``undoable`` marks those still on the undo stack."""
    with db.read_snapshot() as conn:
        return read_history(conn, limit)


def read_history(conn: sqlite3.Connection, limit: int = 50) -> list[AuditEntry]:
    """Read history on an existing snapshot."""
    rows = conn.execute(f"{_ENTRY_SQL} ORDER BY id DESC LIMIT ?", (max(0, limit),)).fetchall()
    return [_entry(row) for row in rows]


def undo_top_id(db: Database) -> int | None:
    """The newest entry that can still be undone, or None when the undo stack is empty."""
    conn = db.connect()
    try:
        top = conn.execute(_TOP_SQL).fetchone()[0]
    finally:
        conn.close()
    return None if top is None else int(top)


def undo(db: Database, audit_id: int) -> UndoResult:
    """Undo the operation recorded as ``audit_id``; only the top of the undo stack can go.

    The whole inverse runs in one transaction and writes no new entry: the undone
    one only gets its ``undone_at`` stamp. An entry that cannot be undone raises
    409 ``undo_unavailable``, one that is not on top 409 ``undo_not_top``. When
    the inverse no longer fits the data (a folder is gone, a name is taken) the
    service that owns the action raises 409 ``undo_blocked`` and nothing changes.
    """
    with db.transaction() as conn:
        row = conn.execute("SELECT * FROM audit_log WHERE id = ?", (audit_id,)).fetchone()
        if row is None:
            raise not_found(f"操作记录不存在（id = {audit_id}）", code="audit_not_found")
        if row["undo_json"] is None:
            raise conflict("undo_unavailable", "这一步操作不支持撤销")
        if row["undone_at"] is not None:
            raise conflict("undo_unavailable", "这一步已经撤销过了")
        top = conn.execute(_TOP_SQL).fetchone()[0]
        if top != audit_id:
            raise conflict("undo_not_top", "只能撤销最近一步操作")
        undoer = _undoer(str(row["action"]))
        if undoer is None:
            raise conflict("undo_unavailable", "这一步操作不支持撤销")
        try:
            data = json.loads(row["undo_json"])
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise conflict("undo_unavailable", "这一步操作的撤销数据已损坏")
        if data.get("version") != UNDO_VERSION:
            # An entry without a version predates the versioned payloads entirely
            # (spec §7.3: old records keep readable history, only the stack is sealed).
            raise conflict("undo_unavailable", "这一步操作的撤销数据版本未知，无法撤销")
        try:
            undoer(conn, data)
        except sqlite3.IntegrityError:
            raise conflict("undo_blocked", "当前的数据与撤销记录对不上，库没有改动") from None
        except (KeyError, TypeError, ValueError):
            raise conflict("undo_unavailable", "这一步操作的撤销数据不完整") from None
        conn.execute(f"UPDATE audit_log SET undone_at = {_NOW} WHERE id = ?", (audit_id,))
    return UndoResult(ok=True, undone_action=str(row["action"]), label=str(row["label"]))


Undoer = Callable[[sqlite3.Connection, dict[str, Any]], None]


def _undoer(action: str) -> Undoer | None:
    """The inverse of one ``action``; None for an action that has none."""
    # Imported here: every service that records entries builds on this module.
    from app.services.library import resources, workspace

    undoers: dict[str, Undoer] = {
        "source.import": _undo_source_import,
        "ws_folder.create": workspace.undo_create_folder,
        "ws_folder.rename": workspace.undo_rename_folder,
        "ws_folder.move": workspace.undo_move_folder,
        "ws_folder.update": workspace.undo_update_folder,
        "ws_folder.delete": workspace.undo_delete_folder,
        "ws_node.move": workspace.undo_move_node,
        "ws_item.copy": workspace.undo_add_items,
        "ws_item.add": workspace.undo_add_items,
        "ws_item.move": workspace.undo_move_items,
        "ws_item.remove": workspace.undo_remove_items,
        "resource.create": resources.undo_create_resource,
        "resource.update": resources.undo_update_resource,
        "resource.delete": workspace.undo_remove_items,
    }
    return undoers.get(action)


def _undo_source_import(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    """Inverse of importing a new source: remove it, as ``remove_source`` does."""
    # Imported here: the sources module records entries, so it builds on this one.
    from app.services.library.sources import delete_source_rows

    source_id = data["source_id"]
    found = conn.execute("SELECT 1 FROM sources WHERE id = ?", (source_id,)).fetchone()
    if found is None:
        raise conflict("undo_blocked", "这个来源已经被移除，无法撤销它的导入")
    delete_source_rows(conn, source_id)


def _entry(row: sqlite3.Row) -> AuditEntry:
    return AuditEntry(
        id=row["id"],
        action=row["action"],
        label=row["label"],
        actor=row["actor"],
        undoable=bool(row["undoable"]),
        undone_at=row["undone_at"],
        created_at=row["created_at"],
    )
