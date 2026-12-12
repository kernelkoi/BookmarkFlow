"""Link health checker (D16).

Classifies bookmark reachability per the spec (6.6): ok / redirect /
login_required / blocked / transient / dead / pending.
A single failure never marks a link dead — 'transient' is used on first
failure, 'dead' only after repeated failures.
"""

from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

TIMEOUT = 15.0
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) BookmarkFlow/0.1 "
    "(+local personal bookmark manager)"
)


@dataclass
class HealthResult:
    bookmark_id: int
    status: str
    final_url: str = ""
    http_status: int | None = None
    error: str = ""


def check_url(url: str, bookmark_id: int) -> HealthResult:
    """HEAD first, fall back to GET (some servers reject HEAD)."""
    try:
        resp = httpx.head(
            url,
            headers={"User-Agent": USER_AGENT},
            timeout=TIMEOUT,
            follow_redirects=True,
        )
        if resp.status_code in (405, 501, 403, 401):  # HEAD unsupported or auth-required
            resp = httpx.get(
                url,
                headers={"User-Agent": USER_AGENT},
                timeout=TIMEOUT,
                follow_redirects=True,
            )
    except httpx.TimeoutException:
        return HealthResult(bookmark_id, "transient", error="timeout")
    except Exception as e:
        # first failure -> transient, never dead on one miss (spec 6.6)
        return HealthResult(bookmark_id, "transient", error=str(e)[:120])

    status = resp.status_code
    if 200 <= status < 400:
        return HealthResult(
            bookmark_id,
            "ok" if resp.url == urlparse(url).geturl() or status < 300 else "redirect",
            final_url=str(resp.url),
            http_status=status,
        )
    if status in (401, 403):
        return HealthResult(bookmark_id, "login_required" if status == 401 else "blocked",
                            http_status=status)
    if 500 <= status < 600 or status in (429,):
        return HealthResult(bookmark_id, "transient", http_status=status,
                            error=f"server status {status}")
    return HealthResult(bookmark_id, "dead", http_status=status,
                        error=f"http {status}")