"""HTML export: written nodes read back unchanged, and the workspace rebuilds as nodes."""


import pytest

from app.db import Database
from app.errors import ApiError
from app.services.export import export_nodes, export_source_nodes
from app.services.library.html_exporter import DOCTYPE, export_html
from app.services.library.html_parser import parse_bookmark_html
from app.services.library.sources import import_html_files
from app.services.library.types import ParsedFolder, ParsedItem
from app.services.library.workspace import (
    add_item,
    copy_resources,
    copy_source_structure,
    create_folder,
)

CHROME_EXPORT = "chrome_export.html"


def rows(db: Database, sql: str, params: tuple = ()) -> list[tuple]:
    conn = db.connect()
    try:
        return [tuple(row) for row in conn.execute(sql, params)]
    finally:
        conn.close()


def item(url: str, title: str, added_at: str | None = None) -> ParsedItem:
    return ParsedItem(url=url, title=title, added_at=added_at)


def read_back(nodes: list[ParsedItem | ParsedFolder]) -> list[ParsedItem | ParsedFolder]:
    """Write ``nodes`` out and parse them again.

    A parsed HTML item records the href it was written with as ``original_url``;
    the round-trip tests compare the pre-existing fields, so that one is checked
    against the URL and then cleared before comparison. A stored node also names
    the resource behind it, which HTML has no place for.
    """

    def forget_resource(nodes: list[ParsedItem | ParsedFolder]) -> None:
        for node in nodes:
            if isinstance(node, ParsedItem):
                node.resource_id = None
            else:
                forget_resource(node.children)

    def clear(nodes: list[ParsedItem | ParsedFolder]) -> None:
        for node in nodes:
            if isinstance(node, ParsedItem):
                assert node.original_url == node.url
                node.original_url = None
            else:
                clear(node.children)

    forget_resource(nodes)
    text = export_html(nodes)
    assert text.startswith(DOCTYPE)
    parsed = parse_bookmark_html(text).roots
    clear(parsed)
    return parsed


def shape(nodes: list[ParsedItem | ParsedFolder]) -> list:
    """Nested names, titles and addresses only: what an import can carry across browsers."""
    result: list = []
    for node in nodes:
        if isinstance(node, ParsedFolder):
            result.append((node.name, shape(node.children)))
        else:
            result.append((node.title, node.url))
    return result


TRICKY = [
    [],
    [item("https://example.com/", ""), item("https://example.org/a", "普通标题")],
    [
        item("https://example.com/?a=1&b=2", "A & B"),
        item('https://example.com/q?a="1"', '引号 "与" 尖括号 <tag> 与单引号 \''),
        item("https://example.com/lt", "a < b > c"),
    ],
    [
        ParsedFolder(
            name="书签栏 / 开发",
            children=[
                item("https://example.com/one", "第一层", "2023-11-14T22:13:21Z"),
                ParsedFolder(
                    name="第二层",
                    children=[
                        item("https://example.com/two", "第二层条目"),
                        ParsedFolder(
                            name="第三层", children=[item("https://example.com/三", "中文")]
                        ),
                    ],
                ),
            ],
        )
    ],
    [
        ParsedFolder(name="空目录", children=[]),
        ParsedFolder(name="同名", children=[item("https://example.com/x", "x")]),
        ParsedFolder(name="同名", children=[item("https://example.com/y", "y")]),
        ParsedFolder(
            name="只有空子目录", children=[ParsedFolder(name="里面也是空的", children=[])]
        ),
    ],
    [
        item("javascript:alert('x')", "小脚本"),
        item("file:///C:/Users/someone/page.html", "本地文件"),
        item("https://example.com/dated", "带时间", "2020-01-02T03:04:05Z"),
        item("https://example.com/undated", "不带时间"),
    ],
    [
        ParsedFolder(
            name='目录名里有 & < > " \' 这些符号',
            children=[item("https://example.com/sym", '标题 & < > " \'')],
        )
    ],
]


@pytest.mark.parametrize("nodes", TRICKY, ids=range(len(TRICKY)))
def test_exported_nodes_read_back_unchanged(nodes) -> None:
    assert read_back(nodes) == nodes


