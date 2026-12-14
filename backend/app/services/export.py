"""The workspace and read-only source snapshots as bookmark nodes (design §5)."""

import sqlite3

from app.db import Database
from app.errors import ApiError, conflict, not_found
from app.services.library import ordered_nodes
from app.services.library.ordered_nodes import NodeScope
from app.services.library.types import ParsedFolder, ParsedItem, ParsedNode, chunked

# Ranges of the old workspace export; a resource selection and a source snapshot have their own
# entry points.
SCOPES = ("workspace", "folder", "items", "resources")
WORKSPACE = NodeScope(kind="workspace")

# A workspace item exports its own snapshot (the title and address the source recorded for
# this very node), falling back to the resource's current fields only when it has none. This is
# the same rule the whole-tree export applies, so one node reads the same everywhere.
_ITEMS_SQL = """
SELECT w.id, w.folder_id, COALESCE(w.original_url, r.url) AS url,
       COALESCE(w.original_title, r.title) AS title, w.added_at
FROM ws_items w JOIN resources r ON r.id = w.resource_id
"""
_RESOURCES_SQL = """
SELECT id, url, title
FROM resources
"""


def export_nodes(
    db: Database,
    *,
    scope: str,
    folder_id: int | None = None,
    item_ids: list[int] | None = None,
    resource_ids: list[int] | None = None,
) -> list[ParsedNode]:
    """Parts of the workspace as parsed nodes, ready for ``export_html``.

    ``scope`` is ``"workspace"`` (the whole tree in stored mixed order), ``"folder"``
    (one node: the folder ``folder_id`` under its own name, 404 ``folder_not_found``),
    ``"items"`` (the workspace items ``item_ids`` as a flat list in the order given;
    unknown ids are ignored) or ``"resources"`` (the resources ``resource_ids`` as a flat
    list in the order given; unknown ids are ignored). Anything else raises 400
    ``invalid_scope``.

    ``"items"`` keeps each workspace node's own snapshot (the title and address its source
    recorded), exactly like the whole-tree export, so one node reads the same in both. A node
    without a snapshot uses the resource's current fields. ``"resources"`` is a different
    thing: the selected deduplicated resources as they are now, with no workspace structure.

    A copied bookmark is written under its own recorded address; only one without a
    snapshot falls back to the resource's current address.
    """
    if scope not in SCOPES:
        raise ApiError(400, "invalid_scope", f"导出范围只能是 {'、'.join(SCOPES)}")
    conn = db.connect()
    try:
        conn.execute("BEGIN")
        try:
            if scope == "workspace":
                return _own_addresses(ordered_nodes.read_subtree(conn, WORKSPACE, 0))
            if scope == "folder":
                return [_folder_node(conn, folder_id)]
            if scope == "items":
                return _selected(conn, item_ids or [])
            return _selected_resources(conn, resource_ids or [])
        finally:
            conn.rollback()
    finally:
        conn.close()


def export_source_nodes(
    db: Database,
    source_id: int,
    *,
    folder_id: int | None = None,
    expected_revision: int | None = None,
    allow_incomplete: bool = False,
) -> tuple[list[ParsedNode], int]:
    """A read-only source snapshot as parsed nodes, plus how many addresses were substituted.

    Nodes keep the source's own titles and addresses and its stored mixed order. The count
    is the number of bookmarks whose original address is unknown (a migrated v2 mirror), so
    their current resource address is written instead. A count above zero raises 409
    ``source_fields_unknown`` (with ``missing_url_count``) unless ``allow_incomplete`` says
    the caller accepts the substitution. An unknown source is 404 ``source_not_found``, a
    given ``expected_revision`` that differs 409 ``source_snapshot_changed`` (a legacy
    source has none, so any expected value is stale), a ``folder_id`` that is not a folder
    of this source 404 ``folder_not_found``. With a ``folder_id`` (0 is the virtual root)
    the result is that folder around its content.
    """
    conn = db.connect()
    try:
        conn.execute("BEGIN")
        try:
            source = conn.execute(
                "SELECT revision FROM sources WHERE id = ?", (source_id,)
            ).fetchone()
            if source is None:
                raise not_found(f"来源不存在（id = {source_id}）", code="source_not_found")
            revision = source["revision"]
            if expected_revision is not None and revision != expected_revision:
                raise conflict(
                    "source_snapshot_changed",
                    f"来源快照已经变化（当前修订号 {revision}），请重新读取后再试",
                )
            folder = None
            if folder_id:
                folder = _source_folder_row(conn, source_id, folder_id)
            nodes = ordered_nodes.read_subtree(
                conn, NodeScope(kind="source", source_id=source_id), folder_id or 0
            )
            if folder is not None:
                nodes = [_source_folder(folder, nodes)]
            missing = _count_missing_addresses(nodes)
            if missing and not allow_incomplete:
                raise ApiError(
                    409,
                    "source_fields_unknown",
                    f"来源快照里 {missing} 条书签没有原地址，导出只能使用资源当前地址；"
                    "如确认接受这一降级，请允许后重试",
                    extra={"missing_url_count": missing},
                )
            return _own_addresses(nodes), missing
        finally:
            conn.rollback()
    finally:
        conn.close()


