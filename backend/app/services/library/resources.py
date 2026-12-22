"""Resources: one row per normalized URL, shared by source mirrors and the workspace."""

import sqlite3
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from typing import Any

from app.db import Database
from app.errors import ApiError, conflict, invalid, not_found
from app.services.audit import UNDO_VERSION, record
from app.services.backup import create_backup
from app.services.library.types import (
    LIKE_ESCAPE,
    Page,
    chunked,
    clamp_page,
    fold_whitespace,
    like_contains,
    split_terms,
)
from app.services.library.urls import REJECT_MESSAGES, classify_url

_NOW = "strftime('%Y-%m-%dT%H:%M:%SZ', 'now')"

_ORPHANS_SQL = """
SELECT r.* FROM resources r
WHERE NOT EXISTS (SELECT 1 FROM items i WHERE i.resource_id = r.id)
  AND NOT EXISTS (SELECT 1 FROM ws_items w WHERE w.resource_id = r.id)
ORDER BY r.id
"""

_OCCURRENCES_SQL = """
SELECT i.source_id, s.name AS source_name, i.folder_id, i.original_title, i.added_at
FROM items i JOIN sources s ON s.id = i.source_id
WHERE i.resource_id = ?
ORDER BY i.source_id, i.position, i.id
"""

# Same as _OCCURRENCES_SQL but for a set of resources, grouped by resource_id for batch details.
_OCCURRENCES_IN_SQL = """
SELECT i.resource_id, i.source_id, s.name AS source_name, i.folder_id,
       i.original_title, i.added_at
FROM items i JOIN sources s ON s.id = i.source_id
WHERE i.resource_id IN ({placeholders})
ORDER BY i.resource_id, i.source_id, i.position, i.id
"""

_SOURCE_NAMES_SQL = """
SELECT DISTINCT i.resource_id, s.id AS source_id, s.name AS source_name
FROM items i JOIN sources s ON s.id = i.source_id
WHERE i.resource_id IN ({placeholders})
ORDER BY i.resource_id, s.id
"""

_RESOURCE_SELECT = """
SELECT r.id, r.url, r.title, r.created_at,
       EXISTS (SELECT 1 FROM ws_items w WHERE w.resource_id = r.id) AS in_workspace
FROM resources r
"""

# One page of legacy item rows. ``position`` is the item's index among the items of its
# folder in its source (folders do not count), ranked before the keyword filter and the
# page: the legacy position never renumbered around a query. ``{cte_where}`` binds the
# source (and folder) inside the CTE so the rank uses the source/folder/position index
# instead of materializing the whole table. Partition keys already include both columns,
# so the rank is unchanged.
_SOURCE_ITEM_PAGE = """
WITH ranked AS MATERIALIZED (
    SELECT i.id AS item_id, i.source_id, i.folder_id, i.resource_id, i.original_title,
           i.added_at,
           ROW_NUMBER() OVER (
               PARTITION BY i.source_id, i.folder_id ORDER BY i.position, i.id
           ) - 1 AS position
    FROM items i{cte_where}
)
SELECT i.item_id, i.folder_id, i.resource_id, r.url, r.title, i.original_title,
       i.added_at, i.position,
       (SELECT COUNT(DISTINCT i2.source_id) FROM items i2
        WHERE i2.resource_id = i.resource_id AND i2.source_id != i.source_id)
           AS other_source_count,
       (SELECT COUNT(DISTINCT w.folder_id) FROM ws_items w
        WHERE w.resource_id = i.resource_id) AS workspace_folder_count
FROM ranked i JOIN resources r ON r.id = i.resource_id
"""

# A query word must occur in the title or the address; LIKE folds ASCII case only.
_MATCH_TITLE_OR_URL = (
    f"(r.title LIKE ? ESCAPE '{LIKE_ESCAPE}' OR r.url LIKE ? ESCAPE '{LIKE_ESCAPE}')"
)


@dataclass
class Resource:
    id: int
    url: str
    url_norm: str
    title: str
    title_locked: int
    created_at: str
    updated_at: str


