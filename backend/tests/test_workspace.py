"""Workspace folders and items: create, rename, move, copy, merge, remove and list them."""

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from app.db import Database
from app.errors import ApiError
from app.services.audit import list_history
from app.services.backup import list_backups
from app.services.library.resources import create_resource
from app.services.library.sources import (
    collect_source_nodes,
    import_html_files,
    import_parsed,
)
from app.services.library.types import ParsedFolder, ParsedItem, ParsedSource
from app.services.library.urls import normalize_url
from app.services.library.workspace import (
    CopyResult,
    MoveResult,
    RemoveResult,
    WsFolder,
    WsFolderNode,
    WsItemRow,
    add_item,
    copy_resources,
    copy_source_folder,
    create_folder,
    delete_folder,
    get_folder,
    get_workspace_tree,
    list_items,
    move_folder,
    move_items,
    remove_items,
    rename_folder,
)

CHROME_EXPORT = "chrome_export.html"
FIREFOX_EXPORT = "firefox_export.html"

ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
DOCS = "https://example.org/docs"
# The four bookmarks of chrome_export.html and the ADD_DATE each one carries.
CHROME_TIMES = {
    "https://example.com/": "2023-11-14T22:13:21Z",
    "https://example.org/search?q=a&b=c": "2023-11-14T22:13:23Z",
    DOCS: "2023-11-14T22:13:24Z",
    "https://example.net/page": "2023-11-14T22:13:26Z",
}


@contextmanager
def api_error(status: int, code: str, **extra: object) -> Iterator[None]:
    """The block must raise ``ApiError`` with this status, code and detail fields."""
    with pytest.raises(ApiError) as caught:
        yield
    assert caught.value.status_code == status, caught.value.detail()
    assert caught.value.detail() == {"code": code, "message": caught.value.message, **extra}


def rows(db: Database, sql: str, params: tuple = ()) -> list[tuple]:
    conn = db.connect()
    try:
        return [tuple(row) for row in conn.execute(sql, params)]
    finally:
        conn.close()


def audit_rows(db: Database) -> list[tuple]:
    return rows(db, "SELECT action, label, undo_json, undone_at FROM audit_log ORDER BY id")


def import_html(db: Database, fixture_bytes, name: str) -> int:
    return import_html_files(db, [(name, fixture_bytes(name))])[0].source_id


def seed(db: Database, *roots: ParsedItem | ParsedFolder) -> int:
    """Import ``roots`` as one HTML-file source; returns its id."""
    parsed = ParsedSource(roots=list(roots))
    return import_parsed(
        db, parsed, kind="html_file", name="seed.html", location="seed.html"
    ).source_id


def rid(db: Database, url: str) -> int:
    return rows(db, "SELECT id FROM resources WHERE url_norm = ?", (normalize_url(url),))[0][0]


def item_ids(db: Database, folder_id: int) -> list[int]:
    """The workspace items of a folder, in stored order."""
    sql = "SELECT id FROM ws_items WHERE folder_id = ? ORDER BY position, id"
    return [row[0] for row in rows(db, sql, (folder_id,))]


def shape(nodes: list[WsFolderNode]) -> list[tuple]:
    return [
        (node.name, node.position, node.count, node.total, shape(node.children)) for node in nodes
    ]


def assert_contiguous(db: Database) -> None:
    """Items and subfolders of every workspace folder are numbered 0, 1, 2, ..."""
    for table, parent in (("ws_items", "folder_id"), ("ws_folders", "parent_id")):
        sql = f"SELECT {parent}, position FROM {table} ORDER BY {parent}, position, id"
        seen: dict[int, list[int]] = {}
        for parent_id, position in rows(db, sql):
            seen.setdefault(parent_id, []).append(position)
        assert all(numbered == list(range(len(numbered))) for numbered in seen.values())


def root_order(db: Database) -> str:
    sql = "SELECT name FROM ws_folders WHERE parent_id = 0 ORDER BY position, id"
    return "".join(name for (name,) in rows(db, sql))


# ---------------------------------------------------------------- folders


