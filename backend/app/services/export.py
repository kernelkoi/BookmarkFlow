"""The workspace as bookmark nodes, for the HTML export (design section 5.5)."""

import sqlite3

from app.db import Database
from app.errors import ApiError, not_found
from app.services.library.types import ParsedFolder, ParsedItem, ParsedNode, chunked

SCOPES = ("workspace", "folder", "items")

# The title is the one the resource has now, not the one its source recorded.
_ITEMS_SQL = """
SELECT w.id, w.folder_id, r.url, r.title, w.added_at
FROM ws_items w JOIN resources r ON r.id = w.resource_id
"""
_SUBFOLDERS_SQL = (
    "SELECT id, name, created_at FROM ws_folders WHERE parent_id = ? ORDER BY position, id"
)


def export_nodes(
    db: Database,
    *,
    scope: str,
    folder_id: int | None = None,
    item_ids: list[int] | None = None,
) -> list[ParsedNode]:
    """Parts of the workspace as parsed nodes, ready for ``export_html``.

    ``scope`` is ``"workspace"`` (the whole tree: the items of the root, then each
    folder with its content), ``"folder"`` (one node: the folder ``folder_id`` under
    its own name, 404 ``folder_not_found``) or ``"items"`` (the workspace items
    ``item_ids`` as a flat list in the order given; unknown ids are ignored).
    Anything else raises 400 ``invalid_scope``.
    """
    if scope not in SCOPES:
        raise ApiError(400, "invalid_scope", f"导出范围只能是 {'、'.join(SCOPES)}")
    conn = db.connect()
    try:
        if scope == "workspace":
            return _content(conn, 0)
        if scope == "folder":
            return [_folder_node(conn, folder_id)]
        return _selected(conn, item_ids or [])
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
    return ParsedFolder(
        name=row["name"], children=_content(conn, row["id"]), added_at=row["created_at"]
    )


def _content(conn: sqlite3.Connection, folder_id: int) -> list[ParsedNode]:
    """The items of a workspace folder in order, then its subfolders the same way."""
    found = conn.execute(
        f"{_ITEMS_SQL} WHERE w.folder_id = ? ORDER BY w.position, w.id", (folder_id,)
    )
    nodes: list[ParsedNode] = [_item(row) for row in found]
    for row in conn.execute(_SUBFOLDERS_SQL, (folder_id,)):
        nodes.append(
            ParsedFolder(
                name=row["name"], children=_content(conn, row["id"]), added_at=row["created_at"]
            )
        )
    return nodes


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


def _item(row: sqlite3.Row) -> ParsedItem:
    return ParsedItem(url=row["url"], title=row["title"], added_at=row["added_at"])
