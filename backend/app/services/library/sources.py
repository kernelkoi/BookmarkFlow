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
    BrowserTarget,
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
from app.services.library.types import ParsedFolder, ParsedItem, ParsedNode, ParsedSource
from app.services.library.urls import normalize_or_skip

HTML_FILE_KIND = "html_file"
DEFAULT_HTML_NAME = "bookmarks.html"
SOURCE_KINDS = frozenset({"chrome", "edge", "brave", "chromium", HTML_FILE_KIND})

_NOW = "strftime('%Y-%m-%dT%H:%M:%SZ', 'now')"
# SQLite allows a few hundred bound parameters at the very least; stay well below.
_CHUNK_SIZE = 500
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
    prepared = []
    for target in targets:
        parsed = read_browser_target(db, target)
        name, location, _ = resolve_target(db, target)
        prepared.append((target, parsed, name, location))
    _preflight_replacements(
        db,
        [
            (parsed, target.kind, location, target.profile)
            for target, parsed, _, location in prepared
        ],
        allow_empty_replace=allow_empty_replace,
    )
    return [
        _import_or_report(
            db,
            parsed,
            kind=target.kind,
            name=name,
            location=location,
            profile=target.profile,
            allow_empty_replace=allow_empty_replace,
        )
        for target, parsed, name, location in prepared
    ]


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
    for node in _walk_nodes(parsed.roots):
        if isinstance(node, ParsedFolder):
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


def _snapshot_shapes(parsed: ParsedSource) -> tuple[bool, bool, bool]:
    """``(accepted_folders, accepted_items, saw_url_nodes)`` for a snapshot.

    Used to decide whether a replacement would leave the mirror empty or drop
    every accepted URL; both are refused even when the caller confirms an empty
    replace.
    """
    folders = False
    items = False
    saw_urls = False
    for node in _walk_nodes(parsed.roots):
        if isinstance(node, ParsedFolder):
            folders = True
            continue
        saw_urls = True
        if normalize_or_skip(node.url, {}) is not None:
            items = True
    return folders, items, saw_urls


def _folders_guids(conn: sqlite3.Connection, source_id: int) -> dict[str, int]:
    """Existing ``external_guid -> folder id`` for this source."""
    return {
        row["external_guid"]: int(row["id"])
        for row in conn.execute(
            "SELECT id, external_guid FROM folders "
            "WHERE source_id = ? AND external_guid IS NOT NULL AND external_guid != ''",
            (source_id,),
        )
        if row["external_guid"]
    }


def _items_guids(conn: sqlite3.Connection, source_id: int) -> dict[str, int]:
    """Existing ``external_guid -> item id`` for this source."""
    return {
        row["external_guid"]: int(row["id"])
        for row in conn.execute(
            "SELECT id, external_guid FROM items "
            "WHERE source_id = ? AND external_guid IS NOT NULL AND external_guid != ''",
            (source_id,),
        )
        if row["external_guid"]
    }


def _folders_root_kinds(conn: sqlite3.Connection, source_id: int) -> dict[str, int]:
    """Existing ``root_kind -> folder id`` for permanent roots of this source."""
    return {
        row["root_kind"]: int(row["id"])
        for row in conn.execute(
            "SELECT id, root_kind FROM folders "
            "WHERE source_id = ? AND root_kind IS NOT NULL AND root_kind != ''",
            (source_id,),
        )
        if row["root_kind"]
    }


