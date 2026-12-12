"""BookmarkFlow MCP Server (D6).

Exposes personal bookmarks to MCP-capable AI Agents through three tools:
search_bookmark / get_bookmark / list_folders.

Mounted into the same FastAPI process as the REST API (Streamable HTTP).
"""

from typing import Any

from mcp.server.fastmcp import FastMCP

from .db import get_db

mcp = FastMCP(
    "BookmarkFlow",
    instructions=(
        "BookmarkFlow gives your Agent access to the user's personal bookmarks. "
        "Use search_bookmark to find resources by keyword, get_bookmark for full "
        "details of one resource, and list_folders to browse the collection tree."
    ),
)


@mcp.tool()
def search_bookmark(query: str, limit: int = 10) -> list[dict[str, Any]]:
    """Search the user's bookmarks by keyword (matches title or URL).

    Args:
        query: Keyword(s) to look for, e.g. "GitHub" or "前端".
        limit: Max results to return (1-50).

    Returns:
        List of bookmarks ranked by relevance (title matches first).
    """
    limit = max(1, min(limit, 50))
    like = f"%{query}%"
    conn = get_db()
    try:
        rows = conn.execute(
            """SELECT b.id, b.title, b.url, f.path AS folder, b.origin, b.tags,
                      CASE WHEN b.title LIKE ? THEN 0 ELSE 1 END AS rank
               FROM bookmarks b LEFT JOIN folders f ON f.id = b.folder_id
               WHERE b.title LIKE ? OR b.url LIKE ?
               ORDER BY rank, b.added_at DESC LIMIT ?""",
            (like, like, like, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


@mcp.tool()
def get_bookmark(url: str) -> dict[str, Any]:
    """Get full details of one bookmark by URL or numeric ID.

    Args:
        url: The bookmark URL, or its numeric id as a string.

    Returns:
        Bookmark detail (with folder path), or {"error": "not found", ...}.
    """
    conn = get_db()
    try:
        row = None
        if url.isdigit():
            row = conn.execute(
                """SELECT b.*, f.path AS folder FROM bookmarks b
                   LEFT JOIN folders f ON f.id = b.folder_id WHERE b.id = ?""",
                (int(url),),
            ).fetchone()
        else:
            row = conn.execute(
                """SELECT b.*, f.path AS folder FROM bookmarks b
                   LEFT JOIN folders f ON f.id = b.folder_id WHERE b.url = ?""",
                (url,),
            ).fetchone()
        if row is None:
            return {"error": "not found", "url": url}
        return dict(row)
    finally:
        conn.close()


@mcp.tool()
def list_folders(folder_name: str | None = None) -> list[dict[str, Any]]:
    """List the bookmark folder tree, optionally filtered by name.

    Args:
        folder_name: Substring filter on folder name; omit for the full tree.

    Returns:
        List of folders with id, name, path, parent_id and bookmark counts.
    """
    conn = get_db()
    try:
        if folder_name:
            folders = conn.execute(
                "SELECT * FROM folders WHERE name LIKE ? ORDER BY path, name",
                (f"%{folder_name}%",),
            ).fetchall()
        else:
            folders = conn.execute(
                "SELECT * FROM folders ORDER BY path, name"
            ).fetchall()
        result = []
        for f in folders:
            count = conn.execute(
                "SELECT COUNT(*) FROM bookmarks WHERE folder_id = ?", (f["id"],)
            ).fetchone()[0]
            result.append(
                {
                    "id": f["id"],
                    "name": f["name"],
                    "path": f["path"],
                    "parent_id": f["parent_id"],
                    "bookmark_count": count,
                }
            )
        return result
    finally:
        conn.close()