def test_create_folder_appends_to_its_parent_and_records_the_audit(make_db):
    db = make_db()
    dev, dev_audit = create_folder(db, "开发")
    front, _ = create_folder(db, "  前端  ", dev.id)
    tools, _ = create_folder(db, "工具")
    assert dev == WsFolder(id=1, parent_id=0, name="开发", position=0)
    assert front == WsFolder(id=2, parent_id=1, name="前端", position=0)
    assert tools == WsFolder(id=3, parent_id=0, name="工具", position=1)
    assert get_folder(db, 2) == front
    assert shape(get_workspace_tree(db)) == [
        ("开发", 0, 0, 0, [("前端", 0, 0, 0, [])]),
        ("工具", 1, 0, 0, []),
    ]
    history = list_history(db)
    assert [entry.id for entry in history] == [3, 2, 1]
    assert [entry.label for entry in history] == ["新建目录 工具", "新建目录 前端", "新建目录 开发"]
    assert all(entry.action == "ws_folder.create" and entry.undoable for entry in history)
    assert audit_rows(db)[0] == ("ws_folder.create", "新建目录 开发", '{"folder_id": 1}', None)
    assert dev_audit == 1
    assert_contiguous(db)


@pytest.mark.parametrize("name", ["", "   ", "\t\n", "x" * 201])
def test_create_folder_rejects_invalid_names(make_db, name):
    db = make_db()
    with api_error(422, "invalid_name"):
        create_folder(db, name)
    assert rows(db, "SELECT COUNT(*) FROM ws_folders") == [(0,)]
    assert audit_rows(db) == []


def test_create_folder_accepts_a_long_name_and_rejects_unknown_parents(make_db):
    db = make_db()
    longest, _ = create_folder(db, "长" * 200)
    assert longest.name == "长" * 200
    for parent in (99, -1):
        with api_error(404, "folder_not_found"):
            create_folder(db, "子目录", parent)
    assert rows(db, "SELECT COUNT(*) FROM ws_folders") == [(1,)]


def test_create_folder_rejects_a_sibling_of_the_same_name(make_db):
    db = make_db()
    dev, _ = create_folder(db, "开发")
    create_folder(db, "库", dev.id)
    with api_error(409, "folder_exists"):
        create_folder(db, "开发")
    with api_error(409, "folder_exists"):
        create_folder(db, " 库 ", dev.id)
    # The same name is fine one level down.
    nested, _ = create_folder(db, "开发", dev.id)
    assert (nested.parent_id, nested.position) == (dev.id, 1)
    stored = rows(db, "SELECT id, parent_id, name, position FROM ws_folders ORDER BY id")
    assert stored == [(1, 0, "开发", 0), (2, 1, "库", 0), (3, 1, "开发", 1)]
    assert [entry.action for entry in list_history(db)] == ["ws_folder.create"] * 3


def test_rename_folder_records_the_previous_name(make_db):
    db = make_db()
    dev, _ = create_folder(db, "开发")
    front, audit_id = rename_folder(db, dev.id, " 前端 ")
    assert front == WsFolder(id=1, parent_id=0, name="前端", position=0)
    assert get_folder(db, dev.id) == front
    assert audit_rows(db) == [
        ("ws_folder.create", "新建目录 开发", '{"folder_id": 1}', None),
        (
            "ws_folder.rename",
            "目录改名 开发 → 前端",
            '{"folder_id": 1, "prev_name": "开发"}',
            None,
        ),
    ]
    assert audit_id == 2


def test_rename_folder_to_its_own_name_changes_nothing(make_db):
    db = make_db()
    create_folder(db, "开发")
    folder, audit_id = rename_folder(db, 1, "开发")
    _, again = rename_folder(db, 1, "  开发  ")
    assert (folder.name, audit_id, again) == ("开发", None, None)
    assert len(audit_rows(db)) == 1


def test_rename_folder_conflicts_and_errors(make_db):
    db = make_db()
    create_folder(db, "开发")
    create_folder(db, "前端")
    with api_error(409, "folder_exists"):
        rename_folder(db, 2, "开发")
    with api_error(404, "folder_not_found"):
        rename_folder(db, 99, "新名字")
    with api_error(422, "invalid_name"):
        rename_folder(db, 2, " ")
    assert rows(db, "SELECT name FROM ws_folders ORDER BY id") == [("开发",), ("前端",)]
    assert len(audit_rows(db)) == 2