def _guard_replaced_snapshot(parsed: ParsedSource, *, allow_empty_replace: bool) -> None:
    """Refuse a replacement that is structurally bad or would silently empty the mirror.

    A genuinely empty explicit Netscape export may replace the mirror only when
    the caller confirms it; every other empty or all-filtered snapshot is refused
    even with ``allow_empty_replace``.
    """
    folders_accepted, items_accepted, saw_url_nodes = _snapshot_shapes(parsed)
    has_nodes = bool(parsed.roots)
    if not has_nodes and parsed.is_netscape_export and not allow_empty_replace:
        raise conflict(
            "empty_replace_requires_confirmation",
            "导入将清空现有镜像，请确认后重试",
        )
    # A snapshot whose URL nodes were all filtered out must never replace an
    # existing mirror, even when the caller confirms an empty replace.
    if saw_url_nodes and not items_accepted:
        raise _structure_error("输入中的地址全部被过滤，不能替换现有镜像")
    if not has_nodes and not parsed.is_netscape_export:
        raise _structure_error("书签文件没有可识别的目录或书签结构")
    if not (folders_accepted or items_accepted) and not allow_empty_replace:
        # Structurally valid Netscape empty export: confirmation required.
        raise conflict("empty_replace_requires_confirmation", "导入将清空现有镜像，请确认后重试")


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
            existing = conn.execute(
                "SELECT 1 FROM sources WHERE kind = ? AND location = ? AND profile = ?",
                (kind, location, profile),
            ).fetchone()
            if existing is not None:
                _guard_replaced_snapshot(parsed, allow_empty_replace=allow_empty_replace)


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
        existing = conn.execute(
            "SELECT id, revision FROM sources WHERE kind = ? AND location = ? AND profile = ?",
            (kind, location, profile),
        ).fetchone()
        replaced = existing is not None
        if replaced:
            _guard_replaced_snapshot(parsed, allow_empty_replace=allow_empty_replace)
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
    conn = db.connect()
    try:
        return [_source_info(row) for row in conn.execute(f"{_SOURCE_SQL} ORDER BY s.id")]
    finally:
        conn.close()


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
    for chunk in _chunks(wanted):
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
    claimed_folders: set[int] = set()
    claimed_items: set[int] = set()

    existing_items = _items_guids(conn, source_id)
    folder_guids = _folders_guids(conn, source_id)
    root_kinds = _folders_root_kinds(conn, source_id)
    existing_folder_ids = {
        int(row["id"])
        for row in conn.execute("SELECT id FROM folders WHERE source_id = ?", (source_id,))
    }
    existing_item_ids = {
        int(row["id"])
        for row in conn.execute("SELECT id FROM items WHERE source_id = ?", (source_id,))
    }

    def visit(nodes: list[ParsedNode], parent_id: int) -> None:
        position = 0
        for node in nodes:
            if isinstance(node, ParsedFolder):
                folder_id = _add_folder(
                    conn, source_id, node, parent_id, position, folder_guids, root_kinds
                )
                claimed_folders.add(folder_id)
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
            if node.external_guid and node.external_guid in existing_items:
                item_id = existing_items[node.external_guid]
                claimed_items.add(item_id)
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
    stale_folders = existing_folder_ids - claimed_folders
    stale_items = existing_item_ids - claimed_items
    if stale_folders:
        folder_phrases = ",".join("?" * len(stale_folders))
        conn.execute(
            f"DELETE FROM folders WHERE source_id = ? AND id IN ({folder_phrases})",
            (source_id, *stale_folders),
        )
    if stale_items:
        item_phrases = ",".join("?" * len(stale_items))
        conn.execute(
            f"DELETE FROM items WHERE source_id = ? AND id IN ({item_phrases})",
            (source_id, *stale_items),
        )
    return mirror


def _add_folder(
    conn: sqlite3.Connection,
    source_id: int,
    node: ParsedFolder,
    parent_id: int,
    position: int,
    folder_guids: dict[str, int],
    root_kinds: dict[str, int],
) -> int:
    """Insert one folder, or update the existing id when its GUID/role matches.

    ``folder_guids`` and ``root_kinds`` are the source's identity maps, read once per import
    and updated here as rows are added, so a tree of N folders costs O(N), not O(N²) scans.
    """
    folder_id: int | None = None
    if node.root_kind and node.root_kind in root_kinds:
        # A recognized permanent root is matched by its fixed role, so a browser
        # that rewrites its GUIDs does not create a duplicate root.
        folder_id = root_kinds[node.root_kind]
    elif node.external_guid and node.external_guid in folder_guids:
        folder_id = folder_guids[node.external_guid]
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
    if node.external_guid:
        folder_guids[node.external_guid] = folder_id
    if node.root_kind:
        root_kinds[node.root_kind] = folder_id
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


def _chunks(values: list[int]) -> Iterator[list[int]]:
    for start in range(0, len(values), _CHUNK_SIZE):
        yield values[start : start + _CHUNK_SIZE]
