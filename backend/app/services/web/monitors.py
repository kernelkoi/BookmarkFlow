"""Persistent continuous monitoring: multi-mode diffing, CRUD, backoff, and lifecycle scheduler."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Mapping
from typing import Any

from app.db import Database
from app.errors import ApiError
from app.services.library.resources import get_or_create_resource
from app.services.web.allowlist import upsert_allowlist_url
from app.services.web.browser import BrowserFetcher, BrowserRenderer
from app.services.web.content import ContentError, normalize_public_https_url
from app.services.web.extractors import (
    build_text_diff,
    extract_json_value,
    extract_rss_entries,
    extract_selector_text,
)
from app.services.web.fetcher import FetchError, FetchResult, SafeFetcher
from app.services.web.monitor_models import (
    _ACCEPT,
    _TASK_SELECT_SQL,
    MAX_BACKOFF_SECONDS,
    MAX_INTERVAL_SECONDS,
    MIN_INTERVAL_SECONDS,
    VALID_MODES,
    MonitorEventView,
    MonitorPreview,
    MonitorRunOutcome,
    MonitorRunView,
    MonitorTaskView,
    SchedulerStatusView,
    _compute_backoff,
    _fetch_raw_outside_tx,
    _load_active_task,
    _load_active_task_row,
    _load_snapshot_body,
    _load_snapshot_links,
    _matches_feed,
    _matches_keyword,
    _matches_text_keyword,
    _parse_json_dict,
    _require_v4,
    _row_to_task,
    _validate_mode_and_config,
)
from app.services.web.monitor_preview import preview_monitor
from app.services.web.monitor_scheduler import MonitorScheduler, run_due_monitors
from app.services.web.notifications import (
    DEFAULT_DISPATCHER,
    NotificationView,
    create_notifications_in_tx,
)
from app.services.web.pages import fetch_resource_page

__all__ = [
    "MAX_BACKOFF_SECONDS",
    "MAX_INTERVAL_SECONDS",
    "MIN_INTERVAL_SECONDS",
    "VALID_MODES",
    "MonitorEventView",
    "MonitorPreview",
    "MonitorRunOutcome",
    "MonitorRunView",
    "MonitorScheduler",
    "MonitorTaskView",
    "SchedulerStatusView",
    "create_monitor_for_url",
    "delete_monitor_task",
    "get_monitor_task",
    "list_monitor_events",
    "list_monitor_runs",
    "list_monitor_tasks",
    "pause_monitor_task",
    "preview_monitor",
    "resume_monitor_task",
    "run_due_monitors",
    "run_monitor_task",
    "update_monitor_task",
    "upsert_monitor_task",
]


def upsert_monitor_task(
    db: Database,
    resource_id: int,
    *,
    expected_url: str | None = None,
    name: str = "",
    mode: str = "links",
    keyword: str = "",
    config: Mapping[str, Any] | None = None,
    interval_seconds: int = 300,
    max_retries: int = 5,
    now_fn: Callable[[], int] | None = None,
) -> MonitorTaskView:
    """Create or update a persistent monitor task bound to an active resource."""
    _require_v4(db)
    if interval_seconds < MIN_INTERVAL_SECONDS or interval_seconds > MAX_INTERVAL_SECONDS:
        raise ApiError(
            400,
            "invalid_interval",
            f"监控间隔必须在 {MIN_INTERVAL_SECONDS} 到 {MAX_INTERVAL_SECONDS} 秒之间",
        )
    if max_retries < 0 or max_retries > 20:
        raise ApiError(400, "invalid_max_retries", "最大重试次数必须在 0 到 20 之间")

    clean_keyword = keyword.strip()
    clean_mode, clean_cfg = _validate_mode_and_config(mode, clean_keyword, config)
    clean_name = name.strip()[:120]
    cfg_json = json.dumps(clean_cfg, ensure_ascii=False, sort_keys=True)
    clock = now_fn or (lambda: int(time.time()))
    now = int(clock())

    with db.transaction() as conn:
        res_row = conn.execute(
            "SELECT id, url, title FROM resources WHERE id = ?", (resource_id,)
        ).fetchone()
        if res_row is None:
            raise ApiError(404, "resource_not_found", f"资源 {resource_id} 不存在")
        raw_url = str(res_row["url"])
        try:
            normalized = normalize_public_https_url(raw_url, check_length=True)
            if expected_url is not None and normalized != normalize_public_https_url(expected_url):
                raise ApiError(409, "resource_url_changed", "收藏网址已变更，请刷新后重试")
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
            "SELECT id, mode, config_json FROM monitor_tasks WHERE target_id = ?", (target_id,)
        ).fetchone()
        if existing is None:
            cur = conn.execute(
                """
                INSERT INTO monitor_tasks
                    (target_id, name, mode, keyword, config_json, interval_seconds,
                     paused, generation, next_run, max_retries, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?)
                """,
                (
                    target_id,
                    clean_name,
                    clean_mode,
                    clean_keyword,
                    cfg_json,
                    int(interval_seconds),
                    now,
                    int(max_retries),
                    now,
                    now,
                ),
            )
            task_id = int(cur.lastrowid)
        else:
            task_id = int(existing["id"])
            mode_changed = (
                str(existing["mode"]) != clean_mode or str(existing["config_json"]) != cfg_json
            )
            if mode_changed:
                conn.execute(
                    """
                    UPDATE monitor_tasks
                    SET name = ?, mode = ?, keyword = ?, config_json = ?, interval_seconds = ?,
                        max_retries = ?, baseline_id = NULL, baseline_state = '',
                        generation = generation + 1, next_run = MIN(next_run, ?), updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        clean_name,
                        clean_mode,
                        clean_keyword,
                        cfg_json,
                        int(interval_seconds),
                        int(max_retries),
                        now,
                        now,
                        task_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE monitor_tasks
                    SET name = ?, keyword = ?, interval_seconds = ?, max_retries = ?,
                        next_run = MIN(next_run, ?), updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        clean_name,
                        clean_keyword,
                        int(interval_seconds),
                        int(max_retries),
                        now + int(interval_seconds),
                        now,
                        task_id,
                    ),
                )

        view = _load_active_task(conn, task_id)
        assert view is not None
        return view


