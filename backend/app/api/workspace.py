"""Workspace endpoints (design §6.3): the tree, folders, and the items filed in them."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, status

from app.api.deps import get_db
from app.db import Database
from app.errors import invalid
from app.schemas import (
    DEFAULT_PAGE_SIZE,
    AddItemIn,
    CopyIn,
    CopyResult,
    CopySourceIn,
    CreateFolderIn,
    DeleteFolderOut,
    FolderQuery,
    LimitQuery,
    MoveIn,
    MoveResult,
    OffsetQuery,
    Page,
    RemoveIn,
    RemoveResult,
    UpdateFolderIn,
    WsFolderNodeOut,
    WsFolderOut,
    WsItemRowOut,
)
from app.services.library import workspace
from app.services.library.types import Page as ServicePage
from app.services.library.workspace import CopyResult as CopyData
from app.services.library.workspace import MoveResult as MoveData
from app.services.library.workspace import RemoveResult as RemoveData
from app.services.library.workspace import (
    WsFolder,
    WsItemRow,
)

router = APIRouter()

FolderId = Annotated[int, Path(ge=1)]
"""Path parameter of a workspace folder: ids start at 1, so 0 or a negative number is invalid."""


@router.get("/workspace/tree")
def tree(db: Annotated[Database, Depends(get_db)]) -> list[WsFolderNodeOut]:
    """The whole workspace tree, each folder with its own and its total item count."""
    return [WsFolderNodeOut.model_validate(node) for node in workspace.get_workspace_tree(db)]


@router.post("/workspace/folders", status_code=status.HTTP_201_CREATED)
def create_folder(
    db: Annotated[Database, Depends(get_db)], body: CreateFolderIn
) -> WsFolderOut:
    """Create a folder under ``parent_id`` (0, the default, is the workspace root)."""
    folder, _audit = workspace.create_folder(db, body.name, body.parent_id)
    return _folder(folder)


@router.patch("/workspace/folders/{folder_id}")
def update_folder(
    db: Annotated[Database, Depends(get_db)], folder_id: FolderId, body: UpdateFolderIn
) -> WsFolderOut:
    """Rename a folder, move it, or both.

    ``position`` is the index the folder takes among the subfolders of its new parent, counting
    after it has left its old place; without it the folder goes last.
    """
    changes = body.changes()
    if not changes:
        raise invalid("empty_patch", "请求里没有任何要修改的字段")
    folder: WsFolder | None = None
    if "name" in changes:
        folder, _audit = workspace.rename_folder(db, folder_id, changes["name"])
    if "parent_id" in changes or "position" in changes:
        parent = changes.get("parent_id")
        if parent is None:
            parent = workspace.get_folder(db, folder_id).parent_id
        folder, _audit = workspace.move_folder(db, folder_id, parent, changes.get("position"))
    assert folder is not None  # "not changes" already returned, so one branch ran
    return _folder(folder)


@router.delete("/workspace/folders/{folder_id}")
def delete_folder(
    db: Annotated[Database, Depends(get_db)], folder_id: FolderId
) -> DeleteFolderOut:
    """Delete a folder and its subfolders; their items leave the workspace, after a backup."""
    removed, audit_id = workspace.delete_folder(db, folder_id)
    return DeleteFolderOut(removed_items=removed, audit_id=audit_id)


@router.get("/workspace/items")
def list_items(
    db: Annotated[Database, Depends(get_db)],
    folder: FolderQuery = None,
    q: str = "",
    limit: LimitQuery = DEFAULT_PAGE_SIZE,
    offset: OffsetQuery = 0,
) -> Page[WsItemRowOut]:
    """Items filed in the workspace: all of them, the root only (``folder=root``), or one folder."""
    page = workspace.list_items(db, folder_id=folder, q=q, limit=limit, offset=offset)
    return _item_page(page)


@router.post("/workspace/items", status_code=status.HTTP_201_CREATED)
def add_item(db: Annotated[Database, Depends(get_db)], body: AddItemIn) -> WsItemRowOut:
    """File an existing resource into a workspace folder; 409 when it is already there."""
    item, _audit = workspace.add_item(db, body.resource_id, body.folder_id)
    return WsItemRowOut.model_validate(item)


@router.post("/workspace/items/copy")
def copy_resources(db: Annotated[Database, Depends(get_db)], body: CopyIn) -> CopyResult:
    """Copy resources into a workspace folder; ones already there are skipped and counted."""
    return _copy(workspace.copy_resources(db, body.resource_ids, body.target_folder_id))


@router.post("/workspace/items/copy-source")
def copy_source_folder(
    db: Annotated[Database, Depends(get_db)], body: CopySourceIn
) -> CopyResult:
    """Copy a source folder, or the whole source (``source_folder_id`` null), into the workspace."""
    result = workspace.copy_source_folder(
        db, body.source_id, body.source_folder_id, body.target_folder_id
    )
    return _copy(result)


@router.post("/workspace/items/move")
def move_items(db: Annotated[Database, Depends(get_db)], body: MoveIn) -> MoveResult:
    """Move workspace items; one whose resource is already in the target is merged away."""
    return _move(workspace.move_items(db, body.item_ids, body.target_folder_id))


@router.post("/workspace/items/remove")
def remove_items(db: Annotated[Database, Depends(get_db)], body: RemoveIn) -> RemoveResult:
    """Take items out of the workspace, after a backup; their resources stay in the sources."""
    return _remove(workspace.remove_items(db, body.item_ids))


def _folder(folder: WsFolder) -> WsFolderOut:
    return WsFolderOut.model_validate(folder)


def _item_page(page: ServicePage[WsItemRow]) -> Page[WsItemRowOut]:
    return Page[WsItemRowOut](
        total=page.total,
        items=[WsItemRowOut.model_validate(item) for item in page.items],
        limit=page.limit,
        offset=page.offset,
    )


def _copy(result: CopyData) -> CopyResult:
    return CopyResult(
        added=[WsItemRowOut.model_validate(item) for item in result.added],
        skipped_existing=result.skipped_existing,
    )


def _move(result: MoveData) -> MoveResult:
    return MoveResult(
        moved=[WsItemRowOut.model_validate(item) for item in result.moved],
        merged=result.merged,
    )


def _remove(result: RemoveData) -> RemoveResult:
    return RemoveResult(removed=result.removed, audit_id=result.audit_id)