def get_or_create_resource(
    conn: sqlite3.Connection, url: str, title: str = ""
) -> tuple[Resource, bool]:
    """Find the resource for ``url`` (by normalized form) or create it.

    Returns ``(resource, created)``. The caller owns the transaction. An existing
    resource takes ``title`` only while its own title is empty and not locked;
    a URL that ``classify_url`` rejects raises 400 with the reject reason as code.
    """
    url_norm, reason = classify_url(url)
    if url_norm is None:
        assert reason is not None  # classify_url sets exactly one of the two
        raise invalid(reason, REJECT_MESSAGES[reason])
    # A whitespace-only title is no title: it must not occupy the resource name
    # and block a later real title from filling it.
    title = title if title and title.strip() else ""
    row = conn.execute("SELECT * FROM resources WHERE url_norm = ?", (url_norm,)).fetchone()
    if row is None:
        row = conn.execute(
            "INSERT INTO resources (url, url_norm, title, title_locked, created_at, updated_at) "
            f"VALUES (?, ?, ?, 0, {_NOW}, {_NOW}) RETURNING *",
            (url.strip(), url_norm, title),
        ).fetchone()
        return _resource(row), True
    resource = _resource(row)
    if title and not resource.title and not resource.title_locked:
        row = conn.execute(
            f"UPDATE resources SET title = ?, updated_at = {_NOW} WHERE id = ? RETURNING *",
            (title, resource.id),
        ).fetchone()
        return _resource(row), False
    return resource, False


def gc_orphan_resources(conn: sqlite3.Connection) -> list[Resource]:
    """Delete resources referenced by neither source items nor workspace items.

    Returns the deleted rows in id order so the caller can store them in undo data.
    """
    rows = conn.execute(_ORPHANS_SQL).fetchall()
    if not rows:
        return []
    conn.executemany("DELETE FROM resources WHERE id = ?", [(row["id"],) for row in rows])
    return [_resource(row) for row in rows]


@dataclass
class ResourceRow:
    """One line of a resource list."""

    id: int
    url: str
    title: str
    display_title: str
    source_count: int
    source_names: list[str]
    in_workspace: bool
    created_at: str


@dataclass
class Occurrence:
    """One appearance of a resource inside a source."""

    source_id: int
    source_name: str
    folder_path: str
    original_title: str
    added_at: str | None


@dataclass
class ResourceDetail:
    """A resource with every place it occurs."""

    id: int
    url: str
    title: str
    title_locked: int
    created_at: str
    updated_at: str
    in_workspace: bool
    occurrences: list[Occurrence]
    workspace_folder_ids: list[int]


@dataclass
class ItemRow:
    """One line of a source's item list: a resource as that source recorded it."""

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


@dataclass
class DeleteResult:
    """Outcome of deleting a resource."""

    workspace_items_removed: int
    resource_deleted: bool
    audit_id: int


# ---------------------------------------------------------------- reading


def display_title_of(title: str, url: str) -> str:
    """What lists show for a resource: its folded title, or its address while it has none.

    The stored title keeps the source's own whitespace; folding it here is a
    display concern, so the original value is never rewritten.
    """
    return fold_whitespace(title) or url


def get_resource(db: Database, resource_id: int) -> ResourceDetail:
    """One resource with every place it occurs; 404 ``resource_not_found`` otherwise."""
    with db.read_snapshot() as conn:
        return _resource_detail(conn, resource_id)


def _resource_detail(conn: sqlite3.Connection, resource_id: int) -> ResourceDetail:
    """``get_resource`` on the caller's connection, so every read shares its snapshot."""
    row = conn.execute("SELECT * FROM resources WHERE id = ?", (resource_id,)).fetchone()
    if row is None:
        raise _resource_not_found(resource_id)
    found = conn.execute(_OCCURRENCES_SQL, (resource_id,)).fetchall()
    folder_ids = [
        item[0]
        for item in conn.execute(
            "SELECT DISTINCT folder_id FROM ws_items WHERE resource_id = ? ORDER BY folder_id",
            (resource_id,),
        )
    ]
    return _detail_of(row, found, folder_ids, _paths_of(conn, [found]))


