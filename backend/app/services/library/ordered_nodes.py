"""The shared ordered-node layer: mixed folder/bookmark children of one scope.

A node is identified by ``(kind, id)``: the same numeric id may belong to a folder and to a
bookmark in one parent. Within a parent the stored ``position`` is a single sequence over both
kinds (Task 2 wrote it that way); on a tie a bookmark sorts before a folder, then by id.

Source mirrors carry a snapshot revision; the workspace has no snapshot and always reads as
``workspace`` fidelity. Every read of one page runs in a single SQLite read transaction, so the
scope check, the revision check, the count and the page see the same state.
"""

import sqlite3
from dataclasses import dataclass
from typing import Literal

from app.db import Database
from app.errors import ApiError, conflict, not_found
from app.services.library.types import (
    LIKE_ESCAPE,
    ParsedFolder,
    ParsedItem,
    ParsedNode,
    clamp_page,
    like_contains,
    split_terms,
)


@dataclass(frozen=True)
class NodeRef:
    """A node inside one scope; the kind is part of the identity."""

    kind: Literal["folder", "bookmark"]
    id: int


@dataclass(frozen=True)
class NodeScope:
    """Where a node lives: one source mirror, or the workspace."""

    kind: Literal["source", "workspace"]
    source_id: int | None = None


@dataclass
class NodeRow:
    """One child node as a page shows it; folder-only fields are None for bookmarks."""

    ref: NodeRef
    parent_id: int
    position: int
    title: str
    resource_id: int | None
    original_title: str | None
    original_url: str | None
    url: str | None
    added_at: str | None
    root_kind: str | None


@dataclass
class ChildrenPage:
    """One page of children plus how faithful the order is and which snapshot it came from."""

    items: list[NodeRow]
    total: int
    limit: int
    offset: int
    order_fidelity: str
    revision: int | None


# One row shape for both kinds: the union is filtered, counted, ordered and paged as a whole.
_SOURCE_CHILDREN = """
SELECT 'folder' AS kind, f.id AS id, f.parent_id AS parent_id, f.position AS position,
       f.name AS title, NULL AS resource_id, NULL AS original_title, NULL AS original_url,
       NULL AS url, f.added_at AS added_at, f.root_kind AS root_kind,
       f.external_id AS external_id, f.external_guid AS external_guid,
       NULL AS resource_title
FROM folders f WHERE f.source_id = ?
UNION ALL
SELECT 'bookmark', i.id, i.folder_id, i.position, i.original_title, i.resource_id,
       i.original_title, i.original_url, r.url, i.added_at, NULL,
       i.external_id, i.external_guid, r.title
FROM items i JOIN resources r ON r.id = i.resource_id WHERE i.source_id = ?
"""

_WORKSPACE_CHILDREN = """
SELECT 'folder' AS kind, f.id AS id, f.parent_id AS parent_id, f.position AS position,
       f.name AS title, NULL AS resource_id, NULL AS original_title, NULL AS original_url,
       NULL AS url, f.created_at AS added_at, NULL AS root_kind,
       '' AS external_id, NULL AS external_guid, NULL AS resource_title
FROM ws_folders f
UNION ALL
SELECT 'bookmark', w.id, w.folder_id, w.position, COALESCE(w.original_title, r.title),
       w.resource_id, w.original_title, w.original_url, r.url, w.added_at, NULL,
       NULL, NULL, r.title
FROM ws_items w JOIN resources r ON r.id = w.resource_id
"""


