"""Resource endpoints (design §6.4): the library list, one resource, and the HTML export."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Response, status

from app.api.deps import get_db
from app.db import Database
from app.errors import invalid
from app.schemas import (
    DEFAULT_PAGE_SIZE,
    CreateResourceIn,
    DeleteResult,
    ExportIn,
    LimitQuery,
    OffsetQuery,
    Page,
    ResourceDetailOut,
    ResourceRowOut,
    UpdateResourceIn,
)
from app.services import export
from app.services.library import resources
from app.services.library.html_exporter import export_html
from app.services.library.resources import ResourceDetail

router = APIRouter()

ResourceId = Annotated[int, Path(ge=1)]
"""Path parameter of a resource: ids start at 1, so 0 or a negative number is invalid."""

ORIGINAL_URL_MISSING_HEADER = "X-BookmarkFlow-Original-URL-Missing"
"""On a source export: how many addresses are the resource's current one, not the original."""


@router.get("/resources")
def list_resources(
    db: Annotated[Database, Depends(get_db)],
    q: str = "",
    source_id: int | None = None,
    in_workspace: bool | None = None,
    duplicates_only: bool = False,
    limit: LimitQuery = DEFAULT_PAGE_SIZE,
    offset: OffsetQuery = 0,
) -> Page[ResourceRowOut]:
    """The library: keyword filter, optionally narrowed by source, workspace, or duplicates."""
    page = resources.list_resources(
        db,
        q=q,
        source_id=source_id,
        in_workspace=in_workspace,
        duplicates_only=duplicates_only,
        limit=limit,
        offset=offset,
    )
    return Page[ResourceRowOut](
        total=page.total,
        items=[ResourceRowOut.model_validate(row) for row in page.items],
        limit=page.limit,
        offset=page.offset,
    )


@router.post("/resources", status_code=status.HTTP_201_CREATED)
def create_resource(
    db: Annotated[Database, Depends(get_db)], body: CreateResourceIn
) -> ResourceDetailOut:
    """Add a resource by address; 409 ``url_exists`` (with the id) when the address is known."""
    folder_id = body.folder_id if "folder_id" in body.model_fields_set else None
    detail, _audit = resources.create_resource(db, body.url, body.title, folder_id)
    return _detail(detail)


@router.get("/resources/{resource_id}")
def get_resource(
    db: Annotated[Database, Depends(get_db)], resource_id: ResourceId
) -> ResourceDetailOut:
    """One resource with every source folder it occurs in and every workspace folder it is in."""
    return _detail(resources.get_resource(db, resource_id))


@router.patch("/resources/{resource_id}")
def update_resource(
    db: Annotated[Database, Depends(get_db)], resource_id: ResourceId, body: UpdateResourceIn
) -> ResourceDetailOut:
    """Change the title, the address, or both. A new title is locked against automatic changes."""
    changes = body.changes()
    if not changes:
        raise invalid("empty_patch", "请求里没有任何要修改的字段")
    detail, _audit = resources.update_resource(db, resource_id, **changes)
    return _detail(detail)


@router.delete("/resources/{resource_id}")
def delete_resource(
    db: Annotated[Database, Depends(get_db)], resource_id: ResourceId
) -> DeleteResult:
    """Delete a resource: it leaves the workspace, and the row goes unless a source still has it."""
    result = resources.delete_resource(db, resource_id)
    return DeleteResult(
        workspace_items_removed=result.workspace_items_removed,
        resource_deleted=result.resource_deleted,
        audit_id=result.audit_id,
    )


@router.post("/export/html")
def export_as_html(db: Annotated[Database, Depends(get_db)], body: ExportIn) -> Response:
    """Write part of the workspace, or a read-only source snapshot, as importable bookmark HTML."""
    missing: int | None = None
    if body.scope == "source":
        if body.source_id is None:
            raise invalid("source_id_required", "来源导出需要在 scope=source 时给出 source_id")
        nodes, missing = export.export_source_nodes(
            db,
            body.source_id,
            folder_id=body.folder_id,
            expected_revision=body.expected_revision,
            allow_incomplete=body.allow_incomplete,
        )
    elif body.source_id is not None:
        # The old scopes never knew a source_id: rejecting it is better than
        # silently exporting something other than what the caller named.
        raise invalid(
            "source_id_requires_source_scope", "旧导出范围只接受工作区数据，不能同时给出 source_id"
        )
    else:
        nodes = export.export_nodes(
            db,
            scope=body.scope,
            folder_id=body.folder_id,
            item_ids=body.item_ids,
            resource_ids=body.resource_ids,
        )
    headers = {"Content-Disposition": f'attachment; filename="bookmarkflow-{body.scope}.html"'}
    if missing is not None:
        # Always sent for a source: zero says every address is the source's own.
        headers[ORIGINAL_URL_MISSING_HEADER] = str(missing)
    if body.scope in ("items", "resources"):
        # A selection may name ids that no longer exist; report what was actually written so the
        # client can say "exported N, skipped M" instead of implying the whole selection went out.
        requested = body.item_ids if body.scope == "items" else body.resource_ids
        wanted = len(dict.fromkeys(requested or []))
        headers["X-BookmarkFlow-Exported"] = str(len(nodes))
        headers["X-BookmarkFlow-Skipped"] = str(max(0, wanted - len(nodes)))
    return Response(
        content=export_html(nodes), media_type="text/html; charset=utf-8", headers=headers
    )


def _detail(detail: ResourceDetail) -> ResourceDetailOut:
    return ResourceDetailOut.model_validate(detail)
