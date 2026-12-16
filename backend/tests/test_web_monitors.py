"""R3 tests for persistent continuous monitoring: baseline, diff, dedup, pause, late, backoff."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.db import Database
from app.errors import ApiError
from app.services.web.fetcher import PinnedRequest, RawResponse, SafeFetcher
from app.services.web.monitors import (
    list_monitor_events,
    list_monitor_runs,
    list_monitor_tasks,
    pause_monitor_task,
    resume_monitor_task,
    run_due_monitors,
    run_monitor_task,
    upsert_monitor_task,
)
from app.settings import Settings

URL = "https://example.com/releases"
PUBLIC_IP = "93.184.216.34"

HTML_V1 = (
    b"<title>Releases</title><main>"
    b"<a href='/releases/v1'>Release v1</a>"
    b"<a href='/releases/v2'>Release v2</a>"
    b"</main>"
)
HTML_V1_REORDERED = (
    b"<title>Releases</title><main>"
    b"<a href='/releases/v2'>Release v2</a>"
    b"<a href='/releases/v1'>Release v1</a>"
    b"</main>"
)
HTML_V2_ADDED = (
    b"<title>Releases</title><main>"
    b"<a href='/releases/v3'>Release v3 security</a>"
    b"<a href='/releases/v2'>Release v2</a>"
    b"<a href='/releases/v1'>Release v1</a>"
    b"<a href='/releases/draft'>Draft note</a>"
    b"</main>"
)
HTML_EMPTY_LINKS = b"<title>Releases</title><main><p>Temporarily empty list</p></main>"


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
                (URL, URL, "Releases", now, now),
            ).lastrowid
        )
    return db, res_id


def _make_fetcher(bodies: list[RawResponse]) -> SafeFetcher:
    queue = list(bodies)
    return SafeFetcher(
        allowed_urls=[URL],
        resolver=lambda _h, _p: [PUBLIC_IP],
        transport=lambda _req: queue.pop(0),
    )


def test_baseline_reorder_new_item_keyword_and_unique_dedup(tmp_path: Path) -> None:
    db, res_id = _make_v4_db(tmp_path)
    clock = [1_700_000_000]
    task = upsert_monitor_task(
        db, res_id, keyword="security", interval_seconds=120, now_fn=lambda: clock[0]
    )
    assert task.baseline_id is None

    fetcher = _make_fetcher(
        [
            RawResponse(200, {"Content-Type": "text/html"}, HTML_V1),
            RawResponse(200, {"Content-Type": "text/html"}, HTML_V1_REORDERED),
            RawResponse(200, {"Content-Type": "text/html"}, HTML_V2_ADDED),
            # Roll back to V1 then reappear V2_ADDED: UNIQUE(task_id, url) prevents duplicate event.
            RawResponse(200, {"Content-Type": "text/html"}, HTML_V1),
            RawResponse(200, {"Content-Type": "text/html"}, HTML_V2_ADDED),
        ]
    )

    # 1. First run builds baseline only, zero events.
    r1 = run_monitor_task(db, task.id, fetcher, manual=True, now_fn=lambda: clock[0])
    assert r1.baseline_initialized
    assert r1.added_events == ()
    assert r1.task is not None and r1.task.baseline_id is not None

    # 2. Reordering existing items produces zero events.
    clock[0] += 120
    r2 = run_monitor_task(db, task.id, fetcher, manual=True, now_fn=lambda: clock[0])
    assert not r2.baseline_initialized
    assert r2.added_events == ()

    # 3. V2 adds '/releases/v3' (matches keyword 'security') and '/releases/draft' (filtered out).
    clock[0] += 120
    r3 = run_monitor_task(db, task.id, fetcher, manual=True, now_fn=lambda: clock[0])
    assert len(r3.added_events) == 1
    assert r3.added_events[0].url == "https://example.com/releases/v3"
    assert r3.added_events[0].title == "Release v3 security"

    # 4. Disappear then reappear does not emit duplicate event due to UNIQUE(task_id, url).
    clock[0] += 120
    run_monitor_task(db, task.id, fetcher, manual=True, now_fn=lambda: clock[0])
    clock[0] += 120
    r5 = run_monitor_task(db, task.id, fetcher, manual=True, now_fn=lambda: clock[0])
    assert r5.added_events == ()

    events = list_monitor_events(db, task_id=task.id)
    assert len(events) == 1
    assert len(list_monitor_runs(db, task.id)) == 5


def test_empty_result_preserves_existing_baseline(tmp_path: Path) -> None:
    db, res_id = _make_v4_db(tmp_path)
    clock = [1_700_000_000]
    task = upsert_monitor_task(db, res_id, interval_seconds=60, now_fn=lambda: clock[0])
    fetcher = _make_fetcher(
        [
            RawResponse(200, {"Content-Type": "text/html"}, HTML_V1),
            RawResponse(200, {"Content-Type": "text/html"}, HTML_EMPTY_LINKS),
            RawResponse(200, {"Content-Type": "text/html"}, HTML_V1),
        ]
    )

    r1 = run_monitor_task(db, task.id, fetcher, manual=True, now_fn=lambda: clock[0])
    baseline_id = r1.task.baseline_id if r1.task else None
    assert baseline_id is not None

    clock[0] += 60
    r2 = run_monitor_task(db, task.id, fetcher, manual=True, now_fn=lambda: clock[0])
    assert r2.empty_preserved_baseline
    assert r2.task is not None and r2.task.baseline_id == baseline_id

    # When V1 returns, existing v1/v2 links must NOT fire as new events.
    clock[0] += 60
    r3 = run_monitor_task(db, task.id, fetcher, manual=True, now_fn=lambda: clock[0])
    assert r3.added_events == ()


def test_pause_resume_and_late_response_discard(tmp_path: Path) -> None:
    db, res_id = _make_v4_db(tmp_path)
    clock = [1_700_000_000]
    task = upsert_monitor_task(db, res_id, interval_seconds=60, now_fn=lambda: clock[0])

    # Pause blocks manual run and skips scheduled run.
    paused = pause_monitor_task(db, task.id)
    assert paused.paused and paused.generation == 1
    fetcher_noop = _make_fetcher([])
    with pytest.raises(ApiError) as exc:
        run_monitor_task(db, task.id, fetcher_noop, manual=True, now_fn=lambda: clock[0])
    assert exc.value.code == "monitor_paused"
    assert run_due_monitors(db, fetcher_noop, now_fn=lambda: clock[0]) == []

    # Resume re-enables execution.
    resumed = resume_monitor_task(db, task.id, now_fn=lambda: clock[0])
    assert not resumed.paused

    # Pause mid-flight causes late response to be discarded without writing baseline or runs.
    def pausing_transport(_req: PinnedRequest) -> RawResponse:
        pause_monitor_task(db, task.id)
        return RawResponse(200, {"Content-Type": "text/html"}, HTML_V1)

    late_fetcher = SafeFetcher(
        allowed_urls=[URL],
        resolver=lambda _h, _p: [PUBLIC_IP],
        transport=pausing_transport,
    )
    outcome = run_monitor_task(db, task.id, late_fetcher, manual=True, now_fn=lambda: clock[0])
    assert outcome.stale_discarded
    assert list_monitor_runs(db, task.id) == []
    assert outcome.task is not None and outcome.task.baseline_id is None
    with db.read_snapshot() as conn:
        assert conn.execute("SELECT COUNT(*) FROM page_snapshots").fetchone()[0] == 0


def test_failure_backoff_and_recovery_and_restart_coalescing(tmp_path: Path) -> None:
    db, res_id = _make_v4_db(tmp_path)
    clock = [1_700_000_000]
    task = upsert_monitor_task(db, res_id, interval_seconds=100, now_fn=lambda: clock[0])

    fetcher = _make_fetcher(
        [
            RawResponse(200, {"Content-Type": "text/html"}, HTML_V1),
            RawResponse(503, {}),
            RawResponse(503, {}),
            RawResponse(200, {"Content-Type": "text/html"}, HTML_V2_ADDED),
        ]
    )

    # Initial baseline.
    r1 = run_monitor_task(db, task.id, fetcher, now_fn=lambda: clock[0])
    assert r1.task is not None and r1.task.next_run == 1_700_000_100

    # Failure 1: backoff = 100 * 2 = 200s.
    clock[0] = 1_700_000_100
    f1 = run_monitor_task(db, task.id, fetcher, now_fn=lambda: clock[0])
    assert f1.error == "http_error"
    assert f1.task is not None and f1.task.failures == 1
    assert f1.task.next_run == 1_700_000_300

    # Failure 2: backoff = 100 * 4 = 400s.
    clock[0] = 1_700_000_300
    f2 = run_monitor_task(db, task.id, fetcher, now_fn=lambda: clock[0])
    assert f2.task is not None and f2.task.failures == 2
    assert f2.task.next_run == 1_700_000_700

    # Simulate process restart long after due time (missed many intervals):
    # reopening DB and running due monitors coalesces into ONE run and recovers cleanly.
    reopened = Database(db.path, db.settings)
    reopened.init_schema()
    clock[0] = 1_700_010_000
    outcomes = run_due_monitors(reopened, fetcher, now_fn=lambda: clock[0])
    assert len(outcomes) == 1
    rec = outcomes[0]
    assert rec.error is None
    assert rec.task is not None
    assert rec.task.failures == 0 and rec.task.last_error is None
    assert rec.task.next_run == 1_700_010_100
    assert len(rec.added_events) == 2  # v3 + draft (no keyword filter)

    # Immediately running due monitors again does nothing (coalesced).
    assert run_due_monitors(reopened, fetcher, now_fn=lambda: clock[0]) == []
    assert len(list_monitor_tasks(reopened)) == 1


def test_rejects_short_interval_and_v3_db(tmp_path: Path) -> None:
    db, res_id = _make_v4_db(tmp_path)
    with pytest.raises(ApiError) as exc:
        upsert_monitor_task(db, res_id, interval_seconds=30)
    assert exc.value.code == "invalid_interval"

    v3_settings = Settings(data_dir=tmp_path / "v3", insights_enabled=False)
    v3_db = Database(v3_settings.data_dir / "bookmarkflow.db", v3_settings)
    v3_db.init_schema()
    with pytest.raises(ApiError) as exc_v3:
        list_monitor_tasks(v3_db)
    assert exc_v3.value.code == "insights_disabled"


def test_first_run_empty_links_does_not_create_empty_baseline(tmp_path: Path) -> None:
    db, res_id = _make_v4_db(tmp_path)
    clock = [1_700_000_000]
    task = upsert_monitor_task(db, res_id, interval_seconds=60, now_fn=lambda: clock[0])
    fetcher = _make_fetcher(
        [
            RawResponse(200, {"Content-Type": "text/html"}, HTML_EMPTY_LINKS),
            RawResponse(200, {"Content-Type": "text/html"}, HTML_V1),
        ]
    )

    r1 = run_monitor_task(db, task.id, fetcher, manual=True, now_fn=lambda: clock[0])
    assert r1.empty_preserved_baseline
    assert not r1.baseline_initialized
    assert r1.task is not None and r1.task.baseline_id is None

    # Next non-empty fetch initializes baseline cleanly with zero false-positive events.
    clock[0] += 60
    r2 = run_monitor_task(db, task.id, fetcher, manual=True, now_fn=lambda: clock[0])
    assert r2.baseline_initialized
    assert r2.added_events == ()
    assert r2.task is not None and r2.task.baseline_id is not None


def test_concurrent_runs_discard_older_stale_result(tmp_path: Path) -> None:
    import threading

    db, res_id = _make_v4_db(tmp_path)
    clock = [1_700_000_000]
    task = upsert_monitor_task(db, res_id, interval_seconds=60, now_fn=lambda: clock[0])

    first_started = threading.Event()
    release_first = threading.Event()
    call_count = [0]

    def transport(_req: PinnedRequest) -> RawResponse:
        call_count[0] += 1
        if call_count[0] == 1:
            first_started.set()
            release_first.wait(timeout=2.0)
            return RawResponse(200, {"Content-Type": "text/html"}, HTML_V1)
        return RawResponse(200, {"Content-Type": "text/html"}, HTML_V2_ADDED)

    fetcher = SafeFetcher(
        allowed_urls=[URL],
        max_concurrency=2,
        resolver=lambda _h, _p: [PUBLIC_IP],
        transport=transport,
    )
    first_outcomes = []

    def run_first() -> None:
        first_outcomes.append(
            run_monitor_task(db, task.id, fetcher, manual=True, now_fn=lambda: clock[0])
        )

    t = threading.Thread(target=run_first)
    t.start()
    try:
        assert first_started.wait(timeout=1.0)
        # Second run claims a newer generation and completes first.
        second = run_monitor_task(db, task.id, fetcher, manual=False, now_fn=lambda: clock[0])
        assert second.baseline_initialized
        assert not second.stale_discarded
        newer_baseline = second.task.baseline_id if second.task else None
        assert newer_baseline is not None
    finally:
        release_first.set()
        t.join(timeout=2.0)

    assert len(first_outcomes) == 1
    assert first_outcomes[0].stale_discarded
    # Newer baseline was preserved; only the second run is recorded.
    assert len(list_monitor_runs(db, task.id)) == 1
    tasks = list_monitor_tasks(db)
    assert len(tasks) == 1 and tasks[0].baseline_id == newer_baseline


def test_midflight_url_change_revokes_task_and_discards_late_result(tmp_path: Path) -> None:
    db, res_id = _make_v4_db(tmp_path)
    clock = [1_700_000_000]
    task = upsert_monitor_task(db, res_id, interval_seconds=60, now_fn=lambda: clock[0])

    def mutating_transport(_req: PinnedRequest) -> RawResponse:
        with db.transaction() as conn:
            conn.execute(
                "UPDATE resources SET url = ?, url_norm = ? WHERE id = ?",
                ("https://example.com/moved", "https://example.com/moved", res_id),
            )
        return RawResponse(200, {"Content-Type": "text/html"}, HTML_V1)

    fetcher = SafeFetcher(
        allowed_urls=[URL],
        resolver=lambda _h, _p: [PUBLIC_IP],
        transport=mutating_transport,
    )
    outcome = run_monitor_task(db, task.id, fetcher, manual=True, now_fn=lambda: clock[0])
    assert outcome.stale_discarded
    assert list_monitor_tasks(db) == []
    with pytest.raises(ApiError) as exc:
        resume_monitor_task(db, task.id)
    assert exc.value.code == "monitor_not_found"