def _folder_node(conn: sqlite3.Connection, folder_id: int | None) -> ParsedFolder:
    """One workspace folder as a node: its own name around its content."""
    row = None
    if folder_id is not None:
        row = conn.execute(
            "SELECT id, name, created_at FROM ws_folders WHERE id = ?", (folder_id,)
        ).fetchone()
    if row is None:
        raise not_found(f"目录不存在（id = {folder_id}）", code="folder_not_found")
    children = ordered_nodes.read_subtree(conn, WORKSPACE, row["id"])
    return ParsedFolder(
        name=row["name"], children=_own_addresses(children), added_at=row["created_at"]
    )


def _source_folder_row(conn: sqlite3.Connection, source_id: int, folder_id: int) -> sqlite3.Row:
    """The folder row of this very source; 404 ``folder_not_found`` when it has none."""
    row = conn.execute(
        "SELECT name, added_at, root_kind FROM folders WHERE id = ? AND source_id = ?",
        (folder_id, source_id),
    ).fetchone()
    if row is None:
        raise not_found(f"目录不存在（id = {folder_id}）", code="folder_not_found")
    return row


def _source_folder(row: sqlite3.Row, children: list[ParsedNode]) -> ParsedFolder:
    """The exported folder around its content, with the role a permanent root carries."""
    return ParsedFolder(
        name=row["name"],
        children=children,
        added_at=row["added_at"],
        root_kind=row["root_kind"],
    )


def _own_addresses(nodes: list[ParsedNode]) -> list[ParsedNode]:
    """Write every bookmark at the address it records; the resource's only when it has none."""
    for node in nodes:
        if isinstance(node, ParsedFolder):
            _own_addresses(node.children)
        elif node.original_url is not None:
            node.url = node.original_url
    return nodes


def _count_missing_addresses(nodes: list[ParsedNode]) -> int:
    """How many bookmarks have no recorded address and must use the resource's current one."""
    missing = 0
    for node in nodes:
        if isinstance(node, ParsedFolder):
            missing += _count_missing_addresses(node.children)
        elif node.original_url is None:
            missing += 1
    return missing


def _selected(conn: sqlite3.Connection, item_ids: list[int]) -> list[ParsedNode]:
    """The workspace items ``item_ids`` as flat bookmarks, in the order of the ids."""
    wanted = list(dict.fromkeys(item_ids))
    by_id: dict[int, ParsedItem] = {}
    for chunk in chunked(wanted):
        placeholders = ",".join("?" * len(chunk))
        found = conn.execute(f"{_ITEMS_SQL} WHERE w.id IN ({placeholders})", chunk)
        for row in found:
            by_id[row["id"]] = _item(row)
    return [by_id[item_id] for item_id in wanted if item_id in by_id]


def _selected_resources(conn: sqlite3.Connection, resource_ids: list[int]) -> list[ParsedNode]:
    """The resources ``resource_ids`` as flat bookmarks, in the order of the ids."""
    wanted = list(dict.fromkeys(resource_ids))
    by_id: dict[int, ParsedItem] = {}
    for chunk in chunked(wanted):
        placeholders = ",".join("?" * len(chunk))
        found = conn.execute(f"{_RESOURCES_SQL} WHERE id IN ({placeholders})", chunk)
        for row in found:
            by_id[row["id"]] = ParsedItem(url=row["url"], title=row["title"])
    return [by_id[resource_id] for resource_id in wanted if resource_id in by_id]


def _item(row: sqlite3.Row) -> ParsedItem:
    return ParsedItem(url=row["url"], title=row["title"], added_at=row["added_at"])