def test_the_document_is_netscape_html_in_utf8_text() -> None:
    text = export_html([item("https://example.com/", "标题")], title="我的书签")
    assert text.startswith("<!DOCTYPE NETSCAPE-Bookmark-file-1>")
    assert '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">' in text
    assert "<TITLE>我的书签</TITLE>" in text
    assert '<A HREF="https://example.com/">标题</A>' in text
    assert text.endswith("\n")


def test_times_become_add_date_only_when_known() -> None:
    text = export_html(
        [
            item("https://example.com/dated", "dated", "2023-11-14T22:13:21Z"),
            item("https://example.com/plain", "plain"),
        ]
    )
    assert 'ADD_DATE="1700000001"' in text
    assert read_back([item("https://example.com/plain", "plain")]) == [
        item("https://example.com/plain", "plain")
    ]


def test_the_whole_workspace_exports_nodes_in_stored_mixed_order(make_db, fixture_bytes) -> None:
    db = make_db()
    source_id = import_html_files(db, [(CHROME_EXPORT, fixture_bytes(CHROME_EXPORT))])[0].source_id
    reading, _ = create_folder(db, "阅读")
    frontend, _ = create_folder(db, "前端", parent_id=reading.id)
    ids = [row[0] for row in rows(db, "SELECT id FROM resources ORDER BY id")]
    loose = add_item(db, ids[0])[0]
    copy_resources(db, ids[1:3], reading.id)
    copy_resources(db, ids[3:], frontend.id)

    nodes = export_nodes(db, scope="workspace")

    # The folder was created before the loose item: one shared sequence, not "items then folders".
    assert [type(node) for node in nodes] == [ParsedFolder, ParsedItem]
    item_node = nodes[1]
    assert item_node.url == rows(db, "SELECT url FROM resources WHERE id = ?", (ids[0],))[0][0]
    assert item_node.added_at == loose.added_at
    folder = nodes[0]
    assert folder.name == "阅读"
    assert len([node for node in folder.children if isinstance(node, ParsedItem)]) == 2
    # The subfolder was created before the copied items, so it is the first child.
    subfolder = folder.children[0]
    assert (subfolder.name, len(subfolder.children)) == ("前端", len(ids) - 3)
    assert read_back(nodes) == nodes
    assert source_id  # the source is not part of the export


def test_a_folder_exports_its_children_in_stored_mixed_order(make_db) -> None:
    db = make_db()
    parent, _ = create_folder(db, "资料")
    child, _ = create_folder(db, "论文", parent_id=parent.id)
    add_item(db, _resource(db, "https://example.com/paper", "一篇论文"), child.id)
    add_item(db, _resource(db, "https://example.com/in-parent", "父目录里的"), parent.id)

    nodes = export_nodes(db, scope="folder", folder_id=parent.id)

    assert len(nodes) == 1
    folder = nodes[0]
    assert folder.name == "资料"
    assert read_back(nodes) == nodes
    assert [node.url for node in folder.children if isinstance(node, ParsedItem)] == [
        "https://example.com/in-parent"
    ]
    # The subfolder came first and keeps its place ahead of the later item.
    subfolder = folder.children[0]
    assert (subfolder.name, subfolder.children[0].url) == ("论文", "https://example.com/paper")


