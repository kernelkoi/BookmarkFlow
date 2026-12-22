"""Workspace: the user's own folder tree of items that refer to resources.

Organizing only ever touches ``ws_folders`` and ``ws_items``: the source mirrors
stay as they are. Every write runs in one transaction, leaves the positions of the
folders and items under each affected parent as one continuous mixed sequence
(0, 1, 2, ...) and appends one audit entry carrying what is needed to undo it.
``folder_id`` 0 is the workspace root, where the unsorted items live.
"""

import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from app.db import Database
from app.errors import ApiError, conflict, invalid, not_found
from app.services.audit import UNDO_VERSION, record
from app.services.backup import create_backup
from app.services.library import ordered_nodes
from app.services.library.ordered_nodes import NodeRef, NodeScope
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

MAX_NAME_LENGTH = 200
# A faithful structure copy keeps the source's names and titles verbatim, so it must not apply
# the manual naming rules (non-empty, at most 200 characters). This far larger absolute cap only
# guards against pathological input; a genuine long title well past 200 characters is kept.
MAX_FAITHFUL_LENGTH = 4096
WORKSPACE_NAME = "工作区"

_NOW = "strftime('%Y-%m-%dT%H:%M:%SZ', 'now')"
_ITEM_SELECT = """
SELECT w.id AS item_id, w.folder_id, w.resource_id, r.url, r.title, w.added_at, w.position
FROM ws_items w JOIN resources r ON r.id = w.resource_id
"""
# One page of legacy item rows. ``position`` is the item's index among the items of its
# folder (folders do not count), ranked before the keyword filter and the page.
# ``{cte_where}`` binds the folder inside the CTE when one is given, so the rank uses the
# folder/position index; the whole-workspace page leaves it empty.
_ITEM_PAGE = """
WITH ranked AS MATERIALIZED (
    SELECT w.id AS item_id, w.folder_id, w.resource_id, w.added_at,
           ROW_NUMBER() OVER (PARTITION BY w.folder_id ORDER BY w.position, w.id) - 1
               AS position
    FROM ws_items w{cte_where}
)
SELECT w.item_id, w.folder_id, w.resource_id, r.url, r.title, w.added_at, w.position
FROM ranked w JOIN resources r ON r.id = w.resource_id
"""
# Parameters: parent_id, name, parent_id, parent_id. A new folder goes to the end of the
# mixed sequence of its parent: folders and bookmarks share one 0..n-1 ordering.
_INSERT_FOLDER_SQL = f"""
INSERT INTO ws_folders (parent_id, name, position, created_at)
VALUES (?, ?, (SELECT COUNT(*) FROM ws_folders WHERE parent_id = ?)
             + (SELECT COUNT(*) FROM ws_items WHERE folder_id = ?), {_NOW})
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
class StructureCopyResult:
    """Outcome of a faithful structure copy: new items, new folder ids (empty ones too), audit."""

    added: list[WsItemRow]
    folder_ids: list[int]
    audit_id: int | None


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
    including every folder below it. ``position`` is the folder's rank among the
    folders of its parent, the legacy projection of the stored order.
    """
    conn = db.connect()
    try:
        children: dict[int, list[sqlite3.Row]] = {}
        for row in conn.execute(
            "SELECT id, parent_id, name, "
            "ROW_NUMBER() OVER (PARTITION BY parent_id ORDER BY position, id) - 1 AS position "
            "FROM ws_folders ORDER BY position, id"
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
        return _folder_with_rank(conn, _require_folder(conn, folder_id))
    finally:
        conn.close()


def create_folder(
    db: Database, name: str, parent_id: int = 0, *, actor: str = "user"
) -> tuple[WsFolder, int]:
    """Create a folder at the end of ``parent_id`` (0 is the root); ``(folder, audit_id)``.

    A name that is empty or longer than 200 characters raises 422 ``invalid_name``,
    a sibling with the same name 409 ``folder_exists``, an unknown parent 404
    ``folder_not_found``.
    """
    name = _checked_name(name)
    with db.transaction() as conn:
        _require_parent(conn, parent_id)
        _require_free_name(conn, parent_id, name)
        row = conn.execute(_INSERT_FOLDER_SQL, (parent_id, name, parent_id, parent_id)).fetchone()
        folder = _folder_with_rank(conn, row)
        audit_id = record(
            conn,
            action="ws_folder.create",
            label=f"新建目录 {name}",
            actor=actor,
            undo={"version": UNDO_VERSION, "folder_id": row["id"]},
        )
    return folder, audit_id


def rename_folder(
    db: Database, folder_id: int, name: str, *, actor: str = "user"
) -> tuple[WsFolder, int | None]:
    """Change the name of a folder; returns ``(folder, audit_id)``.

    Renaming to the name it already has changes nothing and records nothing
    (``audit_id`` is None). A sibling with the new name raises 409 ``folder_exists``.
    """
    name = _checked_name(name)
    audit_id: int | None = None
    with db.transaction() as conn:
        row = _require_folder(conn, folder_id)
        if row["name"] != name:
            _require_free_name(conn, row["parent_id"], name, exclude=folder_id)
            conn.execute("UPDATE ws_folders SET name = ? WHERE id = ?", (name, folder_id))
            audit_id = record(
                conn,
                action="ws_folder.rename",
                label=f"目录改名 {row['name']} → {name}",
                actor=actor,
                undo={"version": UNDO_VERSION, "folder_id": folder_id, "prev_name": row["name"]},
            )
        folder = _folder_with_rank(conn, row)
        folder.name = name
    return folder, audit_id


def move_folder(
    db: Database,
    folder_id: int,
    new_parent_id: int,
    position: int | None = None,
    *,
    actor: str = "user",
) -> tuple[WsFolder, int | None]:
    """Move and/or reorder a folder; returns ``(folder, audit_id)``.

    ``position`` is the legacy same-type index: the folder is taken out and put back as
    the ``position``-th folder of ``new_parent_id`` (bookmarks between folders do not
    count). An out-of-range index is clamped. Without it the folder keeps its place
    under the same parent and goes to the end of a new one. Moving into itself or below
    it raises 409 ``folder_cycle``, next to a sibling of the same name 409
    ``folder_exists``. A move that changes nothing records nothing (``audit_id`` is None).
    """
    audit_id: int | None = None
    with db.transaction() as conn:
        row = _require_folder(conn, folder_id)
        _require_parent(conn, new_parent_id)
        if _is_inside(conn, folder_id, new_parent_id):
            raise conflict("folder_cycle", "不能把目录移进它自己或它的子目录")
        old_parent = row["parent_id"]
        if new_parent_id != old_parent:
            _require_free_name(conn, new_parent_id, row["name"])
        final = _folder_place_order(conn, folder_id, old_parent, new_parent_id, position)
        if final is not None:
            if new_parent_id != old_parent:
                conn.execute(
                    "UPDATE ws_folders SET parent_id = ? WHERE id = ?", (new_parent_id, folder_id)
                )
            _write_mixed_order(conn, final)
            if new_parent_id != old_parent:
                _resequence_parent(conn, old_parent)
            audit_id = record(
                conn,
                action="ws_folder.move",
                label=f"移动目录 {row['name']}",
                actor=actor,
                undo={
                    "version": UNDO_VERSION,
                    "folder_id": folder_id,
                    "prev_parent_id": old_parent,
                    "prev_position": row["position"],
                },
            )
        stored = conn.execute("SELECT * FROM ws_folders WHERE id = ?", (folder_id,)).fetchone()
        folder = _folder_with_rank(conn, stored)
    return folder, audit_id


def update_folder(
    db: Database,
    folder_id: int,
    *,
    name: str | None = None,
    parent_id: int | None = None,
    position: int | None = None,
) -> tuple[WsFolder, int | None]:
    """Rename and/or move a folder in one transaction, for the legacy combined PATCH.

    The final state is validated first: a free name in the final parent, a legal parent
    and no cycle. ``position`` keeps the legacy same-type meaning (see ``move_folder``).
    A conflict leaves both the name and the parent as they were. One audit entry
    describes both changes; a request that changes nothing records none.
    """
    cleaned = _checked_name(name) if name is not None else None
    audit_id: int | None = None
    with db.transaction() as conn:
        row = _require_folder(conn, folder_id)
        target = row["parent_id"] if parent_id is None else parent_id
        _require_parent(conn, target)
        if _is_inside(conn, folder_id, target):
            raise conflict("folder_cycle", "不能把目录移进它自己或它的子目录")
        renamed = cleaned is not None and cleaned != row["name"]
        if renamed or target != row["parent_id"]:
            _require_free_name(
                conn, target, cleaned if renamed else row["name"], exclude=folder_id
            )
        final = _folder_place_order(conn, folder_id, row["parent_id"], target, position)
        moved = target != row["parent_id"] or final is not None
        if not renamed and not moved:
            return _folder_with_rank(conn, row), None
        if renamed:
            conn.execute("UPDATE ws_folders SET name = ? WHERE id = ?", (cleaned, folder_id))
        if moved:
            if target != row["parent_id"]:
                conn.execute(
                    "UPDATE ws_folders SET parent_id = ? WHERE id = ?", (target, folder_id)
                )
            _write_mixed_order(conn, final)
            if target != row["parent_id"]:
                _resequence_parent(conn, row["parent_id"])
        undo = {
            "version": UNDO_VERSION,
            "folder_id": folder_id,
            "prev_name": row["name"],
            "prev_parent_id": row["parent_id"],
            "prev_position": row["position"],
        }
        if renamed and moved:
            audit_id = record(
                conn,
                action="ws_folder.update",
                label=f"更新目录 {row['name']} → {cleaned}",
                undo=undo,
            )
        elif renamed:
            audit_id = record(
                conn,
                action="ws_folder.rename",
                label=f"目录改名 {row['name']} → {cleaned}",
                undo=undo,
            )
        else:
            audit_id = record(
                conn, action="ws_folder.move", label=f"移动目录 {row['name']}", undo=undo
            )
        result = _folder_with_rank(
            conn,
            conn.execute("SELECT * FROM ws_folders WHERE id = ?", (folder_id,)).fetchone(),
        )
        if renamed:
            result.name = cleaned
    return result, audit_id


def delete_folder(
    db: Database, folder_id: int, *, actor: str = "user"
) -> tuple[int, int]:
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
        by_id = {
            int(item["id"]): dict(item)
            for chunk in chunked(subtree)
            for item in conn.execute(
                f"SELECT * FROM ws_folders WHERE id IN ({','.join('?' * len(chunk))})", chunk
            )
        }
        # Parent before child, as ``_ids_under`` walked them: undo must insert a folder
        # only after the parent it points at exists again.
        folders = [by_id[folder_id] for folder_id in subtree if folder_id in by_id]
        items = delete_item_rows(conn, item_ids)
        conn.executemany(
            "DELETE FROM ws_folders WHERE id = ?", [(child,) for child in reversed(subtree)]
        )
        _resequence_parent(conn, folder["parent_id"])
        resources = gc_orphan_resources(conn)
        audit_id = record(
            conn,
            action="ws_folder.delete",
            label=f"删除目录 {folder['name']}（{len(items)} 条）",
            actor=actor,
            undo={
                "version": UNDO_VERSION,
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
    position = _child_count(conn, folder_id)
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
            undo={"version": UNDO_VERSION, "item_ids": [item_id], "folder_ids": []},
        )
        added = _item_rows(conn, _select_items(conn, [item_id]))
    return added[0], audit_id


def copy_resources(
    db: Database,
    resource_ids: list[int],
    target_folder_id: int = 0,
    *,
    actor: str = "user",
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
            _resequence_parent(conn, target_folder_id)
            record(
                conn,
                action="ws_item.copy",
                label=f"复制 {len(run.item_ids)} 条到{_folder_path(conn, target_folder_id)}",
                actor=actor,
                undo={"version": UNDO_VERSION, "item_ids": run.item_ids, "folder_ids": []},
            )
        added = _item_rows(conn, _select_items(conn, run.item_ids))
    return CopyResult(added=added, skipped_existing=run.skipped)


def copy_source_folder(
    db: Database,
    source_id: int,
    folder_id: int | None = None,
    target_folder_id: int = 0,
    *,
    actor: str = "user",
) -> CopyResult:
    """Copy what a source folder holds into a workspace folder, structure included.

    ``folder_id`` None takes the whole source, 0 only the items loose in its root,
    any other id that folder (see ``collect_source_nodes``). A subfolder goes into
    the workspace folder of the same name, which is created when missing (empty
    folders too); several folders of that name raise 409 ``folder_conflict`` instead
    of picking one. Items follow ``add_item``: one the folder holds already is counted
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
        for folder in sorted({target_folder_id, *run.folder_ids, *run.folders_with_items}):
            _resequence_parent(conn, folder)
        if run.item_ids or run.folder_ids:
            record(
                conn,
                action="ws_item.copy",
                label=(
                    f"从来源 {source['name']} 复制 {len(run.item_ids)} 条"
                    f"到{_folder_path(conn, target_folder_id)}"
                ),
                actor=actor,
                undo={
                    "version": UNDO_VERSION,
                    "item_ids": run.item_ids,
                    "folder_ids": run.folder_ids,
                },
            )
        added = _item_rows(conn, _select_items(conn, run.item_ids))
    return CopyResult(added=added, skipped_existing=run.skipped)


def copy_source_structure(
    db: Database,
    source_id: int,
    source_ref: NodeRef | None,
    target_parent_id: int = 0,
    *,
    expected_revision: int,
) -> StructureCopyResult:
    """Copy a source snapshot faithfully: same names, duplicates, empty folders, order.

    ``source_ref`` None copies the whole source content, a folder reference copies that
    folder itself plus its contents, a bookmark reference copies that one occurrence.
    Every node gets a new workspace id; items reuse the source's ``resource_id`` and its
    own title/address snapshots, never a lookup by URL. ``expected_revision`` is checked
    in the same transaction: a stale or unknown (NULL) revision raises 409
    ``source_snapshot_changed`` and adds no workspace rows. A copied empty folder is
    returned in ``folder_ids``. One request leaves one audit entry, none when the
    source had nothing to copy.
    """
    scope = NodeScope(kind="source", source_id=source_id)
    with db.transaction() as conn:
        _require_parent(conn, target_parent_id)
        source = conn.execute(
            "SELECT name, revision FROM sources WHERE id = ?", (source_id,)
        ).fetchone()
        if source is None:
            raise not_found(f"来源不存在（id = {source_id}）", code="source_not_found")
        if source["revision"] != expected_revision:
            raise conflict(
                "source_snapshot_changed",
                f"来源快照已经变化（当前修订号 {source['revision']}），请重新读取后再试",
            )
        item_ids: list[int] = []
        folder_ids: list[int] = []
        if source_ref is None:
            _copy_exact_nodes(
                conn, ordered_nodes.read_subtree(conn, scope, 0), target_parent_id,
                item_ids, folder_ids,
            )
        elif source_ref.kind == "folder":
            row = ordered_nodes.get_node(conn, scope, source_ref)
            # A structure copy keeps the source name verbatim; manual naming rules do not apply.
            _faithful_name(row.title)
            root_id = _insert_folder_at(
                conn,
                target_parent_id,
                row.title,
                _child_count(conn, target_parent_id),
            )
            folder_ids.append(root_id)
            _copy_exact_nodes(
                conn, ordered_nodes.read_subtree(conn, scope, source_ref.id), root_id,
                item_ids, folder_ids,
            )
        else:
            row = ordered_nodes.get_node(conn, scope, source_ref)
            if row.resource_id is not None:
                item_ids.append(
                    _insert_snapshot_item(
                        conn,
                        target_parent_id,
                        row.resource_id,
                        _faithful_title(row.original_title, 0),
                        row.original_url,
                        row.added_at,
                        _child_count(conn, target_parent_id),
                    )
                )
        for folder_id in sorted({target_parent_id, *folder_ids}):
            _resequence_parent(conn, folder_id)
        audit_id: int | None = None
        if item_ids or folder_ids:
            audit_id = record(
                conn,
                action="ws_item.copy",
                label=(
                    f"从来源 {source['name']} 按结构复制 {len(item_ids)} 条"
                    f"到{_folder_path(conn, target_parent_id)}"
                ),
                undo={
                    "version": UNDO_VERSION,
                    "item_ids": item_ids,
                    "folder_ids": folder_ids,
                },
            )
        added = _item_rows(conn, _select_items(conn, item_ids))
    return StructureCopyResult(added=added, folder_ids=folder_ids, audit_id=audit_id)


def move_node(
    db: Database,
    node: NodeRef,
    *,
    destination: Literal["before", "after", "inside"],
    anchor: NodeRef | None,
    expected_parent_id: int,
    target_parent_id: int,
) -> int | None:
    """Move one workspace node relative to an anchor, keeping its id; ``audit_id`` or None.

    ``before``/``after`` put the node next to ``anchor`` inside ``target_parent_id``; the
    anchor must still live in that folder. ``inside`` appends to the target folder: for
    a real folder the anchor is that folder itself, while the virtual root (``0``) takes
    no anchor. The node must still be under ``expected_parent_id`` and the anchor under
    ``target_parent_id``, else 409 ``workspace_order_changed`` (nothing changed). A
    folder may not enter its own subtree (409 ``workspace_cycle``). A move that leaves
    the visible order as it was records nothing and returns None.
    """
    with db.transaction() as conn:
        row = ordered_nodes.get_node(conn, NodeScope(kind="workspace"), node)
        if row.parent_id != expected_parent_id:
            raise conflict("workspace_order_changed", "节点已经不在原来的位置，请刷新后再试")
        _require_parent(conn, target_parent_id)
        if node.kind == "folder" and _is_inside(conn, node.id, target_parent_id):
            raise conflict("workspace_cycle", "不能把目录移进它自己或它的子目录")
        me = (node.kind, node.id)
        current = _mixed_order(conn, target_parent_id)
        rest = [child for child in current if child != me]
        if destination in ("before", "after"):
            if anchor is None:
                raise invalid("invalid_anchor", "before/after 需要一个锚点节点")
            anchor_row = ordered_nodes.get_node(conn, NodeScope(kind="workspace"), anchor)
            if anchor_row.parent_id != target_parent_id:
                raise conflict("workspace_order_changed", "锚点节点已经不在目标目录里")
            anchor_key = (anchor.kind, anchor.id)
            if anchor_key == me:
                return None
            index = rest.index(anchor_key) + (1 if destination == "after" else 0)
        else:
            if anchor is None:
                if target_parent_id != 0:
                    raise invalid("invalid_anchor", "放入目录时锚点必须是目标目录本身")
            elif anchor.kind != "folder" or anchor.id != target_parent_id:
                raise invalid("invalid_anchor", "inside 的锚点必须是目标目录本身")
            index = len(rest)
        final = [*rest[:index], me, *rest[index:]]
        if target_parent_id == row.parent_id and final == current:
            return None
        if node.kind == "folder":
            if target_parent_id != row.parent_id:
                conn.execute(
                    "UPDATE ws_folders SET parent_id = ? WHERE id = ?", (target_parent_id, node.id)
                )
        elif target_parent_id != row.parent_id:
            conn.execute(
                "UPDATE ws_items SET folder_id = ? WHERE id = ?", (target_parent_id, node.id)
            )
        _write_mixed_order(conn, final)
        if target_parent_id != row.parent_id:
            _resequence_parent(conn, row.parent_id)
        return record(
            conn,
            action="ws_node.move",
            label=f"移动{'目录' if node.kind == 'folder' else '书签'} {row.title}",
            undo={
                "version": UNDO_VERSION,
                "kind": node.kind,
                "id": node.id,
                "prev_parent_id": row.parent_id,
                "prev_position": row.position,
            },
        )


def move_items(
    db: Database,
    item_ids: list[int],
    target_folder_id: int = 0,
    *,
    actor: str = "user",
) -> MoveResult:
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
        position = _child_count(conn, target_folder_id)
        for item_id in moved_ids:
            conn.execute(
                "UPDATE ws_items SET folder_id = ?, position = ? WHERE id = ?",
                (target_folder_id, position, item_id),
            )
            position += 1
        for folder_id in sorted(touched):
            _resequence_parent(conn, folder_id)
        if moves or merged:
            label = f"移动 {len(moved_ids)} 条到{_folder_path(conn, target_folder_id)}"
            if merged:
                label += f"（{len(merged)} 条与目录里已有的重复，已合并）"
            record(
                conn,
                action="ws_item.move",
                label=label,
                actor=actor,
                undo={"version": UNDO_VERSION, "moves": moves, "merged": merged},
            )
        moved = _item_rows(conn, _select_items(conn, moved_ids))
    return MoveResult(moved=moved, merged=len(merged))


def remove_items(
    db: Database, item_ids: list[int], *, actor: str = "user"
) -> RemoveResult:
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
            actor=actor,
            undo={
                "version": UNDO_VERSION,
                "items": items,
                "resources": [asdict(resource) for resource in resources],
            },
        )
    return RemoveResult(removed=len(items), audit_id=audit_id)


def list_items(
    db: Database,
    folder_id: int | None = None,
    q: str = "",
    limit: int = 50,
    offset: int = 0,
) -> Page[WsItemRow]:
    """A page of workspace items by folder, legacy position and id.

    ``folder_id`` None takes the whole workspace, 0 only the items loose in its
    root, any other id that folder (404 ``folder_not_found``). ``position`` is the
    item's rank among the items of its folder, before ``q`` and the page. Every
    word of ``q`` must occur in the title or the address of the item's resource.
    """
    limit, offset = clamp_page(limit, offset)
    clauses: list[str] = []
    params: list[object] = []
    conn = db.connect()
    try:
        cte_where = ""
        cte_params: list[object] = []
        if folder_id is not None:
            _require_parent(conn, folder_id)
            clauses.append("w.folder_id = ?")
            params.append(folder_id)
            cte_where = " WHERE w.folder_id = ?"
            cte_params = [folder_id]
        term_clauses, term_params = match_terms(split_terms(q))
        clauses += term_clauses
        params += term_params
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        outer_where = f" WHERE {' AND '.join(term_clauses)}" if term_clauses else ""
        total = conn.execute(
            f"SELECT COUNT(*) FROM ws_items w JOIN resources r ON r.id = w.resource_id{where}",
            params,
        ).fetchone()[0]
        rows = conn.execute(
            f"{_ITEM_PAGE.format(cte_where=cte_where)}{outer_where} "
            "ORDER BY w.folder_id, w.position, w.item_id LIMIT ? OFFSET ?",
            [*cte_params, *term_params, limit, offset],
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
        _resequence_parent(conn, folder_id)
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
    _resequence_parent(conn, row["parent_id"])


def undo_rename_folder(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    """Inverse of ``ws_folder.rename``: give the folder its previous name back.

    A same-named sibling is allowed: faithful copies legitimately leave duplicates,
    so only a missing folder blocks the undo.
    """
    row = _undo_folder(conn, data["folder_id"])
    conn.execute(
        "UPDATE ws_folders SET name = ? WHERE id = ?", (data["prev_name"], row["id"])
    )


def undo_move_folder(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    """Inverse of ``ws_folder.move``: back under the previous parent, at the previous slot."""
    row = _undo_folder(conn, data["folder_id"])
    current_parent = row["parent_id"]
    previous = data["prev_parent_id"]
    _require_undo_folder(conn, previous)
    if previous != current_parent:
        conn.execute("UPDATE ws_folders SET parent_id = ? WHERE id = ?", (previous, row["id"]))
    _refill_mixed(conn, previous, {("folder", row["id"]): data["prev_position"]})
    if previous != current_parent:
        _resequence_parent(conn, current_parent)


def undo_update_folder(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    """Inverse of ``ws_folder.update``: previous name, previous parent, previous slot.

    Duplicate names are restored as they were: only a missing folder or parent
    blocks the undo.
    """
    row = _undo_folder(conn, data["folder_id"])
    current_parent = row["parent_id"]
    previous = data["prev_parent_id"]
    _require_undo_folder(conn, previous)
    conn.execute("UPDATE ws_folders SET name = ? WHERE id = ?", (data["prev_name"], row["id"]))
    if previous != current_parent:
        conn.execute("UPDATE ws_folders SET parent_id = ? WHERE id = ?", (previous, row["id"]))
    _refill_mixed(conn, previous, {("folder", row["id"]): data["prev_position"]})
    if previous != current_parent:
        _resequence_parent(conn, current_parent)


def undo_move_node(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    """Inverse of ``ws_node.move``: the node back into its previous parent and slot."""
    kind = str(data["kind"])
    node_id = int(data["id"])
    table, column = (
        ("ws_folders", "parent_id") if kind == "folder" else ("ws_items", "folder_id")
    )
    row = conn.execute(
        f"SELECT {column} AS parent_id FROM {table} WHERE id = ?", (node_id,)
    ).fetchone()
    if row is None:
        raise conflict("undo_blocked", "节点已经被删除，无法撤销移动")
    current_parent = row["parent_id"]
    previous = data["prev_parent_id"]
    _require_undo_folder(conn, previous)
    if previous != current_parent:
        conn.execute(
            f"UPDATE {table} SET {column} = ? WHERE id = ?", (previous, node_id)
        )
    _refill_mixed(conn, previous, {(kind, node_id): data["prev_position"]})
    if previous != current_parent:
        _resequence_parent(conn, current_parent)


def undo_delete_folder(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    """Inverse of ``ws_folder.delete``: rebuild the folders, their items and the
    resources collected with them, each under its original id."""
    folders = data["folders"]
    rebuilt = {folder["id"] for folder in folders}
    # The payload is parent before child, so every parent exists before its children.
    for folder in folders:
        _require_undo_folder(conn, folder["parent_id"])
        if conn.execute("SELECT 1 FROM ws_folders WHERE id = ?", (folder["id"],)).fetchone():
            raise conflict("undo_blocked", "目录 ID 已被其他目录占用，无法撤销删除")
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
    # folders their slots back in the one mixed sequence of each surviving parent.
    for parent_id in {folder["parent_id"] for folder in folders} - rebuilt:
        _refill_mixed(
            conn,
            parent_id,
            {
                ("folder", folder["id"]): folder["position"]
                for folder in folders
                if folder["parent_id"] == parent_id
            },
        )
    _restore_items(conn, data["items"], data["resources"])


def undo_add_items(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    """Inverse of ``ws_item.copy`` and ``ws_item.add``.

    Deletes the items the operation created, then the folders it created once they
    are empty, children first. Resources are left alone.
    """
    delete_item_rows(conn, data["item_ids"])
    # Folders were created parent before child, so the reverse order empties children first.
    for folder_id in reversed(data["folder_ids"]):
        row = conn.execute(
            "SELECT parent_id FROM ws_folders WHERE id = ?", (folder_id,)
        ).fetchone()
        if row is None or not _is_empty_folder(conn, folder_id):
            continue
        conn.execute("DELETE FROM ws_folders WHERE id = ?", (folder_id,))
        _resequence_parent(conn, row["parent_id"])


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
    # Restore by exact id: a duplicate resource in the folder is legitimate (faithful
    # copies create them), so only a missing folder blocks the undo.
    for _, folder_id, _, _ in plan:
        _require_undo_folder(conn, folder_id)
    for item_id, folder_id, _, _ in plan[: len(moves)]:
        conn.execute("UPDATE ws_items SET folder_id = ? WHERE id = ?", (folder_id, item_id))
    for row in merged:
        conn.execute(
            "INSERT INTO ws_items "
            "(id, folder_id, resource_id, added_at, position, original_title, original_url) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                row["id"],
                row["folder_id"],
                row["resource_id"],
                row["added_at"],
                row["position"],
                row.get("original_title"),
                row.get("original_url"),
            ),
        )
    for folder_id in sources | {folder_id for _, folder_id, _, _ in plan}:
        _refill_mixed(
            conn,
            folder_id,
            {
                ("bookmark", item_id): position
                for item_id, parent, _, position in plan
                if parent == folder_id
            },
        )


def undo_remove_items(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    """Inverse of ``ws_item.remove`` and ``resource.delete``."""
    _restore_items(conn, data["items"], data["resources"])


# ---------------------------------------------------------------- private helpers


def _copy_exact_nodes(
    conn: sqlite3.Connection,
    nodes: list[ParsedNode],
    parent_id: int,
    item_ids: list[int],
    folder_ids: list[int],
) -> None:
    """Copy ``nodes`` into ``parent_id`` in their order, keeping names and duplicates.

    Unlike ``_copy_nodes`` (the legacy merge copy) nothing is merged or skipped: each
    folder becomes a new folder, each bookmark a new item that keeps its resource and
    its own title/address snapshot.
    """
    position = _child_count(conn, parent_id)
    # Validate every name and title first, before any write, so a bad one leaves no
    # partial copy behind.
    for node in nodes:
        if isinstance(node, ParsedFolder):
            _faithful_name(node.name)
            continue
        if node.resource_id is not None:
            _faithful_title(node.title, position)
        position += 1
    position = _child_count(conn, parent_id)
    for node in nodes:
        if isinstance(node, ParsedFolder):
            folder_id = _insert_folder_at(conn, parent_id, node.name, position)
            position += 1
            folder_ids.append(folder_id)
            _copy_exact_nodes(conn, node.children, folder_id, item_ids, folder_ids)
            continue
        if node.resource_id is None:
            continue
        item_ids.append(
            _insert_snapshot_item(
                conn,
                parent_id,
                node.resource_id,
                node.title,
                node.original_url,
                node.added_at,
                position,
            )
        )
        position += 1


def _faithful_title(title: str | None, position: int) -> str:
    """The title of a faithfully copied bookmark, kept verbatim.

    A blank or whitespace-only title is legitimate input and is preserved (the UI shows a
    placeholder without touching the stored value). Only an absurdly long one is refused.
    """
    text = title or ""
    if len(text) > MAX_FAITHFUL_LENGTH:
        raise ApiError(
            422,
            "invalid_name",
            f"第 {position} 个书签的标题过长（超过 {MAX_FAITHFUL_LENGTH} 个字符）",
        )
    return text


def _insert_folder_at(
    conn: sqlite3.Connection, parent_id: int, name: str, position: int
) -> int:
    return int(
        conn.execute(
            f"INSERT INTO ws_folders (parent_id, name, position, created_at) "
            f"VALUES (?, ?, ?, {_NOW}) RETURNING id",
            (parent_id, name, position),
        ).fetchone()["id"]
    )


def _insert_snapshot_item(
    conn: sqlite3.Connection,
    folder_id: int,
    resource_id: int,
    original_title: str | None,
    original_url: str | None,
    added_at: str | None,
    position: int,
) -> int:
    """A faithful copy's item: reuses the resource but keeps the input's own fields."""
    return int(
        conn.execute(
            "INSERT INTO ws_items "
            "(folder_id, resource_id, added_at, position, original_title, original_url) "
            "VALUES (?, ?, ?, ?, ?, ?) RETURNING id",
            (folder_id, resource_id, added_at, position, original_title, original_url),
        ).fetchone()["id"]
    )


def _copy_nodes(
    conn: sqlite3.Connection, nodes: list[ParsedNode], folder_id: int, run: _CopyRun
) -> None:
    """Copy ``nodes`` into workspace folder ``folder_id`` in their stored mixed order.

    A subfolder goes into the child of ``folder_id`` with the same name, which is
    created when missing and remembered in ``run.folder_ids``; its own children
    follow at the point the subfolder appears.
    """
    present = _resources_in(conn, folder_id)
    # Resolve the merge target for every folder first: several same-named source
    # siblings, or several same-named target folders, must fail before anything is
    # written instead of silently merging into whichever was created first.
    counts: dict[str, int] = {}
    for node in nodes:
        if isinstance(node, ParsedFolder):
            counts[node.name] = counts.get(node.name, 0) + 1
    target_ids: dict[str, int | None] = {}
    for name, count in counts.items():
        if count > 1:
            raise conflict(
                "folder_conflict",
                f"来源里有 {count} 个名为「{name}」的同级目录，无法确定合并目标",
            )
        targets = conn.execute(
            "SELECT id FROM ws_folders WHERE parent_id = ? AND name = ? ORDER BY position, id",
            (folder_id, name),
        ).fetchall()
        if len(targets) > 1:
            # A faithful copy may leave several folders of one name here: picking one
            # of them would silently merge into an arbitrary place.
            raise conflict(
                "folder_conflict",
                f"目标目录里有多个名为「{name}」的目录，无法确定合并目标",
            )
        target_ids[name] = int(targets[0]["id"]) if targets else None
    for node in nodes:
        if isinstance(node, ParsedFolder):
            if target_ids[node.name] is None:
                target_id = int(
                    conn.execute(_INSERT_FOLDER_SQL, (folder_id, node.name, folder_id, folder_id))
                    .fetchone()["id"]
                )
                run.folder_ids.append(target_id)
                target_ids[node.name] = target_id
            else:
                target_id = target_ids[node.name]
            _copy_nodes(conn, node.children, target_id, run)
            continue
        # A mirror item carries its resource id; never derive it from the address.
        if node.resource_id is None:
            continue
        resource_id = node.resource_id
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
            "INSERT INTO ws_items "
            "(id, folder_id, resource_id, added_at, position, original_title, original_url) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                row["id"],
                row["folder_id"],
                row["resource_id"],
                row["added_at"],
                row["position"],
                row["original_title"],
                row["original_url"],
            ),
        )
    for folder_id in sorted(folders):
        _refill_mixed(
            conn,
            folder_id,
            {
                ("bookmark", row["id"]): row["position"]
                for row in items
                if row["folder_id"] == folder_id
            },
        )


def _folder_with_rank(conn: sqlite3.Connection, row: sqlite3.Row) -> WsFolder:
    """``WsFolder`` whose ``position`` is the folder's rank among its siblings.

    The stored ``position`` is the mixed folder-and-bookmark index; the legacy
    ``position`` counts folders only, the same projection ``get_workspace_tree`` uses.
    """
    rank = conn.execute(
        "SELECT COUNT(*) FROM ws_folders WHERE parent_id = ? "
        "AND (position < ? OR (position = ? AND id < ?))",
        (row["parent_id"], row["position"], row["position"], row["id"]),
    ).fetchone()[0]
    return WsFolder(
        id=row["id"], parent_id=row["parent_id"], name=row["name"], position=rank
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


def _faithful_name(name: str) -> str:
    """A folder name of a faithful structure copy, kept verbatim.

    The manual naming rules (non-empty, at most 200 characters, trimmed) do not apply: input
    that a browser really stored is copied as it was. Only a pathological length is refused.
    """
    if len(name) > MAX_FAITHFUL_LENGTH:
        raise ApiError(
            422, "invalid_name", f"目录名过长（超过 {MAX_FAITHFUL_LENGTH} 个字符）"
        )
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
) -> None:
    """No sibling of ``exclude`` may be called ``name``; 409 ``folder_exists`` otherwise."""
    found = conn.execute(
        "SELECT 1 FROM ws_folders WHERE parent_id = ? AND name = ? AND id != ?",
        (parent_id, name, exclude),
    ).fetchone()
    if found is not None:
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


def _mixed_children(
    conn: sqlite3.Connection, parent_id: int
) -> list[tuple[str, int, int]]:
    """Folders and bookmarks under one parent as ``(kind, id, position)`` in stored order."""
    rows = conn.execute(
        "SELECT 'bookmark' AS kind, id, position FROM ws_items WHERE folder_id = ? "
        "UNION ALL "
        "SELECT 'folder' AS kind, id, position FROM ws_folders WHERE parent_id = ? "
        "ORDER BY position, kind, id",
        (parent_id, parent_id),
    )
    return [(str(row["kind"]), int(row["id"]), int(row["position"])) for row in rows]


def _mixed_order(conn: sqlite3.Connection, parent_id: int) -> list[tuple[str, int]]:
    """``(kind, id)`` of every child of ``parent_id`` in stored order."""
    return [(kind, node_id) for kind, node_id, _ in _mixed_children(conn, parent_id)]


def _write_mixed_order(conn: sqlite3.Connection, order: Sequence[tuple[str, int]]) -> None:
    """Number the two node tables 0, 1, 2, ... in the given mixed order."""
    conn.executemany(
        "UPDATE ws_items SET position = ? WHERE id = ?",
        [
            (position, node_id)
            for position, (kind, node_id) in enumerate(order)
            if kind == "bookmark"
        ],
    )
    conn.executemany(
        "UPDATE ws_folders SET position = ? WHERE id = ?",
        [(position, node_id) for position, (kind, node_id) in enumerate(order) if kind == "folder"],
    )


def _resequence_parent(conn: sqlite3.Connection, parent_id: int) -> None:
    """Number every child of ``parent_id``, folders and bookmarks together, 0, 1, 2, ..."""
    _write_mixed_order(conn, _mixed_order(conn, parent_id))


def _child_count(conn: sqlite3.Connection, parent_id: int) -> int:
    """How many children (both kinds) ``parent_id`` has; the next position to append at."""
    return conn.execute(
        "SELECT (SELECT COUNT(*) FROM ws_items WHERE folder_id = ?) "
        "+ (SELECT COUNT(*) FROM ws_folders WHERE parent_id = ?)",
        (parent_id, parent_id),
    ).fetchone()[0]


def _folder_place_order(
    conn: sqlite3.Connection,
    folder_id: int,
    current_parent: int,
    target_parent: int,
    position: int | None,
) -> list[tuple[str, int]] | None:
    """The mixed order of ``target_parent`` after a legacy same-type folder move.

    ``position`` counts folders only: the folder goes before the folder that will take
    that index once it has left its old place (or to the end). The other nodes keep
    their relative order. None means the visible order would not change.
    """
    current = _mixed_order(conn, target_parent)
    same_parent = current_parent == target_parent
    if same_parent and position is None:
        return None
    rest = [child for child in current if child != ("folder", folder_id)]
    folders = [child for child in rest if child[0] == "folder"]
    if same_parent:
        now = [child for child in current if child[0] == "folder"].index(
            ("folder", folder_id)
        )
        assert position is not None  # handled above
        index = max(0, min(position, len(folders)))
        if index == now:
            return None
    else:
        index = len(folders) if position is None else max(0, min(position, len(folders)))
    at = rest.index(folders[index]) if index < len(folders) else len(rest)
    final = [*rest[:at], ("folder", folder_id), *rest[at:]]
    return None if same_parent and final == current else final


def _refill_mixed(
    conn: sqlite3.Connection,
    parent_id: int,
    returning: dict[tuple[str, int], int],
) -> None:
    """Number the children of ``parent_id``, ``returning`` {node: position} back in slots.

    The other children keep their relative order and take the slots that remain.
    """
    staying = [
        (kind, node_id)
        for kind, node_id, _ in _mixed_children(conn, parent_id)
        if (kind, node_id) not in returning
    ]
    slots: list[tuple[str, int] | None] = [None] * (len(staying) + len(returning))
    for node, position in returning.items():
        if not 0 <= position < len(slots) or slots[position] is not None:
            raise conflict("undo_blocked", "目录里的顺序与撤销记录对不上，库没有改动")
        slots[position] = node
    rest = iter(staying)
    _write_mixed_order(conn, [slot if slot is not None else next(rest) for slot in slots])
