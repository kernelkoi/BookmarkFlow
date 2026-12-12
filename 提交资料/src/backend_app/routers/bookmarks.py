"""Bookmark and folder tree endpoints (D1 skeleton)."""

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..db import get_db
from ..models import BookmarkIn, BookmarkOut, FolderOut

router = APIRouter(prefix="/api", tags=["bookmarks"])


@router.get("/bookmarks", response_model=list[BookmarkOut])
def list_bookmarks(folder_id: Optional[int] = None) -> list[BookmarkOut]:
    """List bookmarks, optionally filtered by folder."""
    conn = get_db()
    try:
        if folder_id is None:
            rows = conn.execute(
                "SELECT * FROM bookmarks ORDER BY added_at DESC"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM bookmarks WHERE folder_id = ? ORDER BY added_at DESC",
                (folder_id,),
            ).fetchall()
        return [BookmarkOut(**dict(r)) for r in rows]
    finally:
        conn.close()


@router.get("/tree", response_model=list[FolderOut])
def get_tree() -> list[FolderOut]:
    """Return the folder tree (flat list; nesting expressed via parent_id/path)."""
    conn = get_db()
    try:
        rows = conn.execute("SELECT * FROM folders ORDER BY path, name").fetchall()
        return [FolderOut(**dict(r)) for r in rows]
    finally:
        conn.close()


@router.post("/bookmarks", response_model=BookmarkOut, status_code=201)
def add_bookmark(payload: BookmarkIn) -> BookmarkOut:
    """Manually add a bookmark (D2: extension/import flows will reuse this)."""
    conn = get_db()
    try:
        existing = conn.execute(
            "SELECT id FROM bookmarks WHERE url = ?", (payload.url,)
        ).fetchone()
        if existing is not None:
            raise HTTPException(status_code=409, detail="URL already exists")
        cur = conn.execute(
            """INSERT INTO bookmarks (url, title, folder_id, origin, tags)
               VALUES (?, ?, ?, 'manual', ?)""",
            (payload.url, payload.title, payload.folder_id, payload.tags),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM bookmarks WHERE id = ?", (cur.lastrowid,)
        ).fetchone()
        return BookmarkOut(**dict(row))
    finally:
        conn.close()


class BookmarkPatch(BaseModel):
    url: Optional[str] = None
    title: Optional[str] = None
    folder_id: Optional[int] = None
    tags: Optional[str] = None


@router.patch("/bookmarks/{bookmark_id}", response_model=BookmarkOut)
def update_bookmark(bookmark_id: int, payload: BookmarkPatch) -> BookmarkOut:
    """Update a bookmark (title / folder_id / tags)."""
    conn = get_db()
    try:
        row = conn.execute(
            "SELECT * FROM bookmarks WHERE id = ?", (bookmark_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Bookmark not found")
        data = dict(row)
        for field in ("url", "title", "folder_id", "tags"):
            value = getattr(payload, field)
            if value is not None:
                data[field] = value
        if payload.url is not None:
            dup = conn.execute(
                "SELECT id FROM bookmarks WHERE url = ? AND id != ?",
                (payload.url, bookmark_id),
            ).fetchone()
            if dup is not None:
                raise HTTPException(status_code=409, detail="URL already exists")
        cur = conn.execute(
            """UPDATE bookmarks
               SET url = ?, title = ?, folder_id = ?, tags = ?,
                   updated_at = datetime('now', 'localtime')
               WHERE id = ?""",
            (data["url"], data["title"], data["folder_id"], data["tags"], bookmark_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Bookmark not found")
        conn.commit()
        row = conn.execute(
            "SELECT * FROM bookmarks WHERE id = ?", (bookmark_id,)
        ).fetchone()
        return BookmarkOut(**dict(row))
    finally:
        conn.close()


@router.delete("/bookmarks/{bookmark_id}", status_code=204)
def delete_bookmark(bookmark_id: int) -> None:
    """Delete a bookmark permanently."""
    conn = get_db()
    try:
        cur = conn.execute("DELETE FROM bookmarks WHERE id = ?", (bookmark_id,))
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Bookmark not found")
    finally:
        conn.close()