def create_monitor_for_url(
    db: Database,
    raw_url: str,
    *,
    name: str = "",
    mode: str = "links",
    keyword: str = "",
    config: Mapping[str, Any] | None = None,
    interval_seconds: int = 300,
    max_retries: int = 5,
    authorize_url: bool = True,
    now_fn: Callable[[], int] | None = None,
) -> MonitorTaskView:
    """Create a monitor task directly from a public HTTPS URL (reusing or creating a resource)."""
    _require_v4(db)
    try:
        normalized = normalize_public_https_url(raw_url, check_length=True)
    except ContentError as exc:
        raise ApiError(400, exc.code, exc.message) from None
    if normalized is None:
        raise ApiError(
            400,
            "invalid_url",
            "目标网址必须是标准 443 端口、无凭据与查询参数的公开 HTTPS 地址",
        )
    # Validate mode/config/interval/retries before mutating resources or allowlist.
    _validate_mode_and_config(mode, keyword, config)
    if interval_seconds < MIN_INTERVAL_SECONDS or interval_seconds > MAX_INTERVAL_SECONDS:
        raise ApiError(
            400,
            "invalid_interval",
            f"监控间隔必须在 {MIN_INTERVAL_SECONDS} 到 {MAX_INTERVAL_SECONDS} 秒之间",
        )
    if max_retries < 0 or max_retries > 20:
        raise ApiError(400, "invalid_max_retries", "最大重试次数必须在 0 到 20 之间")

    with db.transaction() as conn:
        resource, _created = get_or_create_resource(conn, normalized, name.strip())
        resource_id = resource.id

    if authorize_url:
        upsert_allowlist_url(db, normalized, label=name.strip(), enabled=True, now_fn=now_fn)

    return upsert_monitor_task(
        db,
        resource_id,
        expected_url=normalized,
        name=name,
        mode=mode,
        keyword=keyword,
        config=config,
        interval_seconds=interval_seconds,
        max_retries=max_retries,
        now_fn=now_fn,
    )


