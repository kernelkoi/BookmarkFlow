"""Page fetch orchestration, snapshot cache deduplication, generation safety, and health state."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass

from app.db import INSIGHTS_SCHEMA_VERSION, Database
from app.errors import ApiError
from app.services.web.content import (
    ContentError,
    PageLink,
    extract_page,
    normalize_public_https_url,
)
from app.services.web.fetcher import FetchError, SafeFetcher

SUSPECTED_DEAD_THRESHOLD = 3
DEFAULT_RATE_LIMIT_BACKOFF_SECONDS = 60


@dataclass(frozen=True, slots=True)
class PageSnapshotView:
    id: int
    target_id: int
    digest: str
    url: str
    title: str
    body: str
    links: tuple[PageLink, ...]
    captured_at: int


@dataclass(frozen=True, slots=True)
class PageStatusView:
    resource_id: int
    target_id: int
    url: str
    shared: bool
    health_state: str
    checked_at: int | None
    success_at: int | None
    retry_at: int | None
    failures: int
    missing_count: int
    status: int | None
    error: str | None
    snapshot: PageSnapshotView | None


@dataclass(frozen=True, slots=True)
class FetchPageOutcome:
    status: PageStatusView
    from_cache: bool
    not_modified: bool
    deduplicated: bool
    stale_discarded: bool


def _require_v4(db: Database) -> None:
    if db.schema_version != INSIGHTS_SCHEMA_VERSION:
        raise ApiError(409, "insights_disabled", "当前未启用隔离竞赛模式（第 4 版库）")


def classify_health(
    *,
    checked_at: int | None,
    success_at: int | None,
    error: str | None,
    missing_count: int,
) -> str:
    """Derive a clear health label without ever deleting the underlying bookmark."""
    if checked_at is None:
        return "unknown"
    if error is None and success_at is not None:
        return "healthy"
    if missing_count >= SUSPECTED_DEAD_THRESHOLD:
        return "suspected_dead"
    if error == "rate_limited":
        return "rate_limited"
    if error == "access_denied":
        return "access_denied"
    if error == "timeout":
        return "timeout"
    if error == "not_found":
        return "not_found"
    return "error"


def _row_to_snapshot(row: sqlite3.Row) -> PageSnapshotView:
    raw_links = json.loads(row["links"])
    links = tuple(PageLink(text=str(item["text"]), url=str(item["url"])) for item in raw_links)
    return PageSnapshotView(
        id=int(row["id"]),
        target_id=int(row["target_id"]),
        digest=str(row["digest"]),
        url=str(row["url"]),
        title=str(row["title"]),
        body=str(row["body"]),
        links=links,
        captured_at=int(row["captured_at"]),
    )


def _load_target_view(conn: sqlite3.Connection, target_id: int) -> PageStatusView | None:
    row = conn.execute(
        """
        SELECT t.id, t.resource_id, t.url, t.shared, t.snapshot_id,
               t.checked_at, t.success_at, t.retry_at, t.failures,
               t.missing_count, t.status, t.error
        FROM page_targets t
        JOIN resources r ON r.id = t.resource_id AND r.url = t.url
        WHERE t.id = ?
        """,
        (target_id,),
    ).fetchone()
    if row is None:
        return None
    snapshot: PageSnapshotView | None = None
    if row["snapshot_id"] is not None:
        snap_row = conn.execute(
            "SELECT id, target_id, digest, url, title, body, links, captured_at "
            "FROM page_snapshots WHERE id = ? AND target_id = ?",
            (int(row["snapshot_id"]), target_id),
        ).fetchone()
        if snap_row is not None:
            snapshot = _row_to_snapshot(snap_row)
    return PageStatusView(
        resource_id=int(row["resource_id"]),
        target_id=int(row["id"]),
        url=str(row["url"]),
        shared=bool(row["shared"]),
        health_state=classify_health(
            checked_at=row["checked_at"],
            success_at=row["success_at"],
            error=row["error"],
            missing_count=int(row["missing_count"]),
        ),
        checked_at=row["checked_at"],
        success_at=row["success_at"],
        retry_at=row["retry_at"],
        failures=int(row["failures"]),
        missing_count=int(row["missing_count"]),
        status=row["status"],
        error=row["error"],
        snapshot=snapshot,
    )


def get_resource_page(db: Database, resource_id: int) -> PageStatusView | None:
    """Read the current active target and cached snapshot for an existing resource."""
    _require_v4(db)
    with db.read_snapshot() as conn:
        row = conn.execute(
            """
            SELECT t.id
            FROM page_targets t
            JOIN resources r ON r.id = t.resource_id AND r.url = t.url
            WHERE t.resource_id = ?
            """,
            (resource_id,),
        ).fetchone()
        if row is None:
            return None
        return _load_target_view(conn, int(row["id"]))


def list_page_health(db: Database, *, limit: int = 100, offset: int = 0) -> list[PageStatusView]:
    """List health status for all active, resource-bound page targets."""
    _require_v4(db)
    with db.read_snapshot() as conn:
        rows = conn.execute(
            """
            SELECT t.id
            FROM page_targets t
            JOIN resources r ON r.id = t.resource_id AND r.url = t.url
            ORDER BY t.id ASC
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        ).fetchall()
        results: list[PageStatusView] = []
        for row in rows:
            view = _load_target_view(conn, int(row["id"]))
            if view is not None:
                results.append(view)
        return results