def list_children(
    db: Database,
    scope: NodeScope,
    parent_id: int = 0,
    *,
    q: str = "",
    limit: int = 50,
    offset: int = 0,
    expected_revision: int | None = None,
) -> ChildrenPage:
    """One page of the children of ``parent_id`` (0 is the virtual root) in stored order.

    ``q`` keeps the nodes whose title or address contains every word. An unknown source raises
    404 ``source_not_found``; a parent outside the scope 404 ``node_not_found``; a given
    ``expected_revision`` that is not the source's current revision 409 ``source_snapshot_changed``
    (a workspace or legacy source has no revision, so any expected value is stale).
    """
    limit, offset = clamp_page(limit, offset)
    conn = db.connect()
    try:
        conn.execute("BEGIN")
        try:
            fidelity, revision = _scope_info(conn, scope)
            if expected_revision is not None and revision != expected_revision:
                raise conflict(
                    "source_snapshot_changed",
                    f"来源快照已经变化（当前修订号 {revision}），请重新读取后再试",
                )
            _require_parent(conn, scope, parent_id)
            union, params = _children_sql(scope)
            where, where_params = _where(parent_id, q)
            total = conn.execute(
                f"SELECT COUNT(*) FROM ({union}) AS nodes{where}", [*params, *where_params]
            ).fetchone()[0]
            rows = conn.execute(
                f"SELECT * FROM ({union}) AS nodes{where} "
                "ORDER BY position, kind, id LIMIT ? OFFSET ?",
                [*params, *where_params, limit, offset],
            ).fetchall()
        finally:
            conn.rollback()
    finally:
        conn.close()
    return ChildrenPage(
        items=[_row(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
        order_fidelity=fidelity,
        revision=revision,
    )


def get_node(conn: sqlite3.Connection, scope: NodeScope, ref: NodeRef) -> NodeRow:
    """One node of ``scope`` on the caller's connection; 404 ``node_not_found`` when absent."""
    _scope_info(conn, scope)
    union, params = _children_sql(scope)
    row = conn.execute(
        f"SELECT * FROM ({union}) AS nodes WHERE kind = ? AND id = ?",
        [*params, ref.kind, ref.id],
    ).fetchone()
    if row is None:
        raise _node_not_found(ref)
    return _row(row)


def read_subtree(
    conn: sqlite3.Connection, scope: NodeScope, parent_id: int = 0
) -> list[ParsedNode]:
    """Every node below ``parent_id`` as parsed nodes, in stored mixed order.

    Source items carry the resource id, the input title and the input address, so a copy needs
    no lookup by URL. A parent outside the scope raises 404 ``node_not_found``.
    """
    _scope_info(conn, scope)
    _require_parent(conn, scope, parent_id)
    union, params = _children_sql(scope)
    rows = conn.execute(
        f"SELECT * FROM ({union}) AS nodes ORDER BY parent_id, position, kind, id", params
    ).fetchall()
    children: dict[int, list[sqlite3.Row]] = {}
    for row in rows:
        children.setdefault(row["parent_id"], []).append(row)

    def build(pid: int) -> list[ParsedNode]:
        nodes: list[ParsedNode] = []
        for row in children.get(pid, ()):
            if row["kind"] == "folder":
                nodes.append(
                    ParsedFolder(
                        name=row["title"],
                        children=build(row["id"]),
                        external_id=row["external_id"] or "",
                        added_at=row["added_at"],
                        root_kind=row["root_kind"],
                        external_guid=row["external_guid"],
                    )
                )
                continue
            nodes.append(
                ParsedItem(
                    url=row["url"],
                    title=row["title"],
                    added_at=row["added_at"],
                    original_url=row["original_url"],
                    external_id=row["external_id"],
                    external_guid=row["external_guid"],
                    resource_id=row["resource_id"],
                )
            )
        return nodes

    return build(parent_id)


def _children_sql(scope: NodeScope) -> tuple[str, list[object]]:
    """The union of folders and items of ``scope`` and the parameters it binds."""
    if scope.kind == "workspace":
        return _WORKSPACE_CHILDREN, []
    if scope.source_id is None:
        raise _source_not_found(None)
    return _SOURCE_CHILDREN, [scope.source_id, scope.source_id]


def _scope_info(conn: sqlite3.Connection, scope: NodeScope) -> tuple[str, int | None]:
    """``(order_fidelity, revision)`` of the scope.

    An unknown source is 404 ``source_not_found``.
    """
    if scope.kind == "workspace":
        return "workspace", None
    if scope.source_id is None:
        raise _source_not_found(None)
    row = conn.execute(
        "SELECT order_origin, revision FROM sources WHERE id = ?", (scope.source_id,)
    ).fetchone()
    if row is None:
        raise _source_not_found(scope.source_id)
    fidelity = "original" if row["order_origin"] == "input" else "legacy"
    return fidelity, row["revision"]


def _require_parent(conn: sqlite3.Connection, scope: NodeScope, parent_id: int) -> None:
    """0 is the virtual root; any other parent must be a folder of this very scope."""
    if parent_id == 0:
        return
    if scope.kind == "workspace":
        found = conn.execute("SELECT 1 FROM ws_folders WHERE id = ?", (parent_id,)).fetchone()
    else:
        found = conn.execute(
            "SELECT 1 FROM folders WHERE id = ? AND source_id = ?",
            (parent_id, scope.source_id),
        ).fetchone()
    if found is None:
        raise not_found(f"节点不存在（id = {parent_id}）", code="node_not_found")


def _where(parent_id: int, q: str) -> tuple[str, list[object]]:
    """``WHERE`` clauses and parameters for the parent and every query word.

    A bookmark may show a snapshot title while its resource carries another one (a copy
    whose input title was empty), so the resource title is searchable too, as in ``/items``.
    """
    clauses = ["parent_id = ?"]
    params: list[object] = [parent_id]
    escape = LIKE_ESCAPE
    for term in split_terms(q):
        pattern = like_contains(term)
        clauses.append(
            f"(title LIKE ? ESCAPE '{escape}' OR resource_title LIKE ? ESCAPE '{escape}'"
            f" OR url LIKE ? ESCAPE '{escape}')"
        )
        params += [pattern, pattern, pattern]
    return f" WHERE {' AND '.join(clauses)}", params


def _row(row: sqlite3.Row) -> NodeRow:
    return NodeRow(
        ref=NodeRef(kind=row["kind"], id=row["id"]),
        parent_id=row["parent_id"],
        position=row["position"],
        title=row["title"],
        resource_id=row["resource_id"],
        original_title=row["original_title"],
        original_url=row["original_url"],
        url=row["url"],
        added_at=row["added_at"],
        root_kind=row["root_kind"],
    )


def _source_not_found(source_id: int | None) -> ApiError:
    return not_found(f"来源不存在（id = {source_id}）", code="source_not_found")


def _node_not_found(ref: NodeRef) -> ApiError:
    return not_found(
        f"节点不存在（{ref.kind} id = {ref.id}）", code="node_not_found"
    )
