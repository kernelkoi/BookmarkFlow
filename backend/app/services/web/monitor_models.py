"""Shared monitor models, validation, snapshot helpers, and raw fetch wrapper."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.db import INSIGHTS_SCHEMA_VERSION, Database
from app.errors import ApiError
from app.services.web.browser import ALLOWED_WAIT_UNTIL, MAX_BROWSER_WAIT_MS
from app.services.web.content import ContentError, PageLink
from app.services.web.extractors import RssEntry, parse_css_selector_list
from app.services.web.fetcher import FetchError, FetchResult, SafeFetcher

MIN_INTERVAL_SECONDS = 60
MAX_INTERVAL_SECONDS = 86_400
MAX_BACKOFF_SECONDS = 86_400
_ACCEPT = {
    "availability": "text/html, */*;q=0.5",
    "links": "text/html",
    "keyword": "text/html",
    "page_text": "text/html",
    "selector": "text/html",
    "json_api": "application/json, text/plain",
    "rss": "application/rss+xml, application/atom+xml, application/xml, text/xml",
}
VALID_MODES = frozenset(_ACCEPT)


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
    name: str = ""
    resource_title: str = ""
    mode: str = "links"
    config: dict[str, Any] = None  # type: ignore[assignment]
    max_retries: int = 5
    created_at: int = 0
    updated_at: int = 0
    event_count: int = 0
    http_status: int | None = None

    def __post_init__(self) -> None:
        if self.config is None:
            object.__setattr__(self, "config", {})


@dataclass(frozen=True, slots=True)
class MonitorEventView:
    id: int
    task_id: int
    snapshot_id: int | None
    created_at: int
    title: str
    url: str
    event_key: str = ""
    kind: str = "new_link"
    summary: str = ""
    before_text: str = ""
    after_text: str = ""
    task_name: str = ""
    task_mode: str = "links"


@dataclass(frozen=True, slots=True)
class MonitorRunView:
    id: int
    task_id: int
    checked_at: int
    snapshot_id: int | None
    error: str | None
    added: int
    duration_ms: int = 0
    http_status: int | None = None
    summary: str = ""


@dataclass(frozen=True, slots=True)
class MonitorRunOutcome:
    task: MonitorTaskView | None
    added_events: tuple[MonitorEventView, ...]
    baseline_initialized: bool
    empty_preserved_baseline: bool
    stale_discarded: bool
    skipped_paused: bool
    error: str | None


@dataclass(frozen=True, slots=True)
class SchedulerStatusView:
    running: bool
    poll_interval_seconds: float
    started_at: int | None
    last_tick_at: int | None
    tick_count: int
    error_count: int
    last_error: str | None


@dataclass(frozen=True, slots=True)
class MonitorPreview:
    http_status: int
    matched: bool
    summary: str
    sample: str = ""


def _require_v4(db: Database) -> None:
    if db.schema_version != INSIGHTS_SCHEMA_VERSION:
        raise ApiError(409, "insights_disabled", "当前未启用隔离竞赛模式（第 4 版库）")


def _validate_mode_and_config(
    mode: str, keyword: str, config: Mapping[str, Any] | None
) -> tuple[str, dict[str, Any]]:
    clean_mode = (mode or "links").strip().lower()
    if clean_mode not in VALID_MODES:
        raise ApiError(400, "invalid_mode", f"不支持的监控模式：{mode}")

    raw_cfg = dict(config or {})
    clean_cfg: dict[str, Any] = {}

    render_mode = str(raw_cfg.get("render_mode", "raw")).strip().lower()
    if render_mode not in {"raw", "browser"}:
        raise ApiError(400, "invalid_render_mode", "不支持的网页渲染模式")
    if render_mode == "browser":
        if clean_mode not in {"links", "keyword", "page_text", "selector"}:
            raise ApiError(400, "invalid_render_mode", "浏览器渲染模式只支持网页内容监控")
        wait_until = str(raw_cfg.get("wait_until", "domcontentloaded")).strip().lower()
        if wait_until not in ALLOWED_WAIT_UNTIL:
            raise ApiError(400, "invalid_browser_config", "浏览器等待策略不受支持")
        try:
            wait_ms = int(raw_cfg.get("wait_ms", 0))
        except (TypeError, ValueError):
            raise ApiError(400, "invalid_browser_config", "浏览器等待时间必须是整数") from None
        if wait_ms < 0 or wait_ms > MAX_BROWSER_WAIT_MS:
            raise ApiError(
                400,
                "invalid_browser_config",
                f"浏览器等待时间必须在 0 到 {MAX_BROWSER_WAIT_MS} 毫秒之间",
            )
        wait_for_selector = str(raw_cfg.get("wait_for_selector", "")).strip()
        if len(wait_for_selector) > 200:
            raise ApiError(400, "invalid_browser_config", "等待选择器不能超过 200 个字符")
        if wait_for_selector:
            try:
                parse_css_selector_list(wait_for_selector)
            except ContentError as exc:
                raise ApiError(400, exc.code, exc.message) from None
        clean_cfg.update(
            {
                "render_mode": "browser",
                "wait_until": wait_until,
                "wait_ms": wait_ms,
                "wait_for_selector": wait_for_selector,
            }
        )

    if clean_mode == "selector":
        selector = str(raw_cfg.get("selector", "")).strip()
        try:
            parse_css_selector_list(selector)
        except ContentError as exc:
            raise ApiError(400, exc.code, exc.message) from None
        clean_cfg["selector"] = selector
    elif clean_mode == "json_api":
        json_path = str(raw_cfg.get("json_path", "")).strip()
        if len(json_path) > 200:
            raise ApiError(400, "invalid_json_path", "JSON 路径不能超过 200 个字符")
        clean_cfg["json_path"] = json_path
    elif clean_mode == "keyword":
        if not keyword.strip():
            raise ApiError(400, "keyword_required", "关键词监控模式必须填写关键词")
    elif clean_mode == "availability":
        expected = raw_cfg.get("expected_status", 200)
        try:
            expected_int = int(expected)
        except (TypeError, ValueError):
            raise ApiError(400, "invalid_config", "期望 HTTP 状态码必须是整数") from None
        if expected_int < 100 or expected_int > 599:
            raise ApiError(400, "invalid_config", "期望 HTTP 状态码必须在 100-599 之间")
        clean_cfg["expected_status"] = expected_int

    return clean_mode, clean_cfg


def _parse_json_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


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
        name=str(row["name"] or ""),
        resource_title=str(row["resource_title"] or ""),
        mode=str(row["mode"] or "links"),
        config=_parse_json_dict(row["config_json"]),
        max_retries=int(row["max_retries"]),
        created_at=int(row["created_at"] or 0),
        updated_at=int(row["updated_at"] or 0),
        event_count=int(row["event_count"] or 0),
        http_status=int(row["http_status"]) if row["http_status"] is not None else None,
    )


_TASK_SELECT_SQL = """
SELECT m.id, m.target_id, t.resource_id, t.url, m.name, r.title AS resource_title,
       m.mode, m.keyword, m.config_json, m.interval_seconds,
       m.paused, m.generation, m.next_run, m.baseline_id, m.baseline_state,
       m.failures, m.max_retries, m.last_error, m.last_run,
       m.created_at, m.updated_at, t.status AS http_status,
       (SELECT COUNT(*) FROM monitor_events e WHERE e.task_id = m.id) AS event_count