def fetch_resource_page(
    db: Database,
    resource_id: int,
    fetcher: SafeFetcher,
    *,
    force: bool = False,
    cache_ttl_seconds: int | None = None,
    now_fn: Callable[[], int] | None = None,
) -> FetchPageOutcome:
    """Explicitly fetch, parse, cache, and record health for an existing resource.

    Network I/O and HTML parsing run strictly outside SQLite transactions. The final
    write re-verifies resource binding, URL identity, and ``request_seq`` in a short
    transaction; stale or concurrent-superseded results are discarded without writing.
    """
    _require_v4(db)
    clock = now_fn or (lambda: int(time.time()))
    ttl = (
        db.settings.fetch_cache_ttl_seconds
        if cache_ttl_seconds is None
        else max(0, int(cache_ttl_seconds))
    )
    now = int(clock())

    # Phase 0: read-only check for resource existence, URL validity, and TTL/backoff cache hit.
    with db.read_snapshot() as conn:
        res_row = conn.execute(
            "SELECT id, url FROM resources WHERE id = ?", (resource_id,)
        ).fetchone()
        if res_row is None:
            raise ApiError(404, "resource_not_found", f"资源 {resource_id} 不存在")
        raw_url = str(res_row["url"])
        try:
            normalized_url = normalize_public_https_url(raw_url, check_length=True)
        except ContentError as exc:
            raise ApiError(400, exc.code, exc.message) from None
        if normalized_url is None:
            raise ApiError(400, "invalid_url", "该资源地址不是合法的公开 HTTPS 地址，不能抓取")

        existing = conn.execute(
            "SELECT id, snapshot_id, success_at, retry_at FROM page_targets "
            "WHERE resource_id = ? AND url = ?",
            (resource_id, raw_url),
        ).fetchone()
        if existing is not None:
            if (
                not force
                and existing["snapshot_id"] is not None
                and existing["success_at"] is not None
                and ttl > 0
                and (now - int(existing["success_at"])) < ttl
            ):
                view = _load_target_view(conn, int(existing["id"]))
                assert view is not None
                return FetchPageOutcome(
                    status=view,
                    from_cache=True,
                    not_modified=False,
                    deduplicated=False,
                    stale_discarded=False,
                )
            if not force and existing["retry_at"] is not None and now < int(existing["retry_at"]):
                view = _load_target_view(conn, int(existing["id"]))
                assert view is not None
                return FetchPageOutcome(
                    status=view,
                    from_cache=True,
                    not_modified=False,
                    deduplicated=False,
                    stale_discarded=False,
                )

    # Pre-check outbound policy before touching DB state or bumping request_seq.
    if not fetcher.allowed_urls:
        raise ApiError(403, "network_disabled", "默认关闭外联，未配置允许访问的目标清单")
    if normalized_url not in fetcher.allowed_urls:
        raise ApiError(403, "url_not_allowed", "目标地址不在允许访问清单中，已拒绝请求")

    # Acquire concurrency slot before bumping request_seq so blocked callers never supersede
    # an active in-flight fetch or corrupt page health.
    try:
        slot_ctx = fetcher.acquire_slot()
        slot_ctx.__enter__()
    except FetchError as exc:
        raise ApiError(429, exc.code, exc.message) from None

    try:
        # Phase 1: short transaction to create/lock target and claim a request_seq.
        with db.transaction() as conn:
            res_row = conn.execute(
                "SELECT id, url FROM resources WHERE id = ?", (resource_id,)
            ).fetchone()
            if res_row is None:
                raise ApiError(404, "resource_not_found", f"资源 {resource_id} 不存在")
            if str(res_row["url"]) != raw_url:
                raise ApiError(409, "resource_url_changed", "资源地址已变更，请重试")

            target = conn.execute(
                "SELECT id, url, request_seq, snapshot_id, etag, modified, success_at, retry_at "
                "FROM page_targets WHERE resource_id = ?",
                (resource_id,),
            ).fetchone()
            if target is None:
                cur = conn.execute(
                    "INSERT INTO page_targets (resource_id, url) VALUES (?, ?)",
                    (resource_id, raw_url),
                )
                target_id = int(cur.lastrowid)
                target = conn.execute(
                    "SELECT id, url, request_seq, snapshot_id, etag, modified, "
                    "success_at, retry_at FROM page_targets WHERE id = ?",
                    (target_id,),
                ).fetchone()
            assert target is not None
            target_id = int(target["id"])

            expected_seq = int(target["request_seq"]) + 1
            conn.execute(
                "UPDATE page_targets SET request_seq = ? WHERE id = ?",
                (expected_seq, target_id),
            )
            etag = target["etag"]
            modified = target["modified"]
            prev_snapshot_id = target["snapshot_id"]

        # Phase 2: outbound fetch and pure offline HTML parsing outside any DB transaction.
        fetch_error: FetchError | None = None
        content_error: ContentError | None = None
        fetch_res = None
        parsed = None
        try:
            fetch_res = fetcher.fetch(
                raw_url, etag=etag, last_modified=modified, _slot_acquired=True
            )
            if not fetch_res.not_modified:
                parsed = extract_page(
                    fetch_res.body,
                    url=fetch_res.final_url,
                    content_type=fetch_res.content_type,
                )
        except FetchError as exc:
            fetch_error = exc
        except ContentError as exc:
            content_error = exc
    finally:
        slot_ctx.__exit__(None, None, None)

    finish_now = int(clock())

    # Phase 3: short transaction to re-verify generation/binding and commit atomically.
    with db.transaction() as conn:
        current = conn.execute(
            """
            SELECT t.id, t.resource_id, t.url, t.request_seq, t.snapshot_id,
                   t.etag, t.modified, t.failures, t.missing_count,
                   r.url AS resource_url
            FROM page_targets t
            LEFT JOIN resources r ON r.id = t.resource_id
            WHERE t.id = ?
            """,
            (target_id,),
        ).fetchone()
        if (
            current is None
            or current["resource_id"] != resource_id
            or current["resource_url"] != raw_url
            or current["url"] != raw_url
            or int(current["request_seq"]) != expected_seq
        ):
            # Generation revoked, URL changed, resource deleted, or superseded by a newer fetch.
            fallback = _load_target_view(conn, target_id)
            if fallback is None:
                fallback = PageStatusView(
                    resource_id=resource_id,
                    target_id=target_id,
                    url=raw_url,
                    shared=False,
                    health_state="unknown",
                    checked_at=None,
                    success_at=None,
                    retry_at=None,
                    failures=0,
                    missing_count=0,
                    status=None,
                    error="stale_result_discarded",
                    snapshot=None,
                )
            return FetchPageOutcome(
                status=fallback,
                from_cache=False,
                not_modified=False,
                deduplicated=False,
                stale_discarded=True,
            )

        if fetch_error is not None:
            new_failures = int(current["failures"]) + 1
            new_missing = int(current["missing_count"]) + (
                1 if fetch_error.code == "not_found" else 0
            )
            retry_at = (
                finish_now + (fetch_error.retry_after or DEFAULT_RATE_LIMIT_BACKOFF_SECONDS)
                if fetch_error.code == "rate_limited"
                else None
            )
            conn.execute(
                """
                UPDATE page_targets
                SET checked_at = ?, retry_at = ?, failures = ?, missing_count = ?,
                    status = ?, error = ?
                WHERE id = ?
                """,
                (
                    finish_now,
                    retry_at,
                    new_failures,
                    new_missing,
                    fetch_error.status_code,
                    fetch_error.code,
                    target_id,
                ),
            )
            view = _load_target_view(conn, target_id)
            assert view is not None
            return FetchPageOutcome(
                status=view,
                from_cache=False,
                not_modified=False,
                deduplicated=False,
                stale_discarded=False,
            )

        if content_error is not None:
            new_failures = int(current["failures"]) + 1
            conn.execute(
                """
                UPDATE page_targets
                SET checked_at = ?, retry_at = NULL, failures = ?, status = ?, error = ?
                WHERE id = ?
                """,
                (
                    finish_now,
                    new_failures,
                    fetch_res.status_code if fetch_res is not None else None,
                    content_error.code,
                    target_id,
                ),
            )
            view = _load_target_view(conn, target_id)
            assert view is not None
            return FetchPageOutcome(
                status=view,
                from_cache=False,
                not_modified=False,
                deduplicated=False,
                stale_discarded=False,
            )

        assert fetch_res is not None
        if fetch_res.not_modified:
            if prev_snapshot_id is None:
                # 304 without a prior snapshot cannot synthesize content.
                conn.execute(
                    """
                    UPDATE page_targets
                    SET checked_at = ?, failures = failures + 1, status = 304,
                        error = 'missing_cached_snapshot'
                    WHERE id = ?
                    """,
                    (finish_now, target_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE page_targets
                    SET checked_at = ?, success_at = ?, retry_at = NULL,
                        etag = COALESCE(?, etag), modified = COALESCE(?, modified),
                        failures = 0, missing_count = 0, status = 304, error = NULL
                    WHERE id = ?
                    """,
                    (finish_now, finish_now, fetch_res.etag, fetch_res.last_modified, target_id),
                )
            view = _load_target_view(conn, target_id)
            assert view is not None
            return FetchPageOutcome(
                status=view,
                from_cache=False,
                not_modified=True,
                deduplicated=False,
                stale_discarded=False,
            )

        # 200 OK with parsed content: deduplicate by (target_id, digest).
        assert parsed is not None
        existing_snap = conn.execute(
            "SELECT id FROM page_snapshots WHERE target_id = ? AND digest = ?",
            (target_id, parsed.digest),
        ).fetchone()
        if existing_snap is not None:
            snap_id = int(existing_snap["id"])
            deduplicated = True
        else:
            links_json = json.dumps(
                [{"text": link.text, "url": link.url} for link in parsed.links],
                ensure_ascii=False,
            )
            cur = conn.execute(
                """
                INSERT INTO page_snapshots
                    (target_id, digest, url, title, body, links, captured_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    target_id,
                    parsed.digest,
                    fetch_res.final_url,
                    parsed.title,
                    parsed.text,
                    links_json,
                    finish_now,
                ),
            )
            snap_id = int(cur.lastrowid)
            deduplicated = False

        conn.execute(
            """
            UPDATE page_targets
            SET snapshot_id = ?, etag = ?, modified = ?,
                checked_at = ?, success_at = ?, retry_at = NULL,
                failures = 0, missing_count = 0, status = 200, error = NULL
            WHERE id = ?
            """,
            (snap_id, fetch_res.etag, fetch_res.last_modified, finish_now, finish_now, target_id),
        )
        view = _load_target_view(conn, target_id)
        assert view is not None
        return FetchPageOutcome(
            status=view,
            from_cache=False,
            not_modified=False,
            deduplicated=deduplicated,
            stale_discarded=False,
        )
