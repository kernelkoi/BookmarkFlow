"""Link health + site monitoring endpoints (D16-D19)."""

from typing import Any

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel

from ..db import get_db
from ..services.health_checker import check_url
from ..services.monitor import check_all, check_monitor

router = APIRouter(prefix="/api", tags=["health"])


class CheckIn(BaseModel):
    bookmark_id: int


# ---------- link health ----------

@router.post("/health/check", response_model=dict[str, Any])
def check_bookmark(payload: CheckIn) -> dict[str, Any]:
    """Run link health check on one bookmark (async-friendly, fast)."""
    conn = get_db()
    try:
        row = conn.execute("SELECT url FROM bookmarks WHERE id = ?", (payload.bookmark_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="bookmark not found")
        result = check_url(row["url"], payload.bookmark_id)
        conn.execute(
            """INSERT INTO link_health (bookmark_id, status, final_url, http_status, checked_at)
               VALUES (?, ?, ?, ?, datetime('now', 'localtime'))
               ON CONFLICT(bookmark_id) DO UPDATE SET
                 status = excluded.status,
                 final_url = excluded.final_url,
                 http_status = excluded.http_status,
                 checked_at = excluded.checked_at""",
            (payload.bookmark_id, result.status, result.final_url,
             result.http_status),
        )
        conn.commit()
        return {
            "bookmark_id": payload.bookmark_id,
            "status": result.status,
            "final_url": result.final_url,
            "http_status": result.http_status,
            "error": result.error,
        }
    finally:
        conn.close()


@router.post("/health/check-all")
def check_all_bookmarks() -> dict[str, Any]:
    """Check every bookmark in the library. Returns quickly; statuses stored."""
    from ..db import get_db
    from ..services.health_checker import check_url

    conn = get_db()
    results: list[dict[str, Any]] = []
    try:
        for row in conn.execute("SELECT id, url FROM bookmarks").fetchall():
            result = check_url(row["url"], row["id"])
            conn.execute(
                """INSERT INTO link_health (bookmark_id, status, final_url, http_status, checked_at)
                   VALUES (?, ?, ?, ?, datetime('now', 'localtime'))
                   ON CONFLICT(bookmark_id) DO UPDATE SET
                     status = excluded.status,
                     final_url = excluded.final_url,
                     http_status = excluded.http_status,
                     checked_at = excluded.checked_at""",
                (row["id"], result.status, result.final_url, result.http_status),
            )
            results.append({
                "bookmark_id": row["id"],
                "url": row["url"],
                "status": result.status,
                "http_status": result.http_status,
            })
        conn.commit()
    finally:
        conn.close()
    return {"checked": len(results), "results": results}


@router.get("/health")
def health_overview() -> dict[str, Any]:
    """Health summary: counts per status."""
    conn = get_db()
    try:
        rows = conn.execute(
            """SELECT h.status, COUNT(*) AS n FROM link_health h
               GROUP BY h.status ORDER BY n DESC"""
        ).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0]
        return {
            "total_bookmarks": total,
            "summary": {r["status"]: r["n"] for r in rows},
            "data": [dict(r) for r in conn.execute(
                """SELECT h.bookmark_id, h.status, h.final_url, h.http_status, h.checked_at,
                          b.title, b.url
                   FROM link_health h JOIN bookmarks b ON b.id = h.bookmark_id
                   ORDER BY h.checked_at DESC""").fetchall()],
        }
    finally:
        conn.close()


# ---------- site monitoring ----------

class MonitorIn(BaseModel):
    bookmark_id: int
    keyword: str


@router.post("/monitors")
def create_monitor(payload: MonitorIn) -> dict[str, Any]:
    conn = get_db()
    try:
        row = conn.execute("SELECT id FROM bookmarks WHERE id = ?", (payload.bookmark_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="bookmark not found")
        cur = conn.execute(
            "INSERT INTO monitors (bookmark_id, keyword) VALUES (?, ?)",
            (payload.bookmark_id, payload.keyword),
        )
        conn.commit()
        return {"monitor_id": cur.lastrowid, "bookmark_id": payload.bookmark_id,
                "keyword": payload.keyword}
    finally:
        conn.close()


@router.post("/monitors/run-all")
def run_all_monitors() -> dict[str, Any]:
    """Run every monitor once; results land in monitor_logs."""
    outcomes = check_all()
    return {"ran": len(outcomes),
            "results": [{"monitor_id": o.monitor_id, "status": o.status,
                         "detail": o.detail} for o in outcomes]}


@router.get("/monitors")
def list_monitors() -> list[dict[str, Any]]:
    conn = get_db()
    try:
        rows = conn.execute(
            """SELECT m.id, m.keyword, m.bookmark_id, b.title, b.url, m.created_at,
                      (SELECT COUNT(*) FROM monitor_logs l WHERE l.monitor_id = m.id) AS runs
               FROM monitors m JOIN bookmarks b ON b.id = m.bookmark_id
               ORDER BY m.created_at DESC"""
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


@router.get("/monitors/{monitor_id}/logs")
def monitor_logs(monitor_id: int, limit: int = 20) -> list[dict[str, Any]]:
    limit = max(1, min(limit, 100))
    conn = get_db()
    try:
        rows = conn.execute(
            """SELECT l.id, l.status, l.detail, l.checked_at
               FROM monitor_logs l WHERE l.monitor_id = ?
               ORDER BY l.checked_at DESC LIMIT ?""",
            (monitor_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()