def get_resource_details(
    db: Database, resource_ids: list[int]
) -> dict[int, ResourceDetail]:
    """The details of many resources, fetched in a few queries instead of one per id.

    Returns ``{resource_id: ResourceDetail}`` for the ids that exist; the caller decides the
    order. Search uses this so a page of results does not cost one detail query per row.
    """
    with db.read_snapshot() as conn:
        return read_resource_details(conn, resource_ids)


def read_resource_details(
    conn: sqlite3.Connection, resource_ids: list[int]
) -> dict[int, ResourceDetail]:
    """``get_resource_details`` over an open connection, sharing the caller's snapshot."""
    wanted = list(dict.fromkeys(resource_ids))
    if not wanted:
        return {}
    rows: dict[int, sqlite3.Row] = {}
    occurrences: dict[int, list[sqlite3.Row]] = {}
    folders: dict[int, list[int]] = {}
    for chunk in chunked(wanted):
        placeholders = ",".join("?" * len(chunk))
        for row in conn.execute(
            f"SELECT * FROM resources WHERE id IN ({placeholders})", chunk
        ):
            rows[row["id"]] = row
        for row in conn.execute(_OCCURRENCES_IN_SQL.format(placeholders=placeholders), chunk):
            occurrences.setdefault(row["resource_id"], []).append(row)
        for resource_id, folder_id in conn.execute(
            f"SELECT DISTINCT resource_id, folder_id FROM ws_items "
            f"WHERE resource_id IN ({placeholders}) ORDER BY resource_id, folder_id",
            chunk,
        ):
            folders.setdefault(resource_id, []).append(folder_id)
    paths = _paths_of(conn, occurrences.values())
    return {
        resource_id: _detail_of(
            row,
            occurrences.get(resource_id, []),
            folders.get(resource_id, []),
            paths,
        )
        for resource_id, row in rows.items()
    }


def _paths_of(
    conn: sqlite3.Connection, occurrence_groups: Iterable[list[sqlite3.Row]]
) -> dict[int, str]:
    # Imported here: the sources module builds on this one.
    from app.services.library.sources import read_folder_paths

    folder_ids = [item["folder_id"] for items in occurrence_groups for item in items]
    return read_folder_paths(conn, folder_ids)


