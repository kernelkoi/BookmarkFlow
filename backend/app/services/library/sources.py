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
from app.errors import invalid, not_found
from app.services.audit import clear_undo_stack, record
from app.services.backup import create_backup
from app.services.library.chrome_reader import (
    BrowserTarget,
    read_browser_target,
    resolve_target,
)
from app.services.library.html_parser import parse_bookmark_html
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


def import_html_files(db: Database, files: list[tuple[str, bytes]]) -> list[ImportReport]:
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
        if not source.roots:
            raise invalid(
                "not_bookmarks_html", f"「{name}」不是书签导出文件（既没有目录也没有书签）"
            )
    return [
        import_parsed(db, source, kind=HTML_FILE_KIND, name=name, location=name)
        for name, source in prepared
    ]


def import_browser_targets(db: Database, targets: list[BrowserTarget]) -> list[ImportReport]:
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
    return [
        import_parsed(
            db, parsed, kind=target.kind, name=name, location=location, profile=target.profile
        )
        for target, parsed, name, location in prepared
    ]


def import_parsed(
    db: Database,
    parsed: ParsedSource,
    *,
    kind: str,
    name: str,
    location: str,
    profile: str = "",
) -> ImportReport:
    """Write ``parsed`` as the mirror of the source ``(kind, location, profile)``.

    A new source can be undone (undo removes it). An existing source is backed
    up first, the undo stack is cleared, and its mirror is replaced in place.
    """
    started = time.perf_counter()
    if kind not in SOURCE_KINDS:
        raise invalid("invalid_source_kind", f"不支持的来源类型：{kind}")
    with db.transaction() as conn:
        existing = conn.execute(
            "SELECT id FROM sources WHERE kind = ? AND location = ? AND profile = ?",
            (kind, location, profile),
        ).fetchone()
        replaced = existing is not None
        if replaced:
            source_id = int(existing["id"])
            create_backup(
                db.path, db.backups_dir, "before-reimport", keep=db.settings.backup_keep
            )
            clear_undo_stack(conn)
            _delete_mirror(conn, source_id)
        else:
            source_id = int(
                conn.execute(
                    "INSERT INTO sources (kind, name, location, profile, imported_at) "
                    f"VALUES (?, ?, ?, ?, {_NOW}) RETURNING id",
                    (kind, name, location, profile),
                ).fetchone()[0]
            )
        mirror = _write_mirror(conn, source_id, parsed)
        conn.execute(
            f"UPDATE sources SET name = ?, imported_at = {_NOW}, item_count = ? WHERE id = ?",
            (name, mirror.items, source_id),
        )
        gc_orphan_resources(conn)
        verb = "重新导入" if replaced else "导入"
        record(
            conn,
            action="source.import",
            label=f"{verb}来源 {name}（{mirror.items} 条）",
            undo=None if replaced else {"source_id": source_id},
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
    """Mirror folders of a source as a nested tree, in stored order."""
    conn = db.connect()
    try:
        _require_source(conn, source_id)
        children: dict[int, list[sqlite3.Row]] = {}
        for row in conn.execute(
            "SELECT id, parent_id, name, position, added_at FROM folders "
            "WHERE source_id = ? ORDER BY parent_id, position, id",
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
    wanted = sorted(set(folder_ids) - {0})
    paths: dict[int, str] = {0: ""} if 0 in folder_ids else {}
    if not wanted:
        return paths
    conn = db.connect()
    try:
        parents: dict[int, int] = {}
        names: dict[int, str] = {}
        for chunk in _chunks(wanted):
            placeholders = ",".join("?" * len(chunk))
            rows = conn.execute(
                "SELECT f.id, f.parent_id, f.name FROM folders f "
                "WHERE f.source_id IN "
                f"(SELECT source_id FROM folders WHERE id IN ({placeholders}))",
                chunk,
            )
            for row in rows:
                parents[row["id"]] = row["parent_id"]
                names[row["id"]] = row["name"]
    finally:
        conn.close()

    def path_of(folder_id: int) -> str:
        parent = parents[folder_id]
        own = names[folder_id]
        return f"{path_of(parent)} / {own}" if parent else own

    for folder_id in wanted:
        if folder_id in parents:
            paths[folder_id] = path_of(folder_id)
    return paths


def collect_source_nodes(
    db: Database, source_id: int, folder_id: int | None = None
) -> list[ParsedNode]:
    """Rebuild parsed nodes from a source mirror, keeping original titles and times.

    ``folder_id`` None takes the whole source, 0 only the items loose in the
    source root, any other id the content of that folder (items, then subfolders).
    """
    conn = db.connect()
    try:
        _require_source(conn, source_id)
        items: dict[int, list[ParsedItem]] = {}
        for row in conn.execute(
            "SELECT i.folder_id, r.url, i.original_title, i.added_at FROM items i "
            "JOIN resources r ON r.id = i.resource_id "
            "WHERE i.source_id = ? ORDER BY i.folder_id, i.position, i.id",
            (source_id,),
        ):
            items.setdefault(row["folder_id"], []).append(
                ParsedItem(url=row["url"], title=row["original_title"], added_at=row["added_at"])
            )
        children: dict[int, list[sqlite3.Row]] = {}
        folder_ids: set[int] = set()
        for row in conn.execute(
            "SELECT id, parent_id, name, position, added_at, external_id FROM folders "
            "WHERE source_id = ? ORDER BY parent_id, position, id",
            (source_id,),
        ):
            children.setdefault(row["parent_id"], []).append(row)
            folder_ids.add(row["id"])

        def build(parent_id: int) -> list[ParsedNode]:
            nodes: list[ParsedNode] = list(items.get(parent_id, ()))
            for row in children.get(parent_id, ()):
                nodes.append(
                    ParsedFolder(
                        name=row["name"],
                        children=build(row["id"]),
                        external_id=row["external_id"],
                        added_at=row["added_at"],
                    )
                )
            return nodes

        if folder_id is None:
            return build(0)
        if folder_id == 0:
            return list(items.get(0, ()))
        if folder_id not in folder_ids:
            raise not_found(f"目录不存在（id = {folder_id}）", code="folder_not_found")
        return build(folder_id)
    finally:
        conn.close()


@dataclass
class _Mirror:
    folders: int = 0
    resources_new: int = 0
    resources_existing: int = 0
    skipped: dict[str, int] = field(default_factory=dict)
    item_rows: list[tuple[int, int, int, str, str | None, int]] = field(default_factory=list)

    @property
    def items(self) -> int:
        return len(self.item_rows)


def _write_mirror(conn: sqlite3.Connection, source_id: int, parsed: ParsedSource) -> _Mirror:
    """Insert the folders and items of ``parsed``.

    Folders and items are each numbered in order of appearance within their
    parent; the items are inserted in bulk once the tree has been walked.
    """
    mirror = _Mirror(skipped=dict(parsed.skipped))
    counted: set[int] = set()

    def visit(nodes: list[ParsedNode], parent_id: int) -> None:
        item_position = 0
        folder_position = 0
        for node in nodes:
            if isinstance(node, ParsedFolder):
                new_id = int(
                    conn.execute(
                        "INSERT INTO folders "
                        "(source_id, parent_id, name, position, added_at, external_id) "
                        "VALUES (?, ?, ?, ?, ?, ?) RETURNING id",
                        (
                            source_id,
                            parent_id,
                            node.name,
                            folder_position,
                            node.added_at,
                            node.external_id,
                        ),
                    ).fetchone()[0]
                )
                folder_position += 1
                mirror.folders += 1
                visit(node.children, new_id)
                continue
            if normalize_or_skip(node.url, mirror.skipped) is None:
                continue
            resource, created = get_or_create_resource(conn, node.url, node.title)
            if resource.id not in counted:
                counted.add(resource.id)
                if created:
                    mirror.resources_new += 1
                else:
                    mirror.resources_existing += 1
            mirror.item_rows.append(
                (source_id, parent_id, resource.id, node.title, node.added_at, item_position)
            )
            item_position += 1

    visit(parsed.roots, 0)
    conn.executemany(
        "INSERT INTO items (source_id, folder_id, resource_id, original_title, added_at, position) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        mirror.item_rows,
    )
    return mirror


def _delete_mirror(conn: sqlite3.Connection, source_id: int) -> None:
    """Drop the folders and items of a source; the source row and resources stay."""
    conn.execute("DELETE FROM items WHERE source_id = ?", (source_id,))
    conn.execute("DELETE FROM folders WHERE source_id = ?", (source_id,))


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
