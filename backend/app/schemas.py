"""REST request and response models: design §6.5 and the bodies of §6.1–§6.4.

The service layer returns dataclasses whose fields have the same names as the models here. Models
that mirror one inherit ``OutModel`` and are built with ``Model.model_validate(dataclass)``. Input
models are plain pydantic models; a route unpacks them into the keyword arguments of a service call.

Omitted versus null
-------------------
* **PATCH bodies** (subclasses of ``PatchIn``) declare every field as ``X | None = None``. A field
  absent from the JSON means "leave the stored value alone". An explicit ``null`` is refused with
  422, because no patchable field has a null state. The route forwards what was sent:
  ``update_resource(db, resource_id, **body.changes())``.
* **Folder targets that may be absent** keep the two cases apart on purpose.
  ``CreateResourceIn.folder_id`` omitted or ``null`` means "create the resource only", ``0`` means
  "also file it in the workspace root"; a route tells them apart with
  ``"folder_id" in body.model_fields_set``. ``CopySourceIn.source_folder_id`` must be present and
  may be ``null`` (the whole source) or ``0`` (only what lies loose in the source root).
* **Everywhere else** an omitted optional field and an explicit ``null`` both mean "not given".
* **List queries**: ``folder`` is a folder id or ``root`` for id 0 (``FolderQuery``); omitted, it is
  ``None`` and the service decides what that covers. ``limit`` defaults to ``DEFAULT_PAGE_SIZE`` and
  is capped at ``MAX_PAGE_SIZE``; ``offset`` counts from 0.
"""

from typing import Annotated, Any, Literal, Self

from fastapi import Query
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

MAX_PAGE_SIZE = 500
DEFAULT_PAGE_SIZE = 50


# ---------------------------------------------------------------- shared shapes


class OutModel(BaseModel):
    """Base of the models that mirror a service dataclass.

    The fields keep the names of the dataclass, and the model is filled from its attributes.
    """

    model_config = ConfigDict(from_attributes=True)


class Page[T](OutModel):
    """One page of a list, e.g. ``Page[ItemRowOut]``; the service returns the same shape."""

    total: int
    items: list[T]
    limit: int
    offset: int


class PatchIn(BaseModel):
    """Base of every PATCH body.

    A field that is absent is left unchanged; an explicit ``null`` is an error.
    """

    @model_validator(mode="after")
    def _refuse_null(self) -> Self:
        nulls = sorted(
            name
            for name in type(self).model_fields
            if name in self.model_fields_set and getattr(self, name) is None
        )
        if nulls:
            raise ValueError(f"这些字段不能显式传 null（不想修改就不要传）：{', '.join(nulls)}")
        return self

    def changes(self) -> dict[str, Any]:
        """The fields the request carried, as keyword arguments for the service call."""
        return {
            name: getattr(self, name)
            for name in type(self).model_fields
            if name in self.model_fields_set
        }


def _folder_id(value: object) -> object:
    """``root`` stands for folder id 0; anything else is left to the usual integer parsing."""
    if isinstance(value, str) and value.strip().lower() == "root":
        return 0
    return value


FolderQuery = Annotated[int | None, Query(), BeforeValidator(_folder_id)]
"""``?folder=<id>``: a folder id, ``root`` for 0, or absent (``None``)."""
LimitQuery = Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)]
OffsetQuery = Annotated[int, Query(ge=0)]


# ---------------------------------------------------------------- §6.5 data structures


class SourceInfoOut(OutModel):
    """A source: a browser profile or an imported HTML file, with the counts of its mirror."""

    id: int
    kind: str
    name: str
    location: str
    profile: str
    imported_at: str
    item_count: int
    folder_count: int


class FolderNodeOut(OutModel):
    """A folder of a source mirror; ``count`` counts its own items, ``total`` those below it."""

    id: int
    name: str
    position: int
    added_at: str | None
    count: int
    total: int
    children: list["FolderNodeOut"] = Field(default_factory=list)


class WsFolderNodeOut(OutModel):
    """A folder of the workspace tree; ``count`` and ``total`` as in ``FolderNodeOut``."""

    id: int
    name: str
    position: int
    count: int
    total: int
    children: list["WsFolderNodeOut"] = Field(default_factory=list)