def test_move_folder_inside_its_parent_takes_the_final_index(make_db):
    db = make_db()
    first, second, third, fourth = (create_folder(db, name)[0].id for name in "ABCD")
    # Dragging B behind D: B leaves first (A C D), then takes index 3.
    moved, audit_id = move_folder(db, second, 0, 3)
    assert (root_order(db), moved.position) == ("ACDB", 3)
    # Dragging D to the front.
    moved, _ = move_folder(db, fourth, 0, 0)
    assert (root_order(db), moved.position) == ("DACB", 0)
    # Out of range is clamped: to the end, then back to the front.
    assert move_folder(db, first, 0, 99)[0].position == 3
    assert root_order(db) == "DCBA"
    assert move_folder(db, first, 0, -5)[0].position == 0
    assert root_order(db) == "ADCB"
    assert rows(db, "SELECT name, position FROM ws_folders ORDER BY position") == [
        ("A", 0),
        ("D", 1),
        ("C", 2),
        ("B", 3),
    ]
    assert_contiguous(db)
    # The place it already has, given or omitted, changes nothing.
    assert move_folder(db, first, 0, 0)[1] is None
    assert move_folder(db, second, 0)[1] is None
    history = list_history(db)
    moves = [entry for entry in history if entry.action == "ws_folder.move"]
    assert [entry.label for entry in moves] == [
        "移动目录 A",
        "移动目录 A",
        "移动目录 D",
        "移动目录 B",
    ]
    assert len(history) == 8
    assert audit_rows(db)[4] == (
        "ws_folder.move",
        "移动目录 B",
        '{"folder_id": 2, "prev_parent_id": 0, "prev_position": 1}',
        None,
    )
    assert audit_id == 5


def test_move_folder_to_another_parent_appends_or_inserts(make_db):
    db = make_db()
    a, _ = create_folder(db, "A")
    b, _ = create_folder(db, "B")
    c, _ = create_folder(db, "C")
    create_folder(db, "X", b.id)
    moved, audit_id = move_folder(db, c.id, b.id)
    assert moved == WsFolder(id=c.id, parent_id=b.id, name="C", position=1)
    last = audit_rows(db)[-1]
    assert last[:3] == (
        "ws_folder.move",
        "移动目录 C",
        f'{{"folder_id": {c.id}, "prev_parent_id": 0, "prev_position": 2}}',
    )
    assert audit_id == 5
    assert shape(get_workspace_tree(db)) == [
        ("A", 0, 0, 0, []),
        ("B", 1, 0, 0, [("X", 0, 0, 0, []), ("C", 1, 0, 0, [])]),
    ]
    # Back to the root, at the front; the root closes the gap behind it.
    moved, _ = move_folder(db, c.id, 0, 0)
    assert (moved.parent_id, moved.position) == (0, 0)
    assert root_order(db) == "CAB"
    assert shape(get_workspace_tree(db)) == [
        ("C", 0, 0, 0, []),
        ("A", 1, 0, 0, []),
        ("B", 2, 0, 0, [("X", 0, 0, 0, [])]),
    ]
    assert_contiguous(db)
    assert move_folder(db, c.id, 0)[1] is None


def test_move_folder_refuses_cycles_and_duplicate_names(make_db):
    db = make_db()
    a, _ = create_folder(db, "A")
    b, _ = create_folder(db, "B", a.id)
    c, _ = create_folder(db, "C", b.id)
    before = rows(db, "SELECT id, parent_id, position FROM ws_folders ORDER BY id")
    for target in (a.id, b.id, c.id):
        with api_error(409, "folder_cycle"):
            move_folder(db, a.id, target)
    with api_error(404, "folder_not_found"):
        move_folder(db, a.id, 99)
    with api_error(404, "folder_not_found"):
        move_folder(db, 99, 0)
    # A folder called "B" in the new parent blocks the move.
    other, _ = create_folder(db, "Other")
    create_folder(db, "B", other.id)
    with api_error(409, "folder_exists"):
        move_folder(db, b.id, other.id)
    moved, _ = move_folder(db, c.id, other.id)
    assert (moved.parent_id, moved.position) == (other.id, 1)
    stored = rows(db, "SELECT id, parent_id, position FROM ws_folders ORDER BY id")
    assert stored[:2] == before[:2]
    assert stored[2] == (c.id, other.id, 1)
    assert len(audit_rows(db)) == 6


