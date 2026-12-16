"""Persistent continuous monitoring: baseline, stable-key diff, backoff, and runner."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from app.db import INSIGHTS_SCHEMA_VERSION, Database
from app.errors import ApiError
from app.services.web.content import ContentError, PageLink, normalize_public_https_url
from app.services.web.fetcher import SafeFetcher
from app.services.web.pages import fetch_resource_page

MIN_INTERVAL_SECONDS = 60
MAX_BACKOFF_SECONDS = 86_400


@dataclass(frozen=True, slots=True)
class MonitorTaskView:
    id: int
    target_id: int
    resource_id: int
    url: str
    keyword: str
    interval_seconds: int
    paused: bool
    generation: int
    next_run: int
    baseline_id: int | None
    failures: int
    last_error: str | None
    last_run: int | None


@dataclass(frozen=True, slots=True)
class MonitorEventView:
    id: int
    task_id: int
    snapshot_id: int
    created_at: int
    title: str
    url: str


@dataclass(frozen=True, slots=True)
class MonitorRunView:
    id: int
    task_id: int
    checked_at: int
    snapshot_id: int | None
    error: str | None
    added: int


@dataclass(frozen=True, slots=True)
class MonitorRunOutcome:
    task: MonitorTaskView | None
    added_events: tuple[MonitorEventView, ...]
    baseline_initialized: bool
    empty_preserved_baseline: bool
    stale_discarded: bool
    skipped_paused: bool
    error: str | None


def _require_v4(db: Database) -> None:
    if db.schema_version != INSIGHTS_SCHEMA_VERSION:
        raise ApiError(409, "insights_disabled", "当前未启用隔离竞赛模式（第 4 版库）")


def _row_to_task(row: sqlite3.Row) -> MonitorTaskView:
    return MonitorTaskView(
        id=int(row["id"]),
        target_id=int(row["target_id"]),
        resource_id=int(row["resource_id"]),
        url=str(row["url"]),
        keyword=str(row["keyword"]),
        interval_seconds=int(row["interval_seconds"]),
        paused=bool(row["paused"]),
        generation=int(row["generation"]),
        next_run=int(row["next_run"]),
        baseline_id=int(row["baseline_id"]) if row["baseline_id"] is not None else None,
        failures=int(row["failures"]),
        last_error=row["last_error"],
        last_run=int(row["last_run"]) if row["last_run"] is not None else None,
    )


def _load_active_task(conn: sqlite3.Connection, task_id: int) -> MonitorTaskView | None:
    row = conn.execute(
        """
        SELECT m.id, m.target_id, t.resource_id, t.url, m.keyword, m.interval_seconds,
               m.paused, m.generation, m.next_run, m.baseline_id, m.failures,
               m.last_error, m.last_run
        FROM monitor_tasks m
        JOIN page_targets t ON t.id = m.target_id
        JOIN resources r ON r.id = t.resource_id AND r.url = t.url
        WHERE m.id = ?
        """,
        (task_id,),
    ).fetchone()
    return _row_to_task(row) if row is not None else None


def _load_snapshot_links(
    conn: sqlite3.Connection, snapshot_id: int, target_id: int
) -> list[PageLink]:
    row = conn.execute(
        "SELECT links FROM page_snapshots WHERE id = ? AND target_id = ?",
        (snapshot_id, target_id),
    ).fetchone()
    if row is None:
        return []
    raw = json.loads(row["links"])
    return [PageLink(text=str(item["text"]), url=str(item["url"])) for item in raw]


def _matches_keyword(link: PageLink, keyword: str) -> bool:
    needle = keyword.strip().lower()
    if not needle:
        return True
    return needle in link.text.lower() or needle in link.url.lower()


def _compute_backoff(interval_seconds: int, failures: int) -> int:
    factor = 2 ** min(max(1, failures), 6)
    return min(interval_seconds * factor, MAX_BACKOFF_SECONDS)


def upsert_monitor_task(
    db: Database,
    resource_id: int,
    *,
    keyword: str = "",
    interval_seconds: int = 300,
    now_fn: Callable[[], int] | None = None,
) -> MonitorTaskView:
    """Create or update a persistent monitor task bound to an active resource."""
    _require_v4(db)
    if interval_seconds < MIN_INTERVAL_SECONDS:
        raise ApiError(
            400, "invalid_interval", f"监控间隔不能小于 {MIN_INTERVAL_SECONDS} 秒"
        )
    clock = now_fn or (lambda: int(time.time()))
    now = int(clock())
    clean_keyword = keyword.strip()

    with db.transaction() as conn:
        res_row = conn.execute(
            "SELECT id, url FROM resources WHERE id = ?", (resource_id,)
        ).fetchone()
        if res_row is None:
            raise ApiError(404, "resource_not_found", f"资源 {resource_id} 不存在")
        raw_url = str(res_row["url"])
        try:
            normalized = normalize_public_https_url(raw_url, check_length=True)
        except ContentError as exc:
            raise ApiError(400, exc.code, exc.message) from None
        if normalized is None:
            raise ApiError(400, "invalid_url", "该资源地址不是合法的公开 HTTPS 地址，不能创建监控")

        target = conn.execute(
            "SELECT id FROM page_targets WHERE resource_id = ? AND url = ?",
            (resource_id, raw_url),
        ).fetchone()
        if target is None:
            cur = conn.execute(
                "INSERT INTO page_targets (resource_id, url) VALUES (?, ?)",
                (resource_id, raw_url),
            )
            target_id = int(cur.lastrowid)
        else:
            target_id = int(target["id"])

        existing = conn.execute(
            "SELECT id FROM monitor_tasks WHERE target_id = ?", (target_id,)
        ).fetchone()
        if existing is None:
            cur = conn.execute(
                """
                INSERT INTO monitor_tasks
                    (target_id, keyword, interval_seconds, paused, generation, next_run)
                VALUES (?, ?, ?, 0, 0, ?)
                """,
                (target_id, clean_keyword, int(interval_seconds), now),
            )
            task_id = int(cur.lastrowid)
        else:
            task_id = int(existing["id"])
            conn.execute(
                """
                UPDATE monitor_tasks
                SET keyword = ?, interval_seconds = ?, next_run = MIN(next_run, ?)
                WHERE id = ?
                """,
                (clean_keyword, int(interval_seconds), now + int(interval_seconds), task_id),
            )

        view = _load_active_task(conn, task_id)
        assert view is not None
        return view


def pause_monitor_task(db: Database, task_id: int) -> MonitorTaskView:
    """Pause a monitor task and bump both task generation and target request_seq."""
    _require_v4(db)
    with db.transaction() as conn:
        existing = _load_active_task(conn, task_id)
        if existing is None:
            raise ApiError(404, "monitor_not_found", f"监控任务 {task_id} 不存在或已失效")
        conn.execute(
            "UPDATE monitor_tasks SET paused = 1, generation = generation + 1 WHERE id = ?",
            (task_id,),
        )
        conn.execute(
            "UPDATE page_targets SET request_seq = request_seq + 1 WHERE id = ?",
            (existing.target_id,),
        )
        updated = _load_active_task(conn, task_id)
        assert updated is not None
        return updated


def resume_monitor_task(
    db: Database,
    task_id: int,
    *,
    now_fn: Callable[[], int] | None = None,
) -> MonitorTaskView:
    """Resume a paused monitor task bound to an active resource and schedule it immediately."""
    _require_v4(db)
    clock = now_fn or (lambda: int(time.time()))
    now = int(clock())
    with db.transaction() as conn:
        existing = _load_active_task(conn, task_id)
        if existing is None:
            raise ApiError(404, "monitor_not_found", f"监控任务 {task_id} 不存在或已失效")
        conn.execute(
            """
            UPDATE monitor_tasks
            SET paused = 0, next_run = ?, failures = 0, last_error = NULL
            WHERE id = ?
            """,
            (now, task_id),
        )
        updated = _load_active_task(conn, task_id)
        assert updated is not None
        return updated


def get_monitor_task(db: Database, task_id: int) -> MonitorTaskView | None:
    _require_v4(db)
    with db.read_snapshot() as conn:
        return _load_active_task(conn, task_id)


def list_monitor_tasks(
    db: Database, *, limit: int = 100, offset: int = 0
) -> list[MonitorTaskView]:
    _require_v4(db)
    with db.read_snapshot() as conn:
        rows = conn.execute(
            """
            SELECT m.id, m.target_id, t.resource_id, t.url, m.keyword, m.interval_seconds,
                   m.paused, m.generation, m.next_run, m.baseline_id, m.failures,
                   m.last_error, m.last_run
            FROM monitor_tasks m
            JOIN page_targets t ON t.id = m.target_id
            JOIN resources r ON r.id = t.resource_id AND r.url = t.url
            ORDER BY m.id ASC
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        ).fetchall()
        return [_row_to_task(row) for row in rows]


