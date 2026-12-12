"""Workspace: the user's own folder tree of items that refer to resources.

Organizing only ever touches ``ws_folders`` and ``ws_items``: the source mirrors
stay as they are. Every write runs in one transaction, leaves the positions
inside each affected folder contiguous (0, 1, 2, ...) and appends one audit entry
carrying what is needed to undo it. ``folder_id`` 0 is the workspace root, where
the unsorted items live.
"""

import sqlite3
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from typing import Any

from app.db import Database
from app.errors import ApiError, conflict, not_found
from app.services.audit import record
from app.services.backup import create_backup
from app.services.library.resources import (
    Resource,
    display_title_of,
    gc_orphan_resources,
    match_terms,
    restore_resource,
    source_names_by_resource,
)
from app.services.library.sources import collect_source_nodes
from app.services.library.types import (
    Page,
    ParsedFolder,
    ParsedNode,
    chunked,
    clamp_page,
    split_terms,
)
from app.services.library.urls import normalize_url

MAX_NAME_LENGTH = 200
WORKSPACE_NAME = "工作区"

_NOW = "strftime('%Y-%m-%dT%H:%M:%SZ', 'now')"
_ITEM_SELECT = """
SELECT w.id AS item_id, w.folder_id, w.resource_id, r.url, r.title, w.added_at, w.position
FROM ws_items w JOIN resources r ON r.id = w.resource_id
"""
# Parameters: parent_id, name, parent_id. A new folder goes to the end of its parent.
_INSERT_FOLDER_SQL = f"""
INSERT INTO ws_folders (parent_id, name, position, created_at)
VALUES (?, ?, (SELECT COUNT(*) FROM ws_folders WHERE parent_id = ?), {_NOW})
RETURNING *
"""
# Parameters: folder_id, resource_id, resource_id, position. A new item takes the
# earliest time a source recorded for its resource, or now.
_INSERT_ITEM_SQL = f"""
INSERT INTO ws_items (folder_id, resource_id, added_at, position)
SELECT ?, ?, COALESCE((SELECT MIN(added_at) FROM items WHERE resource_id = ?), {_NOW}), ?
RETURNING *
"""
_EMPTY_FOLDER_SQL = """
SELECT (SELECT COUNT(*) FROM ws_items WHERE folder_id = ?)
     + (SELECT COUNT(*) FROM ws_folders WHERE parent_id = ?)
"""


@dataclass
class WsFolder:
    """One workspace folder row."""

    id: int
    parent_id: int
    name: str
    position: int


@dataclass
class WsFolderNode:
    """A workspace folder in the tree."""

    id: int
    name: str
    position: int
    count: int  # Direct items
    total: int  # Items including every descendant folder
    children: list["WsFolderNode"]


@dataclass
class WsItemRow:
    """One line of a workspace item list."""

    item_id: int
    folder_id: int
    resource_id: int
    url: str
    title: str
    display_title: str
    added_at: str | None
    position: int
    source_names: list[str]


@dataclass
class CopyResult:
    """Outcome of copying resources into a workspace folder."""

    added: list[WsItemRow]
    skipped_existing: int


@dataclass
class MoveResult:
    """Outcome of moving workspace items; ``moved`` are the items that changed folder."""

    moved: list[WsItemRow]
    merged: int


@dataclass
class RemoveResult:
    """Outcome of taking items out of the workspace; ``audit_id`` is None when nothing went."""

    removed: int
    audit_id: int | None


@dataclass
class _CopyRun:
    """What one copy operation has created so far."""

    item_ids: list[int] = field(default_factory=list)
    folder_ids: list[int] = field(default_factory=list)
    folders_with_items: set[int] = field(default_factory=set)
    skipped: int = 0


# ---------------------------------------------------------------- folders


def get_workspace_tree(db: Database) -> list[WsFolderNode]:
    """The workspace folders as a nested tree in stored order.

    ``count`` is the number of items directly in a folder, ``total`` the number
    including every folder below it.
    """
    conn = db.connect()
    try:
        children: dict[int, list[sqlite3.Row]] = {}
        for row in conn.execute(
            "SELECT id, parent_id, name, position FROM ws_folders ORDER BY position, id"
        ):
            children.setdefault(row["parent_id"], []).append(row)
        counts = {
            row["folder_id"]: row["n"]
            for row in conn.execute(
                "SELECT folder_id, COUNT(*) AS n FROM ws_items GROUP BY folder_id"
            )
        }

        def build(parent_id: int) -> list[WsFolderNode]:
            nodes: list[WsFolderNode] = []
            for row in children.get(parent_id, ()):
                sub = build(row["id"])
                count = counts.get(row["id"], 0)
                nodes.append(
                    WsFolderNode(
                        id=row["id"],
                        name=row["name"],
                        position=row["position"],
                        count=count,
                        total=count + sum(node.total for node in sub),
                        children=sub,
                    )
                )
            return nodes

        return build(0)
    finally:
        conn.close()


