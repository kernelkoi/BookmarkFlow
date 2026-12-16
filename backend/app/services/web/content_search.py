"""Keyword search over active cached page snapshots, returning snippets and original sources."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from app.db import INSIGHTS_SCHEMA_VERSION, Database
from app.errors import ApiError

MAX_QUERY_CHARS = 200
MAX_LIMIT = 100
SNIPPET_RADIUS = 80


@dataclass(frozen=True, slots=True)
class SourceRef:
    source_id: int
    source_name: str
    source_kind: str
    original_title: str


@dataclass(frozen=True, slots=True)
class ContentSearchHit:
    resource_id: int
    snapshot_id: int
    url: str
    bookmark_title: str
    page_title: str
    captured_at: int
    snippet: str
    sources: tuple[SourceRef, ...]


@dataclass(frozen=True, slots=True)
class ContentSearchResult:
    query: str
    total: int
    hits: tuple[ContentSearchHit, ...]


def _require_v4(db: Database) -> None:
    if db.schema_version != INSIGHTS_SCHEMA_VERSION:
        raise ApiError(409, "insights_disabled", "当前未启用隔离竞赛模式（第 4 版库）")


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _extract_snippet(title: str, body: str, needle: str) -> str:
    """Return a bounded excerpt around the first case-insensitive match of ``needle``."""
    lower_needle = needle.lower()
    pos = body.lower().find(lower_needle)
    if pos != -1:
        start = max(0, pos - SNIPPET_RADIUS)
        end = min(len(body), pos + len(needle) + SNIPPET_RADIUS)
        prefix = "..." if start > 0 else ""
        suffix = "..." if end < len(body) else ""
        return f"{prefix}{body[start:end].strip()}{suffix}"
    # Matched in page title rather than body.
    lead = body[: SNIPPET_RADIUS * 2].strip()
    if title:
        return f"{title} — {lead}" if lead else title
    return lead


def _load_sources_for_resources(
    conn: sqlite3.Connection, resource_ids: list[int]
) -> dict[int, tuple[SourceRef, ...]]:
    if not resource_ids:
        return {}
    placeholders = ",".join("?" for _ in resource_ids)
    rows = conn.execute(
        f"""
        SELECT i.resource_id, s.id AS source_id, s.name AS source_name,
               s.kind AS source_kind, i.original_title
        FROM items i
        JOIN sources s ON s.id = i.source_id
        WHERE i.resource_id IN ({placeholders})
        ORDER BY i.resource_id ASC, s.id ASC, i.id ASC
        """,
        resource_ids,
    ).fetchall()
    grouped: dict[int, list[SourceRef]] = {rid: [] for rid in resource_ids}
    seen: set[tuple[int, int, str]] = set()
    for row in rows:
        rid = int(row["resource_id"])
        key = (rid, int(row["source_id"]), str(row["original_title"]))
        if key in seen:
            continue
        seen.add(key)
        grouped[rid].append(
            SourceRef(
                source_id=int(row["source_id"]),
                source_name=str(row["source_name"]),
                source_kind=str(row["source_kind"]),
                original_title=str(row["original_title"]),
            )
        )
    return {rid: tuple(refs) for rid, refs in grouped.items()}


def search_page_content(
    db: Database,
    query: str,
    *,
    limit: int = 20,
    offset: int = 0,
) -> ContentSearchResult:
    """Search active cached page titles and bodies without altering legacy bookmark search."""
    _require_v4(db)
    needle = query.strip()
    if not needle:
        return ContentSearchResult(query="", total=0, hits=())
    if len(needle) > MAX_QUERY_CHARS:
        raise ApiError(400, "query_too_long", f"检索词长度不能超过 {MAX_QUERY_CHARS} 字符")

    bounded_limit = max(1, min(int(limit), MAX_LIMIT))
    bounded_offset = max(0, int(offset))
    pattern = f"%{_escape_like(needle.lower())}%"

    with db.read_snapshot() as conn:
        total = int(
            conn.execute(
                """
                SELECT COUNT(*)
                FROM page_targets t
                JOIN resources r ON r.id = t.resource_id AND r.url = t.url
                JOIN page_snapshots s ON s.id = t.snapshot_id AND s.target_id = t.id
                WHERE LOWER(s.title) LIKE ? ESCAPE '\\' OR LOWER(s.body) LIKE ? ESCAPE '\\'
                """,
                (pattern, pattern),
            ).fetchone()[0]
        )
        rows = conn.execute(
            """
            SELECT r.id AS resource_id, s.id AS snapshot_id, r.url, r.title AS bookmark_title,
                   s.title AS page_title, s.body, s.captured_at
            FROM page_targets t
            JOIN resources r ON r.id = t.resource_id AND r.url = t.url
            JOIN page_snapshots s ON s.id = t.snapshot_id AND s.target_id = t.id
            WHERE LOWER(s.title) LIKE ? ESCAPE '\\' OR LOWER(s.body) LIKE ? ESCAPE '\\'
            ORDER BY s.captured_at DESC, r.id ASC
            LIMIT ? OFFSET ?
            """,
            (pattern, pattern, bounded_limit, bounded_offset),
        ).fetchall()

        resource_ids = [int(row["resource_id"]) for row in rows]
        sources_map = _load_sources_for_resources(conn, resource_ids)

    hits = tuple(
        ContentSearchHit(
            resource_id=int(row["resource_id"]),
            snapshot_id=int(row["snapshot_id"]),
            url=str(row["url"]),
            bookmark_title=str(row["bookmark_title"]),
            page_title=str(row["page_title"]),
            captured_at=int(row["captured_at"]),
            snippet=_extract_snippet(str(row["page_title"]), str(row["body"]), needle),
            sources=sources_map.get(int(row["resource_id"]), ()),
        )
        for row in rows
    )
    return ContentSearchResult(query=needle, total=total, hits=hits)
