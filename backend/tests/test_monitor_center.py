"""Phase 1 & Phase 2 tests: lifecycle scheduler, dynamic allowlist, CRUD, and 7 monitor modes."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import INSIGHTS_SCHEMA_VERSION, Database
from app.main import create_app
from app.services.backup import create_backup, restore_backup
from app.services.web.allowlist import active_db_allowlist, upsert_allowlist_url
from app.services.web.content import ContentError
from app.services.web.extractors import (
    extract_json_value,
    extract_rss_entries,
    extract_selector_text,
)
from app.services.web.fetcher import PinnedRequest, RawResponse, SafeFetcher
from app.services.web.monitors import (
    MonitorScheduler,
    create_monitor_for_url,
    delete_monitor_task,
    list_monitor_events,
    list_monitor_runs,
    run_monitor_task,
    update_monitor_task,
)
from app.settings import Settings

PUBLIC_IP = "93.184.216.34"


def _make_v4_db(tmp_path: Path) -> Database:
    settings = Settings(data_dir=tmp_path / "v4", insights_enabled=True)
    db = Database(settings.data_dir / "bookmarkflow.db", settings)
    db.init_schema()
    return db


def _make_fetcher(
    url: str, responses: list[RawResponse], db: Database | None = None
) -> SafeFetcher:
    queue = list(responses)
    return SafeFetcher(
        allowed_urls=() if db is not None else (url,),
        extra_allowlist_provider=(lambda: active_db_allowlist(db)) if db is not None else None,
        resolver=lambda _h, _p: [PUBLIC_IP],
        transport=lambda _req: queue.pop(0),
    )


def test_lifespan_starts_and_stops_scheduler_and_runs_due_tasks_automatically(
    tmp_path: Path,
) -> None:
    url = "https://example.com/auto"
    settings = Settings(
        data_dir=tmp_path / "v4-auto",
        insights_enabled=True,
        allowed_fetch_urls=(url,),
        monitor_scheduler_enabled=True,
        monitor_poll_interval_seconds=0.1,
    )
    app = create_app(settings=settings)
    calls = 0

    def transport(_req: PinnedRequest) -> RawResponse:
        nonlocal calls
        calls += 1
        body = (
            b"<title>Auto</title><main><a href='/auto/1'>Item 1</a></main>"
            if calls == 1
            else b"<title>Auto</title><main><a href='/auto/1'>Item 1</a>"
            b"<a href='/auto/2'>Item 2</a></main>"
        )
        return RawResponse(200, {"Content-Type": "text/html"}, body)

    app.state.fetcher = SafeFetcher(
        allowed_urls=(url,),
        resolver=lambda _h, _p: [PUBLIC_IP],
        transport=transport,
    )

    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        sched = client.get("/api/insights/monitors/scheduler")
        assert sched.status_code == 200
        assert sched.json()["running"] is True

        created = client.post(
            "/api/insights/monitors",
            json={"url": url, "name": "Auto Monitor", "mode": "links", "interval_seconds": 60},
        )
        assert created.status_code == 200
        task_id = created.json()["task"]["id"]

        # Wait for background scheduler to run baseline automatically without manual trigger.
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            runs = client.get(f"/api/insights/monitors/{task_id}/runs").json()["items"]
            if len(runs) >= 1:
                break
            time.sleep(0.05)

        runs = client.get(f"/api/insights/monitors/{task_id}/runs").json()["items"]
        assert len(runs) >= 1
        assert runs[0]["error"] is None
        assert runs[0]["http_status"] == 200

    # After lifespan exit, scheduler thread must be cleanly stopped.
    assert app.state.monitor_scheduler is not None
    assert app.state.monitor_scheduler.status().running is False


def test_scheduler_recovers_from_tick_exceptions(tmp_path: Path) -> None:
    db = _make_v4_db(tmp_path)
    attempts = 0

    def flaky_fetcher() -> SafeFetcher:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("transient boom")
        return SafeFetcher(allowed_urls=())

    scheduler = MonitorScheduler(db, flaky_fetcher, poll_interval_seconds=0.1)
    scheduler.start()
    try:
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            st = scheduler.status()
            if st.tick_count >= 2:
                break
            time.sleep(0.05)
        st = scheduler.status()
        assert st.running is True
        assert st.error_count == 1
        assert st.tick_count >= 2
        assert st.last_error is not None and "RuntimeError" in st.last_error
    finally:
        scheduler.stop()
    assert scheduler.status().running is False


def test_dynamic_allowlist_crud_and_restore_disables_entries(tmp_path: Path) -> None:
    url = "https://example.com/status"
    settings = Settings(
        data_dir=tmp_path / "v4-allow",
        insights_enabled=True,
        monitor_scheduler_enabled=False,
    )
    app = create_app(settings=settings)
    app.state.fetcher = SafeFetcher(
        allowed_urls=(),
        extra_allowlist_provider=lambda: active_db_allowlist(app.state.db),
        resolver=lambda _h, _p: [PUBLIC_IP],
        transport=lambda _req: RawResponse(
            200, {"Content-Type": "text/html"}, b"<title>OK</title><main>Hello</main>"
        ),
    )

    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        # Reject insecure / non-public URLs.
        bad = client.post("/api/insights/allowlist", json={"url": "http://example.com/a"})
        assert bad.status_code == 400
        bad_query = client.post(
            "/api/insights/allowlist", json={"url": "https://example.com/a?x=1"}
        )
        assert bad_query.status_code == 400

        # Add valid HTTPS URL via UI API.
        added = client.post("/api/insights/allowlist", json={"url": url, "label": "状态页"})
        assert added.status_code == 200
        entry_id = added.json()["entry"]["id"]
        assert added.json()["entry"]["enabled"] is True

        # Create resource and fetch -> succeeds via DB allowlist without env var!
        res_id = client.post("/api/resources", json={"url": url, "title": "Status"}).json()["id"]
        fetched = client.post(f"/api/insights/resources/{res_id}/fetch", json={"force": True})
        assert fetched.status_code == 200
        assert fetched.json()["status"]["health_state"] == "healthy"

        # Disable allowlist entry -> fetch is blocked immediately.
        toggled = client.patch(f"/api/insights/allowlist/{entry_id}", json={"enabled": False})
        assert toggled.status_code == 200 and toggled.json()["entry"]["enabled"] is False
        blocked = client.post(f"/api/insights/resources/{res_id}/fetch", json={"force": True})
        assert blocked.status_code == 403
        assert blocked.json()["detail"]["code"] == "network_disabled"

        # Re-enable then delete.
        client.patch(f"/api/insights/allowlist/{entry_id}", json={"enabled": True})
        deleted = client.delete(f"/api/insights/allowlist/{entry_id}")
        assert deleted.status_code == 200
        assert client.get("/api/insights/allowlist").json()["items"] == []

    # Verify backup restore resets fetch_allowlist.enabled to 0.
    db = app.state.db
    upsert_allowlist_url(db, url, label="Restored", enabled=True)
    assert url in active_db_allowlist(db)
    backup = create_backup(db.path, db.backups_dir, "allowlist-test")
    restore_backup(db.path, db.backups_dir, backup, expected_version=INSIGHTS_SCHEMA_VERSION)
    assert active_db_allowlist(db) == frozenset()


def test_monitor_crud_edit_and_delete_preserves_bookmark(tmp_path: Path) -> None:
    url = "https://example.com/blog"
    db = _make_v4_db(tmp_path)
    task = create_monitor_for_url(
        db,
        url,
        name="Tech Blog",
        mode="page_text",
        interval_seconds=120,
        authorize_url=True,
    )
    assert task.name == "Tech Blog"
    assert task.mode == "page_text"
    assert url in active_db_allowlist(db)

    updated = update_monitor_task(
        db,
        task.id,
        name="Tech Blog Selector",
        mode="selector",
        config={"selector": "article.post"},
        interval_seconds=600,
    )
    assert updated.name == "Tech Blog Selector"
    assert updated.mode == "selector"
    assert updated.config == {"selector": "article.post"}
    assert updated.interval_seconds == 600
    assert updated.baseline_id is None

    delete_monitor_task(db, task.id)
    with db.read_snapshot() as conn:
        assert conn.execute("SELECT COUNT(*) FROM monitor_tasks").fetchone()[0] == 0
        # Underlying bookmark resource must still exist.
        res_count = conn.execute(
            "SELECT COUNT(*) FROM resources WHERE id = ?", (task.resource_id,)
        ).fetchone()[0]
        assert res_count == 1


def test_mode_availability_page_text_keyword_selector_json_and_rss(tmp_path: Path) -> None:
    db = _make_v4_db(tmp_path)
    clock = [1_700_000_000]

    # 1. Availability mode: 200 -> 503 -> 200
    avail_url = "https://example.com/health"
    t_avail = create_monitor_for_url(
        db,
        avail_url,
        name="Health",
        mode="availability",
        authorize_url=True,
        now_fn=lambda: clock[0],
    )
    f_avail = _make_fetcher(
        avail_url,
        [
            RawResponse(200, {"Content-Type": "text/plain"}, b"ok"),
            RawResponse(503, {"Content-Type": "text/plain"}, b"down"),
            RawResponse(200, {"Content-Type": "text/plain"}, b"ok"),
        ],
        db=db,
    )
    r1 = run_monitor_task(db, t_avail.id, f_avail, manual=True, now_fn=lambda: clock[0])
    assert r1.baseline_initialized and r1.added_events == ()
    clock[0] += 60
    r2 = run_monitor_task(db, t_avail.id, f_avail, manual=True, now_fn=lambda: clock[0])
    assert len(r2.added_events) == 1 and r2.added_events[0].kind == "status_changed"
    clock[0] += 60
    r3 = run_monitor_task(db, t_avail.id, f_avail, manual=True, now_fn=lambda: clock[0])
    assert len(r3.added_events) == 1 and "正常" in r3.added_events[0].after_text

    # 2. Page text mode
    text_url = "https://example.com/docs"
    t_text = create_monitor_for_url(
        db, text_url, name="Docs", mode="page_text", authorize_url=True, now_fn=lambda: clock[0]
    )
    f_text = _make_fetcher(
        text_url,
        [
            RawResponse(
                200,
                {"Content-Type": "text/html"},
                b"<title>Docs</title><main><p>Line A</p></main>",
            ),
            RawResponse(
                200,
                {"Content-Type": "text/html"},
                b"<title>Docs</title><main><p>Line A</p><p>Line B</p></main>",
            ),
        ],
        db=db,
    )
    run_monitor_task(db, t_text.id, f_text, manual=True, now_fn=lambda: clock[0])
    clock[0] += 60
    rt2 = run_monitor_task(db, t_text.id, f_text, manual=True, now_fn=lambda: clock[0])
    assert len(rt2.added_events) == 1
    assert rt2.added_events[0].kind == "text_changed"
    assert "Line B" in rt2.added_events[0].after_text

    # 3. Keyword mode
    kw_url = "https://example.com/notes"
    t_kw = create_monitor_for_url(
        db,
        kw_url,
        name="Notes",
        mode="keyword",
        keyword="CVE",
        authorize_url=True,
        now_fn=lambda: clock[0],
    )
    f_kw = _make_fetcher(
        kw_url,
        [
            RawResponse(
                200,
                {"Content-Type": "text/html"},
                b"<title>Notes</title><main><p>All clear</p></main>",
            ),
            RawResponse(
                200,
                {"Content-Type": "text/html"},
                b"<title>Notes</title><main><p>CVE-2026-001 fixed</p></main>",
            ),
        ],
        db=db,
    )
    run_monitor_task(db, t_kw.id, f_kw, manual=True, now_fn=lambda: clock[0])
    clock[0] += 60
    rkw2 = run_monitor_task(db, t_kw.id, f_kw, manual=True, now_fn=lambda: clock[0])
    assert len(rkw2.added_events) == 1
    assert rkw2.added_events[0].kind == "keyword_match"
    assert "CVE-2026-001" in rkw2.added_events[0].after_text

    # 4. Selector mode (ignores changes outside selector)
    sel_url = "https://example.com/pricing"
    t_sel = create_monitor_for_url(
        db,
        sel_url,
        name="Pricing",
        mode="selector",
        config={"selector": "div.card > span.price"},
        authorize_url=True,
        now_fn=lambda: clock[0],
    )
    f_sel = _make_fetcher(
        sel_url,
        [
            RawResponse(
                200,
                {"Content-Type": "text/html"},
                b"<div>banner 1</div><div class='card'><span class='price'>$10</span></div>",
            ),
            RawResponse(
                200,
                {"Content-Type": "text/html"},
                b"<div>banner 2</div><div class='card'><span class='price'>$10</span></div>",
            ),
            RawResponse(
                200,
                {"Content-Type": "text/html"},
                b"<div>banner 2</div><div class='card'><span class='price'>$12</span></div>",
            ),
        ],
        db=db,
    )
    run_monitor_task(db, t_sel.id, f_sel, manual=True, now_fn=lambda: clock[0])
    clock[0] += 60
    rs2 = run_monitor_task(db, t_sel.id, f_sel, manual=True, now_fn=lambda: clock[0])
    assert rs2.added_events == ()
    clock[0] += 60
    rs3 = run_monitor_task(db, t_sel.id, f_sel, manual=True, now_fn=lambda: clock[0])
    assert len(rs3.added_events) == 1
    assert rs3.added_events[0].before_text == "$10"
    assert rs3.added_events[0].after_text == "$12"

    # 5. JSON API mode (ignores unrelated keys)
    api_url = "https://example.com/api/release"
    t_api = create_monitor_for_url(
        db,
        api_url,
        name="Release API",
        mode="json_api",
        config={"json_path": "latest.version"},
        authorize_url=True,
        now_fn=lambda: clock[0],
    )
    f_api = _make_fetcher(
        api_url,
        [
            RawResponse(
                200,
                {"Content-Type": "application/json"},
                json.dumps({"ts": 1, "latest": {"version": "1.0.0"}}).encode(),
            ),
            RawResponse(
                200,
                {"Content-Type": "application/json"},
                json.dumps({"ts": 2, "latest": {"version": "1.0.0"}}).encode(),
            ),
            RawResponse(
                200,
                {"Content-Type": "application/json"},
                json.dumps({"ts": 3, "latest": {"version": "1.1.0"}}).encode(),
            ),
        ],
        db=db,
    )
    run_monitor_task(db, t_api.id, f_api, manual=True, now_fn=lambda: clock[0])
    clock[0] += 60
    ra2 = run_monitor_task(db, t_api.id, f_api, manual=True, now_fn=lambda: clock[0])
    assert ra2.added_events == ()
    clock[0] += 60
    ra3 = run_monitor_task(db, t_api.id, f_api, manual=True, now_fn=lambda: clock[0])
    assert len(ra3.added_events) == 1
    assert ra3.added_events[0].before_text == "1.0.0"
    assert ra3.added_events[0].after_text == "1.1.0"

    # 6. RSS mode
    rss_url = "https://example.com/feed.xml"
    t_rss = create_monitor_for_url(
        db, rss_url, name="Feed", mode="rss", authorize_url=True, now_fn=lambda: clock[0]
    )
    rss_v1 = (
        b"<?xml version='1.0' encoding='utf-8'?><rss version='2.0'><channel>"
        b"<item><guid>g1</guid><title>Post 1</title><link>https://example.com/p1</link>"
        b"<description>First</description></item></channel></rss>"
    )
    rss_v2 = (
        b"<?xml version='1.0' encoding='utf-8'?><rss version='2.0'><channel>"
        b"<item><guid>g2</guid><title>Post 2</title><link>https://example.com/p2</link>"
        b"<description>Second</description></item>"
        b"<item><guid>g1</guid><title>Post 1</title><link>https://example.com/p1</link>"
        b"<description>First</description></item></channel></rss>"
    )
    f_rss = _make_fetcher(
        rss_url,
        [
            RawResponse(200, {"Content-Type": "application/rss+xml"}, rss_v1),
            RawResponse(200, {"Content-Type": "application/rss+xml"}, rss_v2),
        ],
        db=db,
    )
    run_monitor_task(db, t_rss.id, f_rss, manual=True, now_fn=lambda: clock[0])
    clock[0] += 60
    rr2 = run_monitor_task(db, t_rss.id, f_rss, manual=True, now_fn=lambda: clock[0])
    assert len(rr2.added_events) == 1
    assert rr2.added_events[0].kind == "rss_item"
    assert rr2.added_events[0].title == "Post 2"
    assert len(list_monitor_runs(db, t_rss.id)) == 2
    assert len(list_monitor_events(db, task_id=t_rss.id)) == 1


def test_extractors_security_bounds() -> None:
    with pytest.raises(ContentError) as exc_xml:
        extract_rss_entries(
            b"<!DOCTYPE foo [<!ENTITY xxe SYSTEM 'file:///etc/passwd'>]><rss/>",
            "application/xml",
            "https://example.com/feed.xml",
        )
    assert exc_xml.value.code == "unsafe_xml"

    # Non-ASCII encoding (UTF-16) must not bypass DOCTYPE/ENTITY rejection.
    utf16_xxe = "<!DOCTYPE foo [<!ENTITY xxe 'boom'>]><rss/>".encode("utf-16")
    with pytest.raises(ContentError) as exc_utf16:
        extract_rss_entries(
            utf16_xxe,
            "application/xml; charset=utf-16",
            "https://example.com/feed.xml",
        )
    assert exc_utf16.value.code == "unsafe_xml"

    # Deeply nested JSON must fail cleanly with content_too_large, never RecursionError.
    deep_json = (b"[" * 1500) + b"1" + (b"]" * 1500)
    with pytest.raises(ContentError) as exc_json:
        extract_json_value(deep_json, "application/json", "")
    assert exc_json.value.code == "content_too_large"

    # Deeply nested XML must fail cleanly with content_too_large.
    deep_xml = (b"<a>" * 300) + b"x" + (b"</a>" * 300)
    with pytest.raises(ContentError) as exc_deep_xml:
        extract_rss_entries(deep_xml, "application/xml", "https://example.com/feed.xml")
    assert exc_deep_xml.value.code == "content_too_large"

    with pytest.raises(ContentError) as exc_sel:
        extract_selector_text(b"<p>hi</p>", "text/html", "div >> span")
    assert exc_sel.value.code == "selector_invalid"

    # Selector chain length > 16 must be rejected; 15-step descendant on deep DOM must be fast.
    too_long_sel = " ".join(["div"] * 17)
    with pytest.raises(ContentError) as exc_long:
        extract_selector_text(b"<div>ok</div>", "text/html", too_long_sel)
    assert exc_long.value.code == "selector_invalid"

    deep_html = (b"<div>" * 120) + b"<span>target</span>" + (b"</div>" * 120)
    sel_15 = " ".join(["div"] * 14 + ["span"])
    t0 = time.monotonic()
    matched, _ = extract_selector_text(deep_html, "text/html", sel_15)
    assert matched == "target"
    assert (time.monotonic() - t0) < 1.0

    val, _ = extract_json_value(b'{"items":[{"id":42}]}', "application/json", "items[0].id")
    assert val == "42"


def test_r3_regressions_304_expected_status_reversion_and_max_retries(tmp_path: Path) -> None:
    db = _make_v4_db(tmp_path)
    clock = [1_700_000_000]

    # 1. Unexpected HTTP 304 in json_api mode must record graceful error, not crash.
    u304 = "https://example.com/api/v304"
    t304 = create_monitor_for_url(
        db, u304, name="API 304", mode="json_api", authorize_url=True, now_fn=lambda: clock[0]
    )
    f304 = _make_fetcher(u304, [RawResponse(304, {}, b"")], db=db)
    out304 = run_monitor_task(db, t304.id, f304, manual=True, now_fn=lambda: clock[0])
    assert out304.error == "unexpected_not_modified"

    # 2. Availability mode with expected_status=204 treats HTTP 204 as up.
    u204 = "https://example.com/ping"
    t204 = create_monitor_for_url(
        db,
        u204,
        name="Ping 204",
        mode="availability",
        config={"expected_status": 204},
        authorize_url=True,
        now_fn=lambda: clock[0],
    )
    f204 = _make_fetcher(u204, [RawResponse(204, {}, b"")], db=db)
    out204 = run_monitor_task(db, t204.id, f204, manual=True, now_fn=lambda: clock[0])
    assert out204.error is None
    assert out204.baseline_initialized is True

    # 3. State reversion (1.0 -> 2.0 -> 1.0 -> 2.0) emits an event on every real change.
    urev = "https://example.com/api/ver"
    trev = create_monitor_for_url(
        db,
        urev,
        name="Ver",
        mode="json_api",
        config={"json_path": "v"},
        authorize_url=True,
        now_fn=lambda: clock[0],
    )
    frev = _make_fetcher(
        urev,
        [
            RawResponse(200, {"Content-Type": "application/json"}, b'{"v":"1.0"}'),
            RawResponse(200, {"Content-Type": "application/json"}, b'{"v":"2.0"}'),
            RawResponse(200, {"Content-Type": "application/json"}, b'{"v":"1.0"}'),
            RawResponse(200, {"Content-Type": "application/json"}, b'{"v":"2.0"}'),
        ],
        db=db,
    )
    run_monitor_task(db, trev.id, frev, manual=True, now_fn=lambda: clock[0])
    clock[0] += 60
    r_a = run_monitor_task(db, trev.id, frev, manual=True, now_fn=lambda: clock[0])
    clock[0] += 60
    r_b = run_monitor_task(db, trev.id, frev, manual=True, now_fn=lambda: clock[0])
    clock[0] += 60
    r_c = run_monitor_task(db, trev.id, frev, manual=True, now_fn=lambda: clock[0])
    assert len(r_a.added_events) == 1
    assert len(r_b.added_events) == 1
    assert len(r_c.added_events) == 1

    # 4. max_retries=2 auto-pauses task on 2nd consecutive failure.
    ufail = "https://example.com/api/fail"
    tfail = create_monitor_for_url(
        db,
        ufail,
        name="FailCap",
        mode="json_api",
        max_retries=2,
        authorize_url=True,
        now_fn=lambda: clock[0],
    )
    ffail = _make_fetcher(
        ufail,
        [RawResponse(500, {}, b"err"), RawResponse(500, {}, b"err")],
        db=db,
    )
    f1 = run_monitor_task(db, tfail.id, ffail, manual=True, now_fn=lambda: clock[0])
    assert f1.task is not None and f1.task.paused is False and f1.task.failures == 1
    clock[0] += 300
    f2 = run_monitor_task(db, tfail.id, ffail, manual=True, now_fn=lambda: clock[0])
    assert f2.task is not None and f2.task.paused is True and f2.task.failures == 2


def test_desktop_tauri_origin_cors_allowed_while_foreign_origin_blocked(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "cors-v3", settings=Settings(insights_enabled=False))
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        # Preflight from packaged Tauri desktop origin succeeds with CORS headers.
        preflight = client.options("/api/resources", headers={"Origin": "http://tauri.localhost"})
        assert preflight.status_code == 204
        assert preflight.headers.get("access-control-allow-origin") == "http://tauri.localhost"

        # Write request from Tauri desktop origin succeeds with CORS header.
        created = client.post(
            "/api/resources",
            json={"url": "https://example.com/desktop", "title": "Desktop"},
            headers={"Origin": "http://tauri.localhost"},
        )
        assert created.status_code == 201
        assert created.headers.get("access-control-allow-origin") == "http://tauri.localhost"

        # Foreign origin is still strictly refused on writes with 403.
        evil = client.post(
            "/api/resources",
            json={"url": "https://example.com/evil", "title": "Evil"},
            headers={"Origin": "https://evil.example"},
        )
        assert evil.status_code == 403
        assert evil.json()["detail"]["code"] == "invalid_origin"
