"""Source endpoints (design §6.2): list, discover, import, folder tree, items, children, removal."""

from typing import Annotated

from fastapi import APIRouter, Depends, File, Path, Query, UploadFile

from app.api.deps import get_db, get_settings, max_upload_bytes, payload_too_large
from app.db import Database
from app.errors import invalid
from app.schemas import (
    DEFAULT_PAGE_SIZE,
    BrowserProfileOut,
    ChildrenPageOut,
    DeleteSourceOut,
    DiscoveredBrowserOut,
    DiscoverOut,
    FolderNodeOut,
    FolderQuery,
    ImportReportOut,
    ItemRowOut,
    LimitQuery,
    OffsetQuery,
    Page,
    ReportsOut,
    ScanIn,
    SourceInfoOut,
)
from app.services.library import chrome_reader, ordered_nodes, resources, sources
from app.services.library.chrome_reader import BrowserTarget
from app.services.library.sources import ImportReport
from app.settings import Settings

router = APIRouter()

SourceId = Annotated[int, Path(ge=1)]
"""Path parameter of a source: ids start at 1, so 0 or a negative number is a bad request."""


@router.get("/sources")
def list_sources(db: Annotated[Database, Depends(get_db)]) -> list[SourceInfoOut]:
    """Every imported source, in creation order."""
    return [SourceInfoOut.model_validate(source) for source in sources.list_sources(db)]


@router.get("/sources/discover", response_model_exclude_none=True)
def discover(db: Annotated[Database, Depends(get_db)]) -> DiscoverOut:
    """Browser profiles that own bookmarks, grouped by browser.

    A browser that has no such profile is left out.
    """
    groups: dict[str, DiscoveredBrowserOut] = {}
    for profile in chrome_reader.discover(db):
        group = groups.setdefault(
            profile.kind, DiscoveredBrowserOut(kind=profile.kind, label=profile.label)
        )
        group.profiles.append(
            BrowserProfileOut(
                profile=profile.profile,
                profile_name=profile.profile_name,
                bookmark_count=profile.bookmark_count,
                skip_reason=profile.skip_reason,
            )
        )
    return DiscoverOut(browsers=list(groups.values()))


@router.post("/sources/import-html")
def import_html(
    db: Annotated[Database, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    files: Annotated[list[UploadFile] | None, File()] = None,
    allow_empty_replace: Annotated[bool, File()] = False,
) -> ReportsOut:
    """Import bookmark export files, sent as multipart form fields named ``files``."""
    if not files:
        raise invalid("no_files", "没有收到文件：请用表单字段 files 上传书签导出文件")
    total = sum(file.size or 0 for file in files)
    if total > max_upload_bytes(settings):
        raise payload_too_large(settings, total)
    # The sizes are known before anything is read, so an oversized request stops at the line above.
    # This endpoint is synchronous, hence the spooled file object is read directly.
    uploads = [(file.filename or "", file.file.read()) for file in files]
    return ReportsOut(
        reports=_reports(
            sources.import_html_files(db, uploads, allow_empty_replace=allow_empty_replace)
        )
    )


@router.post("/sources/scan")
def scan(
    db: Annotated[Database, Depends(get_db)],
    body: ScanIn,
) -> ReportsOut:
    """Import browser profiles; the server resolves their directories itself, from the settings."""
    targets = [BrowserTarget(kind=target.kind, profile=target.profile) for target in body.targets]
    return ReportsOut(
        reports=_reports(
            sources.import_browser_targets(
                db, targets, allow_empty_replace=body.allow_empty_replace
            )
        )
    )


@router.get("/sources/{source_id}/tree")
def tree(db: Annotated[Database, Depends(get_db)], source_id: SourceId) -> list[FolderNodeOut]:
    """Mirror folders of one source as a nested tree, in stored order."""
    nodes = sources.get_source_tree(db, source_id)
    return [FolderNodeOut.model_validate(node) for node in nodes]


@router.get("/sources/{source_id}/items")
def items(
    db: Annotated[Database, Depends(get_db)],
    source_id: SourceId,
    folder: FolderQuery = None,
    q: str = "",
    limit: LimitQuery = DEFAULT_PAGE_SIZE,
    offset: OffsetQuery = 0,
) -> Page[ItemRowOut]:
    """Bookmarks as the source recorded them: the whole source, its root only, or one folder."""
    page = resources.list_source_items(
        db, source_id, folder_id=folder, q=q, limit=limit, offset=offset
    )
    return Page[ItemRowOut](
        total=page.total,
        items=[ItemRowOut.model_validate(row) for row in page.items],
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/sources/{source_id}/children")
def children(
    db: Annotated[Database, Depends(get_db)],
    source_id: SourceId,
    parent_id: Annotated[int, Query(ge=0)] = 0,
    q: str = "",
    limit: LimitQuery = DEFAULT_PAGE_SIZE,
    offset: OffsetQuery = 0,
    expected_revision: int | None = None,
) -> ChildrenPageOut:
    """Children of one source node (0 is the virtual root), folders and bookmarks mixed."""
    page = ordered_nodes.list_children(
        db,
        ordered_nodes.NodeScope(kind="source", source_id=source_id),
        parent_id,
        q=q,
        limit=limit,
        offset=offset,
        expected_revision=expected_revision,
    )
    return ChildrenPageOut.model_validate(page)


@router.delete("/sources/{source_id}")
def remove_source(db: Annotated[Database, Depends(get_db)], source_id: SourceId) -> DeleteSourceOut:
    """Remove a source and its mirror; a backup is taken first. The workspace keeps its items."""
    return DeleteSourceOut(backup=sources.remove_source(db, source_id))


def _reports(reports: list[ImportReport]) -> list[ImportReportOut]:
    results = [ImportReportOut.model_validate(report) for report in reports]
    for result in results:
        if result.error_code == "import_failed" and "编码无法识别" not in (result.error or ""):
            # Unexpected filesystem/database exceptions can contain local paths.
            result.error = "写入来源失败，请检查本地存储后重试"
    return results