def list_monitor_events(
    db: Database, *, task_id: int | None = None, limit: int = 100, offset: int = 0
) -> list[MonitorEventView]:
    _require_v4(db)
    with db.read_snapshot() as conn:
        if task_id is not None:
            rows = conn.execute(
                """
                SELECT e.id, e.task_id, e.snapshot_id, e.created_at, e.title, e.url
                FROM monitor_events e
                JOIN monitor_tasks m ON m.id = e.task_id
                JOIN page_targets t ON t.id = m.target_id
                JOIN resources r ON r.id = t.resource_id AND r.url = t.url
                WHERE e.task_id = ?
                ORDER BY e.id DESC
                LIMIT ? OFFSET ?
                """,
                (task_id, limit, offset),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT e.id, e.task_id, e.snapshot_id, e.created_at, e.title, e.url
                FROM monitor_events e
                JOIN monitor_tasks m ON m.id = e.task_id
                JOIN page_targets t ON t.id = m.target_id
                JOIN resources r ON r.id = t.resource_id AND r.url = t.url
                ORDER BY e.id DESC
                LIMIT ? OFFSET ?
                """,
                (limit, offset),
            ).fetchall()
        return [
            MonitorEventView(
                id=int(row["id"]),
                task_id=int(row["task_id"]),
                snapshot_id=int(row["snapshot_id"]),
                created_at=int(row["created_at"]),
                title=str(row["title"]),
                url=str(row["url"]),
            )
            for row in rows
        ]


def list_monitor_runs(
    db: Database, task_id: int, *, limit: int = 50
) -> list[MonitorRunView]:
    _require_v4(db)
    with db.read_snapshot() as conn:
        rows = conn.execute(
            """
            SELECT r.id, r.task_id, r.checked_at, r.snapshot_id, r.error, r.added
            FROM monitor_runs r
            JOIN monitor_tasks m ON m.id = r.task_id
            JOIN page_targets t ON t.id = m.target_id
            JOIN resources res ON res.id = t.resource_id AND res.url = t.url
            WHERE r.task_id = ?
            ORDER BY r.id DESC
            LIMIT ?
            """,
            (task_id, limit),
        ).fetchall()
        return [
            MonitorRunView(
                id=int(row["id"]),
                task_id=int(row["task_id"]),
                checked_at=int(row["checked_at"]),
                snapshot_id=int(row["snapshot_id"]) if row["snapshot_id"] is not None else None,
                error=row["error"],
                added=int(row["added"]),
            )
            for row in rows
        ]


def run_monitor_task(
    db: Database,
    task_id: int,
    fetcher: SafeFetcher,
    *,
    manual: bool = False,
    now_fn: Callable[[], int] | None = None,
) -> MonitorRunOutcome:
    """Single execution function used by both immediate checks and scheduled runs.

    Fetches outside transactions, re-verifies generation/pause/binding in a short write
    transaction, initializes baseline on first run without emitting events, detects new
    items by stable URL key (ignoring reorder), preserves baseline on empty results, and
    applies exponential backoff on failures.
    """
    _require_v4(db)
    clock = now_fn or (lambda: int(time.time()))

    # Phase 1: short write transaction to verify active binding and claim a monotonic generation.
    with db.transaction() as conn:
        task = _load_active_task(conn, task_id)
        if task is None:
            raise ApiError(404, "monitor_not_found", f"监控任务 {task_id} 不存在或已失效")
        if task.paused:
            if manual:
                raise ApiError(409, "monitor_paused", "监控任务已暂停，请先恢复后再检查")
            return MonitorRunOutcome(
                task=task,
                added_events=(),
                baseline_initialized=False,
                empty_preserved_baseline=False,
                stale_discarded=False,
                skipped_paused=True,
                error=None,
            )
        claimed_generation = task.generation + 1
        conn.execute(
            "UPDATE monitor_tasks SET generation = ? WHERE id = ?",
            (claimed_generation, task_id),
        )
        resource_id = task.resource_id
        target_id = task.target_id

    expected_generation = claimed_generation

    # Phase 2: execute page fetch and offline parsing outside any monitor transaction.
    fetch_api_error: ApiError | None = None
    fetch_outcome = None
    try:
        fetch_outcome = fetch_resource_page(
            db, resource_id, fetcher, force=True, now_fn=clock
        )
    except ApiError as exc:
        if manual and exc.code in ("network_disabled", "url_not_allowed", "concurrency_limited"):
            raise
        fetch_api_error = exc

    finish_now = int(clock())

    # Phase 3: short transaction to re-verify generation/pause/binding and commit atomically.
    with db.transaction() as conn:
        current = _load_active_task(conn, task_id)
        if (
            current is None
            or current.paused
            or current.generation != expected_generation
            or current.resource_id != resource_id
            or current.target_id != target_id
            or (fetch_outcome is not None and fetch_outcome.stale_discarded)
        ):
            return MonitorRunOutcome(
                task=current,
                added_events=(),
                baseline_initialized=False,
                empty_preserved_baseline=False,
                stale_discarded=True,
                skipped_paused=False,
                error="stale_result_discarded",
            )

        # Handle fetch/parse failure with exponential backoff; preserve existing baseline.
        error_code: str | None = None
        retry_at: int | None = None
        if fetch_api_error is not None:
            error_code = fetch_api_error.code
        elif fetch_outcome is not None and fetch_outcome.status.error is not None:
            error_code = fetch_outcome.status.error
            retry_at = fetch_outcome.status.retry_at

        if error_code is not None:
            new_failures = current.failures + 1
            backoff = _compute_backoff(current.interval_seconds, new_failures)
            next_run = finish_now + backoff
            if retry_at is not None and retry_at > next_run:
                next_run = retry_at
            conn.execute(
                """
                UPDATE monitor_tasks
                SET failures = ?, last_error = ?, last_run = ?, next_run = ?
                WHERE id = ?
                """,
                (new_failures, error_code, finish_now, next_run, task_id),
            )
            conn.execute(
                """
                INSERT INTO monitor_runs (task_id, checked_at, snapshot_id, error, added)
                VALUES (?, ?, NULL, ?, 0)
                """,
                (task_id, finish_now, error_code),
            )
            updated = _load_active_task(conn, task_id)
            return MonitorRunOutcome(
                task=updated,
                added_events=(),
                baseline_initialized=False,
                empty_preserved_baseline=False,
                stale_discarded=False,
                skipped_paused=False,
                error=error_code,
            )

        assert fetch_outcome is not None and fetch_outcome.status.snapshot is not None
        snap = fetch_outcome.status.snapshot
        current_links = _load_snapshot_links(conn, snap.id, target_id)
        matched_links = [link for link in current_links if _matches_keyword(link, current.keyword)]

        baseline_initialized = False
        empty_preserved_baseline = False
        added_events: list[MonitorEventView] = []
        new_baseline_id = current.baseline_id

        if not current_links:
            # Empty result never establishes an empty baseline or overwrites an existing one.
            empty_preserved_baseline = True
        elif current.baseline_id is None:
            # First non-empty run establishes baseline without emitting events.
            new_baseline_id = snap.id
            baseline_initialized = True
        else:
            baseline_links = _load_snapshot_links(conn, current.baseline_id, target_id)
            baseline_urls = {link.url for link in baseline_links}
            for link in matched_links:
                if link.url in baseline_urls:
                    continue
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO monitor_events
                        (task_id, snapshot_id, created_at, title, url)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (task_id, snap.id, finish_now, link.text or link.url, link.url),
                )
                if cur.rowcount == 1:
                    added_events.append(
                        MonitorEventView(
                            id=int(cur.lastrowid),
                            task_id=task_id,
                            snapshot_id=snap.id,
                            created_at=finish_now,
                            title=link.text or link.url,
                            url=link.url,
                        )
                    )
            new_baseline_id = snap.id

        next_run = finish_now + current.interval_seconds
        conn.execute(
            """
            UPDATE monitor_tasks
            SET baseline_id = ?, failures = 0, last_error = NULL, last_run = ?, next_run = ?
            WHERE id = ?
            """,
            (new_baseline_id, finish_now, next_run, task_id),
        )
        conn.execute(
            """
            INSERT INTO monitor_runs (task_id, checked_at, snapshot_id, error, added)
            VALUES (?, ?, ?, NULL, ?)
            """,
            (task_id, finish_now, snap.id, len(added_events)),
        )
        updated = _load_active_task(conn, task_id)
        return MonitorRunOutcome(
            task=updated,
            added_events=tuple(added_events),
            baseline_initialized=baseline_initialized,
            empty_preserved_baseline=empty_preserved_baseline,
            stale_discarded=False,
            skipped_paused=False,
            error=None,
        )


_DUE_RUNNER_LOCK = threading.Lock()


def run_due_monitors(
    db: Database,
    fetcher: SafeFetcher,
    *,
    now_fn: Callable[[], int] | None = None,
    max_tasks: int = 20,
) -> list[MonitorRunOutcome]:
    """Run all currently due, unpaused, active monitor tasks once (coalescing missed ticks)."""
    _require_v4(db)
    if not _DUE_RUNNER_LOCK.acquire(blocking=False):
        return []
    try:
        clock = now_fn or (lambda: int(time.time()))
        now = int(clock())
        with db.read_snapshot() as conn:
            rows = conn.execute(
                """
                SELECT m.id
                FROM monitor_tasks m
                JOIN page_targets t ON t.id = m.target_id
                JOIN resources r ON r.id = t.resource_id AND r.url = t.url
                WHERE m.paused = 0 AND m.next_run <= ?
                ORDER BY m.next_run ASC, m.id ASC
                LIMIT ?
                """,
                (now, max(1, int(max_tasks))),
            ).fetchall()
        outcomes: list[MonitorRunOutcome] = []
        for row in rows:
            try:
                outcome = run_monitor_task(
                    db, int(row["id"]), fetcher, manual=False, now_fn=clock
                )
                outcomes.append(outcome)
            except ApiError:
                continue
        return outcomes
    finally:
        _DUE_RUNNER_LOCK.release()


class MonitorScheduler:
    """Single-instance background loop that periodically invokes ``run_due_monitors``."""

    def __init__(
        self,
        db: Database,
        fetcher: SafeFetcher,
        *,
        poll_interval_seconds: float = 5.0,
        now_fn: Callable[[], int] | None = None,
    ) -> None:
        self._db = db
        self._fetcher = fetcher
        self._poll_interval = max(0.1, float(poll_interval_seconds))
        self._now_fn = now_fn
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._loop, name="bookmarkflow-monitor-scheduler", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            if not self._thread.is_alive():
                self._thread = None

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                run_due_monitors(self._db, self._fetcher, now_fn=self._now_fn)
            except Exception:
                pass
            self._stop_event.wait(self._poll_interval)