def test_workspace_html_roundtrip_mixed_nodes_and_exact_copy_fields(make_db, fixture_bytes) -> None:
    from app.services.library.resources import update_resource

    db = make_db()
    source_id = import_html_files(db, [(CHROME_EXPORT, fixture_bytes(CHROME_EXPORT))])[0].source_id
    # Two faithful copies: every resource occurs twice and both root folders repeat.
    first = copy_source_structure(db, source_id, None, 0, expected_revision=1)
    copy_source_structure(db, source_id, None, 0, expected_revision=1)
    bar = first.folder_ids[0]  # the copied "书签栏" folder
    late = _resource(db, "https://example.com/late", "后加的旧标题")
    add_item(db, late, bar)  # appended after the folder "开发 & 工具"
    update_resource(db, late, title="后加的新标题")

    # An ordinary item in the root: it keeps using the resource's current fields.
    docs = rows(db, "SELECT id FROM resources WHERE url = ?", ("https://example.org/docs",))[0][0]
    add_item(db, docs)
    update_resource(db, docs, title="改过的标题", url="https://example.org/docs-v2")
    create_folder(db, "空目录")

    nodes = export_nodes(db, scope="workspace")

    def copied_bar(with_late: bool) -> tuple:
        children: list = [
            ("Example Domain", "https://example.com/"),
            (
                "开发 & 工具",
                [
                    ('Search "a & b"', "https://example.org/search?q=a&b=c"),
                    ("Example 文档", "https://example.org/docs"),
                ],
            ),
        ]
        if with_late:
            children.append(("后加的新标题", "https://example.com/late"))
        return ("书签栏", children)

    other = ("其他书签", [("Example Page", "https://example.net/page")])
    assert shape(nodes) == [
        copied_bar(with_late=True),
        other,
        copied_bar(with_late=False),
        other,
        # The ordinary item shows the edited resource; the copies above keep their snapshots.
        ("改过的标题", "https://example.org/docs-v2"),
        ("空目录", []),
    ]

    text = export_html(nodes)
    assert shape(parse_bookmark_html(text).roots) == shape(nodes)
    # A workspace folder is not a browser's permanent root, whatever its name.
    assert "PERSONAL_TOOLBAR_FOLDER" not in text


def test_unknown_sources_and_stale_revisions_are_refused(make_db, fixture_bytes) -> None:
    db = make_db()
    source_id = import_html_files(db, [(CHROME_EXPORT, fixture_bytes(CHROME_EXPORT))])[0].source_id

    with pytest.raises(ApiError) as caught:
        export_source_nodes(db, 99)
    assert (caught.value.status_code, caught.value.code) == (404, "source_not_found")

    with pytest.raises(ApiError) as caught:
        export_source_nodes(db, source_id, expected_revision=2)
    assert (caught.value.status_code, caught.value.code) == (409, "source_snapshot_changed")

    nodes, missing = export_source_nodes(db, source_id, expected_revision=1)
    assert missing == 0
    assert [node.name for node in nodes] == ["书签栏", "其他书签"]


def test_a_source_folder_export_keeps_its_wrapper_folder(make_db, fixture_bytes) -> None:
    db = make_db()
    source_id = import_html_files(db, [(CHROME_EXPORT, fixture_bytes(CHROME_EXPORT))])[0].source_id
    folder = rows(
        db, "SELECT id FROM folders WHERE source_id = ? AND name = ?", (source_id, "开发 & 工具")
    )[0][0]

    nodes, missing = export_source_nodes(db, source_id, folder_id=folder)

    assert missing == 0
    assert len(nodes) == 1
    wrapper = nodes[0]
    assert wrapper.name == "开发 & 工具"
    assert [(node.title, node.url) for node in wrapper.children] == [
        ('Search "a & b"', "https://example.org/search?q=a&b=c"),
        ("Example 文档", "https://example.org/docs"),
    ]
    text = export_html(nodes)
    assert shape(parse_bookmark_html(text).roots) == shape(nodes)
    # The HTML parser records no permanent-root role, so no bar marker greets the import.
    assert "PERSONAL_TOOLBAR_FOLDER" not in text


def test_a_folder_of_another_source_or_none_at_all_is_refused(make_db, fixture_bytes) -> None:
    db = make_db()
    imported = import_html_files(
        db,
        [
            (CHROME_EXPORT, fixture_bytes(CHROME_EXPORT)),
            ("firefox_export.html", fixture_bytes("firefox_export.html")),
        ],
    )
    source_id = imported[0].source_id
    foreign = rows(
        db, "SELECT id FROM folders WHERE source_id = ? ORDER BY id", (imported[1].source_id,)
    )[0][0]

    # A folder of another source is not a folder of this one, and an id nobody has is not either.
    for folder_id in (foreign, 99999):
        with pytest.raises(ApiError) as caught:
            export_source_nodes(db, source_id, folder_id=folder_id)
        assert (caught.value.status_code, caught.value.code) == (404, "folder_not_found")


