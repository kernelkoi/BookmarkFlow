"""Single-instance monitor scheduler and due-task runner."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

from app.db import Database
from app.errors import ApiError
from app.services.web.browser import BrowserRenderer
from app.services.web.fetcher import SafeFetcher
from app.services.web.monitor_models import (
    MonitorRunOutcome,
    SchedulerStatusView,
    _require_v4,
)

logger = logging.getLogger(__name__)

_DB_LOCKS_GUARD = threading.Lock()
_DB_DUE_LOCKS: dict[Path, threading.Lock] = {}


def _due_lock_for(db_path: Path) -> threading.Lock:
    resolved = db_path.resolve()
    with _DB_LOCKS_GUARD:
        lock = _DB_DUE_LOCKS.get(resolved)
        if lock is None:
            lock = threading.Lock()
            _DB_DUE_LOCKS[resolved] = lock
        return lock


def run_due_monitors(
    db: Database,
    fetcher: SafeFetcher,
    *,
    now_fn: Callable[[], int] | None = None,
    max_tasks: int = 20,
    renderer: BrowserRenderer | None = None,
) -> list[MonitorRunOutcome]:
    """Run all currently due, unpaused, active monitor tasks once (coalescing missed ticks)."""
    from app.services.web.monitors import run_monitor_task

    _require_v4(db)
    due_lock = _due_lock_for(db.path)
    if not due_lock.acquire(blocking=False):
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
            due_task_id = int(row["id"])
            try:
                outcome = run_monitor_task(
                    db, due_task_id, fetcher, manual=False, now_fn=clock, renderer=renderer
                )
                outcomes.append(outcome)
            except ApiError:
                continue
            except Exception:
                logger.exception("Unexpected error running due monitor task %s", due_task_id)
                continue
        return outcomes
    finally:
        due_lock.release()


class MonitorScheduler:
    """Single-instance background loop wired to FastAPI lifespan with exception recovery."""

    def __init__(
        self,
        db: Database,
        fetcher: SafeFetcher | Callable[[], SafeFetcher],
        *,
        renderer: BrowserRenderer | Callable[[], BrowserRenderer] | None = None,
        poll_interval_seconds: float = 5.0,
        now_fn: Callable[[], int] | None = None,
    ) -> None:
        self._db = db
        self._fetcher_source = fetcher
        self._renderer_source = renderer
        self._poll_interval = max(0.1, float(poll_interval_seconds))
        self._now_fn = now_fn
        self._stop_event = threading.Event()
        self._state_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._started_at: int | None = None
        self._last_tick_at: int | None = None
        self._tick_count = 0
        self._error_count = 0
        self._last_error: str | None = None

    def _resolve_fetcher(self) -> SafeFetcher:
        if callable(self._fetcher_source):
            return self._fetcher_source()
        return self._fetcher_source

    def _resolve_renderer(self) -> BrowserRenderer | None:
        if self._renderer_source is None:
            return None
        if callable(self._renderer_source):
            return self._renderer_source()
        return self._renderer_source

    def status(self) -> SchedulerStatusView:
        with self._state_lock:
            running = self._thread is not None and self._thread.is_alive()
            return SchedulerStatusView(
                running=running,
                poll_interval_seconds=self._poll_interval,
                started_at=self._started_at,
                last_tick_at=self._last_tick_at,
                tick_count=self._tick_count,
                error_count=self._error_count,
                last_error=self._last_error,
            )

    def start(self) -> None:
        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            clock = self._now_fn or (lambda: int(time.time()))
            self._started_at = int(clock())
            self._thread = threading.Thread(
                target=self._loop, name="bookmarkflow-monitor-scheduler", daemon=True
            )
            self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        with self._state_lock:
            thread = self._thread
        if thread is not None:
            thread.join(timeout=timeout)
            with self._state_lock:
                if not thread.is_alive():
                    self._thread = None

    def _loop(self) -> None:
        clock = self._now_fn or (lambda: int(time.time()))
        while not self._stop_event.is_set():
            try:
                run_due_monitors(
                    self._db,
                    self._resolve_fetcher(),
                    now_fn=self._now_fn,
                    renderer=self._resolve_renderer(),
                )
                with self._state_lock:
                    self._last_tick_at = int(clock())
                    self._tick_count += 1
            except Exception as exc:
                logger.exception("MonitorScheduler tick failed; continuing after backoff")
                with self._state_lock:
                    self._last_tick_at = int(clock())
                    self._tick_count += 1
                    self._error_count += 1
                    self._last_error = f"{type(exc).__name__}: {exc}"
            self._stop_event.wait(self._poll_interval)
