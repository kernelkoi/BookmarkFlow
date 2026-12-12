"""Bookmark content extraction + full-text search endpoints (D11)."""

from typing import Any, Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel

from ..db import get_db
from ..services.content_extractor import extract

router = APIRouter(prefix="/api", tags=["content"])


class ExtractIn(BaseModel):
    url: str
    save: bool = True


class ExtractResp(BaseModel):
    ok: bool
    title: str = ""
    text: str = ""
    word_count: int = 0
    error: str = ""
    bookmark_id: Optional[int] = None


@router.post("/extract", response_model=ExtractResp)
def extract_content(payload: ExtractIn) -> ExtractResp:
    """Fetch a public webpage, extract main content, store in extracts table.

    If the URL is not yet a bookmark, it is inserted (origin=extracted) so
    the FTS index and frontend see it immediately.
    """
    result = extract(payload.url)
    resp = ExtractResp(
        ok=result.ok,
        title=result.title,
        text=result.text[:500] if not result.ok else result.text,
        word_count=result.word_count,
        error=result.error,
    )
    if not result.ok:
        return resp

    conn = get_db()
    try:
        row = conn.execute("SELECT id FROM bookmarks WHERE url = ?", (result.url,)).fetchone()
        if row is None:
            cur = conn.execute(
                """INSERT INTO bookmarks (url, title, origin, tags)
                   VALUES (?, ?, 'html', 'extracted')""",
                (result.url, result.title or result.url),
            )
            bookmark_id = int(cur.lastrowid)
        else:
            bookmark_id = row["id"]
            conn.execute(
                "UPDATE bookmarks SET title = ?, updated_at = datetime('now','localtime') WHERE id = ?",
                (result.title or result.url, bookmark_id),
            )
        conn.execute(
            """INSERT INTO extracts (bookmark_id, url, title, content, word_count, fetched_at)
               VALUES (?, ?, ?, ?, ?, datetime('now', 'localtime'))
               ON CONFLICT(url) DO UPDATE SET
                 title = excluded.title,
                 content = excluded.content,
                 word_count = excluded.word_count,
                 fetched_at = excluded.fetched_at""",
            (bookmark_id, result.url, result.title, result.text, result.word_count),
        )
        # keep FTS in sync: drop old entry (if any), insert fresh
        conn.execute("DELETE FROM bookmarks_fts WHERE rowid = ?", (bookmark_id,))
        conn.execute(
            "INSERT INTO bookmarks_fts(rowid, title, url, content) VALUES (?, ?, ?, ?)",
            (bookmark_id, result.title or result.url, result.url, result.text),
        )
        conn.commit()
        resp.bookmark_id = bookmark_id
        resp.text = result.text[:500]
    finally:
        conn.close()
    return resp


@router.get("/search", response_model=list[dict[str, Any]])
def search(q: str, limit: int = 20) -> list[dict[str, Any]]:
    """Full-text search across title / url / extracted content (D11).

    Uses FTS5 with rank ordering; falls back to LIKE scan when the index
    is empty so the endpoint stays usable before extraction.
    """
    limit = max(1, min(limit, 100))
    conn = get_db()
    try:
        rows = conn.execute(
            """SELECT b.id, b.title, b.url, f.path AS folder, e.content,
                      snippet(bookmarks_fts, 2, '<', '>', '...', 24) AS snippet
               FROM bookmarks_fts
               JOIN bookmarks b ON b.id = bookmarks_fts.rowid
               LEFT JOIN folders f ON f.id = b.folder_id
               LEFT JOIN extracts e ON e.bookmark_id = b.id
               WHERE bookmarks_fts MATCH ?
               ORDER BY rank LIMIT ?""",
            (q, limit),
        ).fetchall()
        if rows:
            return [dict(r) for r in rows]
        # fallback: LIKE over title/url
        like = f"%{q}%"
        rows = conn.execute(
            """SELECT b.id, b.title, b.url, f.path AS folder, '' AS content, '' AS snippet
               FROM bookmarks b LEFT JOIN folders f ON f.id = b.folder_id
               WHERE b.title LIKE ? OR b.url LIKE ?
               ORDER BY b.added_at DESC LIMIT ?""",
            (like, like, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()