def test_delete_folder_removes_the_subtree_and_collects_orphans(make_db):
    db = make_db()
    seed(
        db,
        ParsedFolder(
            "Src", [ParsedItem("https://example.com/", "From source", "2020-01-01T00:00:00Z")]
        ),
    )
    own = create_resource(db, "https://example.org/own", "Only in the workspace")[0].id
    dev, _ = create_folder(db, "开发")
    sub, _ = create_folder(db, "前端", dev.id)
    keep, _ = create_folder(db, "保留")
    add_item(db, rid(db, "https://example.com/"), sub.id)
    add_item(db, own, dev.id)
    removed, audit_id = delete_folder(db, dev.id)
    assert (removed, audit_id) == (2, 8)
    assert shape(get_workspace_tree(db)) == [("保留", 0, 0, 0, [])]
    assert rows(db, "SELECT id FROM ws_folders") == [(keep.id,)]
    assert rows(db, "SELECT COUNT(*) FROM ws_items") == [(0,)]
    # The source-backed resource stays; the one only the workspace held is gone.
    assert rows(db, "SELECT url FROM resources") == [("https://example.com/",)]
    assert rows(db, "SELECT COUNT(*) FROM items") == [(1,)]
    backups = list_backups(db.backups_dir)
    assert len(backups) == 1 and backups[0].filename.endswith("-before-delete-folder.db")
    action, label, undo_json, _ = audit_rows(db)[-1]
    assert (action, label) == ("ws_folder.delete", "删除目录 开发（2 条）")
    data = json.loads(undo_json)
    assert [folder["id"] for folder in data["folders"]] == [dev.id, sub.id]
    assert sorted(data["folders"][0]) == ["created_at", "id", "name", "parent_id", "position"]
    assert len(data["items"]) == 2
    assert [resource["id"] for resource in data["resources"]] == [own]
    with api_error(404, "folder_not_found"):
        delete_folder(db, dev.id)
    assert len(list_backups(db.backups_dir)) == 1


# ---------------------------------------------------------------- items


def test_add_item_takes_the_earliest_source_time_and_lists_its_sources(make_db, fixture_bytes):
    db = make_db()
    import_html(db, fixture_bytes, CHROME_EXPORT)
    import_html(db, fixture_bytes, FIREFOX_EXPORT)
    example = rid(db, "https://example.com/")
    item, audit_id = add_item(db, example)
    assert item == WsItemRow(
        item_id=1,
        folder_id=0,
        resource_id=example,
        url="https://example.com/",
        title="Example Domain",
        display_title="Example Domain",
        # Chrome's 1700000001 is earlier than Firefox's 1700000011 for the same address.
        added_at="2023-11-14T22:13:21Z",
        position=0,
        source_names=["chrome_export.html", "firefox_export.html"],
    )
    second, _ = add_item(db, rid(db, DOCS))
    assert (second.item_id, second.position, second.display_title) == (2, 1, "Example 文档")
    assert second.source_names == ["chrome_export.html"]
    with api_error(409, "already_in_folder"):
        add_item(db, example)
    dev, _ = create_folder(db, "开发")
    other, _ = add_item(db, example, dev.id)
    assert (other.folder_id, other.position) == (dev.id, 0)
    with api_error(404, "resource_not_found"):
        add_item(db, 999)
    with api_error(404, "folder_not_found"):
        add_item(db, example, 999)
    assert audit_rows(db)[2:] == [
        ("ws_item.add", "复制 1 条到工作区", '{"item_ids": [1], "folder_ids": []}', None),
        ("ws_item.add", "复制 1 条到工作区", '{"item_ids": [2], "folder_ids": []}', None),
        ("ws_folder.create", "新建目录 开发", '{"folder_id": 1}', None),
        ("ws_item.add", "复制 1 条到工作区/开发", '{"item_ids": [3], "folder_ids": []}', None),
    ]
    assert audit_id == 3
    assert_contiguous(db)