FROM monitor_tasks m
JOIN page_targets t ON t.id = m.target_id
JOIN resources r ON r.id = t.resource_id AND r.url = t.url
"""


def _load_active_task_row(conn: sqlite3.Connection, task_id: int) -> sqlite3.Row | None:
    return conn.execute(f"{_TASK_SELECT_SQL} WHERE m.id = ?", (task_id,)).fetchone()


def _load_active_task(conn: sqlite3.Connection, task_id: int) -> MonitorTaskView | None:
    row = _load_active_task_row(conn, task_id)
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


def _load_snapshot_body(conn: sqlite3.Connection, snapshot_id: int, target_id: int) -> str:
    row = conn.execute(
        "SELECT body FROM page_snapshots WHERE id = ? AND target_id = ?",
        (snapshot_id, target_id),
    ).fetchone()
    return str(row["body"]) if row is not None else ""


def _matches_keyword(link: PageLink, keyword: str) -> bool:
    needle = keyword.strip().lower()
    if not needle:
        return True
    return needle in link.text.lower() or needle in link.url.lower()


def _matches_feed(entry: RssEntry, needle: str) -> bool:
    return not needle or any(
        needle in field.lower() for field in (entry.title, entry.summary, entry.url)
    )


def _matches_text_keyword(text: str, keyword: str) -> list[str]:
    needle = keyword.strip().lower()
    if not needle:
        return []
    hits: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and needle in stripped.lower():
            hits.append(stripped)
            if len(hits) >= 20:
                break
    return hits


def _compute_backoff(interval_seconds: int, failures: int) -> int:
    factor = 2 ** min(max(1, failures), 6)
    return min(interval_seconds * factor, MAX_BACKOFF_SECONDS)


def _fetch_raw_outside_tx(
    fetcher: SafeFetcher, url: str, *, accept: str, manual: bool
) -> tuple[FetchResult | None, FetchError | None]:
    try:
        result = fetcher.fetch(url, accept=accept)
        return result, None
    except FetchError as exc:
        if manual and exc.code in ("network_disabled", "url_not_allowed", "concurrency_limited"):
            status = 429 if exc.code == "concurrency_limited" else 403
            raise ApiError(status, exc.code, exc.message) from None
        return None, exc