def _detail_of(
    row: sqlite3.Row,
    found: list[sqlite3.Row],
    folder_ids: list[int],
    paths: dict[int, str],
) -> ResourceDetail:
    return ResourceDetail(
        id=row["id"],
        url=row["url"],
        title=row["title"],
        title_locked=row["title_locked"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        in_workspace=bool(folder_ids),
        occurrences=[
            Occurrence(
                source_id=item["source_id"],
                source_name=item["source_name"],
                folder_path=paths.get(item["folder_id"], ""),
                original_title=item["original_title"],
                added_at=item["added_at"],
            )
            for item in found
        ],
        workspace_folder_ids=folder_ids,
    )


def find_resource(db: Database, url_or_id: str) -> ResourceDetail | None:
    """A resource by its id (all digits) or by its address; None when there is no such resource."""
    text = (url_or_id or "").strip()
    if not text:
        return None
    if text.isdigit():
        with db.read_snapshot() as conn:
            try:
                return _resource_detail(conn, int(text))
            except ApiError:
                return None
    url_norm, _reason = classify_url(text)
    if url_norm is None:
        return None
    with db.read_snapshot() as conn:
        row = conn.execute("SELECT id FROM resources WHERE url_norm = ?", (url_norm,)).fetchone()
        return _resource_detail(conn, int(row["id"])) if row is not None else None


def list_resources(
    db: Database,
    q: str = "",
    source_id: int | None = None,
    in_workspace: bool | None = None,
    limit: int = 50,
    offset: int = 0,
    *,
    duplicates_only: bool = False,
) -> Page[ResourceRow]:
    """A page of resources, newest first.

    ``source_id`` keeps the resources that occur in that source (404
    ``source_not_found`` for an unknown source), ``in_workspace`` those that
    are (not) in the workspace, and ``duplicates_only`` those occurring in two
    or more distinct sources. With words in ``q`` the search ranks the result
    instead (see ``search_resources``).
    """
    limit, offset = clamp_page(limit, offset)
    # Imported here: the search module builds on this one.
    from app.services.search import search_resource_page

    with db.read_snapshot() as conn:
        require_source(conn, source_id)
        clauses, params = resource_filters(
            source_id, in_workspace, duplicates_only=duplicates_only
        )
        if q.strip():
            return search_resource_page(conn, q, clauses, params, limit, offset)
        return resource_page(
            conn, clauses, params, "r.created_at DESC, r.id DESC", limit, offset
        )


def list_source_items(
    db: Database,
    source_id: int,
    folder_id: int | None = None,
    q: str = "",
    limit: int = 50,
    offset: int = 0,
) -> Page[ItemRow]:
    """A page of the items of one source, by folder, legacy position and id.

    ``folder_id`` None takes the whole source, 0 only the items loose in its
    root, any other id that folder of the source (404 ``folder_not_found``).
    ``position`` is the item's rank among the items of its folder as the source
    stored them, before ``q`` and the page are applied.
    ``other_source_count`` is the number of other sources holding the resource,
    ``workspace_folder_count`` the number of workspace folders it is in.
    """
    limit, offset = clamp_page(limit, offset)
    cte_clauses = ["i.source_id = ?"]
    cte_params: list[object] = [source_id]
    conn = db.connect()
    try:
        require_source(conn, source_id)
        if folder_id is not None:
            if (
                folder_id != 0
                and conn.execute(
                    "SELECT 1 FROM folders WHERE id = ? AND source_id = ?",
                    (folder_id, source_id),
                ).fetchone()
                is None
            ):
                raise _folder_not_found(folder_id)
            cte_clauses.append("i.folder_id = ?")
            cte_params.append(folder_id)
        term_clauses, term_params = match_terms(split_terms(q))
        cte_where = f" WHERE {' AND '.join(cte_clauses)}"
        outer_where = f" WHERE {' AND '.join(term_clauses)}" if term_clauses else ""
        total_where = f" WHERE {' AND '.join(cte_clauses + term_clauses)}"
        total = conn.execute(
            f"SELECT COUNT(*) FROM items i JOIN resources r ON r.id = i.resource_id{total_where}",
            [*cte_params, *term_params],
        ).fetchone()[0]
        rows = conn.execute(
            f"{_SOURCE_ITEM_PAGE.format(cte_where=cte_where)}{outer_where} "
            "ORDER BY i.folder_id, i.position, i.item_id LIMIT ? OFFSET ?",
            [*cte_params, *term_params, limit, offset],
        ).fetchall()
    finally:
        conn.close()
    return Page(
        items=[
            ItemRow(
                item_id=row["item_id"],
                folder_id=row["folder_id"],
                resource_id=row["resource_id"],
                url=row["url"],
                title=row["title"],
                original_title=row["original_title"],
                display_title=display_title_of(row["title"], row["url"]),
                added_at=row["added_at"],
                position=row["position"],
                other_source_count=row["other_source_count"],
                workspace_folder_count=row["workspace_folder_count"],
            )
            for row in rows
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


def require_source(conn: sqlite3.Connection, source_id: int | None) -> None:
    """Raise ``source_not_found`` unless ``source_id`` is None or names an existing source."""
    if source_id is None:
        return
    if conn.execute("SELECT 1 FROM sources WHERE id = ?", (source_id,)).fetchone() is None:
        raise _source_not_found(source_id)


def source_names_by_resource(
    conn: sqlite3.Connection, resource_ids: list[int]
) -> dict[int, list[str]]:
    """Names of the sources holding each resource, by resource id and in source id order."""
    names: dict[int, list[str]] = {}
    for chunk in chunked(resource_ids):
        placeholders = ",".join("?" * len(chunk))
        rows = conn.execute(_SOURCE_NAMES_SQL.format(placeholders=placeholders), chunk)
        for row in rows:
            names.setdefault(row["resource_id"], []).append(row["source_name"])
    return names


def match_terms(terms: list[str]) -> tuple[list[str], list[str]]:
    """``WHERE`` clauses and parameters for a keyword query over ``resources r``.

    Every term must occur in the title or in the address, as a substring; LIKE
    wildcards inside a term are quoted so they match themselves.
    """
    clauses: list[str] = []
    params: list[str] = []
    for term in terms:
        pattern = like_contains(term)
        clauses.append(_MATCH_TITLE_OR_URL)
        params += [pattern, pattern]
    return clauses, params


def resource_filters(
    source_id: int | None,
    in_workspace: bool | None,
    *,
    duplicates_only: bool = False,
) -> tuple[list[str], list[object]]:
    """Clauses and parameters keeping the resources of one source, (not) in the workspace,
    and/or occurring across multiple distinct sources.

    The clauses are to be joined with AND after ``FROM resources r``.
    """
    clauses: list[str] = []
    params: list[object] = []
    if source_id is not None:
        clauses.append(
            "EXISTS (SELECT 1 FROM items i WHERE i.resource_id = r.id AND i.source_id = ?)"
        )
        params.append(source_id)
    if in_workspace is not None:
        clause = "EXISTS (SELECT 1 FROM ws_items w WHERE w.resource_id = r.id)"
        clauses.append(clause if in_workspace else f"NOT {clause}")
    if duplicates_only:
        clauses.append(
            "r.id IN (SELECT i.resource_id FROM items i GROUP BY i.resource_id "
            "HAVING MIN(i.source_id) <> MAX(i.source_id))"
        )
    return clauses, params


def resource_page(
    conn: sqlite3.Connection,
    clauses: list[str],
    params: list[object],
    order: str,
    limit: int,
    offset: int,
) -> Page[ResourceRow]:
    """One page of the resources selected by ``clauses`` (over ``resources r``)."""
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    total = conn.execute(f"SELECT COUNT(*) FROM resources r{where}", params).fetchone()[0]
    rows = conn.execute(
        f"{_RESOURCE_SELECT}{where} ORDER BY {order} LIMIT ? OFFSET ?",
        [*params, limit, offset],
    ).fetchall()
    return Page(items=resource_rows(conn, rows), total=total, limit=limit, offset=offset)


def resource_rows(conn: sqlite3.Connection, rows: Iterable[sqlite3.Row]) -> list[ResourceRow]:
    """``ResourceRow`` for each row of a query starting like ``_RESOURCE_SELECT``."""
    selected = list(rows)
    names = source_names_by_resource(conn, [row["id"] for row in selected])
    items: list[ResourceRow] = []
    for row in selected:
        sources = names.get(row["id"], [])
        items.append(
            ResourceRow(
                id=row["id"],
                url=row["url"],
                title=row["title"],
                display_title=display_title_of(row["title"], row["url"]),
                source_count=len(sources),
                source_names=sources,
                in_workspace=bool(row["in_workspace"]),
                created_at=row["created_at"],
            )
        )
    return items


# ---------------------------------------------------------------- writing


def create_resource(
    db: Database, url: str, title: str = "", folder_id: int | None = None
) -> tuple[ResourceDetail, int]:
    """Store a new address as a resource; a title given here is locked.

    ``folder_id`` None keeps the resource out of the workspace, 0 puts it in the
    workspace root and any other id in that folder. A rejected address raises 400
    with the reject reason as code; a stored one 409 ``url_exists`` with its id.
    """
    url_norm, reason = classify_url(url)
    if url_norm is None:
        assert reason is not None  # classify_url sets exactly one of the two
        raise invalid(reason, REJECT_MESSAGES[reason])
    title = title.strip()
    url = url.strip()
    # Imported here: the workspace module builds on this one.
    from app.services.library.workspace import insert_item

    with db.transaction() as conn:
        existing = conn.execute(
            "SELECT id FROM resources WHERE url_norm = ?", (url_norm,)
        ).fetchone()
        if existing is not None:
            raise _url_exists(int(existing["id"]))
        resource_id = int(
            conn.execute(
                "INSERT INTO resources (url, url_norm, title, title_locked, "
                f"created_at, updated_at) VALUES (?, ?, ?, ?, {_NOW}, {_NOW}) RETURNING id",
                (url, url_norm, title, 1 if title else 0),
            ).fetchone()[0]
        )
        item_ids: list[int] = []
        if folder_id is not None:
            item_ids.append(insert_item(conn, resource_id, folder_id)["id"])
        audit_id = record(
            conn,
            action="resource.create",
            label=f"新建资源 {display_title_of(title, url)}",
            undo={
                "version": UNDO_VERSION,
                "resource_id": resource_id,
                "item_ids": item_ids,
            },
        )
    return get_resource(db, resource_id), audit_id


def update_resource(
    db: Database, resource_id: int, title: str | None = None, url: str | None = None
) -> tuple[ResourceDetail, int | None]:
    """Change the title and/or the address of a resource.

    A title that differs from the stored one is written and locked; an address is
    normalized again and must not belong to another resource (409 ``url_exists``).
    When both stay the same nothing is written and no audit entry is recorded,
    and the audit id is None.
    """
    url_norm: str | None = None
    if url is not None:
        url_norm, reason = classify_url(url)
        if url_norm is None:
            assert reason is not None  # classify_url sets exactly one of the two
            raise invalid(reason, REJECT_MESSAGES[reason])
    audit_id: int | None = None
    with db.transaction() as conn:
        row = conn.execute("SELECT * FROM resources WHERE id = ?", (resource_id,)).fetchone()
        if row is None:
            raise _resource_not_found(resource_id)
        changes: dict[str, object] = {}
        changed: list[str] = []
        if title is not None and title.strip() != row["title"]:
            changes.update(title=title.strip(), title_locked=1)
            changed.append("标题")
        if url is not None and url_norm != row["url_norm"]:
            other = conn.execute(
                "SELECT id FROM resources WHERE url_norm = ? AND id != ?",
                (url_norm, resource_id),
            ).fetchone()
            if other is not None:
                raise _url_exists(int(other["id"]))
            changes.update(url=url.strip(), url_norm=url_norm)
            changed.append("地址")
        if changes:
            assignments = ", ".join(f"{column} = ?" for column in changes)
            conn.execute(
                f"UPDATE resources SET {assignments}, updated_at = {_NOW} WHERE id = ?",
                [*changes.values(), resource_id],
            )
            new_title = str(changes.get("title", row["title"]))
            new_url = str(changes.get("url", row["url"]))
            audit_id = record(
                conn,
                action="resource.update",
                label=f"修改资源 {display_title_of(new_title, new_url)}"
                f"（{'、'.join(changed)}）",
                undo={
                    "version": UNDO_VERSION,
                    "resource_id": resource_id,
                    "prev_title": row["title"],
                    "prev_url": row["url"],
                    "prev_title_locked": row["title_locked"],
                    # Not in the design table: undo puts the row back exactly as it was.
                    "prev_updated_at": row["updated_at"],
                },
            )
    return get_resource(db, resource_id), audit_id


def delete_resource(db: Database, resource_id: int) -> DeleteResult:
    """Take a resource out of the workspace; delete it only when no source lists it.

    The source mirrors are never touched: a resource still bookmarked in a source
    stays, only its workspace items go, and the entry is a ``ws_item.remove``.
    """
    # Imported here: the workspace module builds on this one.
    from app.services.library.workspace import delete_item_rows

    with db.transaction() as conn:
        row = conn.execute("SELECT * FROM resources WHERE id = ?", (resource_id,)).fetchone()
        if row is None:
            raise _resource_not_found(resource_id)
        resource = _resource(row)
        create_backup(
            db.path, db.backups_dir, "before-delete-resource", keep=db.settings.backup_keep
        )
        item_ids = [
            item[0]
            for item in conn.execute(
                "SELECT id FROM ws_items WHERE resource_id = ?", (resource_id,)
            )
        ]
        items = delete_item_rows(conn, item_ids)
        shown = display_title_of(resource.title, resource.url)
        in_sources = (
            conn.execute(
                "SELECT 1 FROM items WHERE resource_id = ? LIMIT 1", (resource_id,)
            ).fetchone()
            is not None
        )
        resources: list[Resource] = []
        if in_sources:
            action = "ws_item.remove"
            label = f"删除资源 {shown}（来源里仍有，已移出工作区 {len(items)} 条）"
        else:
            conn.execute("DELETE FROM resources WHERE id = ?", (resource_id,))
            action = "resource.delete"
            resources = [resource]
            label = f"删除资源 {shown}"
        audit_id = record(
            conn,
            action=action,
            label=label,
            undo={
                "version": UNDO_VERSION,
                "items": items,
                "resources": [asdict(deleted) for deleted in resources],
            },
        )
    return DeleteResult(
        workspace_items_removed=len(items), resource_deleted=not in_sources, audit_id=audit_id
    )


# ---------------------------------------------------------------- undoing


def restore_resource(conn: sqlite3.Connection, resource: Resource) -> None:
    """Re-create a deleted resource under its original id, inside the caller's transaction."""
    conn.execute(
        "INSERT INTO resources (id, url, url_norm, title, title_locked, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            resource.id,
            resource.url,
            resource.url_norm,
            resource.title,
            resource.title_locked,
            resource.created_at,
            resource.updated_at,
        ),
    )


def undo_create_resource(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    """Inverse of ``resource.create``: delete the resource and the items it was filed in.

    Blocked (409 ``undo_blocked``) while a source or another workspace folder
    still refers to the resource.
    """
    # Imported here: the workspace module builds on this one.
    from app.services.library.workspace import delete_item_rows

    resource_id = data["resource_id"]
    if conn.execute("SELECT 1 FROM resources WHERE id = ?", (resource_id,)).fetchone() is None:
        raise conflict("undo_blocked", "资源已被删除，无法撤销新建")
    if conn.execute(
        "SELECT 1 FROM items WHERE resource_id = ? LIMIT 1", (resource_id,)
    ).fetchone() is not None:
        raise conflict("undo_blocked", "资源已出现在来源的书签里，无法撤销新建")
    created: list[int] = data["item_ids"]
    elsewhere_sql = "SELECT 1 FROM ws_items WHERE resource_id = ?"
    elsewhere_params: list[object] = [resource_id]
    if created:
        elsewhere_sql += f" AND id NOT IN ({','.join('?' * len(created))})"
        elsewhere_params += created
    if conn.execute(elsewhere_sql + " LIMIT 1", elsewhere_params).fetchone() is not None:
        raise conflict("undo_blocked", "资源仍在工作区的其他目录里，无法撤销新建")
    delete_item_rows(conn, created)
    conn.execute("DELETE FROM resources WHERE id = ?", (resource_id,))


def undo_update_resource(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    """Inverse of ``resource.update``: write the previous title and address back."""
    resource_id = data["resource_id"]
    if conn.execute("SELECT 1 FROM resources WHERE id = ?", (resource_id,)).fetchone() is None:
        raise conflict("undo_blocked", "资源已被删除，无法撤销修改")
    url_norm, reason = classify_url(data["prev_url"])
    if url_norm is None:
        assert reason is not None  # classify_url sets exactly one of the two
        raise conflict("undo_blocked", "原来的地址已不被接受，无法撤销修改")
    other = conn.execute(
        "SELECT 1 FROM resources WHERE url_norm = ? AND id != ?", (url_norm, resource_id)
    ).fetchone()
    if other is not None:
        raise conflict("undo_blocked", "原来的地址已被另一个资源占用，无法撤销修改")
    conn.execute(
        "UPDATE resources SET title = ?, url = ?, url_norm = ?, title_locked = ?, "
        "updated_at = ? WHERE id = ?",
        (
            data["prev_title"],
            data["prev_url"],
            url_norm,
            data["prev_title_locked"],
            data["prev_updated_at"],
            resource_id,
        ),
    )


# ---------------------------------------------------------------- private helpers


def _resource(row: sqlite3.Row) -> Resource:
    return Resource(
        id=row["id"],
        url=row["url"],
        url_norm=row["url_norm"],
        title=row["title"],
        title_locked=row["title_locked"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _resource_not_found(resource_id: int) -> ApiError:
    return not_found(f"资源不存在（id = {resource_id}）", code="resource_not_found")


def _source_not_found(source_id: int) -> ApiError:
    return not_found(f"来源不存在（id = {source_id}）", code="source_not_found")


def _folder_not_found(folder_id: int) -> ApiError:
    return not_found(f"目录不存在（id = {folder_id}）", code="folder_not_found")


def _url_exists(resource_id: int) -> ApiError:
    return ApiError(
        409, "url_exists", f"地址已存在（资源 id = {resource_id}）", extra={"id": resource_id}
    )