def test_add_item_without_a_source_time_takes_now(make_db):
    db = make_db()
    own = create_resource(db, "https://example.org/own")[0].id
    item, _ = add_item(db, own)
    # No title: the list shows the address instead.
    assert item.display_title == "https://example.org/own"
    assert item.added_at is not None and ISO_RE.match(item.added_at)


def test_copy_resources_dedupes_skips_and_fails_as_a_whole(make_db, fixture_bytes):
    db = make_db()
    import_html(db, fixture_bytes, CHROME_EXPORT)
    a, b, c = (rid(db, url) for url in ("https://example.com/", DOCS, "https://example.net/page"))
    add_item(db, c)
    result = copy_resources(db, [a, b, a, c])
    assert isinstance(result, CopyResult)
    assert [(row.item_id, row.resource_id, row.position) for row in result.added] == [
        (2, a, 1),
        (3, b, 2),
    ]
    assert result.skipped_existing == 1
    assert len(audit_rows(db)) == 3
    action, label, undo_json, _ = audit_rows(db)[-1]
    assert (action, label, json.loads(undo_json)) == (
        "ws_item.copy",
        "复制 2 条到工作区",
        {"item_ids": [2, 3], "folder_ids": []},
    )
    before = rows(db, "SELECT * FROM ws_items ORDER BY id")
    with api_error(404, "resource_not_found"):
        copy_resources(db, [a, 999])
    assert rows(db, "SELECT * FROM ws_items ORDER BY id") == before
    assert len(audit_rows(db)) == 3
    # All of them are there already: nothing is written or recorded.
    again = copy_resources(db, [a, b])
    assert (again.added, again.skipped_existing) == ([], 2)
    assert len(audit_rows(db)) == 3
    dev, _ = create_folder(db, "开发")
    result = copy_resources(db, [a], dev.id)
    assert [(row.folder_id, row.position) for row in result.added] == [(dev.id, 0)]
    with api_error(404, "folder_not_found"):
        copy_resources(db, [a], 99)
    assert_contiguous(db)


def test_copy_source_folder_builds_folders_and_reuses_them(make_db, fixture_bytes):
    db = make_db()
    source_id = import_html(db, fixture_bytes, CHROME_EXPORT)
    first = copy_source_folder(db, source_id)
    assert isinstance(first, CopyResult)
    assert (len(first.added), first.skipped_existing) == (4, 0)
    assert shape(get_workspace_tree(db)) == [
        ("书签栏", 0, 1, 3, [("开发 & 工具", 0, 2, 2, [])]),
        ("其他书签", 1, 1, 1, []),
    ]
    # An item keeps the time its source recorded.
    assert {row.url: row.added_at for row in first.added} == CHROME_TIMES
    assert audit_rows(db)[1] == (
        "ws_item.copy",
        "从来源 chrome_export.html 复制 4 条到工作区",
        '{"item_ids": [1, 2, 3, 4], "folder_ids": [1, 2, 3]}',
        None,
    )
    # Again: every item is there already and no second set of folders appears.
    second = copy_source_folder(db, source_id)
    assert (second.added, second.skipped_existing) == ([], 4)
    assert len(audit_rows(db)) == 2
    # ``folder_id`` names the folder whose content is copied, items first.
    bar, sub = (
        rows(db, "SELECT id FROM folders WHERE source_id = ? AND name = ?", (source_id, name))[0][0]
        for name in ("书签栏", "开发 & 工具")
    )
    assert collect_source_nodes(db, source_id, bar)[0].url == "https://example.com/"
    # The content of "书签栏" into the workspace's "书签栏": its subfolder is reused.
    third = copy_source_folder(db, source_id, bar, 1)
    assert (third.added, third.skipped_existing) == ([], 3)
    assert len(rows(db, "SELECT id FROM ws_folders")) == 3
    # The same content into another folder: "开发 & 工具" is created below it.
    archive, _ = create_folder(db, "备份")
    fourth = copy_source_folder(db, source_id, bar, archive.id)
    assert (len(fourth.added), fourth.skipped_existing) == (3, 0)
    assert shape(get_workspace_tree(db)) == [
        ("书签栏", 0, 1, 3, [("开发 & 工具", 0, 2, 2, [])]),
        ("其他书签", 1, 1, 1, []),
        ("备份", 2, 1, 3, [("开发 & 工具", 0, 2, 2, [])]),
    ]
    assert audit_rows(db)[-1] == (
        "ws_item.copy",
        "从来源 chrome_export.html 复制 3 条到工作区/备份",
        '{"item_ids": [5, 6, 7], "folder_ids": [5]}',
        None,
    )
    with api_error(404, "source_not_found"):
        copy_source_folder(db, 99)
    with api_error(404, "folder_not_found"):
        copy_source_folder(db, source_id, 999)
    with api_error(404, "folder_not_found"):
        copy_source_folder(db, source_id, sub, 999)
    assert len(audit_rows(db)) == 4
    assert_contiguous(db)


