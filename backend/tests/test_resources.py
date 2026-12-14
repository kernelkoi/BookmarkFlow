"""Resources: create, read, update, delete and the three lists."""

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from app.db import Database
from app.errors import ApiError
from app.services.audit import undo, undo_top_id
from app.services.backup import list_backups
from app.services.library.ordered_nodes import NodeRef, NodeScope, list_children
from app.services.library.resources import (
    DeleteResult,
    ItemRow,
    Occurrence,
    ResourceDetail,
    ResourceRow,
    create_resource,
    delete_resource,
    get_resource,
    get_resource_details,
    list_resources,
    list_source_items,
    update_resource,
)
from app.services.library.sources import import_html_files, import_parsed
from app.services.library.types import ParsedItem, ParsedSource
from app.services.library.urls import REJECT_MESSAGES, normalize_url
from app.services.library.workspace import (
    add_item,
    copy_source_structure,
    create_folder,
)

CHROME_EXPORT = "chrome_export.html"
FIREFOX_EXPORT = "firefox_export.html"
TRICKY = "tricky.html"
EXAMPLE = "https://example.com/"
DOCS = "https://example.org/docs"
PAPER = "https://research.example.net/paper?id=7"

ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")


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


def rid(db: Database, url: str) -> int:
    return rows(db, "SELECT id FROM resources WHERE url_norm = ?", (normalize_url(url),))[0][0]


# ---------------------------------------------------------------- create


def test_create_resource_keeps_the_address_as_given_and_locks_the_title(make_db):
    db = make_db()
    detail, audit_id = create_resource(db, " HTTPS://Example.COM:443/path#frag ", " 我的书签 ")
    assert detail == ResourceDetail(
        id=1,
        url="HTTPS://Example.COM:443/path#frag",
        title="我的书签",
        title_locked=1,
        created_at=detail.created_at,
        updated_at=detail.updated_at,
        in_workspace=False,
        occurrences=[],
        workspace_folder_ids=[],
    )
    assert ISO_RE.match(detail.created_at) and ISO_RE.match(detail.updated_at)
    assert get_resource(db, 1) == detail
    stored = rows(db, "SELECT url, url_norm, title, title_locked FROM resources")
    assert stored == [
        ("HTTPS://Example.COM:443/path#frag", "https://example.com/path", "我的书签", 1)
    ]
    assert audit_rows(db) == [
        (
            "resource.create",
            "新建资源 我的书签",
            '{"version": 1, "resource_id": 1, "item_ids": []}',
            None,
        )
    ]
    assert audit_id == 1


def test_create_resource_without_a_title_leaves_it_unlocked(make_db):
    db = make_db()
    detail, _ = create_resource(db, "https://example.org/untitled")
    assert (detail.title, detail.title_locked) == ("", 0)
    # A source may still name it: a later import fills the empty title.
    assert audit_rows(db)[0][1] == "新建资源 https://example.org/untitled"


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("", "empty_url"),
        ("   ", "empty_url"),
        ("data:text/html,<b>hi</b>", "unsupported_scheme"),
        ("place:sort=8", "unsupported_scheme"),
        ("http://", "invalid_url"),
        ("http://example.org:port/", "invalid_url"),
        ("http://[::1", "invalid_url"),
    ],
)
def test_create_resource_rejects_an_unusable_address(make_db, url, code):
    db = make_db()
    with pytest.raises(ApiError) as caught:
        create_resource(db, url, "Nope")
    assert (caught.value.status_code, caught.value.code) == (400, code)
    assert caught.value.message == REJECT_MESSAGES[code]
    assert rows(db, "SELECT COUNT(*) FROM resources") == [(0,)]
    assert audit_rows(db) == []


def test_create_resource_reports_an_address_that_exists(make_db):
    db = make_db()
    first, _ = create_resource(db, "https://example.com/a?utm_source=x&b=2&a=1", "First")
    # The same address after normalizing: tracking parameter, order, fragment and case.
    with api_error(409, "url_exists", id=first.id):
        create_resource(db, "https://EXAMPLE.com/a?a=1&b=2#top", "Second")
    assert rows(db, "SELECT COUNT(*) FROM resources") == [(1,)]
    assert len(audit_rows(db)) == 1


