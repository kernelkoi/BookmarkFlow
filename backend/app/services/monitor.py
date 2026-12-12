"""Site keyword monitoring (D16-D19, lightweight version).

Each monitor watches one bookmark for a keyword and logs found/missing
plus content-change detection (word count + first 200 chars hash).
Run check_all() from a background task or the /api/monitor/run endpoint.
"""

import hashlib
from dataclasses import dataclass

from .content_extractor import extract
from .health_checker import check_url

from ..db import get_db


@dataclass
class MonitorOutcome:
    monitor_id: int
    status: str
    detail: str = ""


def check_monitor(conn, monitor_id: int) -> MonitorOutcome:
    row = conn.execute(
        """SELECT m.id, m.keyword, m.bookmark_id, b.url
           FROM monitors m JOIN bookmarks b ON b.id = m.bookmark_id
           WHERE m.id = ?""",
        (monitor_id,),
    ).fetchone()
    if row is None:
        return MonitorOutcome(monitor_id, "error", "monitor not found")

    # 1. health check doubles as reachability gate
    health = check_url(row["url"], row["bookmark_id"])
    if health.status != "ok" and health.status != "redirect":
        return MonitorOutcome(monitor_id, "error",
                              f"site unreachable: {health.status}")

    # 2. extract content and look for the keyword
    ext = extract(row["url"])
    if not ext.ok:
        return MonitorOutcome(monitor_id, "error", ext.error[:120])

    found = row["keyword"].lower() in ext.text.lower()
    status = "keyword_found" if found else "keyword_missing"

    # 3. change detection against previous run
    prev = conn.execute(
        "SELECT content FROM extracts WHERE bookmark_id = ?",
        (row["bookmark_id"],),
    ).fetchone()
    content_hash = hashlib.md5(ext.text.encode()).hexdigest()[:12]
    detail = f"keyword={row['keyword']!r} found={found}"
    if prev and prev["content"]:
        prev_hash = hashlib.md5(prev["content"].encode()).hexdigest()[:12]
        if prev_hash != content_hash:
            status = "content_changed"
            detail += f" | content hash {prev_hash}->{content_hash}"

    conn.execute(
        """INSERT INTO extracts (bookmark_id, url, title, content, word_count, fetched_at)
           VALUES (?, ?, ?, ?, ?, datetime('now', 'localtime'))
           ON CONFLICT(url) DO UPDATE SET content = excluded.content""",
        (row["bookmark_id"], row["url"], ext.title, ext.text, ext.word_count),
    )
    conn.execute(
        """INSERT INTO monitor_logs (monitor_id, status, detail, checked_at)
           VALUES (?, ?, ?, datetime('now', 'localtime'))""",
        (monitor_id, status, detail),
    )
    conn.commit()
    return MonitorOutcome(monitor_id, status, detail)


def check_all() -> list[MonitorOutcome]:
    conn = get_db()
    try:
        ids = [r["id"] for r in conn.execute("SELECT id FROM monitors").fetchall()]
        return [check_monitor(conn, mid) for mid in ids]
    finally:
        conn.close()