def test_copy_source_folder_keeps_empty_folders_and_lands_in_a_folder(make_db):
    db = make_db()
    source_id = seed(
        db,
        ParsedFolder(
            "空目录",
            [
                ParsedFolder("更空"),
                ParsedItem("https://example.com/", "A", "2020-01-01T00:00:00Z"),
            ],
        ),
        ParsedFolder("全空"),
    )
    target, _ = create_folder(db, "开发")
    result = copy_source_folder(db, source_id, None, target.id)
    assert [row.url for row in result.added] == ["https://example.com/"]
    assert shape(get_workspace_tree(db)) == [
        ("开发", 0, 0, 1, [("空目录", 0, 1, 1, [("更空", 0, 0, 0, [])]), ("全空", 1, 0, 0, [])])
    ]
    assert audit_rows(db)[-1] == (
        "ws_item.copy",
        "从来源 seed.html 复制 1 条到工作区/开发",
        '{"item_ids": [1], "folder_ids": [2, 3, 4]}',
        None,
    )
    again = copy_source_folder(db, source_id, None, target.id)
    assert (again.added, again.skipped_existing) == ([], 1)
    assert len(rows(db, "SELECT id FROM ws_folders")) == 4
    assert len(audit_rows(db)) == 3


def test_move_items_merges_and_moves_back_to_the_root(make_db):
    db = make_db()
    seed(db, *(ParsedItem(f"https://{name}.example.com/", name.upper()) for name in "abcd"))
    a, b = (rid(db, f"https://{name}.example.com/") for name in "ab")
    x, _ = create_folder(db, "X")
    y, _ = create_folder(db, "Y")
    in_x, _ = add_item(db, a, x.id)  # X: A
    loose, _ = add_item(db, b)  # root: B
    i3, _ = add_item(db, a, y.id)  # Y: A, B, C
    i4, _ = add_item(db, b, y.id)
    i5, _ = add_item(db, rid(db, "https://c.example.com/"), y.id)
    result = move_items(db, [i3.item_id, i4.item_id, i5.item_id], x.id)
    assert isinstance(result, MoveResult)
    # X holds A already, so Y's A merged into it; B and C moved.
    assert result.merged == 1
    assert [(row.item_id, row.folder_id, row.position) for row in result.moved] == [
        (i4.item_id, x.id, 1),
        (i5.item_id, x.id, 2),
    ]
    assert result.moved[0].display_title == "B"
    assert rows(db, "SELECT COUNT(*) FROM ws_items WHERE id = ?", (i3.item_id,)) == [(0,)]
    assert item_ids(db, y.id) == []
    assert_contiguous(db)
    action, label, undo_json, _ = audit_rows(db)[-1]
    assert action == "ws_item.move"
    assert label == "移动 2 条到工作区/X（1 条与目录里已有的重复，已合并）"
    data = json.loads(undo_json)
    assert data["moves"] == [
        {"item_id": i4.item_id, "prev_folder_id": y.id, "prev_position": 1},
        {"item_id": i5.item_id, "prev_folder_id": y.id, "prev_position": 2},
    ]
    merged_row = data["merged"][0]
    assert (merged_row["id"], merged_row["folder_id"]) == (i3.item_id, y.id)
    assert (merged_row["resource_id"], merged_row["position"]) == (a, 0)
    # Items that are in the target already stay put, and nothing is recorded.
    count = len(audit_rows(db))
    same = move_items(db, [i4.item_id, in_x.item_id], x.id)
    assert (same.moved, same.merged) == ([], 0)
    assert len(audit_rows(db)) == count
    # Back to the workspace root, loose next to B.
    back = move_items(db, [i5.item_id], 0)
    assert [(row.item_id, row.folder_id, row.position) for row in back.moved] == [
        (i5.item_id, 0, 1)
    ]
    assert item_ids(db, 0) == [loose.item_id, i5.item_id]
    assert item_ids(db, x.id) == [in_x.item_id, i4.item_id]
    # B is loose in the root already: X's B merges into it.
    merged = move_items(db, [i4.item_id], 0)
    assert (merged.moved, merged.merged) == ([], 1)
    assert item_ids(db, 0) == [loose.item_id, i5.item_id]
    assert item_ids(db, x.id) == [in_x.item_id]
    # An unknown id fails the whole request before anything is written.
    with api_error(404, "item_not_found"):
        move_items(db, [in_x.item_id, 999])
    assert item_ids(db, x.id) == [in_x.item_id]
    with api_error(404, "folder_not_found"):
        move_items(db, [in_x.item_id], 99)
    assert_contiguous(db)