class WsFolderOut(OutModel):
    """A workspace folder as it is stored."""

    id: int
    parent_id: int
    name: str
    position: int


class ImportReportOut(OutModel):
    """What one imported file or profile became: a new source, or a replacement of an old one."""

    source_id: int
    kind: str
    name: str
    replaced: bool
    folders: int
    items: int
    resources_new: int
    resources_existing: int
    skipped: dict[str, int]
    duration_ms: int
    ok: bool = True
    error: str | None = None
    error_code: str | None = None


class ItemRowOut(OutModel):
    """One line of a source folder: a resource as that source recorded it."""

    item_id: int
    folder_id: int
    resource_id: int
    url: str
    title: str
    original_title: str
    display_title: str
    added_at: str | None
    position: int
    other_source_count: int
    workspace_folder_count: int


class WsItemRowOut(OutModel):
    """One line of a workspace folder."""

    item_id: int
    folder_id: int
    resource_id: int
    url: str
    title: str
    display_title: str
    added_at: str | None
    position: int
    source_names: list[str] = Field(default_factory=list)


class NodeRefOut(OutModel):
    """A node inside one scope; the kind is part of its identity."""

    kind: Literal["folder", "bookmark"]
    id: int


class NodeRowOut(OutModel):
    """One child node of a source mirror or of the workspace, folders and bookmarks mixed."""

    ref: NodeRefOut
    parent_id: int
    position: int
    title: str
    resource_id: int | None
    original_title: str | None
    original_url: str | None
    url: str | None
    added_at: str | None
    root_kind: str | None


class ChildrenPageOut(OutModel):
    """One page of children, with how faithful the order is and its snapshot revision."""

    items: list[NodeRowOut]
    total: int
    limit: int
    offset: int
    order_fidelity: str
    revision: int | None


class ResourceRowOut(OutModel):
    """One line of the resource list."""

    id: int
    url: str
    title: str
    display_title: str
    source_count: int
    source_names: list[str] = Field(default_factory=list)
    in_workspace: bool
    created_at: str


class OccurrenceOut(OutModel):
    """One appearance of a resource inside a source mirror."""

    source_id: int
    source_name: str
    folder_path: str
    original_title: str
    added_at: str | None


class ResourceDetailOut(OutModel):
    """A resource with every place it occurs. ``title_locked`` is 1 in the service layer."""

    id: int
    url: str
    title: str
    title_locked: bool
    created_at: str
    updated_at: str
    in_workspace: bool
    occurrences: list[OccurrenceOut] = Field(default_factory=list)
    workspace_folder_ids: list[int] = Field(default_factory=list)


class CopyResult(OutModel):
    added: list[WsItemRowOut]
    skipped_existing: int


class MoveResult(OutModel):
    moved: list[WsItemRowOut]
    merged: int


class RemoveResult(OutModel):
    removed: int
    audit_id: int


class DeleteResult(OutModel):
    workspace_items_removed: int
    resource_deleted: bool
    audit_id: int


class UndoResult(OutModel):
    ok: bool
    undone_action: str
    label: str


class BackupInfoOut(OutModel):
    filename: str
    size_bytes: int
    created_at: str


class AuditEntryOut(OutModel):
    id: int
    action: str
    label: str
    actor: str
    undoable: bool
    undone_at: str | None
    created_at: str


class StatsOut(OutModel):
    """Numbers for the dashboard, with the sources and the latest history entries."""

    resources: int
    workspace_items: int
    workspace_folders: int
    duplicates_cross_source: int
    storage_bytes: int
    sources: list[SourceInfoOut]
    recent_history: list[AuditEntryOut]


# ---------------------------------------------------------------- §6.1 system


class HealthOut(OutModel):
    status: str = "ok"
    version: str
    schema_version: int


class HistoryOut(OutModel):
    items: list[AuditEntryOut]
    undo_top_id: int | None


# ---------------------------------------------------------------- §6.2 sources


