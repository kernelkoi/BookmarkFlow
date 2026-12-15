"""One page of folder summaries for MCP ``list_folders``.

The folder tree is walked in SQLite with an ordered recursive CTE. Its order key is the
fixed-width path of ``(position, id)`` segments from the source root, so ordering by
``source_id`` and that key yields each source's depth-first order with parents before
children. LIMIT/OFFSET cut the page before paths and recursive bookmark counts are
computed, and those two lookups only cover the folders on the page.
"""

import sqlite3
from dataclasses import dataclass

from app.db import Database
from app.errors import not_found
from app.services.library import sources

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 500
_SQLITE_MAX_INT = 2**63 - 1


@dataclass
class FolderSummary:
    """One folder row of ``list_folders``."""

    id: int
    name: str
    path: str
    bookmark_count: int
    source_id: int
    source_name: str


def list_folder_page(
    db: Database,
    source_id: int | None,
    limit: int | None,
    offset: int,
) -> list[FolderSummary]:
    """Folders of one source, or of every source in ascending source id order, one page.

    ``limit=None`` means 50 and a larger explicit limit is capped at 500; a limit of zero
    or less returns an empty list. A negative offset counts as zero and an offset beyond
    SQLite's integer range returns an empty list. An unknown source always raises
    ``source_not_found``, even when the requested page would be empty.
    """
    page_limit = DEFAULT_PAGE_SIZE if limit is None else min(limit, MAX_PAGE_SIZE)
    page_offset = max(0, offset)
    with db.read_snapshot() as conn:
        if (
            source_id is not None
            and conn.execute("SELECT 1 FROM sources WHERE id = ?", (source_id,)).fetchone() is None
        ):
            raise not_found(f"来源不存在（id = {source_id}）", code="source_not_found")
        if page_limit <= 0 or page_offset > _SQLITE_MAX_INT:
            return []
        if source_id is None:
            source_filter = ""
            params: list[object] = []
        else:
            source_filter = " AND f.source_id = ?"
            params = [source_id]
        page_rows = conn.execute(
            _tree_sql(source_filter), [*params, page_limit, page_offset]
        ).fetchall()
        if not page_rows:
            return []
        folder_ids = [int(row[0]) for row in page_rows]
        counts = _subtree_counts(conn, folder_ids)
        paths = sources.read_folder_paths(conn, folder_ids)
        return [
            FolderSummary(
                id=folder_id,
                name=str(row[2]),
                path=paths.get(folder_id, str(row[2])),
                bookmark_count=counts.get(folder_id, 0),
                source_id=int(row[1]),
                source_name=str(row[3]),
            )
            for row, folder_id in zip(page_rows, folder_ids, strict=True)
        ]


def _order_segment(column: str) -> str:
    """A fixed-width text segment whose SQLite collation matches signed integer order."""
    return f"(CASE WHEN {column} < 0 THEN '0' ELSE '1' END || printf('%016x', {column}))"


def _tree_sql(source_filter: str) -> str:
    return f"""
WITH RECURSIVE folder_tree(id, source_id, name, order_key) AS (
    SELECT f.id, f.source_id, f.name,
           {_order_segment("f.position")} || {_order_segment("f.id")}
    FROM folders f
    WHERE f.parent_id = 0 AND f.id <> 0{source_filter}
    UNION ALL
    SELECT f.id, f.source_id, f.name,
           folder_tree.order_key
               || {_order_segment("f.position")} || {_order_segment("f.id")}
    FROM folders f
    JOIN folder_tree
      ON f.parent_id = folder_tree.id
     AND f.source_id = folder_tree.source_id
    WHERE f.id <> 0
)
SELECT folder_tree.id, folder_tree.source_id, folder_tree.name, s.name
FROM folder_tree
JOIN sources s ON s.id = folder_tree.source_id
ORDER BY folder_tree.source_id, folder_tree.order_key
LIMIT ? OFFSET ?
"""


def _subtree_counts(conn: sqlite3.Connection, folder_ids: list[int]) -> dict[int, int]:
    """Bookmark counts of the requested folders, each including all of its subfolders."""
    placeholders = ",".join("?" * len(folder_ids))
    rows = conn.execute(
        f"""
WITH RECURSIVE subtree(root_id, id, source_id) AS (
    SELECT id, id, source_id FROM folders WHERE id IN ({placeholders}) AND id <> 0
    UNION ALL
    SELECT subtree.root_id, f.id, f.source_id
    FROM folders f
    JOIN subtree
      ON f.parent_id = subtree.id
     AND f.source_id = subtree.source_id
)
SELECT subtree.root_id, COUNT(i.id)
FROM subtree
JOIN items i
  ON i.folder_id = subtree.id
 AND i.source_id = subtree.source_id
GROUP BY subtree.root_id
""",
        folder_ids,
    )
    return {int(row[0]): int(row[1]) for row in rows}
