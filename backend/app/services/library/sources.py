"""Sources: import browser profiles and bookmark files into read-only mirrors.

A source is identified by ``(kind, location, profile)``. Importing the same
identity again replaces its mirror (folders and items) in one transaction while
the source row, the resources and the workspace stay. Orphan resources are
collected only after the new mirror is written, so resources that are still
bookmarked keep their ids.
"""

import sqlite3
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import PureWindowsPath

from app.db import Database
from app.errors import ApiError, conflict, invalid, not_found
from app.services.audit import UNDO_VERSION, clear_undo_stack, record
from app.services.backup import create_backup
from app.services.library.chrome_reader import (
    ENCODING_FAILURE_TEXT,
    BrowserTarget,
    EncodingNotDecodable,
    read_browser_target,
    resolve_target,
)
from app.services.library.html_parser import parse_bookmark_html
from app.services.library.ordered_nodes import NodeScope, read_subtree
from app.services.library.resources import (
    Resource,
    gc_orphan_resources,
    get_or_create_resource,
)
from app.services.library.types import (
    PARAM_CHUNK_SIZE,
    ParsedFolder,
    ParsedItem,
    ParsedNode,
    ParsedSource,
    chunked,
)
from app.services.library.urls import normalize_or_skip

HTML_FILE_KIND = "html_file"
DEFAULT_HTML_NAME = "bookmarks.html"
SOURCE_KINDS = frozenset({"chrome", "edge", "brave", "chromium", HTML_FILE_KIND})

_NOW = "strftime('%Y-%m-%dT%H:%M:%SZ', 'now')"
_SOURCE_SQL = """
SELECT s.*, (SELECT COUNT(*) FROM folders f WHERE f.source_id = s.id) AS folder_count
FROM sources s
"""


@dataclass
class ImportReport:
    source_id: int
    kind: str
    name: str
    location: str
    profile: str
    replaced: bool
    folders: int
    items: int
    resources_new: int
    resources_existing: int
    skipped: dict[str, int]
    duration_ms: int
    # A batch imports its sources one by one; one that fails reports ``ok=False`` with the
    # reason instead of sinking the whole request. ``source_id`` is 0 when nothing was written.
    ok: bool = True
    error: str | None = None
    error_code: str | None = None


@dataclass
class SourceInfo:
    id: int
    kind: str
    name: str
    location: str
    profile: str
    imported_at: str
    item_count: int
    folder_count: int


@dataclass
class FolderNode:
    id: int
    name: str
    position: int
    added_at: str | None
    count: int  # Direct items
    total: int  # Items including every descendant folder
    children: list["FolderNode"]


def import_html_files(
    db: Database,
    files: list[tuple[str, bytes]],
    *,
    allow_empty_replace: bool = False,
) -> list[ImportReport]:
    """Import bookmark export files given as ``(file name, content)``.

    Every file is parsed before anything is written: one file that is not a
    bookmark export (no folder and no bookmark) fails the whole request.
    """
    names: list[str] = []
    for filename, _ in files:
        name = PureWindowsPath(filename).name.strip() or DEFAULT_HTML_NAME
        if name in names:
            raise invalid("duplicate_filename", f"一次导入里出现了重复的文件名：{name}")
        names.append(name)
    prepared = [
        (name, parse_bookmark_html(data)) for name, (_, data) in zip(names, files, strict=True)
    ]
    for name, source in prepared:
        if not source.roots and not source.is_netscape_export:
            raise invalid(
                "not_bookmarks_html", f"「{name}」不是书签导出文件（既没有目录也没有书签）"
            )
    _preflight_replacements(
        db,
        [(source, HTML_FILE_KIND, name, "") for name, source in prepared],
        allow_empty_replace=allow_empty_replace,
    )
    return [
        _import_or_report(
            db,
            source,
            kind=HTML_FILE_KIND,
            name=name,
            location=name,
            allow_empty_replace=allow_empty_replace,
        )
        for name, source in prepared
    ]