def get_folder(db: Database, folder_id: int) -> WsFolder:
    """One workspace folder; 404 ``folder_not_found`` otherwise (the root is not a folder row)."""
    conn = db.connect()
    try:
        return _folder(_require_folder(conn, folder_id))
    finally:
        conn.close()


def create_folder(db: Database, name: str, parent_id: int = 0) -> tuple[WsFolder, int]:
    """Create a folder at the end of ``parent_id`` (0 is the root); ``(folder, audit_id)``.

    A name that is empty or longer than 200 characters raises 422 ``invalid_name``,
    a sibling with the same name 409 ``folder_exists``, an unknown parent 404
    ``folder_not_found``.
    """
    name = _checked_name(name)
    with db.transaction() as conn:
        _require_parent(conn, parent_id)
        _require_free_name(conn, parent_id, name)
        row = conn.execute(_INSERT_FOLDER_SQL, (parent_id, name, parent_id)).fetchone()
        audit_id = record(
            conn,
            action="ws_folder.create",
            label=f"新建目录 {name}",
            undo={"folder_id": row["id"]},
        )
    return _folder(row), audit_id


def rename_folder(db: Database, folder_id: int, name: str) -> tuple[WsFolder, int | None]:
    """Change the name of a folder; returns ``(folder, audit_id)``.

    Renaming to the name it already has changes nothing and records nothing
    (``audit_id`` is None). A sibling with the new name raises 409 ``folder_exists``.
    """
    name = _checked_name(name)
    audit_id: int | None = None
    with db.transaction() as conn:
        row = _require_folder(conn, folder_id)
        folder = _folder(row)
        if row["name"] != name:
            _require_free_name(conn, row["parent_id"], name, exclude=folder_id)
            conn.execute("UPDATE ws_folders SET name = ? WHERE id = ?", (name, folder_id))
            audit_id = record(
                conn,
                action="ws_folder.rename",
                label=f"目录改名 {row['name']} → {name}",
                undo={"folder_id": folder_id, "prev_name": row["name"]},
            )
            folder.name = name
    return folder, audit_id


def move_folder(
    db: Database, folder_id: int, new_parent_id: int, position: int | None = None
) -> tuple[WsFolder, int | None]:
    """Move and/or reorder a folder; returns ``(folder, audit_id)``.

    ``position`` is the index the folder ends up at among the children of
    ``new_parent_id`` once it has been taken out of its old place: an out-of-range
    index is clamped. Without it the folder keeps its place under the same parent
    and goes to the end of a new one. Moving into itself or below it raises 409
    ``folder_cycle``, next to a sibling of the same name 409 ``folder_exists``.
    A move that changes nothing records nothing (``audit_id`` is None).
    """
    audit_id: int | None = None
    with db.transaction() as conn:
        row = _require_folder(conn, folder_id)
        _require_parent(conn, new_parent_id)
        if _is_inside(conn, folder_id, new_parent_id):
            raise conflict("folder_cycle", "不能把目录移进它自己或它的子目录")
        old_parent = row["parent_id"]
        current = _child_ids(conn, "ws_folders", "parent_id", old_parent)
        if new_parent_id == old_parent:
            rest = [child for child in current if child != folder_id]
            # Without an index the folder simply stays where it is.
            index = row["position"] if position is None else max(0, min(position, len(rest)))
        else:
            _require_free_name(conn, new_parent_id, row["name"])
            rest = _child_ids(conn, "ws_folders", "parent_id", new_parent_id)
            index = len(rest) if position is None else max(0, min(position, len(rest)))
        order = [*rest[:index], folder_id, *rest[index:]]
        if new_parent_id != old_parent or order != current:
            conn.execute(
                "UPDATE ws_folders SET parent_id = ? WHERE id = ?", (new_parent_id, folder_id)
            )
            _write_positions(conn, "ws_folders", order)
            if new_parent_id != old_parent:
                _resequence(conn, "ws_folders", "parent_id", old_parent)
            audit_id = record(
                conn,
                action="ws_folder.move",
                label=f"移动目录 {row['name']}",
                undo={
                    "folder_id": folder_id,
                    "prev_parent_id": old_parent,
                    "prev_position": row["position"],
                },
            )
    folder = WsFolder(id=folder_id, parent_id=new_parent_id, name=row["name"], position=index)
    return folder, audit_id