def test_create_resource_files_it_only_when_asked_to(make_db):
    db = make_db()
    dev, _ = create_folder(db, "开发")
    loose, _ = create_resource(db, "https://example.com/root", "Root", 0)
    filed, _ = create_resource(db, "https://example.com/dev", "Dev", dev.id)
    unfiled, _ = create_resource(db, "https://example.com/none", "None", None)
    assert (loose.in_workspace, loose.workspace_folder_ids) == (True, [0])
    assert (filed.in_workspace, filed.workspace_folder_ids) == (True, [dev.id])
    assert (unfiled.in_workspace, unfiled.workspace_folder_ids) == (False, [])
    stored = rows(db, "SELECT id, folder_id, resource_id, position FROM ws_items ORDER BY id")
    # The root item sits after the folder in the one mixed sequence.
    assert stored == [(1, 0, loose.id, 1), (2, dev.id, filed.id, 0)]
    with api_error(404, "folder_not_found"):
        create_resource(db, "https://example.com/lost", "Lost", 99)
    # The request fails as a whole: the resource is not stored either.
    assert rows(db, "SELECT COUNT(*) FROM resources") == [(3,)]
    assert len(audit_rows(db)) == 4
    assert [audit_rows(db)[index][2] for index in (1, 2, 3)] == [
        '{"version": 1, "resource_id": 1, "item_ids": [1]}',
        '{"version": 1, "resource_id": 2, "item_ids": [2]}',
        '{"version": 1, "resource_id": 3, "item_ids": []}',
    ]


# ---------------------------------------------------------------- read


def test_get_resource_lists_every_place_it_occurs(make_db, fixture_bytes):
    db = make_db()
    chrome = import_html(db, fixture_bytes, CHROME_EXPORT)
    firefox = import_html(db, fixture_bytes, FIREFOX_EXPORT)
    tricky = import_html(db, fixture_bytes, TRICKY)
    example = rid(db, EXAMPLE)
    dev, _ = create_folder(db, "开发")
    add_item(db, example)
    add_item(db, example, dev.id)
    detail = get_resource(db, example)
    assert (detail.id, detail.title, detail.title_locked) == (example, "Example Domain", 0)
    assert detail.in_workspace is True
    assert detail.workspace_folder_ids == [0, dev.id]
    assert detail.occurrences == [
        Occurrence(
            source_id=chrome,
            source_name=CHROME_EXPORT,
            folder_path="书签栏",
            original_title="Example Domain",
            added_at="2023-11-14T22:13:21Z",
        ),
        Occurrence(
            source_id=firefox,
            source_name=FIREFOX_EXPORT,
            folder_path="Bookmarks Toolbar",
            original_title="Example Domain\n        with a wrapped title",
            added_at="2023-11-14T22:13:31Z",
        ),
    ]
    # A bookmark loose in a source root has an empty path.
    loose = get_resource(db, rid(db, "https://example.org/unquoted"))
    assert [(place.source_id, place.folder_path) for place in loose.occurrences] == [(tricky, "")]
    assert (loose.in_workspace, loose.workspace_folder_ids) == (False, [])
    # Three levels of folders give a path of three names.
    nested = get_resource(db, rid(db, "https://example.org/vue/router"))
    assert nested.occurrences[0].folder_path == "前端/框架 / Vue/Router"
    with api_error(404, "resource_not_found"):
        get_resource(db, 99)


def test_batch_details_match_one_by_one(make_db, fixture_bytes):
    """F09: the batch projection search uses returns exactly what per-id lookup gives."""
    db = make_db()
    import_html(db, fixture_bytes, CHROME_EXPORT)
    import_html(db, fixture_bytes, FIREFOX_EXPORT)
    import_html(db, fixture_bytes, TRICKY)
    example = rid(db, EXAMPLE)
    dev, _ = create_folder(db, "开发")
    add_item(db, example)
    add_item(db, example, dev.id)
    nested = rid(db, "https://example.org/vue/router")

    batch = get_resource_details(db, [example, nested, 99999])

    assert set(batch) == {example, nested}
    for resource_id in batch:
        assert batch[resource_id] == get_resource(db, resource_id)
    assert get_resource_details(db, []) == {}


# ---------------------------------------------------------------- update


def test_update_resource_locks_a_new_title_and_records_the_old_one(make_db, fixture_bytes):
    db = make_db()
    import_html(db, fixture_bytes, CHROME_EXPORT)
    docs = rid(db, DOCS)
    before = get_resource(db, docs)
    detail, audit_id = update_resource(db, docs, title=" 新标题 ")
    assert (detail.title, detail.title_locked) == ("新标题", 1)
    assert get_resource(db, docs) == detail
    assert ISO_RE.match(detail.updated_at)
    action, label, undo_json, _ = audit_rows(db)[-1]
    assert (action, label) == ("resource.update", "修改资源 新标题（标题）")
    assert json.loads(undo_json) == {
        "version": 1,
        "resource_id": docs,
        "prev_title": "Example 文档",
        "prev_url": DOCS,
        "prev_title_locked": 0,
        "prev_updated_at": before.updated_at,
    }
    assert audit_id == 2
    # The same title (or nothing at all) changes nothing and records nothing.
    assert update_resource(db, docs, title="新标题")[1] is None
    assert update_resource(db, docs)[1] is None
    # Clearing the title is a change; a source no longer fills it in.
    detail, _ = update_resource(db, docs, title="  ")
    assert (detail.title, detail.title_locked) == ("", 1)
    assert len(audit_rows(db)) == 3