def import_browser_targets(
    db: Database,
    targets: list[BrowserTarget],
    *,
    allow_empty_replace: bool = False,
) -> list[ImportReport]:
    """Import browser profiles given as ``(kind, profile)``; paths come from settings.

    Every target is read before anything is written, so a busy browser fails the
    whole request without a partial import.
    """
    seen: set[tuple[str, str]] = set()
    for target in targets:
        key = (target.kind, target.profile)
        if key in seen:
            raise invalid(
                "duplicate_target",
                f"一次导入里重复出现了同一个浏览器配置：{target.kind} / {target.profile}",
            )
        seen.add(key)
    # One entry per target, in request order: ``parsed`` is None for a profile
    # whose bookmarks file is neither UTF-8 nor GB18030, and ``message`` then
    # carries the explicit failure report instead of a partial parse.
    prepared: list[tuple[BrowserTarget, ParsedSource | None, str, str, str]] = []
    for target in targets:
        try:
            parsed = read_browser_target(db, target)
        except EncodingNotDecodable:
            name, location, _ = resolve_target(db, target)
            prepared.append(
                (
                    target,
                    None,
                    name,
                    location,
                    f"{name}：{ENCODING_FAILURE_TEXT}",
                )
            )
            continue
        name, location, _ = resolve_target(db, target)
        prepared.append((target, parsed, name, location, ""))
    _preflight_replacements(
        db,
        [
            (parsed, target.kind, location, target.profile)
            for target, parsed, _, location, _ in prepared
            if parsed is not None
        ],
        allow_empty_replace=allow_empty_replace,
    )
    reports = []
    for target, parsed, name, location, message in prepared:
        if parsed is None:
            reports.append(
                _failed_report(
                    target.kind,
                    name,
                    location,
                    target.profile,
                    message,
                    "import_failed",
                )
            )
            continue
        reports.append(
            _import_or_report(
                db,
                parsed,
                kind=target.kind,
                name=name,
                location=location,
                profile=target.profile,
                allow_empty_replace=allow_empty_replace,
            )
        )
    return reports


def _import_or_report(
    db: Database,
    parsed: ParsedSource,
    *,
    kind: str,
    name: str,
    location: str,
    profile: str = "",
    allow_empty_replace: bool = False,
) -> ImportReport:
    """Import one source of a batch; a failure becomes a report, never a partial batch.

    Each source writes in its own transaction (``import_parsed``), so a failure rolls back
    only that source. The source identity ``(kind, location, profile)`` is unique, so retrying
    a failed source replaces it rather than adding a duplicate, and the sources that already
    succeeded keep their data.
    """
    try:
        return import_parsed(
            db,
            parsed,
            kind=kind,
            name=name,
            location=location,
            profile=profile,
            allow_empty_replace=allow_empty_replace,
        )
    except ApiError as exc:
        return _failed_report(kind, name, location, profile, exc.message, exc.code)
    except Exception as exc:  # a single write failure must not sink the whole batch
        return _failed_report(
            kind, name, location, profile, str(exc) or exc.__class__.__name__, "import_failed"
        )


def _failed_report(
    kind: str, name: str, location: str, profile: str, message: str, code: str
) -> ImportReport:
    """The report of a source that could not be written; nothing of it remains."""
    return ImportReport(
        source_id=0,
        kind=kind,
        name=name,
        location=location,
        profile=profile,
        replaced=False,
        folders=0,
        items=0,
        resources_new=0,
        resources_existing=0,
        skipped={},
        duration_ms=0,
        ok=False,
        error=message,
        error_code=code,
    )


def _structure_error(message: str) -> ApiError:
    return ApiError(400, "invalid_source_structure", message)


def _validate_parsed(parsed: ParsedSource) -> None:
    """Reject input that is not a recognizable bookmark snapshot before writing.

    A document with no nodes is acceptable only when it is an explicit Netscape
    export (``parsed.is_netscape_export``); anything else gives ``invalid_source_structure``.
    """
    if parsed.roots:
        return
    if parsed.is_netscape_export:
        return
    raise _structure_error("书签文件没有可识别的目录或书签结构")