def delete_folder(db: Database, folder_id: int) -> tuple[int, int]:
    """Delete a folder with every folder below it and the items inside them.

    Resources left without any item are collected. Returns ``(items removed,
    audit_id)``. The database is backed up first (tag ``before-delete-folder``).
    """
    with db.transaction() as conn:
        folder = _require_folder(conn, folder_id)
        create_backup(
            db.path, db.backups_dir, "before-delete-folder", keep=db.settings.backup_keep
        )
        subtree = _ids_under(conn, folder_id)
        item_ids: list[int] = []
        for child in subtree:
            item_ids += [
                item[0]
                for item in conn.execute("SELECT id FROM ws_items WHERE folder_id = ?", (child,))
            ]
        folders: list[dict[str, Any]] = []
        for chunk in chunked(subtree):
            placeholders = ",".join("?" * len(chunk))
            found = conn.execute(
                f"SELECT * FROM ws_folders WHERE id IN ({placeholders}) ORDER BY id", chunk
            )
            folders += [dict(item) for item in found]
        items = delete_item_rows(conn, item_ids)
        conn.executemany(
            "DELETE FROM ws_folders WHERE id = ?", [(child,) for child in reversed(subtree)]
        )
        _resequence(conn, "ws_folders", "parent_id", folder["parent_id"])
        resources = gc_orphan_resources(conn)
        audit_id = record(
            conn,
            action="ws_folder.delete",
            label=f"删除目录 {folder['name']}（{len(items)} 条）",
            undo={
                "folders": folders,
                "items": items,
                "resources": [asdict(resource) for resource in resources],
            },
        )
    return len(items), audit_id


# ---------------------------------------------------------------- items


def insert_item(conn: sqlite3.Connection, resource_id: int, folder_id: int = 0) -> dict[str, Any]:
    """Append a resource to a workspace folder inside the caller's transaction.

    Returns the new row (``id, folder_id, resource_id, added_at, position``); the
    caller records the audit entry. Raises 404 ``resource_not_found`` for an unknown
    resource, 404 ``folder_not_found`` for an unknown folder and 409
    ``already_in_folder`` when the resource is in the folder already.
    """
    found = conn.execute("SELECT 1 FROM resources WHERE id = ?", (resource_id,)).fetchone()
    if found is None:
        raise _resource_not_found(resource_id)
    _require_parent(conn, folder_id)
    if _resource_in_folder(conn, folder_id, resource_id):
        raise conflict("already_in_folder", "这个网址已经在这个目录里了")
    position = conn.execute(
        "SELECT COUNT(*) FROM ws_items WHERE folder_id = ?", (folder_id,)
    ).fetchone()[0]
    row = conn.execute(_INSERT_ITEM_SQL, (folder_id, resource_id, resource_id, position))
    return dict(row.fetchone())


def add_item(db: Database, resource_id: int, folder_id: int = 0) -> tuple[WsItemRow, int]:
    """Put a resource into a workspace folder; returns ``(item, audit_id)``.

    Raises 404 ``resource_not_found``, 404 ``folder_not_found`` or 409
    ``already_in_folder`` (see ``insert_item``).
    """
    with db.transaction() as conn:
        item_id = int(insert_item(conn, resource_id, folder_id)["id"])
        audit_id = record(
            conn,
            action="ws_item.add",
            label=f"复制 1 条到{_folder_path(conn, folder_id)}",
            undo={"item_ids": [item_id], "folder_ids": []},
        )
        added = _item_rows(conn, _select_items(conn, [item_id]))
    return added[0], audit_id


def copy_resources(
    db: Database, resource_ids: list[int], target_folder_id: int = 0
) -> CopyResult:
    """Copy resources into a workspace folder; ``resource_ids`` is deduplicated in order.

    A resource the folder holds already is counted in ``skipped_existing``. An
    unknown resource id fails the whole request with 404 ``resource_not_found``
    before anything is written. ``added`` holds the new items in the order of
    ``resource_ids``. One request leaves one audit entry, none when nothing was added.
    """
    wanted = list(dict.fromkeys(resource_ids))
    with db.transaction() as conn:
        _require_parent(conn, target_folder_id)
        known = _existing_ids(conn, "resources", wanted)
        for resource_id in wanted:
            if resource_id not in known:
                raise _resource_not_found(resource_id)
        run = _CopyRun()
        present = _resources_in(conn, target_folder_id)
        for resource_id in wanted:
            if resource_id in present:
                run.skipped += 1
                continue
            run.item_ids.append(int(insert_item(conn, resource_id, target_folder_id)["id"]))
            present.add(resource_id)
        if run.item_ids:
            _resequence(conn, "ws_items", "folder_id", target_folder_id)
            record(
                conn,
                action="ws_item.copy",
                label=f"复制 {len(run.item_ids)} 条到{_folder_path(conn, target_folder_id)}",
                undo={"item_ids": run.item_ids, "folder_ids": []},
            )
        added = _item_rows(conn, _select_items(conn, run.item_ids))
    return CopyResult(added=added, skipped_existing=run.skipped)


