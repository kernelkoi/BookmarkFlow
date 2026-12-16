"""REST routes for competition-mode insights (pages, health, cards, content search, monitors).

Routes delegate exclusively to ``app.services.web.*``; no SQL lives here.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.api.deps import get_db, get_fetcher
from app.db import Database
from app.errors import ApiError
from app.services.web import cards, content_search, monitors, pages
from app.services.web.fetcher import SafeFetcher

router = APIRouter(prefix="/insights", tags=["insights"])

DbDep = Annotated[Database, Depends(get_db)]
FetcherDep = Annotated[SafeFetcher, Depends(get_fetcher)]


class FetchRequest(BaseModel):
    force: bool = False


class GenerateCardRequest(BaseModel):
    force: bool = False


class UpsertMonitorRequest(BaseModel):
    resource_id: int = Field(..., ge=1)
    keyword: str = Field(default="", max_length=200)
    interval_seconds: int = Field(default=300, ge=60, le=86_400)


@router.get("/status")
def insights_status(db: DbDep) -> dict[str, Any]:
    """Report whether competition mode is enabled without exposing allowlists or config."""
    return {
        "enabled": bool(db.settings.insights_enabled),
        "schema_version": db.schema_version,
    }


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
    task = monitors.upsert_monitor_task(
        db,
        body.resource_id,
        keyword=body.keyword,
        interval_seconds=body.interval_seconds,
    )
    return {"task": asdict(task)}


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