def _check_guid_conflicts(parsed: ParsedSource) -> None:
    """Reject a snapshot whose GUIDs repeat within one store (items and folders together)."""
    folder_guids: set[str] = set()
    item_guids: set[str] = set()
    root_roles: set[str] = set()
    for node in _walk_nodes(parsed.roots):
        if isinstance(node, ParsedFolder):
            if node.root_kind:
                if node.root_kind in root_roles:
                    raise _structure_error("书签快照中存在重复的永久根目录")
                root_roles.add(node.root_kind)
            if node.external_guid is None:
                continue
            if node.external_guid in folder_guids:
                raise _structure_error(f"目录 GUID 重复：{node.external_guid}")
            folder_guids.add(node.external_guid)
        else:
            if node.external_guid is None:
                continue
            if node.external_guid in item_guids:
                raise _structure_error(f"书签 GUID 重复：{node.external_guid}")
            item_guids.add(node.external_guid)
    # A GUID is only stable within its kind; the same value on an item and a
    # folder is a programming error in the browser file, not a match.
    shared = folder_guids & item_guids
    if shared:
        raise _structure_error(f"同存储域目录与书签共享 GUID：{next(iter(shared))}")


def _walk_nodes(nodes: list[ParsedNode]) -> Iterator[ParsedNode]:
    for node in nodes:
        yield node
        if isinstance(node, ParsedFolder):
            yield from _walk_nodes(node.children)


def _checked_existing_source(
    conn: sqlite3.Connection,
    parsed: ParsedSource,
    kind: str,
    location: str,
    profile: str,
    *,
    allow_empty_replace: bool,
) -> sqlite3.Row | None:
    """Check the same replacement rule at batch preflight and again under the write lock."""
    existing = conn.execute(
        "SELECT id, revision, name, EXISTS(SELECT 1 FROM items WHERE source_id = s.id) "
        "AS has_items FROM sources s WHERE kind = ? AND location = ? AND profile = ?",
        (kind, location, profile),
    ).fetchone()
    if existing is None:
        return None

    # Both parsers have already removed rejected URLs and malformed nodes. Direct
    # service callers may instead supply unfiltered ParsedItems. Check both forms.
    rejected = any(parsed.skipped.values())
    for node in _walk_nodes(parsed.roots):
        if isinstance(node, ParsedItem):
            if normalize_or_skip(node.url, {}) is not None:
                return existing
            rejected = True
    if rejected:
        raise _structure_error("输入中没有有效书签，不能用全部被过滤的快照替换现有镜像")
    # An explicit empty Netscape document still requires confirmation even when
    # only old folders remain. Legitimate empty folders alone can also erase items.
    if not allow_empty_replace and (existing["has_items"] or not parsed.roots):
        raise conflict(
            "empty_replace_requires_confirmation",
            f"来源「{existing['name']}」将被没有书签的新快照替换，请确认后重试",
        )
    return existing


@dataclass
class _PreviousNodes:
    """Keys from the previous snapshot only. An ambiguous key never picks a winner."""

    stale_folders: set[int] = field(default_factory=set)
    stale_items: set[int] = field(default_factory=set)
    roots: dict[str, int | None] = field(default_factory=dict)
    guids: dict[str, tuple[str, int] | None] = field(default_factory=dict)

    def take_guid(self, kind: str, guid: str | None) -> int | None:
        candidate = self.guids.pop(guid, None) if guid else None
        return candidate[1] if candidate and candidate[0] == kind else None


def _previous_nodes(conn: sqlite3.Connection, source_id: int) -> _PreviousNodes:
    previous = _PreviousNodes()
    rows = conn.execute(
        "SELECT id, 'folder', root_kind, external_guid FROM folders WHERE source_id = ? "
        "UNION ALL SELECT id, 'item', NULL, external_guid FROM items WHERE source_id = ?",
        (source_id, source_id),
    )
    for node_id, kind, role, guid in rows:
        if kind == "folder":
            previous.stale_folders.add(node_id)
        else:
            previous.stale_items.add(node_id)
        if role:
            previous.roots[role] = node_id if role not in previous.roots else None
        if guid:
            # A permanent root can never be claimed by an ordinary node, in either
            # traversal order. Treat duplicates across kinds as ambiguous too.
            previous.guids[guid] = (
                (kind, node_id) if not role and guid not in previous.guids else None
            )
    return previous