def copy_source_folder(
    db: Database,
    source_id: int,
    folder_id: int | None = None,
    target_folder_id: int = 0,
) -> CopyResult:
    """Copy what a source folder holds into a workspace folder, structure included.

    ``folder_id`` None takes the whole source, 0 only the items loose in its root,
    any other id that folder (see ``collect_source_nodes``). A subfolder goes into
    the workspace folder of the same name, which is created when missing (empty
    folders too). Items follow ``add_item``: one the folder holds already is counted
    in ``skipped_existing``. One request leaves one audit entry.
    """
    nodes = collect_source_nodes(db, source_id, folder_id)
    with db.transaction() as conn:
        source = conn.execute("SELECT name FROM sources WHERE id = ?", (source_id,)).fetchone()
        if source is None:
            raise not_found(f"来源不存在（id = {source_id}）", code="source_not_found")
        _require_parent(conn, target_folder_id)
        run = _CopyRun()
        _copy_nodes(conn, nodes, target_folder_id, run)
        for folder in sorted(run.folders_with_items):
            _resequence(conn, "ws_items", "folder_id", folder)
        if run.item_ids or run.folder_ids:
            record(
                conn,
                action="ws_item.copy",
                label=(
                    f"从来源 {source['name']} 复制 {len(run.item_ids)} 条"
                    f"到{_folder_path(conn, target_folder_id)}"
                ),
                undo={"item_ids": run.item_ids, "folder_ids": run.folder_ids},
            )
        added = _item_rows(conn, _select_items(conn, run.item_ids))
    return CopyResult(added=added, skipped_existing=run.skipped)


def move_items(db: Database, item_ids: list[int], target_folder_id: int = 0) -> MoveResult:
    """Move workspace items to the end of a workspace folder; ``item_ids`` is deduplicated.

    An unknown item id fails the whole request with 404 ``item_not_found``. When
    the folder holds the same resource already, the moved item is deleted instead
    and counted in ``merged``; an item that is in the folder already stays as it is.
    One request leaves one audit entry, none when nothing changed.
    """
    wanted = list(dict.fromkeys(item_ids))
    with db.transaction() as conn:
        _require_parent(conn, target_folder_id)
        rows: list[sqlite3.Row] = []
        for item_id in wanted:
            row = conn.execute("SELECT * FROM ws_items WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                raise not_found(
                    f"工作区条目不存在（id = {item_id}）", code="item_not_found"
                )
            rows.append(row)
        target_resources = _resources_in(conn, target_folder_id)
        moves: list[dict[str, int]] = []
        merged: list[dict[str, Any]] = []
        moved_ids: list[int] = []
        touched = {target_folder_id}
        for row in rows:
            if row["folder_id"] == target_folder_id:
                continue
            touched.add(row["folder_id"])
            if row["resource_id"] in target_resources:
                merged.append(dict(row))
                conn.execute("DELETE FROM ws_items WHERE id = ?", (row["id"],))
                continue
            moves.append(
                {
                    "item_id": row["id"],
                    "prev_folder_id": row["folder_id"],
                    "prev_position": row["position"],
                }
            )
            moved_ids.append(row["id"])
            target_resources.add(row["resource_id"])
        position = conn.execute(
            "SELECT COUNT(*) FROM ws_items WHERE folder_id = ?", (target_folder_id,)
        ).fetchone()[0]
        for item_id in moved_ids:
            conn.execute(
                "UPDATE ws_items SET folder_id = ?, position = ? WHERE id = ?",
                (target_folder_id, position, item_id),
            )
            position += 1
        for folder_id in sorted(touched):
            _resequence(conn, "ws_items", "folder_id", folder_id)
        if moves or merged:
            label = f"移动 {len(moved_ids)} 条到{_folder_path(conn, target_folder_id)}"
            if merged:
                label += f"（{len(merged)} 条与目录里已有的重复，已合并）"
            record(
                conn, action="ws_item.move", label=label, undo={"moves": moves, "merged": merged}
            )
        moved = _item_rows(conn, _select_items(conn, moved_ids))
    return MoveResult(moved=moved, merged=len(merged))


def remove_items(db: Database, item_ids: list[int]) -> RemoveResult:
    """Take workspace items out of the workspace; unknown ids are ignored.

    Resources left without any item are collected. The database is backed up first
    (tag ``before-remove-items``). Nothing to remove leaves the database, the
    backups and the history untouched and gives ``audit_id`` None.
    """
    wanted = list(dict.fromkeys(item_ids))
    with db.transaction() as conn:
        found = sorted(_existing_ids(conn, "ws_items", wanted))
        if not found:
            return RemoveResult(removed=0, audit_id=None)
        create_backup(
            db.path, db.backups_dir, "before-remove-items", keep=db.settings.backup_keep
        )
        items = delete_item_rows(conn, found)
        resources = gc_orphan_resources(conn)
        audit_id = record(
            conn,
            action="ws_item.remove",
            label=f"移出工作区 {len(items)} 条",
            undo={"items": items, "resources": [asdict(resource) for resource in resources]},
        )
    return RemoveResult(removed=len(items), audit_id=audit_id)