def test_update_resource_normalizes_a_new_address(make_db):
    db = make_db()
    first, _ = create_resource(db, "https://example.com/a")  # no title, nothing locked
    second, _ = create_resource(db, "https://example.com/c", "C")
    detail, _ = update_resource(db, first.id, url="HTTPS://Example.com:443/b?x=1&utm_source=x#f")
    assert detail.url == "HTTPS://Example.com:443/b?x=1&utm_source=x#f"
    assert rows(db, "SELECT url_norm FROM resources WHERE id = 1") == [("https://example.com/b?x=1",)]
    # Changing the address leaves the title and its flag alone.
    assert (detail.title, detail.title_locked) == ("", 0)
    # The same address in another spelling is not a change.
    assert update_resource(db, first.id, url="https://example.com/b?x=1")[1] is None
    with api_error(409, "url_exists", id=first.id):
        update_resource(db, second.id, url="https://example.com/b?x=1")
    with api_error(400, "unsupported_scheme"):
        update_resource(db, second.id, url="place:sort=8")
    with api_error(400, "empty_url"):
        update_resource(db, second.id, url=" ")
    with api_error(404, "resource_not_found"):
        update_resource(db, 99, title="Nope")
    assert rows(db, "SELECT id, url_norm FROM resources ORDER BY id") == [
        (first.id, "https://example.com/b?x=1"),
        (second.id, "https://example.com/c"),
    ]
    assert len(audit_rows(db)) == 3
    assert audit_rows(db)[-1][:2] == (
        "resource.update",
        # No title, so the label shows the address exactly as it was given.
        "修改资源 HTTPS://Example.com:443/b?x=1&utm_source=x#f（地址）",
    )


def test_update_resource_changes_title_and_address_in_one_step(make_db):
    db = make_db()
    own, _ = create_resource(db, "https://example.org/old", "Old")
    detail, _ = update_resource(db, own.id, title="New", url="https://example.org/new")
    assert (detail.title, detail.url, detail.title_locked) == ("New", "https://example.org/new", 1)
    assert audit_rows(db)[-1][1] == "修改资源 New（标题、地址）"


# ---------------------------------------------------------------- delete


def test_delete_resource_keeps_one_that_a_source_still_has(make_db, fixture_bytes):
    db = make_db()
    import_html(db, fixture_bytes, CHROME_EXPORT)
    docs = rid(db, DOCS)
    dev, _ = create_folder(db, "开发")
    add_item(db, docs)
    add_item(db, docs, dev.id)
    assert list_backups(db.backups_dir) == []
    result = delete_resource(db, docs)
    assert result == DeleteResult(
        workspace_items_removed=2, resource_deleted=False, audit_id=5
    )
    after = get_resource(db, docs)
    assert (after.id, after.url, after.title, after.title_locked) == (docs, DOCS, "Example 文档", 0)
    assert (after.in_workspace, after.workspace_folder_ids) == (False, [])
    assert after.occurrences == [
        Occurrence(
            source_id=1,
            source_name=CHROME_EXPORT,
            folder_path="书签栏 / 开发 & 工具",
            original_title="Example 文档",
            added_at="2023-11-14T22:13:24Z",
        )
    ]
    assert rows(db, "SELECT COUNT(*) FROM ws_items") == [(0,)]
    backups = list_backups(db.backups_dir)
    assert len(backups) == 1 and backups[0].filename.endswith("-before-delete-resource.db")
    action, label, undo_json, _ = audit_rows(db)[-1]
    assert action == "ws_item.remove"
    assert label == "删除资源 Example 文档（来源里仍有，已移出工作区 2 条）"
    added = "2023-11-14T22:13:24Z"
    assert json.loads(undo_json) == {
        "version": 1,
        "items": [
            {"id": 1, "folder_id": 0, "resource_id": docs, "added_at": added, "position": 1,
             "original_title": None, "original_url": None},
            {"id": 2, "folder_id": dev.id, "resource_id": docs, "added_at": added, "position": 0,
             "original_title": None, "original_url": None},
        ],
        "resources": [],
    }