def _preflight_replacements(
    db: Database,
    prepared: list[tuple[ParsedSource, str, str, str]],
    *,
    allow_empty_replace: bool,
) -> None:
    """Read-only pass over every snapshot of one request before any is written.

    A later file that needs confirmation or is structurally invalid must not
    leave earlier files in the request already written.
    """
    with db.transaction() as conn:
        for parsed, kind, location, profile in prepared:
            _validate_parsed(parsed)
            _check_guid_conflicts(parsed)
            _checked_existing_source(
                conn, parsed, kind, location, profile, allow_empty_replace=allow_empty_replace
            )


def import_parsed(
    db: Database,
    parsed: ParsedSource,
    *,
    kind: str,
    name: str,
    location: str,
    profile: str = "",
    allow_empty_replace: bool = False,
) -> ImportReport:
    """Write ``parsed`` as the mirror of the source ``(kind, location, profile)``.

    A new source can be undone (undo removes it). An existing source is backed
    up first, the undo stack is cleared, and its mirror is replaced in place.

    A snapshot that is structurally invalid is rejected before any write. A
    snapshot that is valid but contains no accepted nodes would clear the
    existing mirror; unless ``allow_empty_replace`` is true that is refused
    with ``empty_replace_requires_confirmation``.
    """
    started = time.perf_counter()
    if kind not in SOURCE_KINDS:
        raise invalid("invalid_source_kind", f"不支持的来源类型：{kind}")
    _validate_parsed(parsed)
    _check_guid_conflicts(parsed)
    with db.transaction() as conn:
        existing = _checked_existing_source(
            conn, parsed, kind, location, profile, allow_empty_replace=allow_empty_replace
        )
        replaced = existing is not None
        if existing is not None:
            source_id = int(existing["id"])
            create_backup(
                db.path, db.backups_dir, "before-reimport", keep=db.settings.backup_keep
            )
            clear_undo_stack(conn)
        else:
            source_id = int(
                conn.execute(
                    "INSERT INTO sources (kind, name, location, profile, imported_at) "
                    f"VALUES (?, ?, ?, ?, {_NOW}) RETURNING id",
                    (kind, name, location, profile),
                ).fetchone()[0]
            )
        mirror = _write_mirror(conn, source_id, parsed)
        new_revision = 1 if not replaced else _next_revision(existing["revision"])
        conn.execute(
            f"UPDATE sources SET name = ?, imported_at = {_NOW}, item_count = ?, "
            f"order_origin = 'input', revision = ? WHERE id = ?",
            (name, mirror.items, new_revision, source_id),
        )
        gc_orphan_resources(conn)
        verb = "重新导入" if replaced else "导入"
        record(
            conn,
            action="source.import",
            label=f"{verb}来源 {name}（{mirror.items} 条）",
            undo=None if replaced else {"version": UNDO_VERSION, "source_id": source_id},
        )
    return ImportReport(
        source_id=source_id,
        kind=kind,
        name=name,
        location=location,
        profile=profile,
        replaced=replaced,
        folders=mirror.folders,
        items=mirror.items,
        resources_new=mirror.resources_new,
        resources_existing=mirror.resources_existing,
        skipped=mirror.skipped,
        duration_ms=int((time.perf_counter() - started) * 1000),
    )


def _next_revision(current: int | None) -> int:
    """Revision after one successful re-import.

    ``None`` means a migrated legacy row: its first re-import sets revision 1
    rather than incrementing NULL in place.
    """
    return 1 if current is None else int(current) + 1


