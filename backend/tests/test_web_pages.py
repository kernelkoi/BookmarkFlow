"""R3 tests for page cache TTL, 304 reuse, digest dedup, health states, and stale discard."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.db import Database
from app.errors import ApiError
from app.services.web.fetcher import PinnedRequest, RawResponse, SafeFetcher
from app.services.web.pages import fetch_resource_page, get_resource_page, list_page_health
from app.settings import Settings

URL = "https://example.com/updates"
PUBLIC_IP = "93.184.216.34"


def _make_v4_db(tmp_path: Path) -> tuple[Database, int]:
    settings = Settings(data_dir=tmp_path / "v4", insights_enabled=True)
    db = Database(settings.data_dir / "bookmarkflow.db", settings)
    db.init_schema()
    with db.transaction() as conn:
        now = "2026-12-16T00:00:00Z"
        res_id = int(
            conn.execute(
                "INSERT INTO resources (url, url_norm, title, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (URL, URL, "Original Bookmark Title", now, now),
            ).lastrowid
        )
    return db, res_id


def test_fetch_caches_within_ttl_reuses_304_and_deduplicates_digest(tmp_path: Path) -> None:
    db, res_id = _make_v4_db(tmp_path)
    clock = [1_700_000_000]
    calls: list[PinnedRequest] = []
    responses = [
        RawResponse(
            200,
            {"Content-Type": "text/html", "ETag": '"e1"', "Last-Modified": "Mon"},
            b"<title>Page Title</title><main><p>Version 1</p></main>",
        ),
        RawResponse(304, {"ETag": '"e1"'}),
        # Cosmetic change only (same digest): must deduplicate without adding a second snapshot row.
        RawResponse(
            200,
            {"Content-Type": "text/html", "ETag": '"e2"'},
            b"<title> Page Title </title><main><p class='x'>Version 1</p></main>",
        ),
    ]

    def transport(req: PinnedRequest) -> RawResponse:
        calls.append(req)
        return responses.pop(0)

    fetcher = SafeFetcher(
        allowed_urls=[URL],
        resolver=lambda _h, _p: [PUBLIC_IP],
        transport=transport,
    )

    # 1. Initial fetch creates snapshot and does not touch bookmark title or audit_log.
    first = fetch_resource_page(
        db, res_id, fetcher, cache_ttl_seconds=600, now_fn=lambda: clock[0]
    )
    assert not first.from_cache and not first.not_modified and not first.deduplicated
    assert first.status.health_state == "healthy"
    assert first.status.snapshot is not None
    assert first.status.snapshot.title == "Page Title"
    assert first.status.snapshot.body == "Version 1"
    with db.read_snapshot() as conn:
        title_row = conn.execute("SELECT title FROM resources WHERE id = ?", (res_id,)).fetchone()
        assert title_row[0] == "Original Bookmark Title"
        assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 0

    # 2. Within TTL: served from cache with zero network calls.
    clock[0] += 300
    cached = fetch_resource_page(
        db, res_id, fetcher, cache_ttl_seconds=600, now_fn=lambda: clock[0]
    )
    assert cached.from_cache
    assert len(calls) == 1

    # 3. Past TTL: sends conditional headers, 304 reuses existing snapshot.
    clock[0] += 400
    revalidated = fetch_resource_page(
        db, res_id, fetcher, cache_ttl_seconds=600, now_fn=lambda: clock[0]
    )
    assert revalidated.not_modified
    assert revalidated.status.snapshot is not None
    assert revalidated.status.snapshot.id == first.status.snapshot.id
    assert calls[1].headers["If-None-Match"] == '"e1"'
    assert calls[1].headers["If-Modified-Since"] == "Mon"

    # 4. Forced refetch with cosmetically identical HTML deduplicates snapshot row.
    clock[0] += 10
    dedup = fetch_resource_page(
        db, res_id, fetcher, force=True, cache_ttl_seconds=600, now_fn=lambda: clock[0]
    )
    assert dedup.deduplicated
    assert dedup.status.snapshot is not None
    assert dedup.status.snapshot.id == first.status.snapshot.id
    with db.read_snapshot() as conn:
        assert conn.execute("SELECT COUNT(*) FROM page_snapshots").fetchone()[0] == 1


def test_failures_preserve_last_snapshot_and_classify_health_without_deleting(
    tmp_path: Path,
) -> None:
    db, res_id = _make_v4_db(tmp_path)
    clock = [1_700_000_000]
    responses = [
        RawResponse(200, {"Content-Type": "text/html"}, b"<p>Saved body</p>"),
        RawResponse(429, {"Retry-After": "120"}),
        RawResponse(403, {}),
        RawResponse(404, {}),
        RawResponse(404, {}),
        RawResponse(410, {}),
    ]

    fetcher = SafeFetcher(
        allowed_urls=[URL],
        resolver=lambda _h, _p: [PUBLIC_IP],
        transport=lambda _r: responses.pop(0),
    )

    ok = fetch_resource_page(db, res_id, fetcher, now_fn=lambda: clock[0])
    assert ok.status.health_state == "healthy"
    saved_snap_id = ok.status.snapshot.id if ok.status.snapshot else None
    saved_success_at = ok.status.success_at

    # 429 rate_limited keeps last snapshot and sets retry_at backoff.
    clock[0] += 10
    rl = fetch_resource_page(db, res_id, fetcher, force=True, now_fn=lambda: clock[0])
    assert rl.status.health_state == "rate_limited"
    assert rl.status.retry_at == clock[0] + 120
    assert rl.status.snapshot is not None and rl.status.snapshot.id == saved_snap_id
    assert rl.status.success_at == saved_success_at

    # 403 access_denied keeps last snapshot.
    clock[0] += 10
    denied = fetch_resource_page(db, res_id, fetcher, force=True, now_fn=lambda: clock[0])
    assert denied.status.health_state == "access_denied"
    assert denied.status.snapshot is not None and denied.status.snapshot.id == saved_snap_id

    # Repeated 404/410 marks suspected_dead on the 3rd miss and NEVER deletes the resource.
    for expected_state in ("not_found", "not_found", "suspected_dead"):
        clock[0] += 10
        out = fetch_resource_page(db, res_id, fetcher, force=True, now_fn=lambda: clock[0])
        assert out.status.health_state == expected_state
        assert out.status.snapshot is not None and out.status.snapshot.id == saved_snap_id

    health_list = list_page_health(db)
    assert len(health_list) == 1 and health_list[0].health_state == "suspected_dead"
    with db.read_snapshot() as conn:
        count = conn.execute("SELECT COUNT(*) FROM resources WHERE id = ?", (res_id,)).fetchone()[0]
        assert count == 1


def test_late_result_is_discarded_when_url_changes_during_fetch(tmp_path: Path) -> None:
    db, res_id = _make_v4_db(tmp_path)

    def mutating_transport(_req: PinnedRequest) -> RawResponse:
        # Simulate URL change happening while the outbound network request is in flight.
        with db.transaction() as conn:
            conn.execute(
                "UPDATE resources SET url = ?, url_norm = ? WHERE id = ?",
                ("https://example.com/other", "https://example.com/other", res_id),
            )
        return RawResponse(200, {"Content-Type": "text/html"}, b"<p>Stale body</p>")

    fetcher = SafeFetcher(
        allowed_urls=[URL],
        resolver=lambda _h, _p: [PUBLIC_IP],
        transport=mutating_transport,
    )
    outcome = fetch_resource_page(db, res_id, fetcher)
    assert outcome.stale_discarded
    # Stale snapshot was NOT written, and get_resource_page sees no active target for new URL.
    assert get_resource_page(db, res_id) is None
    with db.read_snapshot() as conn:
        assert conn.execute("SELECT COUNT(*) FROM page_snapshots").fetchone()[0] == 0


def test_refuses_v3_database(tmp_path: Path) -> None:
    v3_settings = Settings(data_dir=tmp_path / "v3", insights_enabled=False)
    v3_db = Database(v3_settings.data_dir / "bookmarkflow.db", v3_settings)
    v3_db.init_schema()
    fetcher = SafeFetcher(allowed_urls=[URL], resolver=lambda _h, _p: [PUBLIC_IP])
    with pytest.raises(ApiError) as exc:
        fetch_resource_page(v3_db, 1, fetcher)
    assert exc.value.code == "insights_disabled"


def test_local_policy_refusal_does_not_mutate_db_or_health(tmp_path: Path) -> None:
    db, res_id = _make_v4_db(tmp_path)
    disabled_fetcher = SafeFetcher(allowed_urls=(), resolver=lambda _h, _p: [PUBLIC_IP])
    with pytest.raises(ApiError) as exc:
        fetch_resource_page(db, res_id, disabled_fetcher)
    assert exc.value.code == "network_disabled"
    assert get_resource_page(db, res_id) is None
    with db.read_snapshot() as conn:
        assert conn.execute("SELECT COUNT(*) FROM page_targets").fetchone()[0] == 0


def test_concurrency_limit_does_not_supersede_inflight_fetch(tmp_path: Path) -> None:
    import threading

    db, res_id = _make_v4_db(tmp_path)
    entered = threading.Event()
    release = threading.Event()

    def slow_transport(_req: PinnedRequest) -> RawResponse:
        entered.set()
        release.wait(timeout=2.0)
        return RawResponse(200, {"Content-Type": "text/html"}, b"<p>Valid body</p>")

    fetcher = SafeFetcher(
        allowed_urls=[URL],
        timeout_seconds=0.15,
        max_concurrency=1,
        resolver=lambda _h, _p: [PUBLIC_IP],
        transport=slow_transport,
    )
    outcomes = []

    def worker() -> None:
        outcomes.append(fetch_resource_page(db, res_id, fetcher))

    t = threading.Thread(target=worker)
    t.start()
    try:
        assert entered.wait(timeout=1.0)
        with pytest.raises(ApiError) as exc:
            fetch_resource_page(db, res_id, fetcher, force=True)
        assert exc.value.code == "concurrency_limited"
    finally:
        release.set()
        t.join(timeout=2.0)

    assert len(outcomes) == 1
    assert not outcomes[0].stale_discarded
    assert outcomes[0].status.health_state == "healthy"
    assert outcomes[0].status.snapshot is not None
    assert outcomes[0].status.snapshot.body == "Valid body"