def list_items(
    db: Database,
    folder_id: int | None = None,
    q: str = "",
    limit: int = 50,
    offset: int = 0,
) -> Page[WsItemRow]:
    """A page of workspace items by folder, position and id.

    ``folder_id`` None takes the whole workspace, 0 only the items loose in its
    root, any other id that folder (404 ``folder_not_found``). Every word of ``q``
    must occur in the title or the address of the item's resource.
    """
    limit, offset = clamp_page(limit, offset)
    clauses: list[str] = []
    params: list[object] = []
    conn = db.connect()
    try:
        if folder_id is not None:
            _require_parent(conn, folder_id)
            clauses.append("w.folder_id = ?")
            params.append(folder_id)
        term_clauses, term_params = match_terms(split_terms(q))
        clauses += term_clauses
        params += term_params
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        total = conn.execute(
            f"SELECT COUNT(*) FROM ws_items w JOIN resources r ON r.id = w.resource_id{where}",
            params,
        ).fetchone()[0]
        rows = conn.execute(
            f"{_ITEM_SELECT}{where} ORDER BY w.folder_id, w.position, w.id LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
        items = _item_rows(conn, rows)
    finally:
        conn.close()
    return Page(items=items, total=total, limit=limit, offset=offset)


def delete_item_rows(
    conn: sqlite3.Connection, item_ids: Iterable[int]
) -> list[dict[str, Any]]:
    """Delete workspace items by id and close the gaps they leave in their folders.

    Returns the deleted rows (``id, folder_id, resource_id, added_at, position``)
    in id order for the caller's undo data; unknown ids are ignored. No audit entry.
    """
    rows: list[dict[str, Any]] = []
    for chunk in chunked(sorted(set(item_ids))):
        placeholders = ",".join("?" * len(chunk))
        found = conn.execute(f"SELECT * FROM ws_items WHERE id IN ({placeholders})", chunk)
        rows += [dict(item) for item in found]
    conn.executemany("DELETE FROM ws_items WHERE id = ?", [(row["id"],) for row in rows])
    for folder_id in sorted({row["folder_id"] for row in rows}):
        _resequence(conn, "ws_items", "folder_id", folder_id)
    return sorted(rows, key=lambda row: row["id"])


# ---------------------------------------------------------------- undoing


def undo_create_folder(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    """Inverse of ``ws_folder.create``: delete the folder, but only while it is empty."""
    row = conn.execute(
        "SELECT id, parent_id FROM ws_folders WHERE id = ?", (data["folder_id"],)
    ).fetchone()
    if row is None:
        raise conflict("undo_blocked", "目录已经被删除，无法撤销新建")
    if not _is_empty_folder(conn, row["id"]):
        raise conflict("undo_blocked", "目录里已经有内容，无法撤销新建")
    conn.execute("DELETE FROM ws_folders WHERE id = ?", (row["id"],))
    _resequence(conn, "ws_folders", "parent_id", row["parent_id"])


def undo_rename_folder(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    """Inverse of ``ws_folder.rename``: give the folder its previous name back."""
    row = _undo_folder(conn, data["folder_id"])
    _require_free_name(conn, row["parent_id"], data["prev_name"], exclude=row["id"], undoing=True)
    conn.execute(
        "UPDATE ws_folders SET name = ? WHERE id = ?", (data["prev_name"], row["id"])
    )


def undo_move_folder(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    """Inverse of ``ws_folder.move``: back under the previous parent, at the previous index."""
    row = _undo_folder(conn, data["folder_id"])
    previous = data["prev_parent_id"]
    if previous == row["parent_id"]:
        rest = [
            child
            for child in _child_ids(conn, "ws_folders", "parent_id", previous)
            if child != row["id"]
        ]
    else:
        _require_undo_folder(conn, previous)
        _require_free_name(conn, previous, row["name"], undoing=True)
        rest = _child_ids(conn, "ws_folders", "parent_id", previous)
    index = max(0, min(data["prev_position"], len(rest)))
    conn.execute(
        "UPDATE ws_folders SET parent_id = ? WHERE id = ?", (previous, row["id"])
    )
    _write_positions(conn, "ws_folders", [*rest[:index], row["id"], *rest[index:]])
    if previous != row["parent_id"]:
        _resequence(conn, "ws_folders", "parent_id", row["parent_id"])


def undo_delete_folder(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    """Inverse of ``ws_folder.delete``: rebuild the folders, their items and the
    resources collected with them, each under its original id."""
    folders = data["folders"]
    rebuilt = {folder["id"] for folder in folders}
    for folder in sorted(folders, key=lambda folder: folder["id"]):
        _require_undo_folder(conn, folder["parent_id"])
        _require_free_name(conn, folder["parent_id"], folder["name"], undoing=True)
        conn.execute(
            "INSERT INTO ws_folders (id, parent_id, name, position, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                folder["id"],
                folder["parent_id"],
                folder["name"],
                folder["position"],
                folder["created_at"],
            ),
        )
    # The siblings that stayed were renumbered after the delete: give the deleted
    # folders their slots back.
    # The siblings that stayed were renumbered after the delete: give the deleted
    # folders their slots back.
    for parent_id in {folder["parent_id"] for folder in folders} - rebuilt:
        _refill(conn, "ws_folders", "parent_id", parent_id, _slots(folders, "parent_id", parent_id))
    _restore_items(conn, data["items"], data["resources"])


def undo_add_items(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    """Inverse of ``ws_item.copy`` and ``ws_item.add``.

    Deletes the items the operation created, then the folders it created once they
    are empty, children first. Resources are left alone.
    """
    delete_item_rows(conn, data["item_ids"])
    for folder_id in sorted(data["folder_ids"], reverse=True):
        row = conn.execute(
            "SELECT parent_id FROM ws_folders WHERE id = ?", (folder_id,)
        ).fetchone()
        if row is None or not _is_empty_folder(conn, folder_id):
            continue
        conn.execute("DELETE FROM ws_folders WHERE id = ?", (folder_id,))
        _resequence(conn, "ws_folders", "parent_id", row["parent_id"])


def undo_move_items(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    """Inverse of ``ws_item.move``: every moved item back to its folder and slot,
    the items merged away rebuilt."""
    moves = data["moves"]
    merged = data["merged"]
    # (item id, previous folder, resource, previous position) for each item to put back.
    plan: list[tuple[int, int, int, int]] = []
    sources: set[int] = set()
    for move in moves:
        row = conn.execute(
            "SELECT folder_id, resource_id FROM ws_items WHERE id = ?", (move["item_id"],)
        ).fetchone()
        if row is None:
            raise conflict("undo_blocked", "条目已经被移出工作区，无法撤销移动")
        sources.add(row["folder_id"])
        plan.append(
            (move["item_id"], move["prev_folder_id"], row["resource_id"], move["prev_position"])
        )
    for row in merged:
        plan.append((row["id"], row["folder_id"], row["resource_id"], row["position"]))
    for item_id, folder_id, resource_id, _ in plan:
        _require_undo_folder(conn, folder_id)
        if _resource_in_folder(conn, folder_id, resource_id, exclude=item_id):
            raise conflict("undo_blocked", "原来的目录里已经有同一网址的条目，无法撤销移动")
    for item_id, folder_id, _, _ in plan[: len(moves)]:
        conn.execute("UPDATE ws_items SET folder_id = ? WHERE id = ?", (folder_id, item_id))
    for row in merged:
        conn.execute(
            "INSERT INTO ws_items (id, folder_id, resource_id, added_at, position) "
            "VALUES (?, ?, ?, ?, ?)",
            (row["id"], row["folder_id"], row["resource_id"], row["added_at"], row["position"]),
        )
    for folder_id in sources | {folder_id for _, folder_id, _, _ in plan}:
        _refill(
            conn,
            "ws_items",
            "folder_id",
            folder_id,
            {item_id: position for item_id, parent, _, position in plan if parent == folder_id},
        )


def undo_remove_items(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    """Inverse of ``ws_item.remove`` and ``resource.delete``."""
    _restore_items(conn, data["items"], data["resources"])


# ---------------------------------------------------------------- private helpers


def _copy_nodes(
    conn: sqlite3.Connection, nodes: list[ParsedNode], folder_id: int, run: _CopyRun
) -> None:
    """Copy ``nodes`` into workspace folder ``folder_id``: items in order, then subfolders.

    A subfolder goes into the child of ``folder_id`` with the same name, which is
    created when missing and remembered in ``run.folder_ids``.
    """
    present = _resources_in(conn, folder_id)
    for node in nodes:
        if isinstance(node, ParsedFolder):
            target = conn.execute(
                "SELECT id FROM ws_folders WHERE parent_id = ? AND name = ? "
                "ORDER BY position, id LIMIT 1",
                (folder_id, node.name),
            ).fetchone()
            if target is None:
                target_id = int(
                    conn.execute(_INSERT_FOLDER_SQL, (folder_id, node.name, folder_id))
                    .fetchone()["id"]
                )
                run.folder_ids.append(target_id)
            else:
                target_id = int(target["id"])
            _copy_nodes(conn, node.children, target_id, run)
            continue
        # A mirror item always has its resource; it is found by normalized address.
        found = conn.execute(
            "SELECT id FROM resources WHERE url_norm = ?", (normalize_url(node.url),)
        ).fetchone()
        if found is None:
            continue
        resource_id = int(found["id"])
        if resource_id in present:
            run.skipped += 1
            continue
        run.item_ids.append(int(insert_item(conn, resource_id, folder_id)["id"]))
        present.add(resource_id)
        run.folders_with_items.add(folder_id)


def _restore_items(
    conn: sqlite3.Connection, items: list[dict[str, Any]], resources: list[dict[str, Any]]
) -> None:
    """Rebuild deleted workspace items, and the resources collected with them.

    Every row comes back under its original id and into its original slot, so the
    folders look exactly as they did before the delete.
    """
    for row in resources:
        restore_resource(conn, Resource(**row))
    folders = {row["folder_id"] for row in items}
    for folder_id in sorted(folders):
        _require_undo_folder(conn, folder_id)
    for row in sorted(items, key=lambda row: row["id"]):
        conn.execute(
            "INSERT INTO ws_items (id, folder_id, resource_id, added_at, position) "
            "VALUES (?, ?, ?, ?, ?)",
            (row["id"], row["folder_id"], row["resource_id"], row["added_at"], row["position"]),
        )
    for folder_id in sorted(folders):
        _refill(conn, "ws_items", "folder_id", folder_id, _slots(items, "folder_id", folder_id))


def _slots(rows: list[dict[str, Any]], column: str, parent_id: int) -> dict[int, int]:
    """``{id: position}`` for the rows whose parent column ``column`` holds ``parent_id``."""
    return {row["id"]: row["position"] for row in rows if row[column] == parent_id}


def _folder(row: sqlite3.Row) -> WsFolder:
    return WsFolder(
        id=row["id"], parent_id=row["parent_id"], name=row["name"], position=row["position"]
    )


def _item_rows(conn: sqlite3.Connection, rows: Iterable[sqlite3.Row]) -> list[WsItemRow]:
    """``WsItemRow`` for each row of a query starting like ``_ITEM_SELECT``."""
    selected = list(rows)
    names = source_names_by_resource(conn, [row["resource_id"] for row in selected])
    return [
        WsItemRow(
            item_id=row["item_id"],
            folder_id=row["folder_id"],
            resource_id=row["resource_id"],
            url=row["url"],
            title=row["title"],
            display_title=display_title_of(row["title"], row["url"]),
            added_at=row["added_at"],
            position=row["position"],
            source_names=names.get(row["resource_id"], []),
        )
        for row in selected
    ]


def _select_items(conn: sqlite3.Connection, item_ids: list[int]) -> list[sqlite3.Row]:
    """``_ITEM_SELECT`` rows for ``item_ids`` in id order; unknown ids are left out."""
    rows: list[sqlite3.Row] = []
    for chunk in chunked(sorted(set(item_ids))):
        placeholders = ",".join("?" * len(chunk))
        found = conn.execute(
            f"{_ITEM_SELECT} WHERE w.id IN ({placeholders}) ORDER BY w.id", chunk
        )
        rows += found.fetchall()
    return rows


def _checked_name(name: str) -> str:
    """Trim ``name``; 422 ``invalid_name`` when it is empty or longer than allowed."""
    name = name.strip()
    if not name:
        raise ApiError(422, "invalid_name", "目录名不能为空")
    if len(name) > MAX_NAME_LENGTH:
        raise ApiError(422, "invalid_name", f"目录名不能超过 {MAX_NAME_LENGTH} 个字符")
    return name


def _require_folder(conn: sqlite3.Connection, folder_id: int) -> sqlite3.Row:
    """The workspace folder row; 404 ``folder_not_found`` otherwise."""
    row = conn.execute("SELECT * FROM ws_folders WHERE id = ?", (folder_id,)).fetchone()
    if row is None:
        raise not_found(f"目录不存在（id = {folder_id}）", code="folder_not_found")
    return row


def _require_parent(conn: sqlite3.Connection, folder_id: int) -> None:
    """Allow 0 (the workspace root) or an existing folder; 404 ``folder_not_found`` otherwise."""
    if folder_id != 0:
        _require_folder(conn, folder_id)


def _require_free_name(
    conn: sqlite3.Connection,
    parent_id: int,
    name: str,
    exclude: int = 0,
    *,
    undoing: bool = False,
) -> None:
    """No sibling of ``exclude`` may be called ``name``.

    Raises 409 ``folder_exists``, or 409 ``undo_blocked`` while undoing.
    """
    found = conn.execute(
        "SELECT 1 FROM ws_folders WHERE parent_id = ? AND name = ? AND id != ?",
        (parent_id, name, exclude),
    ).fetchone()
    if found is not None:
        if undoing:
            raise conflict("undo_blocked", f"同级已经有名为「{name}」的目录，无法撤销")
        raise conflict("folder_exists", f"同级已经有名为「{name}」的目录")


def _require_undo_folder(conn: sqlite3.Connection, folder_id: int) -> None:
    """409 ``undo_blocked`` unless ``folder_id`` is the root or still exists."""
    found = conn.execute("SELECT 1 FROM ws_folders WHERE id = ?", (folder_id,)).fetchone()
    if folder_id != 0 and found is None:
        raise conflict("undo_blocked", "目录已经被删除，无法撤销")


def _undo_folder(conn: sqlite3.Connection, folder_id: int) -> sqlite3.Row:
    """The folder an undo is about; 409 ``undo_blocked`` when it is gone."""
    row = conn.execute("SELECT * FROM ws_folders WHERE id = ?", (folder_id,)).fetchone()
    if row is None:
        raise conflict("undo_blocked", "目录已经被删除，无法撤销")
    return row


def _resource_not_found(resource_id: int) -> ApiError:
    return not_found(f"资源不存在（id = {resource_id}）", code="resource_not_found")


def _resource_in_folder(
    conn: sqlite3.Connection, folder_id: int, resource_id: int, exclude: int = 0
) -> bool:
    """Is ``resource_id`` in the folder, in a row other than ``exclude``?"""
    found = conn.execute(
        "SELECT 1 FROM ws_items WHERE folder_id = ? AND resource_id = ? AND id != ? LIMIT 1",
        (folder_id, resource_id, exclude),
    ).fetchone()
    return found is not None


def _resources_in(conn: sqlite3.Connection, folder_id: int) -> set[int]:
    return {
        row[0]
        for row in conn.execute(
            "SELECT resource_id FROM ws_items WHERE folder_id = ?", (folder_id,)
        )
    }


def _existing_ids(conn: sqlite3.Connection, table: str, ids: list[int]) -> set[int]:
    """The ids from ``ids`` that are a row of ``table``."""
    found: set[int] = set()
    for chunk in chunked(ids):
        placeholders = ",".join("?" * len(chunk))
        rows = conn.execute(f"SELECT id FROM {table} WHERE id IN ({placeholders})", chunk)
        found.update(row[0] for row in rows)
    return found


def _is_empty_folder(conn: sqlite3.Connection, folder_id: int) -> bool:
    return conn.execute(_EMPTY_FOLDER_SQL, (folder_id, folder_id)).fetchone()[0] == 0


def _is_inside(conn: sqlite3.Connection, ancestor_id: int, folder_id: int) -> bool:
    """Is ``folder_id`` ``ancestor_id`` itself or one of the folders below it?"""
    current = folder_id
    while current != 0:
        if current == ancestor_id:
            return True
        row = conn.execute(
            "SELECT parent_id FROM ws_folders WHERE id = ?", (current,)
        ).fetchone()
        if row is None:
            return False
        current = row["parent_id"]
    return False


def _ids_under(conn: sqlite3.Connection, folder_id: int) -> list[int]:
    """``folder_id`` and every folder below it, each before its children."""
    ids = [folder_id]
    index = 0
    while index < len(ids):
        ids += _child_ids(conn, "ws_folders", "parent_id", ids[index])
        index += 1
    return ids


def _folder_path(conn: sqlite3.Connection, folder_id: int) -> str:
    """``工作区`` for the root, ``工作区/开发/前端`` for a nested folder."""
    names: list[str] = []
    current = folder_id
    while current != 0:
        row = conn.execute(
            "SELECT parent_id, name FROM ws_folders WHERE id = ?", (current,)
        ).fetchone()
        if row is None:
            break
        names.append(row["name"])
        current = row["parent_id"]
    return "/".join([WORKSPACE_NAME, *reversed(names)])


def _child_ids(
    conn: sqlite3.Connection, table: str, parent_column: str, parent_id: int
) -> list[int]:
    """Ids of the rows of ``table`` under ``parent_id``, in stored order."""
    rows = conn.execute(
        f"SELECT id FROM {table} WHERE {parent_column} = ? ORDER BY position, id", (parent_id,)
    )
    return [row[0] for row in rows]


def _write_positions(conn: sqlite3.Connection, table: str, ids: list[int]) -> None:
    """Number the rows of ``table`` named in ``ids`` 0, 1, 2, ... in that order."""
    conn.executemany(
        f"UPDATE {table} SET position = ? WHERE id = ?", list(enumerate(ids))
    )


def _resequence(conn: sqlite3.Connection, table: str, parent_column: str, parent_id: int) -> None:
    """Number the children of ``parent_id`` 0, 1, 2, ... in their stored order."""
    _write_positions(conn, table, _child_ids(conn, table, parent_column, parent_id))


def _refill(
    conn: sqlite3.Connection,
    table: str,
    parent_column: str,
    parent_id: int,
    returning: dict[int, int],
) -> None:
    """Number the children of ``parent_id``, ``returning`` {id: position} back in their slots.

    The other children keep their relative order and take the slots that remain.
    """
    staying = [
        child
        for child in _child_ids(conn, table, parent_column, parent_id)
        if child not in returning
    ]
    slots: list[int | None] = [None] * (len(staying) + len(returning))
    for child_id, position in returning.items():
        if not 0 <= position < len(slots) or slots[position] is not None:
            raise conflict("undo_blocked", "目录里的顺序与撤销记录对不上，库没有改动")
        slots[position] = child_id
    rest = iter(staying)
    _write_positions(conn, table, [slot if slot is not None else next(rest) for slot in slots])