class BrowserProfileOut(OutModel):
    """A browser profile that owns bookmarks.

    ``skip_reason`` appears only for a profile whose file could not be decoded;
    a healthy profile keeps the historical three-field shape.
    """

    profile: str
    profile_name: str
    bookmark_count: int
    skip_reason: str | None = None


class DiscoveredBrowserOut(OutModel):
    """A browser installed on this machine and the profiles found under it."""

    kind: str
    label: str
    profiles: list[BrowserProfileOut] = Field(default_factory=list)


class DiscoverOut(OutModel):
    browsers: list[DiscoveredBrowserOut] = Field(default_factory=list)


class ScanTargetIn(BaseModel):
    """One profile to import, named as ``/api/sources/discover`` reported it."""

    kind: str
    profile: str


class ScanIn(BaseModel):
    targets: list[ScanTargetIn]
    allow_empty_replace: bool = False


class ReportsOut(BaseModel):
    reports: list[ImportReportOut]


class DeleteSourceOut(BaseModel):
    ok: bool = True
    backup: str | None


# ---------------------------------------------------------------- §6.3 workspace


class CreateFolderIn(BaseModel):
    name: str
    parent_id: int = 0


class UpdateFolderIn(PatchIn):
    """Fields to change on a workspace folder; ``position`` means the index after the move."""

    name: str | None = None
    parent_id: int | None = None
    position: int | None = None


class DeleteFolderOut(BaseModel):
    ok: bool = True
    removed_items: int
    audit_id: int


class AddItemIn(BaseModel):
    resource_id: int
    folder_id: int = 0


class CopyIn(BaseModel):
    resource_ids: list[int]
    target_folder_id: int = 0


class CopySourceIn(BaseModel):
    source_id: int
    source_folder_id: int | None
    target_folder_id: int = 0


class MoveIn(BaseModel):
    item_ids: list[int]
    target_folder_id: int = 0


class RemoveIn(BaseModel):
    item_ids: list[int]


class NodeRefIn(BaseModel):
    """A node inside the workspace; the kind is part of its identity."""

    kind: Literal["folder", "bookmark"]
    id: int


class MoveNodeIn(BaseModel):
    """A drop expressed with an anchor: before/after a sibling, or inside a folder.

    ``inside`` uses the target folder itself as ``anchor``; for the virtual root
    (``target_parent_id`` 0) the anchor is omitted.
    """

    node: NodeRefIn
    destination: Literal["before", "after", "inside"]
    anchor: NodeRefIn | None = None
    expected_parent_id: int = 0
    target_parent_id: int = 0


class MoveNodeOut(BaseModel):
    """``audit_id`` is None when the request left the workspace exactly as it was."""

    audit_id: int | None


class CopySourceStructureIn(BaseModel):
    """Copy a source snapshot faithfully; ``source_ref`` null means the whole source."""

    source_id: int
    source_ref: NodeRefIn | None = None
    target_parent_id: int = 0
    expected_revision: int


class StructureCopyOut(BaseModel):
    added: list[WsItemRowOut]
    folder_ids: list[int]
    audit_id: int | None


# ---------------------------------------------------------------- §6.4 resources, export


class UpdateResourceIn(PatchIn):
    title: str | None = None
    url: str | None = None


class CreateResourceIn(BaseModel):
    """Body of a new resource.

    ``folder_id`` absent or ``null`` creates the resource only; ``0`` also puts it in the root.
    """

    url: str
    title: str = ""
    folder_id: int | None = None


class ExportIn(BaseModel):
    """What to export: the workspace, one workspace folder (``folder_id``), the chosen items,
    the chosen resources, or one read-only source snapshot (``source_id``; ``folder_id`` narrows
    it to a source folder, ``expected_revision`` refuses a stale snapshot and ``allow_incomplete``
    accepts substituting the resource's current address for an unknown original one).
    """

    scope: Literal["workspace", "folder", "items", "resources", "source"]
    source_id: int | None = None
    folder_id: int | None = None
    item_ids: list[int] | None = None
    resource_ids: list[int] | None = None
    expected_revision: int | None = None
    allow_incomplete: bool = False