def delete_source_rows(conn: sqlite3.Connection, source_id: int) -> list[Resource]:
    """Remove a source and its mirror inside the caller's transaction.

    Returns the orphan resources deleted with it, for the caller's undo data.
    Shared by ``remove_source`` and by undoing a source import.
    """
    conn.execute("DELETE FROM items WHERE source_id = ?", (source_id,))
    conn.execute("DELETE FROM folders WHERE source_id = ?", (source_id,))
    conn.execute("DELETE FROM sources WHERE id = ?", (source_id,))
    return gc_orphan_resources(conn)


def remove_source(db: Database, source_id: int) -> str | None:
    """Back up, remove a source and collect its orphan resources. Not undoable.

    Returns the backup file name.
    """
    with db.transaction() as conn:
        row = conn.execute(
            "SELECT name, (SELECT COUNT(*) FROM items WHERE source_id = ?) AS item_count "
            "FROM sources WHERE id = ?",
            (source_id, source_id),
        ).fetchone()
        if row is None:
            raise not_found(f"来源不存在（id = {source_id}）", code="source_not_found")
        backup = create_backup(
            db.path, db.backups_dir, "before-remove-source", keep=db.settings.backup_keep
        )
        clear_undo_stack(conn)
        delete_source_rows(conn, source_id)
        record(
            conn, action="source.remove", label=f"移除来源 {row['name']}（{row['item_count']} 条）"
        )
    return backup.name


def list_sources(db: Database) -> list[SourceInfo]:
    """All sources in creation order."""
    with db.read_snapshot() as conn:
        return read_sources(conn)


def read_sources(conn: sqlite3.Connection) -> list[SourceInfo]:
    """Read all sources on an existing snapshot."""
    return [_source_info(row) for row in conn.execute(f"{_SOURCE_SQL} ORDER BY s.id")]


def get_source(db: Database, source_id: int) -> SourceInfo:
    """One source; ``source_not_found`` when it does not exist."""
    conn = db.connect()
    try:
        row = conn.execute(f"{_SOURCE_SQL} WHERE s.id = ?", (source_id,)).fetchone()
        if row is None:
            raise not_found(f"来源不存在（id = {source_id}）", code="source_not_found")
        return _source_info(row)
    finally:
        conn.close()


def get_source_tree(db: Database, source_id: int) -> list[FolderNode]:
    """Mirror folders of a source as a nested tree in stored order.

    ``position`` is the legacy projection: the folder's rank among the folders of
    its parent, not the mixed position the mirror stores.
    """
    conn = db.connect()
    try:
        _require_source(conn, source_id)
        children: dict[int, list[sqlite3.Row]] = {}
        for row in conn.execute(
            "SELECT id, parent_id, name, added_at, "
            "ROW_NUMBER() OVER (PARTITION BY parent_id ORDER BY position, id) - 1 AS position "
            "FROM folders WHERE source_id = ? ORDER BY parent_id, position, id",
            (source_id,),
        ):
            children.setdefault(row["parent_id"], []).append(row)
        counts = {
            row["folder_id"]: row["n"]
            for row in conn.execute(
                "SELECT folder_id, COUNT(*) AS n FROM items WHERE source_id = ? GROUP BY folder_id",
                (source_id,),
            )
        }

        def build(parent_id: int) -> list[FolderNode]:
            nodes: list[FolderNode] = []
            for row in children.get(parent_id, ()):
                sub = build(row["id"])
                count = counts.get(row["id"], 0)
                nodes.append(
                    FolderNode(
                        id=row["id"],
                        name=row["name"],
                        position=row["position"],
                        added_at=row["added_at"],
                        count=count,
                        total=count + sum(node.total for node in sub),
                        children=sub,
                    )
                )
            return nodes

        return build(0)
    finally:
        conn.close()


def get_folder_paths(db: Database, folder_ids: list[int]) -> dict[int, str]:
    """Path of each requested folder as ``"书签栏 / 开发"``; id 0 (a source root) maps to ``""``.

    Ids that do not exist are left out.
    """
    with db.read_snapshot() as conn:
        return read_folder_paths(conn, folder_ids)