def test_delete_resource_removes_one_that_no_source_has(make_db):
    db = make_db()
    own, _ = create_resource(db, "https://example.org/own", "Own", 0)
    result = delete_resource(db, own.id)
    assert result == DeleteResult(workspace_items_removed=1, resource_deleted=True, audit_id=2)
    assert rows(db, "SELECT COUNT(*) FROM resources") == [(0,)]
    assert rows(db, "SELECT COUNT(*) FROM ws_items") == [(0,)]
    action, label, undo_json, _ = audit_rows(db)[-1]
    assert (action, label) == ("resource.delete", "删除资源 Own")
    data = json.loads(undo_json)
    assert [resource["id"] for resource in data["resources"]] == [own.id]
    assert data["resources"][0]["url_norm"] == "https://example.org/own"
    assert data["resources"][0]["title"] == "Own"
    assert [item["id"] for item in data["items"]] == [1]
    with api_error(404, "resource_not_found"):
        delete_resource(db, own.id)
    assert len(audit_rows(db)) == 2


# ---------------------------------------------------------------- list


def test_list_resources_orders_filters_and_pages(make_db, fixture_bytes):
    db = make_db()
    chrome = import_html(db, fixture_bytes, CHROME_EXPORT)
    firefox = import_html(db, fixture_bytes, FIREFOX_EXPORT)
    example = rid(db, EXAMPLE)
    docs = rid(db, DOCS)
    add_item(db, example)
    add_item(db, docs)
    everything = list_resources(db)
    assert (everything.total, everything.limit, everything.offset) == (7, 50, 0)
    # Newest first; ids grow with creation, so this is simply descending.
    assert [row.id for row in everything.items] == [7, 6, 5, 4, 3, 2, 1]
    assert everything.items[0] == ResourceRow(
        id=rid(db, PAPER),
        url=PAPER,
        title="Paper 7",
        display_title="Paper 7",
        source_count=1,
        source_names=[FIREFOX_EXPORT],
        in_workspace=False,
        created_at=everything.items[0].created_at,
    )
    shared = next(row for row in everything.items if row.id == example)
    assert (shared.source_count, shared.source_names) == (2, [CHROME_EXPORT, FIREFOX_EXPORT])
    assert (shared.in_workspace, shared.title, shared.display_title) == (
        True,
        "Example Domain",
        "Example Domain",
    )
    # By source.
    assert [row.id for row in list_resources(db, source_id=firefox).items] == [7, 6, 5, example]
    assert [row.id for row in list_resources(db, source_id=chrome).items] == [4, docs, 2, example]
    # By workspace membership.
    assert [row.id for row in list_resources(db, in_workspace=True).items] == [docs, example]
    assert [row.id for row in list_resources(db, in_workspace=False).items] == [7, 6, 5, 4, 2]
    # Both together, and paging with clamping.
    both = list_resources(db, source_id=firefox, in_workspace=True)
    assert [row.id for row in both.items] == [example]
    page = list_resources(db, limit=2, offset=2)
    assert (page.total, page.limit, page.offset) == (7, 2, 2)
    assert [row.id for row in page.items] == [5, 4]
    assert list_resources(db, limit=0).limit == 1
    assert list_resources(db, limit=10_000).limit == 500
    assert list_resources(db, offset=-3).offset == 0
    assert list_resources(db, offset=100).items == []
    with api_error(404, "source_not_found"):
        list_resources(db, source_id=99)
    with api_error(404, "source_not_found"):
        list_resources(db, q="paper", source_id=99)
    # A query ranks the result but keeps the filters.
    ranked = list_resources(db, q="example", source_id=firefox, in_workspace=True)
    assert [row.id for row in ranked.items] == [example]
    assert [row.id for row in list_resources(db, q="paper").items] == [rid(db, PAPER)]