def update_monitor_task(
    db: Database,
    task_id: int,
    *,
    name: str | None = None,
    mode: str | None = None,
    keyword: str | None = None,
    config: Mapping[str, Any] | None = None,
    interval_seconds: int | None = None,
    max_retries: int | None = None,
    now_fn: Callable[[], int] | None = None,
) -> MonitorTaskView:
    """Edit an existing monitor task's name, mode, keyword, config, interval, or retry cap."""
    _require_v4(db)
    clock = now_fn or (lambda: int(time.time()))
    now = int(clock())

    with db.transaction() as conn:
        existing = _load_active_task(conn, task_id)
        if existing is None:
            raise ApiError(404, "monitor_not_found", f"监控任务 {task_id} 不存在或已失效")

        new_name = existing.name if name is None else name.strip()[:120]
        new_mode_raw = existing.mode if mode is None else mode
        new_keyword = existing.keyword if keyword is None else keyword.strip()
        new_cfg_raw = existing.config if config is None else config
        new_interval = existing.interval_seconds if interval_seconds is None else interval_seconds
        new_max_retries = existing.max_retries if max_retries is None else max_retries

        if new_interval < MIN_INTERVAL_SECONDS or new_interval > MAX_INTERVAL_SECONDS:
            raise ApiError(
                400,
                "invalid_interval",
                f"监控间隔必须在 {MIN_INTERVAL_SECONDS} 到 {MAX_INTERVAL_SECONDS} 秒之间",
            )
        if new_max_retries < 0 or new_max_retries > 20:
            raise ApiError(400, "invalid_max_retries", "最大重试次数必须在 0 到 20 之间")

        clean_mode, clean_cfg = _validate_mode_and_config(new_mode_raw, new_keyword, new_cfg_raw)
        cfg_json = json.dumps(clean_cfg, ensure_ascii=False, sort_keys=True)
        old_cfg_json = json.dumps(existing.config, ensure_ascii=False, sort_keys=True)
        mode_changed = clean_mode != existing.mode or cfg_json != old_cfg_json

        if mode_changed:
            conn.execute(
                """
                UPDATE monitor_tasks
                SET name = ?, mode = ?, keyword = ?, config_json = ?, interval_seconds = ?,
                    max_retries = ?, baseline_id = NULL, baseline_state = '',
                    generation = generation + 1, next_run = MIN(next_run, ?), updated_at = ?
                WHERE id = ?
                """,
                (
                    new_name,
                    clean_mode,
                    new_keyword,
                    cfg_json,
                    int(new_interval),
                    int(new_max_retries),
                    now,
                    now,
                    task_id,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE monitor_tasks
                SET name = ?, keyword = ?, interval_seconds = ?, max_retries = ?,
                    next_run = MIN(next_run, ?), updated_at = ?
                WHERE id = ?
                """,
                (
                    new_name,
                    new_keyword,
                    int(new_interval),
                    int(new_max_retries),
                    now + int(new_interval),
                    now,
                    task_id,
                ),
            )

        updated = _load_active_task(conn, task_id)
        assert updated is not None
        return updated


def delete_monitor_task(db: Database, task_id: int) -> None:
    """Delete a monitor task along with its run history and events (never deletes the bookmark)."""
    _require_v4(db)
    with db.transaction() as conn:
        row = conn.execute(
            "SELECT id, target_id FROM monitor_tasks WHERE id = ?", (task_id,)
        ).fetchone()
        if row is None:
            raise ApiError(404, "monitor_not_found", f"监控任务 {task_id} 不存在")
        target_id = int(row["target_id"])
        conn.execute("DELETE FROM monitor_events WHERE task_id = ?", (task_id,))
        conn.execute("DELETE FROM monitor_runs WHERE task_id = ?", (task_id,))
        conn.execute("DELETE FROM monitor_tasks WHERE id = ?", (task_id,))
        conn.execute(
            "UPDATE page_targets SET request_seq = request_seq + 1 WHERE id = ?",
            (target_id,),
        )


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
            SET paused = 0, next_run = ?, failures = 0, last_error = NULL, updated_at = ?
            WHERE id = ?
            """,
            (now, now, task_id),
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
            f"{_TASK_SELECT_SQL} ORDER BY m.id ASC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        return [_row_to_task(row) for row in rows]


def list_monitor_events(
    db: Database, *, task_id: int | None = None, limit: int = 100, offset: int = 0
) -> list[MonitorEventView]:
    _require_v4(db)
    with db.read_snapshot() as conn:
        base_sql = """
            SELECT e.id, e.task_id, e.snapshot_id, e.created_at, e.title, e.url,
                   e.event_key, e.kind, e.summary, e.before_text, e.after_text,
                   COALESCE(NULLIF(m.name, ''), NULLIF(r.title, ''), t.url) AS task_name,
                   m.mode AS task_mode
            FROM monitor_events e
            JOIN monitor_tasks m ON m.id = e.task_id
            JOIN page_targets t ON t.id = m.target_id
            JOIN resources r ON r.id = t.resource_id AND r.url = t.url
        """
        if task_id is not None:
            rows = conn.execute(
                f"{base_sql} WHERE e.task_id = ? ORDER BY e.id DESC LIMIT ? OFFSET ?",
                (task_id, limit, offset),
            ).fetchall()
        else:
            rows = conn.execute(
                f"{base_sql} ORDER BY e.id DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        return [
            MonitorEventView(
                id=int(row["id"]),
                task_id=int(row["task_id"]),
                snapshot_id=int(row["snapshot_id"]) if row["snapshot_id"] is not None else None,
                created_at=int(row["created_at"]),
                title=str(row["title"]),
                url=str(row["url"]),
                event_key=str(row["event_key"] or ""),
                kind=str(row["kind"] or "new_link"),
                summary=str(row["summary"] or ""),
                before_text=str(row["before_text"] or ""),
                after_text=str(row["after_text"] or ""),
                task_name=str(row["task_name"] or ""),
                task_mode=str(row["task_mode"] or "links"),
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
            SELECT r.id, r.task_id, r.checked_at, r.snapshot_id, r.error, r.added,
                   r.duration_ms, r.http_status, r.summary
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
                duration_ms=int(row["duration_ms"] or 0),
                http_status=int(row["http_status"]) if row["http_status"] is not None else None,
                summary=str(row["summary"] or ""),
            )
            for row in rows
        ]


def _insert_event(
    conn: sqlite3.Connection,
    *,
    task_id: int,
    task_name: str,
    task_mode: str,
    snapshot_id: int | None,
    created_at: int,
    title: str,
    url: str,
    event_key: str,
    kind: str,
    summary: str = "",
    before_text: str = "",
    after_text: str = "",
) -> MonitorEventView | None:
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO monitor_events
            (task_id, snapshot_id, created_at, title, url, event_key, kind,
             summary, before_text, after_text)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            task_id,
            snapshot_id,
            created_at,
            title,
            url,
            event_key,
            kind,
            summary[:400],
            before_text[:2000],
            after_text[:2000],
        ),
    )
    if cur.rowcount != 1:
        return None
    return MonitorEventView(
        id=int(cur.lastrowid),
        task_id=task_id,
        snapshot_id=snapshot_id,
        created_at=created_at,
        title=title,
        url=url,
        event_key=event_key,
        kind=kind,
        summary=summary[:400],
        before_text=before_text[:2000],
        after_text=after_text[:2000],
        task_name=task_name,
        task_mode=task_mode,
    )


