"""AI analysis endpoints (D12): summary, tags, embeddings, hybrid search."""

import json
from typing import Any

from fastapi import APIRouter, HTTPException

from ..db import get_db
from ..services import llm_client, vector_search
from ..services.content_extractor import extract

router = APIRouter(prefix="/api", tags=["analyze"])


@router.post("/analyze/{bookmark_id}")
def analyze_bookmark(bookmark_id: int) -> dict[str, Any]:
    """Extract content (if needed), then generate summary + tags + embedding.

    Degrades gracefully: without LLM config, extraction still runs and
    FTS/keyword search remain available.
    """
    conn = get_db()
    try:
        row = conn.execute("SELECT * FROM bookmarks WHERE id = ?", (bookmark_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="bookmark not found")
        url, title = row["url"], row["title"]

        # get content: prefer stored extract, else fetch now
        ext = conn.execute(
            "SELECT content FROM extracts WHERE bookmark_id = ?", (bookmark_id,)
        ).fetchone()
        if ext and ext["content"]:
            content = ext["content"]
        else:
            result = extract(url)
            if not result.ok:
                return {
                    "ok": False,
                    "bookmark_id": bookmark_id,
                    "summary": "",
                    "tags": "",
                    "error": result.error,
                }
            content = result.text
            conn.execute(
                """INSERT INTO extracts (bookmark_id, url, title, content, word_count, fetched_at)
                   VALUES (?, ?, ?, ?, ?, datetime('now', 'localtime'))
                   ON CONFLICT(url) DO UPDATE SET content = excluded.content""",
                (bookmark_id, url, result.title, result.text, result.word_count),
            )

        # also index into FTS (idempotent)
        conn.execute("DELETE FROM bookmarks_fts WHERE rowid = ?", (bookmark_id,))
        conn.execute(
            "INSERT INTO bookmarks_fts(rowid, title, url, content) VALUES (?, ?, ?, ?)",
            (bookmark_id, title, url, content),
        )
        conn.commit()
    finally:
        conn.close()

    summary_res = llm_client.summarize(content)
    tags_res = llm_client.tag(content)
    embedding = llm_client.embed(content)

    if embedding:
        vector_search.upsert(bookmark_id, embedding)

    if not summary_res.ok and not tags_res.ok and embedding is None:
        return {
            "ok": False,
            "bookmark_id": bookmark_id,
            "summary": "",
            "tags": "",
            "error": "LLM not configured; content extracted and indexed, "
            "but summary/tags/embedding unavailable",
        }

    # store analysis results back to the bookmark row
    conn = get_db()
    try:
        updates = []
        params: list[Any] = []
        if summary_res.ok:
            conn.execute(
                "UPDATE bookmarks SET summary = ? WHERE id = ?",
                (summary_res.text, bookmark_id),
            )
        if tags_res.ok:
            tags = [t.strip() for t in tags_res.text.split(",") if t.strip()][:8]
            conn.execute(
                "UPDATE bookmarks SET tags = ? WHERE id = ?",
                (",".join(tags), bookmark_id),
            )
        conn.commit()
    finally:
        conn.close()

    return {
        "ok": True,
        "bookmark_id": bookmark_id,
        "summary": summary_res.text,
        "tags": tags_res.text,
        "error": summary_res.error or tags_res.error or "",
    }


@router.post("/search/semantic")
def semantic_search(payload: dict) -> dict[str, Any]:
    """Natural-language semantic search (D13).

    Body: {"query": "...", "top_k": 10}
    """
    from ..services.llm_client import embed

    query = payload.get("query", "")
    top_k = min(int(payload.get("top_k", 10)), 50)
    query_vec = embed(query)
    if query_vec is None:
        return {
            "ok": False,
            "error": "LLM not configured (set BOOKMARKFLOW_LLM_*); semantic search unavailable",
            "results": [],
        }

    hits = vector_search.search(query_vec, top_k)
    conn = get_db()
    try:
        out = []
        for h in hits:
            row = conn.execute(
                """SELECT b.id, b.title, b.url, f.path AS folder,
                          COALESCE(b.summary, '') AS summary
                   FROM bookmarks b LEFT JOIN folders f ON f.id = b.folder_id
                   WHERE b.id = ?""",
                (h["bookmark_id"],),
            ).fetchone()
            if row:
                out.append({**dict(row), "distance": h["distance"]})
        return {"ok": True, "results": out}
    finally:
        conn.close()


@router.post("/search/hybrid")
def hybrid_search(payload: dict) -> dict[str, Any]:
    """Hybrid search: FTS5 keyword + vector semantic, merged (D13).

    Body: {"query": "...", "top_k": 10}
    """
    query = payload.get("query", "")
    top_k = min(int(payload.get("top_k", 10)), 50)

    fts_hits: list[dict[str, Any]] = []
    conn = get_db()
    try:
        rows = conn.execute(
            """SELECT b.id, b.title, b.url, f.path AS folder,
                      snippet(bookmarks_fts, 2, '<', '>', '...', 24) AS snippet
               FROM bookmarks_fts
               JOIN bookmarks b ON b.id = bookmarks_fts.rowid
               LEFT JOIN folders f ON f.id = b.folder_id
               WHERE bookmarks_fts MATCH ?
               ORDER BY rank LIMIT ?""",
            (query, top_k),
        ).fetchall()
        fts_hits = [dict(r) for r in rows]
    finally:
        conn.close()

    semantic_hits: list[dict[str, Any]] = []
    query_vec = llm_client.embed(query)
    if query_vec:
        hits = vector_search.search(query_vec, top_k)
        conn = get_db()
        try:
            for h in hits:
                row = conn.execute(
                    """SELECT b.id, b.title, b.url, f.path AS folder
                       FROM bookmarks b LEFT JOIN folders f ON f.id = b.folder_id
                       WHERE b.id = ?""",
                    (h["bookmark_id"],),
                ).fetchone()
                if row:
                    semantic_hits.append({**dict(row), "distance": h["distance"]})
        finally:
            conn.close()

    # merge: FTS first (exact keyword), then semantic-only entries
    seen: set[int] = {h["id"] for h in fts_hits}
    merged = fts_hits + [h for h in semantic_hits if h["id"] not in seen]
    return {
        "ok": True,
        "keyword_hits": len(fts_hits),
        "semantic_hits": len(semantic_hits),
        "results": merged[:top_k],
    }