def test_list_source_items_counts_other_sources_and_workspace_folders(make_db, fixture_bytes):
    db = make_db()
    chrome = import_html(db, fixture_bytes, CHROME_EXPORT)
    firefox = import_html(db, fixture_bytes, FIREFOX_EXPORT)
    example = rid(db, EXAMPLE)
    docs = rid(db, DOCS)
    search = rid(db, "https://example.org/search?q=a&b=c")
    dev, _ = create_folder(db, "开发")
    add_item(db, example)
    add_item(db, example, dev.id)
    add_item(db, docs)
    whole = list_source_items(db, chrome)
    assert (whole.total, whole.limit, whole.offset) == (4, 50, 0)
    assert [(row.item_id, row.folder_id, row.position) for row in whole.items] == [
        (1, 1, 0),
        (2, 2, 0),
        (3, 2, 1),
        (4, 3, 0),
    ]
    assert whole.items[0] == ItemRow(
        item_id=1,
        folder_id=1,
        resource_id=example,
        url=EXAMPLE,
        title="Example Domain",
        original_title="Example Domain",
        display_title="Example Domain",
        added_at="2023-11-14T22:13:21Z",
        position=0,
        other_source_count=1,
        workspace_folder_count=2,  # loose in the root and in 开发
    )
    assert whole.items[1] == ItemRow(
        item_id=2,
        folder_id=2,
        resource_id=search,
        url="https://example.org/search?q=a&b=c",
        title='Search "a & b"',
        original_title='Search "a & b"',
        display_title='Search "a & b"',
        added_at="2023-11-14T22:13:23Z",
        position=0,
        other_source_count=0,
        workspace_folder_count=0,
    )
    assert [row.workspace_folder_count for row in whole.items] == [2, 0, 1, 0]
    # The same address in the other source, with that source's own title and time.
    first = list_source_items(db, firefox).items[0]
    assert (first.resource_id, first.other_source_count) == (example, 1)
    assert first.original_title == "Example Domain\n        with a wrapped title"
    assert (first.title, first.added_at) == ("Example Domain", "2023-11-14T22:13:31Z")
    # Folder scopes: 0 is the source root, an id must belong to this source.
    assert list_source_items(db, chrome, 0).items == []
    assert [row.item_id for row in list_source_items(db, chrome, 2).items] == [2, 3]
    # A folder of another source is not a folder of this one.
    foreign = rows(db, "SELECT id FROM folders WHERE source_id = ?", (firefox,))[0][0]
    with api_error(404, "folder_not_found"):
        list_source_items(db, chrome, 99)
    with api_error(404, "folder_not_found"):
        list_source_items(db, chrome, foreign)
    with api_error(404, "source_not_found"):
        list_source_items(db, 99)
    # Keywords: every word must occur in the title or the address.
    def found(q: str) -> list[int]:
        return [row.item_id for row in list_source_items(db, chrome, q=q).items]

    assert found("example page") == [4]
    assert found("SEARCH") == [2]  # only the address of this one says "search"
    assert found("docs 文档") == [3]
    assert found("example nothing") == []
    page = list_source_items(db, chrome, limit=1, offset=1)
    assert (page.total, page.limit, page.offset, [row.item_id for row in page.items]) == (
        4,
        1,
        1,
        [2],
    )
    assert list_source_items(db, chrome, limit=0).limit == 1


# ---------------------------------------------------- exact copies and the shared resource


def test_editing_or_deleting_a_resource_keeps_every_faithful_copy(make_db):
    db = make_db()
    source_id = import_parsed(
        db,
        ParsedSource(
            roots=[
                ParsedItem(
                    "https://example.org/docs",
                    "Original docs",
                    "2020-01-01T00:00:00Z",
                    original_url="https://example.org/docs?utm_source=x",
                )
            ]
        ),
        kind="html_file",
        name="seed.html",
        location="seed.html",
    ).source_id
    docs = rid(db, "https://example.org/docs")
    (source_item,) = rows(db, "SELECT id FROM items WHERE source_id = ?", (source_id,))[0]
    copy_source_structure(db, source_id, NodeRef("bookmark", source_item), 0, expected_revision=1)
    # Editing the shared resource leaves the copy's own snapshot alone.
    update_resource(db, docs, title="Snapshot only")
    assert rows(db, "SELECT original_title, original_url FROM ws_items") == [
        ("Original docs", "https://example.org/docs?utm_source=x")
    ]
    page = list_children(db, NodeScope(kind="workspace"))
    assert [row.title for row in page.items] == ["Original docs"]
    # The search also sees the resource title, as the old /items list did.
    found = list_children(db, NodeScope(kind="workspace"), q="snapshot")
    assert [row.ref.id for row in found.items] == [1]
    # A second faithful copy of one resource in one folder is allowed.
    copy_source_structure(db, source_id, NodeRef("bookmark", source_item), 0, expected_revision=1)
    before = rows(db, "SELECT * FROM ws_items ORDER BY id")
    assert len(before) == 2 and before[0][2] == before[1][2]  # same resource_id
    # Deleting the resource takes every copy out, and undo puts both rows back exactly.
    result = delete_resource(db, docs)
    assert result.workspace_items_removed == 2
    assert rows(db, "SELECT COUNT(*) FROM ws_items") == [(0,)]
    top = undo_top_id(db)
    assert top is not None
    assert undo(db, top).undone_action == "ws_item.remove"
    assert rows(db, "SELECT * FROM ws_items ORDER BY id") == before