def read_folder_paths(conn: sqlite3.Connection, folder_ids: list[int]) -> dict[int, str]:
    """``get_folder_paths`` over an open connection, so paths share the caller's snapshot.

    Only the requested folders and their ancestors are read, not every folder of their
    sources; the path is assembled iteratively, so deep trees do not hit Python's
    recursion limit.
    """
    wanted = sorted(set(folder_ids) - {0})
    paths: dict[int, str] = {0: ""} if 0 in folder_ids else {}
    if not wanted:
        return paths
    parents: dict[int, int] = {}
    names: dict[int, str] = {}
    for chunk in chunked(wanted):
        placeholders = ",".join("?" * len(chunk))
        rows = conn.execute(
            f"""
WITH RECURSIVE ancestors(id, parent_id, name) AS (
    SELECT id, parent_id, name FROM folders WHERE id IN ({placeholders})
    UNION
    SELECT f.id, f.parent_id, f.name
    FROM folders f
    JOIN ancestors a ON f.id = a.parent_id
    WHERE f.id <> 0
)
SELECT id, parent_id, name FROM ancestors
""",
            chunk,
        )
        for row in rows:
            parents[row["id"]] = row["parent_id"]
            names[row["id"]] = row["name"]
    for folder_id in wanted:
        if folder_id in parents:
            paths[folder_id] = _folder_path(folder_id, parents, names)
    return paths


def _folder_path(folder_id: int, parents: dict[int, int], names: dict[int, str]) -> str:
    parts: list[str] = []
    seen: set[int] = set()
    current = folder_id
    while current and current not in seen:
        seen.add(current)
        parts.append(names[current])
        current = parents.get(current, 0)
    return " / ".join(reversed(parts))


def collect_source_nodes(
    db: Database, source_id: int, folder_id: int | None = None
) -> list[ParsedNode]:
    """Rebuild parsed nodes from a source mirror, keeping original titles and times.

    ``folder_id`` None takes the whole source, 0 only the bookmarks loose in the
    source root, any other id the content of that folder. A whole tree or subtree
    comes back in the canonical mixed order of the shared ordered-node reader.
    """
    conn = db.connect()
    try:
        _require_source(conn, source_id)
        if (
            folder_id not in (None, 0)
            and conn.execute(
                "SELECT 1 FROM folders WHERE id = ? AND source_id = ?",
                (folder_id, source_id),
            ).fetchone()
            is None
        ):
            raise not_found(f"目录不存在（id = {folder_id}）", code="folder_not_found")
        nodes = read_subtree(
            conn, NodeScope(kind="source", source_id=source_id), folder_id or 0
        )
        if folder_id == 0:
            return [node for node in nodes if isinstance(node, ParsedItem)]
        return nodes
    finally:
        conn.close()


@dataclass
class _Mirror:
    folders: int = 0
    items: int = 0
    resources_new: int = 0
    resources_existing: int = 0
    skipped: dict[str, int] = field(default_factory=dict)