def test_only_a_confirmed_source_bar_root_gets_the_toolbar_marker() -> None:
    bar = ParsedFolder(
        name="书签栏", children=[item("https://example.com/", "一")], root_kind="bookmark_bar"
    )
    other = ParsedFolder(name="其他书签", children=[], root_kind="other")
    synced = ParsedFolder(name="移动设备书签", children=[], root_kind="synced")
    workspace_like = ParsedFolder(name="工作区目录", children=[item("https://example.com/w", "二")])

    text = export_html([bar, other, synced, workspace_like])

    assert 'PERSONAL_TOOLBAR_FOLDER="true">书签栏</H3>' in text
    assert ">其他书签</H3>" in text
    assert ">移动设备书签</H3>" in text
    assert ">工作区目录</H3>" in text
    assert text.count("PERSONAL_TOOLBAR_FOLDER") == 1


def test_selected_items_export_flat_in_the_given_order(make_db) -> None:
    db = make_db()
    first, _ = add_item(db, _resource(db, "https://example.com/1", "一"))
    second, _ = add_item(db, _resource(db, "https://example.com/2", "二"))

    nodes = export_nodes(db, scope="items", item_ids=[second.item_id, 999, first.item_id])

    assert nodes == [
        item("https://example.com/2", "二", second.added_at),
        item("https://example.com/1", "一", first.added_at),
    ]


def test_selected_items_export_keeps_the_snapshot_like_the_whole_tree(
    make_db, fixture_bytes
) -> None:
    """F01: a workspace node exports its own snapshot, the same in both scopes."""
    from app.services.library.resources import update_resource

    db = make_db()
    source_id = import_html_files(db, [(CHROME_EXPORT, fixture_bytes(CHROME_EXPORT))])[0].source_id
    copy_source_structure(db, source_id, None, 0, expected_revision=1)
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT id, resource_id, original_title, original_url FROM ws_items ORDER BY id LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    assert row["original_title"] is not None and row["original_url"] is not None
    # The shared resource changes after the copy; the node's snapshot must not follow it.
    update_resource(db, row["resource_id"], title="改过的资源标题", url="https://changed.example/x")

    selected = export_nodes(db, scope="items", item_ids=[row["id"]])
    assert [(node.title, node.url) for node in selected] == [
        (row["original_title"], row["original_url"])
    ]

    def collect(nodes: list, out: list) -> None:
        for node in nodes:
            if isinstance(node, ParsedFolder):
                collect(node.children, out)
            else:
                out.append((node.title, node.url))

    whole: list = []
    collect(export_nodes(db, scope="workspace"), whole)
    # Same node, same fields in the whole-tree export; the edited resource is absent.
    assert (row["original_title"], row["original_url"]) in whole
    assert ("改过的资源标题", "https://changed.example/x") not in whole


def test_selected_resources_export_flat_in_the_given_order(make_db) -> None:
    db = make_db()
    first = _resource(db, "https://example.com/1", "一")
    second = _resource(db, "https://example.com/2", "二")

    nodes = export_nodes(db, scope="resources", resource_ids=[second, 999, first])

    assert nodes == [
        item("https://example.com/2", "二"),
        item("https://example.com/1", "一"),
    ]


def test_export_uses_the_current_title_not_the_one_of_the_source(make_db) -> None:
    db = make_db()
    from app.services.library.resources import update_resource

    resource_id = _resource(db, "https://example.com/renamed", "旧标题")
    add_item(db, resource_id)
    update_resource(db, resource_id, title="新标题")

    assert export_nodes(db, scope="workspace")[0].title == "新标题"


def test_unknown_scopes_and_folders_are_refused(make_db) -> None:
    db = make_db()
    with pytest.raises(ApiError) as caught:
        export_nodes(db, scope="everything")
    assert (caught.value.status_code, caught.value.code) == (400, "invalid_scope")

    with pytest.raises(ApiError) as caught:
        export_nodes(db, scope="folder", folder_id=99)
    assert (caught.value.status_code, caught.value.code) == (404, "folder_not_found")


def _resource(db: Database, url: str, title: str) -> int:
    from app.services.library.resources import create_resource

    return create_resource(db, url, title)[0].id
