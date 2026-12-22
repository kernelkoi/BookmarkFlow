"""The numbers the workbench shows: totals, cross-source duplicates and recent history."""

from dataclasses import dataclass

from app.db import Database
from app.services.audit import AuditEntry, read_history
from app.services.library.sources import SourceInfo, read_sources

RECENT_HISTORY = 10

_COUNTS_SQL = """
SELECT (SELECT COUNT(*) FROM resources),
       (SELECT COUNT(*) FROM ws_items),
       (SELECT COUNT(*) FROM ws_folders),
       (SELECT COUNT(*) FROM (
            SELECT resource_id FROM items GROUP BY resource_id
            HAVING MIN(source_id) <> MAX(source_id)))
"""


@dataclass
class StatsOut:
    """Everything ``GET /api/stats`` returns."""

    resources: int
    workspace_items: int
    workspace_folders: int
    duplicates_cross_source: int
    storage_bytes: int
    sources: list[SourceInfo]
    recent_history: list[AuditEntry]


def workspace_stats(db: Database) -> StatsOut:
    """Totals over the whole library; ``duplicates_cross_source`` counts the resources
    that occur in two or more sources, ``storage_bytes`` is the size of the database
    file and ``recent_history`` the newest ten audit entries."""
    with db.read_snapshot() as conn:
        resources, workspace_items, workspace_folders, duplicates = conn.execute(
            _COUNTS_SQL
        ).fetchone()
        sources = read_sources(conn)
        recent_history = read_history(conn, limit=RECENT_HISTORY)
    return StatsOut(
        resources=resources,
        workspace_items=workspace_items,
        workspace_folders=workspace_folders,
        duplicates_cross_source=duplicates,
        storage_bytes=db.path.stat().st_size if db.path.is_file() else 0,
        sources=sources,
        recent_history=recent_history,
    )