def test_remove_items_collects_orphans_and_backs_up_first(make_db):
    db = make_db()
    seed(db, ParsedItem("https://example.com/", "From source", "2020-01-01T00:00:00Z"))
    own = create_resource(db, "https://example.org/own", "Only here")[0].id
    keep = add_item(db, own)[0].item_id
    gone = add_item(db, rid(db, "https://example.com/"))[0].item_id
    other = create_resource(db, "https://example.org/other")[0].id
    dev, _ = create_folder(db, "开发")
    add_item(db, other, dev.id)
    also_loose = add_item(db, other)[0].item_id
    result = remove_items(db, [gone, keep, keep, 999])
    assert result == RemoveResult(removed=2, audit_id=9)
    assert item_ids(db, 0) == [also_loose]
    assert item_ids(db, dev.id)
    # "example.com" is still in its source, "other" still in 开发; "own" is gone.
    assert rows(db, "SELECT url FROM resources ORDER BY id") == [
        ("https://example.com/",),
        ("https://example.org/other",),
    ]
    backups = list_backups(db.backups_dir)
    assert len(backups) == 1 and backups[0].filename.endswith("-before-remove-items.db")
    action, label, undo_json, _ = audit_rows(db)[-1]
    assert (action, label) == ("ws_item.remove", "移出工作区 2 条")
    data = json.loads(undo_json)
    assert [item["id"] for item in data["items"]] == [keep, gone]
    assert sorted(data["items"][0]) == ["added_at", "folder_id", "id", "position", "resource_id"]
    assert [resource["id"] for resource in data["resources"]] == [own]
    # Nothing left to remove: no backup and no entry.
    again = remove_items(db, [gone, 999])
    assert again == RemoveResult(removed=0, audit_id=None)
    assert len(list_backups(db.backups_dir)) == 1
    assert len(audit_rows(db)) == 9


def test_list_items_by_scope(make_db, fixture_bytes):
    db = make_db()
    source_id = import_html(db, fixture_bytes, CHROME_EXPORT)
    copy_source_folder(db, source_id)
    everything = list_items(db)
    assert (everything.total, everything.limit, everything.offset) == (4, 50, 0)
    assert [(row.url, row.folder_id) for row in everything.items] == [
        ("https://example.com/", 1),
        ("https://example.org/search?q=a&b=c", 2),
        (DOCS, 2),
        ("https://example.net/page", 3),
    ]
    assert list_items(db, 0).items == []
    docs = rid(db, DOCS)
    tools = list_items(db, 2)
    assert [row.url for row in tools.items] == ["https://example.org/search?q=a&b=c", DOCS]
    assert tools.items[1] == WsItemRow(
        item_id=3,
        folder_id=2,
        resource_id=docs,
        url=DOCS,
        title="Example 文档",
        display_title="Example 文档",
        added_at="2023-11-14T22:13:24Z",
        position=1,
        source_names=["chrome_export.html"],
    )
    with api_error(404, "folder_not_found"):
        list_items(db, 99)
    dev, _ = create_folder(db, "开发")
    copy_resources(db, [docs], dev.id)
    # The same resource is listed once per folder it is in.
    assert [row.folder_id for row in list_items(db, q="docs").items] == [2, dev.id]
    assert list_items(db, dev.id).total == 1