def _write_mirror(conn: sqlite3.Connection, source_id: int, parsed: ParsedSource) -> _Mirror:
    """Write ``parsed`` as the mirror of ``source_id``, reusing nodes when identity allows.

    Within one parent the accepted folders and items share a single position
    sequence numbered in input order, so mixed siblings survive the round trip.
    Folders are written as encountered (children need their parent id); items are
    collected and bulk-inserted once the tree is walked. A folder or item whose
    GUID matches an existing local node updates that row in place; everything
    else gets a new id. Rows the snapshot no longer claims are dropped.
    """
    mirror = _Mirror(skipped=dict(parsed.skipped))
    counted: set[int] = set()
    item_inserts: list[tuple] = []
    previous = _previous_nodes(conn, source_id)

    def visit(nodes: list[ParsedNode], parent_id: int) -> None:
        position = 0
        for node in nodes:
            if isinstance(node, ParsedFolder):
                folder_id = _add_folder(conn, source_id, node, parent_id, position, previous)
                previous.stale_folders.discard(folder_id)
                mirror.folders += 1
                position += 1
                visit(node.children, folder_id)
                continue
            url_norm = normalize_or_skip(node.url, mirror.skipped)
            if url_norm is None:
                continue
            resource, created = get_or_create_resource(conn, node.url, node.title)
            if resource.id not in counted:
                counted.add(resource.id)
                if created:
                    mirror.resources_new += 1
                else:
                    mirror.resources_existing += 1
            original_url = node.original_url if node.original_url is not None else node.url
            item_id = previous.take_guid("item", node.external_guid)
            if item_id is not None:
                previous.stale_items.remove(item_id)
                mirror.items += 1
                conn.execute(
                    "UPDATE items SET folder_id = ?, resource_id = ?, original_title = ?, "
                    "added_at = ?, position = ?, original_url = ?, external_id = ?, "
                    "external_guid = ? WHERE id = ?",
                    (
                        parent_id,
                        resource.id,
                        node.title,
                        node.added_at,
                        position,
                        original_url,
                        node.external_id,
                        node.external_guid,
                        item_id,
                    ),
                )
            else:
                mirror.items += 1
                item_inserts.append(
                    (
                        parent_id,
                        resource.id,
                        node.title,
                        node.added_at,
                        position,
                        original_url,
                        node.external_id,
                        node.external_guid,
                    )
                )
            position += 1

    visit(parsed.roots, 0)
    if item_inserts:
        conn.executemany(
            "INSERT INTO items (source_id, folder_id, resource_id, original_title, added_at, "
            "position, original_url, external_id, external_guid) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(source_id, *row) for row in item_inserts],
        )
    # Reserve a binding for the source constraint even on a low-limit connection.
    batch_size = min(PARAM_CHUNK_SIZE, conn.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER) - 1)
    for table, stale in (("items", previous.stale_items), ("folders", previous.stale_folders)):
        for batch in chunked(stale, batch_size):
            placeholders = ",".join("?" * len(batch))
            conn.execute(
                f"DELETE FROM {table} WHERE source_id = ? AND id IN ({placeholders})",
                (source_id, *batch),
            )
    return mirror


def _add_folder(
    conn: sqlite3.Connection,
    source_id: int,
    node: ParsedFolder,
    parent_id: int,
    position: int,
    previous: _PreviousNodes,
) -> int:
    """Claim one old folder by root role or ordinary GUID, never both."""
    folder_id = (
        previous.roots.pop(node.root_kind, None)
        if node.root_kind
        else previous.take_guid("folder", node.external_guid)
    )
    if folder_id is not None:
        conn.execute(
            "UPDATE folders SET parent_id = ?, name = ?, position = ?, added_at = ?, "
            "external_id = ?, root_kind = ?, external_guid = ? WHERE id = ?",
            (
                parent_id,
                node.name,
                position,
                node.added_at,
                node.external_id,
                node.root_kind,
                node.external_guid,
                folder_id,
            ),
        )
        return folder_id
    folder_id = int(
        conn.execute(
            "INSERT INTO folders "
            "(source_id, parent_id, name, position, added_at, external_id, "
            "root_kind, external_guid) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
            (
                source_id,
                parent_id,
                node.name,
                position,
                node.added_at,
                node.external_id,
                node.root_kind,
                node.external_guid,
            ),
        ).fetchone()[0]
    )
    return folder_id


def _require_source(conn: sqlite3.Connection, source_id: int) -> None:
    if conn.execute("SELECT 1 FROM sources WHERE id = ?", (source_id,)).fetchone() is None:
        raise not_found(f"来源不存在（id = {source_id}）", code="source_not_found")


def _source_info(row: sqlite3.Row) -> SourceInfo:
    return SourceInfo(
        id=row["id"],
        kind=row["kind"],
        name=row["name"],
        location=row["location"],
        profile=row["profile"],
        imported_at=row["imported_at"],
        item_count=row["item_count"],
        folder_count=row["folder_count"],
    )
