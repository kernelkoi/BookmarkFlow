"""Workspace endpoints (design §6.3): the tree, folders, and the items filed in them."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, status

from app.api.deps import get_db
from app.db import Database
from app.errors import invalid
from app.schemas import (
    DEFAULT_PAGE_SIZE,
    AddItemIn,
    ChildrenPageOut,
    CopyIn,
    CopyResult,
    CopySourceIn,
    CopySourceStructureIn,
    CreateFolderIn,
    DeleteFolderOut,
    FolderQuery,
    LimitQuery,
    MoveIn,
    MoveNodeIn,
    MoveNodeOut,
    MoveResult,
    OffsetQuery,
    Page,
    RemoveIn,
    RemoveResult,
    StructureCopyOut,
    UpdateFolderIn,
    WsFolderNodeOut,
    WsFolderOut,
    WsItemRowOut,
)
from app.services.library import ordered_nodes, workspace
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
    # One transaction: the final state is checked before either change is written.
    folder, _audit = workspace.update_folder(
        db,
        folder_id,
        name=changes.get("name"),
        parent_id=changes.get("parent_id"),
        position=changes.get("position"),
    )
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


@router.get("/workspace/children")
def children(
    db: Annotated[Database, Depends(get_db)],
    parent_id: Annotated[int, Query(ge=0)] = 0,
    q: str = "",
    limit: LimitQuery = DEFAULT_PAGE_SIZE,
    offset: OffsetQuery = 0,
) -> ChildrenPageOut:
    """Children of one workspace node (0 is the virtual root), folders and items mixed."""
    page = ordered_nodes.list_children(
        db, ordered_nodes.NodeScope(kind="workspace"), parent_id, q=q, limit=limit, offset=offset
    )
    return ChildrenPageOut.model_validate(page)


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


@router.post("/workspace/nodes/move")
def move_node(db: Annotated[Database, Depends(get_db)], body: MoveNodeIn) -> MoveNodeOut:
    """Move one folder or bookmark next to an anchor, or into a folder."""
    anchor = None
    if body.anchor is not None:
        anchor = ordered_nodes.NodeRef(kind=body.anchor.kind, id=body.anchor.id)
    audit_id = workspace.move_node(
        db,
        ordered_nodes.NodeRef(kind=body.node.kind, id=body.node.id),
        destination=body.destination,
        anchor=anchor,
        expected_parent_id=body.expected_parent_id,
        target_parent_id=body.target_parent_id,
    )
    return MoveNodeOut(audit_id=audit_id)


@router.post("/workspace/nodes/copy-source")
def copy_source_structure(
    db: Annotated[Database, Depends(get_db)], body: CopySourceStructureIn
) -> StructureCopyOut:
    """Copy a source snapshot faithfully: names, duplicates, empty folders, order."""
    source_ref = None
    if body.source_ref is not None:
        source_ref = ordered_nodes.NodeRef(kind=body.source_ref.kind, id=body.source_ref.id)
    result = workspace.copy_source_structure(
        db,
        body.source_id,
        source_ref,
        body.target_parent_id,
        expected_revision=body.expected_revision,
    )
    return StructureCopyOut(
        added=[WsItemRowOut.model_validate(item) for item in result.added],
        folder_ids=result.folder_ids,
        audit_id=result.audit_id,
    )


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