def test_list_items_matches_every_word_and_quotes_wildcards(make_db, fixture_bytes):
    db = make_db()
    source_id = import_html(db, fixture_bytes, CHROME_EXPORT)
    copy_source_folder(db, source_id)
    docs = list_items(db, 2).items[1].item_id  # "Example 文档" at https://example.org/docs
    percent = add_item(
        db, create_resource(db, "https://example.org/100%25off", "百分%号")[0].id
    )[0].item_id
    under = add_item(
        db, create_resource(db, "https://example.org/under_score", "snake_case")[0].id
    )[0].item_id
    slash = add_item(
        db, create_resource(db, "https://example.org/back\\slash", "C:\\path")[0].id
    )[0].item_id

    def found(q: str) -> list[int]:
        return [row.item_id for row in list_items(db, q=q).items]

    assert found("example 文档") == [docs]  # both words are in the title
    assert found("docs 文档") == [docs]  # one word from the address
    assert found("EXAMPLE   domain") == [1]  # case and repeated blanks do not matter
    assert found("example nothing") == []
    assert len(found("  ")) == 7  # a blank query lists everything
    # A wildcard is looked for as itself instead of matching every row.
    assert found("%") == [percent]
    assert found("_") == [under]
    assert found("\\") == [slash]
    assert found("%_") == []
    assert found("snake_case") == [under]


def test_list_items_pages(make_db):
    db = make_db()
    items = [
        add_item(db, create_resource(db, f"https://example.org/{number}")[0].id)[0]
        for number in range(5)
    ]
    page = list_items(db, limit=2, offset=1)
    assert (page.total, page.limit, page.offset) == (5, 2, 1)
    assert [row.item_id for row in page.items] == [items[1].item_id, items[2].item_id]
    assert [row.position for row in page.items] == [1, 2]
    assert list_items(db, limit=0).limit == 1
    assert list_items(db, limit=10**6).limit == 500
    assert list_items(db, offset=-5).offset == 0
    assert list_items(db, limit=500).total == 5


def test_workspace_items_survive_reimporting_their_source(make_db, fixture_bytes):
    db = make_db()
    source_id = import_html(db, fixture_bytes, CHROME_EXPORT)
    copy_source_folder(db, source_id)
    add_item(db, rid(db, DOCS))
    items_before = rows(db, "SELECT * FROM ws_items ORDER BY id")
    folders_before = rows(db, "SELECT * FROM ws_folders ORDER BY id")
    docs = rid(db, DOCS)
    # The browser lost "开发 & 工具" and the docs bookmark with it.
    changed = ParsedSource(
        roots=[
            ParsedFolder(
                "书签栏",
                [ParsedItem("https://example.com/", "Example Domain", "2023-11-14T22:13:21Z")],
            ),
            ParsedFolder(
                "其他书签",
                [ParsedItem("https://example.net/page", "Example Page", "2023-11-14T22:13:26Z")],
            ),
        ]
    )
    report = import_parsed(
        db, changed, kind="html_file", name=CHROME_EXPORT, location=CHROME_EXPORT
    )
    assert (report.replaced, report.source_id) == (True, source_id)
    assert rows(db, "SELECT * FROM ws_items ORDER BY id") == items_before
    assert rows(db, "SELECT * FROM ws_folders ORDER BY id") == folders_before
    # The workspace copies keep their resource alive.
    assert rows(db, "SELECT url FROM resources WHERE id = ?", (docs,)) == [(DOCS,)]
    assert list_items(db, 2).total == 2
    assert list_items(db, 0).items[0].url == DOCS
    assert shape(get_workspace_tree(db)) == [
        ("书签栏", 0, 1, 3, [("开发 & 工具", 0, 2, 2, [])]),
        ("其他书签", 1, 1, 1, []),
    ]
