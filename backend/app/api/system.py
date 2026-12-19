"""System endpoints (design §6.1): health, backups, the dashboard numbers and the undo stack."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path

from app import __version__
from app.api.deps import get_db
from app.db import Database
from app.schemas import (
    AuditEntryOut,
    BackupInfoOut,
    HealthOut,
    HistoryOut,
    StatsOut,
    UndoResult,
)
from app.services import stats as stats_service
from app.services.audit import AuditEntry, list_history, undo, undo_top_id
from app.services.backup import list_backups

router = APIRouter()

HistoryId = Annotated[int, Path(ge=1)]
"""Path parameter of a history entry: ids start at 1, so 0 or a negative number is invalid."""


@router.get("/health")
def health(db: Annotated[Database, Depends(get_db)]) -> HealthOut:
    """Report the configured schema version without opening the database.

    It is the only route on this path: a second one would shadow it (a defect of the old demo).
    """
    return HealthOut(version=__version__, schema_version=db.schema_version)


@router.get("/stats")
def stats(db: Annotated[Database, Depends(get_db)]) -> StatsOut:
    """Totals for the workbench: resources, workspace size, cross-source duplicates, history."""
    return StatsOut.model_validate(stats_service.workspace_stats(db))


@router.get("/backups")
def backups(db: Annotated[Database, Depends(get_db)]) -> list[BackupInfoOut]:
    """Backup files in ``data/backups``, newest first."""
    return [BackupInfoOut.model_validate(info) for info in list_backups(db.backups_dir)]


@router.get("/history")
def history(db: Annotated[Database, Depends(get_db)], limit: int = 50) -> HistoryOut:
    """The newest history entries, with the id of the one the undo button would undo."""
    return HistoryOut(
        items=[_entry(entry) for entry in list_history(db, limit=limit)],
        undo_top_id=undo_top_id(db),
    )


@router.post("/history/{audit_id}/undo")
def undo_entry(db: Annotated[Database, Depends(get_db)], audit_id: HistoryId) -> UndoResult:
    """Undo one entry, the newest undoable one only; an older one is refused with 409."""
    return UndoResult.model_validate(undo(db, audit_id))


def _entry(entry: AuditEntry) -> AuditEntryOut:
    return AuditEntryOut.model_validate(entry)
