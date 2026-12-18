"""REST routes for insights & monitor center (pages, health, cards, search, monitors, allowlist).

Routes delegate exclusively to ``app.services.web.*``; no SQL lives here.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.api.deps import get_db, get_fetcher, get_scheduler
from app.db import INSIGHTS_SCHEMA_VERSION, Database
from app.errors import ApiError
from app.services.web import allowlist, cards, content_search, monitors, pages
from app.services.web.fetcher import SafeFetcher
from app.services.web.monitors import MonitorScheduler

router = APIRouter(prefix="/insights", tags=["insights"])

DbDep = Annotated[Database, Depends(get_db)]
FetcherDep = Annotated[SafeFetcher, Depends(get_fetcher)]
SchedulerDep = Annotated[object | None, Depends(get_scheduler)]


class FetchRequest(BaseModel):
    force: bool = False


class GenerateCardRequest(BaseModel):
    force: bool = False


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


@router.post("/monitors")
def upsert_monitor(body: UpsertMonitorRequest, db: DbDep) -> dict[str, Any]:
    if body.resource_id is None and not (body.url and body.url.strip()):
        raise ApiError(400, "missing_target", "必须指定已有资源 ID 或目标公开 HTTPS 网址")
    if body.resource_id is not None:
        task = monitors.upsert_monitor_task(
            db,
            body.resource_id,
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
def run_monitor(task_id: int, db: DbDep, fetcher: FetcherDep) -> dict[str, Any]:
    outcome = monitors.run_monitor_task(db, task_id, fetcher, manual=True)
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