def run_monitor_task(
    db: Database,
    task_id: int,
    fetcher: SafeFetcher,
    *,
    manual: bool = False,
    now_fn: Callable[[], int] | None = None,
    renderer: BrowserRenderer | None = None,
) -> MonitorRunOutcome:
    """Single execution function used by both immediate checks and scheduled runs.

    Fetches and parses strictly outside SQLite transactions, re-verifies generation/pause/binding
    in a short write transaction, supports all 7 deterministic monitor modes, prevents duplicate
    events, preserves baselines on empty results, and applies exponential backoff on failures.
    """
    outcome, created_notifications = _run_monitor_task_core(
        db, task_id, fetcher, manual=manual, now_fn=now_fn, renderer=renderer
    )
    if created_notifications:
        DEFAULT_DISPATCHER.dispatch_external(db, created_notifications)
    return outcome


def _run_monitor_task_core(
    db: Database,
    task_id: int,
    fetcher: SafeFetcher,
    *,
    manual: bool = False,
    now_fn: Callable[[], int] | None = None,
    renderer: BrowserRenderer | None = None,
) -> tuple[MonitorRunOutcome, list[NotificationView]]:
    _require_v4(db)
    clock = now_fn or (lambda: int(time.time()))
    started_mono = time.monotonic()

    # Phase 1: short write transaction to verify active binding and claim a monotonic generation.
    with db.transaction() as conn:
        task_row = _load_active_task_row(conn, task_id)
        if task_row is None:
            raise ApiError(404, "monitor_not_found", f"监控任务 {task_id} 不存在或已失效")
        task = _row_to_task(task_row)
        if task.paused:
            if manual:
                raise ApiError(409, "monitor_paused", "监控任务已暂停，请先恢复后再检查")
            return (
                MonitorRunOutcome(
                    task=task,
                    added_events=(),
                    baseline_initialized=False,
                    empty_preserved_baseline=False,
                    stale_discarded=False,
                    skipped_paused=True,
                    error=None,
                ),
                [],
            )
        claimed_generation = task.generation + 1
        conn.execute(
            "UPDATE monitor_tasks SET generation = ? WHERE id = ?",
            (claimed_generation, task_id),
        )
        resource_id = task.resource_id
        target_id = task.target_id
        mode = task.mode
        url = task.url
        config = task.config

    expected_generation = claimed_generation

    # Phase 2: execute network I/O and offline parsing strictly outside any monitor transaction.
    fetch_api_error: ApiError | None = None
    fetch_outcome = None
    raw_result: FetchResult | None = None
    raw_fetch_error: FetchError | None = None
    extracted_text: str | None = None
    extracted_digest: str | None = None
    rss_entries = None
    parse_error_code: str | None = None
    browser_config = config if str(config.get("render_mode", "raw")) == "browser" else None
    if browser_config is not None and renderer is None:
        fetch_api_error = ApiError(503, "browser_unavailable", "浏览器渲染服务不可用")
    page_fetcher = (
        BrowserFetcher(fetcher, renderer, browser_config)
        if browser_config is not None and renderer is not None
        else fetcher
    )

    if fetch_api_error is not None:
        pass
    elif mode in ("links", "keyword", "page_text"):
        try:
            fetch_outcome = fetch_resource_page(
                db, resource_id, page_fetcher, force=True, now_fn=clock
            )
        except ApiError as exc:
            if manual and exc.code in (
                "network_disabled",
                "url_not_allowed",
                "concurrency_limited",
            ):
                raise
            fetch_api_error = exc
    elif mode == "availability":
        raw_result, raw_fetch_error = _fetch_raw_outside_tx(
            fetcher, url, accept=_ACCEPT[mode], manual=manual
        )
    elif mode == "selector":
        if browser_config is not None:
            if renderer is None:
                raw_fetch_error = FetchError("browser_unavailable", "浏览器渲染服务不可用")
            else:
                try:
                    raw_result = renderer.render(url, browser_config)
                except FetchError as exc:
                    raw_fetch_error = exc
        else:
            raw_result, raw_fetch_error = _fetch_raw_outside_tx(
                fetcher, url, accept=_ACCEPT[mode], manual=manual
            )
        if raw_result is not None:
            if raw_result.not_modified:
                parse_error_code = "unexpected_not_modified"
            else:
                try:
                    extracted_text, extracted_digest = extract_selector_text(
                        raw_result.body, raw_result.content_type, str(config.get("selector", ""))
                    )
                except ContentError as exc:
                    parse_error_code = exc.code
    elif mode == "json_api":
        raw_result, raw_fetch_error = _fetch_raw_outside_tx(
            fetcher, url, accept=_ACCEPT[mode], manual=manual
        )
        if raw_result is not None:
            if raw_result.not_modified:
                parse_error_code = "unexpected_not_modified"
            else:
                try:
                    extracted_text, extracted_digest = extract_json_value(
                        raw_result.body, raw_result.content_type, str(config.get("json_path", ""))
                    )
                except ContentError as exc:
                    parse_error_code = exc.code
    elif mode == "rss":
        raw_result, raw_fetch_error = _fetch_raw_outside_tx(
            fetcher,
            url,
            accept=_ACCEPT[mode],
            manual=manual,
        )
        if raw_result is not None:
            if raw_result.not_modified:
                parse_error_code = "unexpected_not_modified"
            else:
                try:
                    rss_entries = extract_rss_entries(
                        raw_result.body, raw_result.content_type, url
                    )
                except ContentError as exc:
                    parse_error_code = exc.code

    finish_now = int(clock())
    duration_ms = max(0, int((time.monotonic() - started_mono) * 1000))

    # Phase 3: short transaction to re-verify generation/pause/binding and commit atomically.
    with db.transaction() as conn:
        current_row = _load_active_task_row(conn, task_id)
        current = _row_to_task(current_row) if current_row is not None else None
        if (
            current is None
            or current_row is None
            or current.paused
            or current.generation != expected_generation
            or current.resource_id != resource_id
            or current.target_id != target_id
            or (fetch_outcome is not None and fetch_outcome.stale_discarded)
        ):
            return (
                MonitorRunOutcome(
                    task=current,
                    added_events=(),
                    baseline_initialized=False,
                    empty_preserved_baseline=False,
                    stale_discarded=True,
                    skipped_paused=False,
                    error="stale_result_discarded",
                ),
                [],
            )

        task_display_name = current.name or current.resource_title or current.url
        baseline_state_raw = str(current_row["baseline_state"] or "")
        baseline_state = _parse_json_dict(baseline_state_raw)
        http_status: int | None = None
        if fetch_outcome is not None:
            http_status = fetch_outcome.status.status
        elif raw_result is not None:
            http_status = raw_result.status_code
        elif raw_fetch_error is not None:
            http_status = raw_fetch_error.status_code

        # Availability mode treats HTTP errors/network failures as state transitions too.
        if mode == "availability":
            expected_status = int(current.config.get("expected_status", 200))
            if raw_result is not None:
                is_up = raw_result.status_code in (expected_status, 304)
                prefix = "up" if is_up else "status"
                state_code = f"{prefix}:{raw_result.status_code}"
                state_label = (
                    f"正常（HTTP {raw_result.status_code}）"
                    if is_up
                    else f"状态异常（HTTP {raw_result.status_code}，期望 {expected_status}）"
                )
                err_code = None if is_up else f"http_{raw_result.status_code}"
                retry_after = None
            else:
                assert raw_fetch_error is not None
                if raw_fetch_error.status_code == expected_status:
                    is_up = True
                    state_code = f"up:{raw_fetch_error.status_code}"
                    state_label = f"正常（HTTP {raw_fetch_error.status_code}）"
                    err_code = None
                    retry_after = None
                else:
                    is_up = False
                    state_code = (
                        f"down:{raw_fetch_error.code}:{raw_fetch_error.status_code or 0}"
                    )
                    state_label = f"不可用（{raw_fetch_error.message}）"
                    err_code = raw_fetch_error.code
                    retry_after = raw_fetch_error.retry_after

            prev_state = str(baseline_state.get("state", ""))
            prev_label = str(baseline_state.get("label", ""))
            added_events: list[MonitorEventView] = []
            baseline_initialized = False

            if not prev_state:
                baseline_initialized = True
                run_summary = f"已建立可用性基线：{state_label}"
            elif prev_state != state_code:
                ev = _insert_event(
                    conn,
                    task_id=task_id,
                    task_name=task_display_name,
                    task_mode=mode,
                    snapshot_id=None,
                    created_at=finish_now,
                    title=f"可用性状态变化：{state_label}",
                    url=current.url,
                    event_key=f"availability:{finish_now}:{state_code}",
                    kind="status_changed",
                    summary=f"{prev_label} → {state_label}",
                    before_text=prev_label,
                    after_text=state_label,
                )
                if ev is not None:
                    added_events.append(ev)
                run_summary = f"状态变化：{prev_label} → {state_label}"
            else:
                run_summary = f"状态未变化：{state_label}"

            new_state_json = json.dumps(
                {"state": state_code, "label": state_label, "status": http_status},
                ensure_ascii=False,
            )
            if is_up:
                new_failures = 0
                next_run = finish_now + current.interval_seconds
                conn.execute(
                    "UPDATE page_targets SET status = ?, checked_at = ?, success_at = ?, "
                    "error = NULL WHERE id = ?",
                    (http_status, finish_now, finish_now, target_id),
                )
            else:
                new_failures = current.failures + 1
                backoff = _compute_backoff(current.interval_seconds, new_failures)
                next_run = finish_now + backoff
                if retry_after is not None and finish_now + retry_after > next_run:
                    next_run = finish_now + retry_after
                conn.execute(
                    "UPDATE page_targets SET status = ?, checked_at = ?, error = ? WHERE id = ?",
                    (http_status, finish_now, err_code, target_id),
                )

            conn.execute(
                """
                UPDATE monitor_tasks
                SET baseline_state = ?, failures = ?, last_error = ?, last_run = ?, next_run = ?
                WHERE id = ?
                """,
                (new_state_json, new_failures, err_code, finish_now, next_run, task_id),
            )
            conn.execute(
                """
                INSERT INTO monitor_runs
                    (task_id, checked_at, snapshot_id, error, added,
                     duration_ms, http_status, summary)
                VALUES (?, ?, NULL, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    finish_now,
                    err_code,
                    len(added_events),
                    duration_ms,
                    http_status,
                    run_summary,
                ),
            )
            notifs = (
                create_notifications_in_tx(
                    conn,
                    task_id=task_id,
                    task_name=task_display_name,
                    events=added_events,
                    created_at=finish_now,
                )
                if added_events
                else []
            )
            updated = _load_active_task(conn, task_id)
            return (
                MonitorRunOutcome(
                    task=updated,
                    added_events=tuple(added_events),
                    baseline_initialized=baseline_initialized,
                    empty_preserved_baseline=False,
                    stale_discarded=False,
                    skipped_paused=False,
                    error=err_code,
                ),
                notifs,
            )

        # Standard failure handling for non-availability modes.
        error_code: str | None = None
        retry_at: int | None = None
        if fetch_api_error is not None:
            error_code = fetch_api_error.code
        elif raw_fetch_error is not None:
            error_code = raw_fetch_error.code
            if raw_fetch_error.retry_after is not None:
                retry_at = finish_now + raw_fetch_error.retry_after
        elif parse_error_code is not None:
            error_code = parse_error_code
        elif fetch_outcome is not None and fetch_outcome.status.error is not None:
            error_code = fetch_outcome.status.error
            retry_at = fetch_outcome.status.retry_at

        if error_code is not None:
            new_failures = current.failures + 1
            backoff = _compute_backoff(current.interval_seconds, new_failures)
            next_run = finish_now + backoff
            if retry_at is not None and retry_at > next_run:
                next_run = retry_at
            should_pause = current.max_retries > 0 and new_failures >= current.max_retries
            if should_pause:
                conn.execute(
                    """
                    UPDATE monitor_tasks
                    SET failures = ?, last_error = ?, last_run = ?, next_run = ?,
                        paused = 1, generation = generation + 1
                    WHERE id = ?
                    """,
                    (new_failures, error_code, finish_now, next_run, task_id),
                )
                fail_summary = (
                    f"检查失败（第 {new_failures} 次，已达重试上限并自动暂停）：{error_code}"
                )
            else:
                conn.execute(
                    """
                    UPDATE monitor_tasks
                    SET failures = ?, last_error = ?, last_run = ?, next_run = ?
                    WHERE id = ?
                    """,
                    (new_failures, error_code, finish_now, next_run, task_id),
                )
                fail_summary = f"检查失败（第 {new_failures} 次）：{error_code}"
            conn.execute(
                """
                INSERT INTO monitor_runs
                    (task_id, checked_at, snapshot_id, error, added,
                     duration_ms, http_status, summary)
                VALUES (?, ?, NULL, ?, 0, ?, ?, ?)
                """,
                (
                    task_id,
                    finish_now,
                    error_code,
                    duration_ms,
                    http_status,
                    fail_summary,
                ),
            )
            updated = _load_active_task(conn, task_id)
            return (
                MonitorRunOutcome(
                    task=updated,
                    added_events=(),
                    baseline_initialized=False,
                    empty_preserved_baseline=False,
                    stale_discarded=False,
                    skipped_paused=False,
                    error=error_code,
                ),
                [],
            )

        # Success paths by mode.
        baseline_initialized = False
        empty_preserved_baseline = False
        added_events = []
        new_baseline_id = current.baseline_id
        new_baseline_state = baseline_state_raw
        snap_id: int | None = None
        run_summary = "无新变化"

        if mode == "links":
            assert fetch_outcome is not None and fetch_outcome.status.snapshot is not None
            snap = fetch_outcome.status.snapshot
            snap_id = snap.id
            current_links = _load_snapshot_links(conn, snap.id, target_id)
            matched_links = [
                link for link in current_links if _matches_keyword(link, current.keyword)
            ]
            if not current_links:
                empty_preserved_baseline = True
                run_summary = "页面未提取到链接，已保留旧基线"
            elif current.baseline_id is None:
                new_baseline_id = snap.id
                baseline_initialized = True
                run_summary = f"已建立基线（{len(current_links)} 条链接）"
            else:
                baseline_links = _load_snapshot_links(conn, current.baseline_id, target_id)
                baseline_urls = {link.url for link in baseline_links}
                for link in matched_links:
                    if link.url in baseline_urls:
                        continue
                    ev = _insert_event(
                        conn,
                        task_id=task_id,
                        task_name=task_display_name,
                        task_mode=mode,
                        snapshot_id=snap.id,
                        created_at=finish_now,
                        title=link.text or link.url,
                        url=link.url,
                        event_key=link.url,
                        kind="new_link",
                        summary="发现新增链接",
                        before_text="",
                        after_text=f"{link.text or '(无标题)'}\n{link.url}",
                    )
                    if ev is not None:
                        added_events.append(ev)
                new_baseline_id = snap.id
                run_summary = (
                    f"发现 {len(added_events)} 条新增链接" if added_events else "无新增链接"
                )

        elif mode == "page_text":
            assert fetch_outcome is not None and fetch_outcome.status.snapshot is not None
            snap = fetch_outcome.status.snapshot
            snap_id = snap.id
            if not snap.body.strip():
                empty_preserved_baseline = True
                run_summary = "正文为空，已保留旧基线"
            elif current.baseline_id is None:
                new_baseline_id = snap.id
                baseline_initialized = True
                run_summary = f"已建立正文基线（{len(snap.body)} 字）"
            else:
                old_body = _load_snapshot_body(conn, current.baseline_id, target_id)
                if old_body != snap.body:
                    diff_summary, before_ex, after_ex = build_text_diff(old_body, snap.body)
                    ev = _insert_event(
                        conn,
                        task_id=task_id,
                        task_name=task_display_name,
                        task_mode=mode,
                        snapshot_id=snap.id,
                        created_at=finish_now,
                        title=f"{snap.title or task_display_name} · 正文内容更新",
                        url=current.url,
                        event_key=f"page_text:{finish_now}:{snap.digest}",
                        kind="text_changed",
                        summary=diff_summary,
                        before_text=before_ex,
                        after_text=after_ex,
                    )
                    if ev is not None:
                        added_events.append(ev)
                    run_summary = f"正文发生变化（{diff_summary}）"
                else:
                    run_summary = "正文无变化"
                new_baseline_id = snap.id

        elif mode == "keyword":
            assert fetch_outcome is not None and fetch_outcome.status.snapshot is not None
            snap = fetch_outcome.status.snapshot
            snap_id = snap.id
            hits = _matches_text_keyword(f"{snap.title}\n{snap.body}", current.keyword)
            hit_text = "\n".join(hits)
            hit_digest = hashlib.sha256(hit_text.encode("utf-8")).hexdigest() if hit_text else ""
            if not snap.body.strip():
                empty_preserved_baseline = True
                run_summary = "正文为空，已保留旧基线"
            elif current.baseline_id is None:
                new_baseline_id = snap.id
                new_baseline_state = json.dumps(
                    {"hit_text": hit_text, "hit_digest": hit_digest}, ensure_ascii=False
                )
                baseline_initialized = True
                run_summary = f"已建立关键词基线（当前命中 {len(hits)} 处）"
            else:
                old_hit_text = str(baseline_state.get("hit_text", ""))
                old_hit_digest = str(baseline_state.get("hit_digest", ""))
                if hit_text and hit_digest != old_hit_digest:
                    diff_summary, before_ex, after_ex = build_text_diff(old_hit_text, hit_text)
                    ev = _insert_event(
                        conn,
                        task_id=task_id,
                        task_name=task_display_name,
                        task_mode=mode,
                        snapshot_id=snap.id,
                        created_at=finish_now,
                        title=f"关键词「{current.keyword}」命中更新",
                        url=current.url,
                        event_key=f"keyword:{finish_now}:{hit_digest}",
                        kind="keyword_match",
                        summary=f"命中 {len(hits)} 处（{diff_summary}）",
                        before_text=before_ex,
                        after_text=after_ex,
                    )
                    if ev is not None:
                        added_events.append(ev)
                    run_summary = f"关键词命中变化（共 {len(hits)} 处）"
                else:
                    run_summary = f"关键词无新增命中（当前 {len(hits)} 处）"
                new_baseline_id = snap.id
                new_baseline_state = json.dumps(
                    {"hit_text": hit_text, "hit_digest": hit_digest}, ensure_ascii=False
                )

        elif mode in ("selector", "json_api"):
            assert extracted_text is not None and extracted_digest is not None
            conn.execute(
                "UPDATE page_targets SET status = ?, checked_at = ?, success_at = ?, "
                "error = NULL WHERE id = ?",
                (http_status, finish_now, finish_now, target_id),
            )
            if mode == "selector" and not extracted_text.strip():
                empty_preserved_baseline = True
                run_summary = "指定区域未匹配到内容，已保留旧基线"
            elif not baseline_state.get("digest"):
                new_baseline_state = json.dumps(
                    {"text": extracted_text, "digest": extracted_digest}, ensure_ascii=False
                )
                baseline_initialized = True
                run_summary = (
                    "已建立区域监控基线" if mode == "selector" else "已建立 JSON 字段基线"
                )
            else:
                old_text = str(baseline_state.get("text", ""))
                old_digest = str(baseline_state.get("digest", ""))
                if extracted_digest != old_digest:
                    diff_summary, before_ex, after_ex = build_text_diff(old_text, extracted_text)
                    label = (
                        f"区域「{current.config.get('selector', '')}」内容变化"
                        if mode == "selector"
                        else f"字段「{current.config.get('json_path') or '根节点'}」值变化"
                    )
                    ev = _insert_event(
                        conn,
                        task_id=task_id,
                        task_name=task_display_name,
                        task_mode=mode,
                        snapshot_id=None,
                        created_at=finish_now,
                        title=label,
                        url=current.url,
                        event_key=f"{mode}:{finish_now}:{extracted_digest}",
                        kind="selector_changed" if mode == "selector" else "json_changed",
                        summary=diff_summary,
                        before_text=old_text[:2000] if mode == "json_api" else before_ex,
                        after_text=extracted_text[:2000] if mode == "json_api" else after_ex,
                    )
                    if ev is not None:
                        added_events.append(ev)
                    run_summary = f"检测到变化（{diff_summary}）"
                else:
                    run_summary = "内容无变化"
                new_baseline_state = json.dumps(
                    {"text": extracted_text, "digest": extracted_digest}, ensure_ascii=False
                )

        elif mode == "rss":
            assert rss_entries is not None
            conn.execute(
                "UPDATE page_targets SET status = ?, checked_at = ?, success_at = ?, "
                "error = NULL WHERE id = ?",
                (http_status, finish_now, finish_now, target_id),
            )
            if not rss_entries:
                empty_preserved_baseline = True
                run_summary = "RSS 条目为空，已保留旧基线"
            elif not baseline_state.get("keys"):
                new_baseline_state = json.dumps(
                    {"keys": [entry.key for entry in rss_entries]}, ensure_ascii=False
                )
                baseline_initialized = True
                run_summary = f"已建立 RSS 基线（{len(rss_entries)} 条）"
            else:
                known_keys = set(str(k) for k in baseline_state.get("keys", []))
                needle = current.keyword.strip().lower()
                for entry in rss_entries:
                    if entry.key in known_keys:
                        continue
                    if not _matches_feed(entry, needle):
                        continue
                    ev = _insert_event(
                        conn,
                        task_id=task_id,
                        task_name=task_display_name,
                        task_mode=mode,
                        snapshot_id=None,
                        created_at=finish_now,
                        title=entry.title,
                        url=entry.url,
                        event_key=f"rss:{entry.key}",
                        kind="rss_item",
                        summary=entry.summary or "RSS 新增条目",
                        before_text="",
                        after_text=f"{entry.title}\n{entry.summary}".strip(),
                    )
                    if ev is not None:
                        added_events.append(ev)
                merged_keys = [entry.key for entry in rss_entries]
                new_baseline_state = json.dumps({"keys": merged_keys}, ensure_ascii=False)
                run_summary = (
                    f"发现 {len(added_events)} 条 RSS 更新" if added_events else "无 RSS 更新"
                )

        next_run = finish_now + current.interval_seconds
        conn.execute(
            """
            UPDATE monitor_tasks
            SET baseline_id = ?, baseline_state = ?, failures = 0, last_error = NULL,
                last_run = ?, next_run = ?
            WHERE id = ?
            """,
            (new_baseline_id, new_baseline_state, finish_now, next_run, task_id),
        )
        conn.execute(
            """
            INSERT INTO monitor_runs
                (task_id, checked_at, snapshot_id, error, added, duration_ms, http_status, summary)
            VALUES (?, ?, ?, NULL, ?, ?, ?, ?)
            """,
            (
                task_id,
                finish_now,
                snap_id,
                len(added_events),
                duration_ms,
                http_status,
                run_summary,
            ),
        )
        notifs = (
            create_notifications_in_tx(
                conn,
                task_id=task_id,
                task_name=task_display_name,
                events=added_events,
                created_at=finish_now,
            )
            if added_events
            else []
        )
        updated = _load_active_task(conn, task_id)
        return (
            MonitorRunOutcome(
                task=updated,
                added_events=tuple(added_events),
                baseline_initialized=baseline_initialized,
                empty_preserved_baseline=empty_preserved_baseline,
                stale_discarded=False,
                skipped_paused=False,
                error=None,
            ),
            notifs,
        )
