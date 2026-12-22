"""REST routes for insights & monitor center (pages, health, cards, search, monitors, allowlist).

Routes delegate exclusively to ``app.services.web.*``; no SQL lives here.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field

from app.api.deps import get_browser_renderer, get_db, get_fetcher, get_scheduler
from app.db import INSIGHTS_SCHEMA_VERSION, Database
from app.errors import ApiError
from app.services.web import allowlist, cards, content_search, monitors, notifications, pages
from app.services.web.browser import BrowserRenderer
from app.services.web.fetcher import SafeFetcher
from app.services.web.monitors import MonitorScheduler

router = APIRouter(prefix="/insights", tags=["insights"])

DbDep = Annotated[Database, Depends(get_db)]
FetcherDep = Annotated[SafeFetcher, Depends(get_fetcher)]
BrowserRendererDep = Annotated[BrowserRenderer, Depends(get_browser_renderer)]
SchedulerDep = Annotated[object | None, Depends(get_scheduler)]


class FetchRequest(BaseModel):
    force: bool = False


class GenerateCardRequest(BaseModel):
    force: bool = False


class PreviewConfig(BaseModel, extra="forbid"):
    selector: str = Field(default="", max_length=200)
    json_path: str = Field(default="", max_length=200)
    expected_status: int = Field(default=200, ge=100, le=599, strict=True)
    render_mode: str = Field(default="raw", max_length=16)
    wait_until: str = Field(default="domcontentloaded", max_length=32)
    wait_ms: int = Field(default=0, ge=0, le=10_000, strict=True)
    wait_for_selector: str = Field(default="", max_length=200)


class PreviewMonitorRequest(BaseModel, extra="forbid"):
    resource_id: int | None = Field(default=None, ge=1, le=2**63 - 1, strict=True)
    url: str = Field(min_length=1, max_length=2048)
    mode: str = Field(default="links", min_length=1, max_length=32)
    keyword: str = Field(default="", max_length=200)
    config: PreviewConfig = Field(default_factory=PreviewConfig)


class UpsertMonitorRequest(BaseModel):
    resource_id: int | None = Field(default=None, ge=1)
    url: str | None = Field(default=None, max_length=2048)
    name: str = Field(default="", max_length=120)
    mode: str = Field(default="links", max_length=32)
    keyword: str = Field(default="", max_length=200)
    config: dict[str, Any] = Field(default_factory=dict)
    interval_seconds: int = Field(default=300, ge=60, le=86_400)
    max_retries: int = Field(default=5, ge=0, le=20)
    authorize_url: bool = False


class UpdateMonitorRequest(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    mode: str | None = Field(default=None, max_length=32)
    keyword: str | None = Field(default=None, max_length=200)
    config: dict[str, Any] | None = None
    interval_seconds: int | None = Field(default=None, ge=60, le=86_400)
    max_retries: int | None = Field(default=None, ge=0, le=20)


class UpsertAllowlistRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=2048)
    label: str = Field(default="", max_length=120)
    enabled: bool = True


class ToggleAllowlistRequest(BaseModel):
    enabled: bool


class MarkNotificationReadRequest(BaseModel):
    is_read: bool = True


class ReadAllNotificationsRequest(BaseModel):
    task_id: int | None = Field(default=None, ge=1)


class UpsertNotificationRuleRequest(BaseModel):
    task_id: int = Field(default=0, ge=0)
    enabled: bool = True
    kinds: list[str] = Field(default_factory=list)
    keyword_filter: str = Field(default="", max_length=200)
    quiet_start_hour: int | None = Field(default=None, ge=0, le=23)
    quiet_end_hour: int | None = Field(default=None, ge=0, le=23)


class UpsertNotificationChannelRequest(BaseModel):
    channel_id: int | None = Field(default=None, ge=1)
    channel_type: str = Field(..., max_length=32)
    name: str = Field(..., min_length=1, max_length=80)
    enabled: bool = False
    config: dict[str, Any] = Field(default_factory=dict)


@router.get("/status")
def insights_status(db: DbDep) -> dict[str, Any]:
    """Report whether competition mode is enabled without exposing allowlists or config."""
    return {
        "enabled": bool(db.settings.insights_enabled),
        "schema_version": db.schema_version,
    }


@router.get("/allowlist")
def get_allowlist(db: DbDep) -> dict[str, Any]:
    items = allowlist.list_allowlist(db)
    return {"items": [asdict(item) for item in items]}


@router.post("/allowlist")
def add_allowlist(body: UpsertAllowlistRequest, db: DbDep) -> dict[str, Any]:
    entry = allowlist.upsert_allowlist_url(
        db, body.url, label=body.label, enabled=body.enabled
    )
    return {"entry": asdict(entry)}


@router.patch("/allowlist/{entry_id}")
def toggle_allowlist(
    entry_id: int, body: ToggleAllowlistRequest, db: DbDep
) -> dict[str, Any]:
    entry = allowlist.set_allowlist_enabled(db, entry_id, enabled=body.enabled)
    return {"entry": asdict(entry)}


@router.delete("/allowlist/{entry_id}")
def remove_allowlist(entry_id: int, db: DbDep) -> dict[str, Any]:
    allowlist.delete_allowlist_entry(db, entry_id)
    return {"ok": True}


@router.get("/resources/{resource_id}/page")
def get_page(resource_id: int, db: DbDep) -> dict[str, Any]:
    status = pages.get_resource_page(db, resource_id)
    return {"page": asdict(status) if status is not None else None}


@router.post("/resources/{resource_id}/fetch")
def fetch_page(
    resource_id: int,
    db: DbDep,
    fetcher: FetcherDep,
    body: FetchRequest | None = None,
) -> dict[str, Any]:
    force = body.force if body is not None else False
    outcome = pages.fetch_resource_page(db, resource_id, fetcher, force=force)
    return asdict(outcome)


@router.get("/health")
def list_health(
    db: DbDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    items = pages.list_page_health(db, limit=limit, offset=offset)
    return {"items": [asdict(item) for item in items]}


@router.get("/resources/{resource_id}/cards")
def get_cards(resource_id: int, db: DbDep) -> dict[str, Any]:
    items = cards.list_resource_cards(db, resource_id)
    return {"items": [asdict(item) for item in items]}


@router.post("/resources/{resource_id}/cards")
def create_card(
    resource_id: int,
    db: DbDep,
    body: GenerateCardRequest | None = None,
) -> dict[str, Any]:
    force = body.force if body is not None else False
    try:
        outcome = cards.generate_knowledge_card(db, resource_id, use_model=False, force=force)
    except cards.CardError as exc:
        raise ApiError(422, exc.code, exc.message) from None
    return asdict(outcome)


@router.get("/search")
def search_content(
    db: DbDep,
    q: Annotated[str, Query(max_length=200)] = "",
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    result = content_search.search_page_content(db, q, limit=limit, offset=offset)
    return asdict(result)


@router.get("/monitors/scheduler")
def get_scheduler_status(db: DbDep, scheduler: SchedulerDep) -> dict[str, Any]:
    if db.schema_version != INSIGHTS_SCHEMA_VERSION:
        raise ApiError(409, "insights_disabled", "当前未启用隔离竞赛模式（第 4 版库）")
    if isinstance(scheduler, MonitorScheduler):
        return asdict(scheduler.status())
    return {
        "running": False,
        "poll_interval_seconds": db.settings.monitor_poll_interval_seconds,
        "started_at": None,
        "last_tick_at": None,
        "tick_count": 0,
        "error_count": 0,
        "last_error": None,
    }


@router.get("/monitors")
def get_monitors(
    db: DbDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    items = monitors.list_monitor_tasks(db, limit=limit, offset=offset)
    return {"items": [asdict(item) for item in items]}


@router.post("/monitors/preview")
def preview_monitor(
    body: PreviewMonitorRequest,
    db: DbDep,
    fetcher: FetcherDep,
    renderer: BrowserRendererDep,
    response: Response,
) -> monitors.MonitorPreview:
    response.headers["Cache-Control"] = "no-store"
    return monitors.preview_monitor(
        db, fetcher, resource_id=body.resource_id, url=body.url,
        mode=body.mode,
        keyword=body.keyword,
        config=body.config.model_dump(),
        renderer=renderer,
    )


@router.post("/monitors")
def upsert_monitor(body: UpsertMonitorRequest, db: DbDep) -> dict[str, Any]:
    if body.resource_id is None and not (body.url and body.url.strip()):
        raise ApiError(400, "missing_target", "必须指定已有资源 ID 或目标公开 HTTPS 网址")
    if body.resource_id is not None:
        task = monitors.upsert_monitor_task(
            db,
            body.resource_id,
            expected_url=body.url,
            name=body.name,
            mode=body.mode,
            keyword=body.keyword,
            config=body.config,
            interval_seconds=body.interval_seconds,
            max_retries=body.max_retries,
        )
        if body.authorize_url:
            allowlist.upsert_allowlist_url(
                db, task.url, label=task.name or task.resource_title, enabled=True
            )
        return {"task": asdict(task)}

    assert body.url is not None
    task = monitors.create_monitor_for_url(
        db,
        body.url,
        name=body.name,
        mode=body.mode,
        keyword=body.keyword,
        config=body.config,
        interval_seconds=body.interval_seconds,
        max_retries=body.max_retries,
        authorize_url=body.authorize_url,
    )
    return {"task": asdict(task)}


@router.patch("/monitors/{task_id}")
def patch_monitor(task_id: int, body: UpdateMonitorRequest, db: DbDep) -> dict[str, Any]:
    task = monitors.update_monitor_task(
        db,
        task_id,
        name=body.name,
        mode=body.mode,
        keyword=body.keyword,
        config=body.config,
        interval_seconds=body.interval_seconds,
        max_retries=body.max_retries,
    )
    return {"task": asdict(task)}


@router.delete("/monitors/{task_id}")
def delete_monitor(task_id: int, db: DbDep) -> dict[str, Any]:
    monitors.delete_monitor_task(db, task_id)
    return {"ok": True}


@router.get("/monitors/events")
def get_monitor_events(
    db: DbDep,
    task_id: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    items = monitors.list_monitor_events(db, task_id=task_id, limit=limit, offset=offset)
    return {"items": [asdict(item) for item in items]}


@router.post("/monitors/{task_id}/run")
def run_monitor(
    task_id: int, db: DbDep, fetcher: FetcherDep, renderer: BrowserRendererDep
) -> dict[str, Any]:
    outcome = monitors.run_monitor_task(db, task_id, fetcher, manual=True, renderer=renderer)
    return asdict(outcome)


@router.post("/monitors/{task_id}/pause")
def pause_monitor(task_id: int, db: DbDep) -> dict[str, Any]:
    task = monitors.pause_monitor_task(db, task_id)
    return {"task": asdict(task)}


@router.post("/monitors/{task_id}/resume")
def resume_monitor(task_id: int, db: DbDep) -> dict[str, Any]:
    task = monitors.resume_monitor_task(db, task_id)
    return {"task": asdict(task)}


@router.get("/monitors/{task_id}/runs")
def get_monitor_runs(
    task_id: int,
    db: DbDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    items = monitors.list_monitor_runs(db, task_id, limit=limit)
    return {"items": [asdict(item) for item in items]}


@router.get("/notifications")
def get_notifications(
    db: DbDep,
    unread_only: bool = False,
    task_id: Annotated[int | None, Query(ge=1)] = None,
    kind: Annotated[str | None, Query(max_length=32)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    page = notifications.list_notifications(
        db,
        unread_only=unread_only,
        task_id=task_id,
        kind=kind,
        limit=limit,
        offset=offset,
    )
    return {
        "items": [asdict(item) for item in page.items],
        "total": page.total,
        "unread_count": page.unread_count,
        "limit": page.limit,
        "offset": page.offset,
    }


@router.get("/notifications/unread-count")
def get_unread_count(db: DbDep) -> dict[str, Any]:
    return {"unread_count": notifications.unread_notification_count(db)}


@router.patch("/notifications/{notification_id}")
def patch_notification(
    notification_id: int, body: MarkNotificationReadRequest, db: DbDep
) -> dict[str, Any]:
    item = notifications.mark_notification_read(db, notification_id, is_read=body.is_read)
    return {"notification": asdict(item)}


@router.post("/notifications/read-all")
def read_all_notifications(
    db: DbDep, body: ReadAllNotificationsRequest | None = None
) -> dict[str, Any]:
    tid = body.task_id if body is not None else None
    updated = notifications.mark_all_notifications_read(db, task_id=tid)
    return {"updated": updated}


@router.delete("/notifications/{notification_id}")
def remove_notification(notification_id: int, db: DbDep) -> dict[str, Any]:
    notifications.delete_notification(db, notification_id)
    return {"ok": True}


@router.post("/notifications/clear-read")
def clear_read_notifications(db: DbDep) -> dict[str, Any]:
    deleted = notifications.clear_read_notifications(db)
    return {"deleted": deleted}


@router.get("/notifications/rules")
def get_notification_rule(
    db: DbDep, task_id: Annotated[int, Query(ge=0)] = 0
) -> dict[str, Any]:
    rule = notifications.get_notification_rule(db, task_id=task_id)
    return {"rule": asdict(rule)}


@router.put("/notifications/rules")
def put_notification_rule(
    body: UpsertNotificationRuleRequest, db: DbDep
) -> dict[str, Any]:
    rule = notifications.upsert_notification_rule(
        db,
        task_id=body.task_id,
        enabled=body.enabled,
        kinds=body.kinds,
        keyword_filter=body.keyword_filter,
        quiet_start_hour=body.quiet_start_hour,
        quiet_end_hour=body.quiet_end_hour,
    )
    return {"rule": asdict(rule)}


@router.get("/notifications/channels")
def get_notification_channels(db: DbDep) -> dict[str, Any]:
    items = notifications.list_notification_channels(db)
    return {"items": [asdict(item) for item in items]}


@router.post("/notifications/channels")
def save_notification_channel(
    body: UpsertNotificationChannelRequest, db: DbDep
) -> dict[str, Any]:
    channel = notifications.upsert_notification_channel(
        db,
        channel_type=body.channel_type,
        name=body.name,
        enabled=body.enabled,
        config=body.config,
        channel_id=body.channel_id,
    )
    return {"channel": asdict(channel)}


@router.delete("/notifications/channels/{channel_id}")
def remove_notification_channel(channel_id: int, db: DbDep) -> dict[str, Any]:
    notifications.delete_notification_channel(db, channel_id)
    return {"ok": True}
