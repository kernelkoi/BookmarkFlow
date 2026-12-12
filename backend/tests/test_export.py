"""HTML export: written nodes read back unchanged, and the workspace rebuilds as nodes."""


import pytest

from app.db import Database
from app.errors import ApiError
from app.services.export import export_nodes
from app.services.library.html_exporter import DOCTYPE, export_html
from app.services.library.html_parser import parse_bookmark_html
from app.services.library.sources import import_html_files
from app.services.library.types import ParsedFolder, ParsedItem
from app.services.library.workspace import add_item, copy_resources, create_folder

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
    """Write ``nodes`` out and parse them again."""
    text = export_html(nodes)
    assert text.startswith(DOCTYPE)
    return parse_bookmark_html(text).roots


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


def test_the_whole_workspace_exports_root_items_then_folders(make_db, fixture_bytes) -> None:
    db = make_db()
    source_id = import_html_files(db, [(CHROME_EXPORT, fixture_bytes(CHROME_EXPORT))])[0].source_id
    reading, _ = create_folder(db, "阅读")
    frontend, _ = create_folder(db, "前端", parent_id=reading.id)
    ids = [row[0] for row in rows(db, "SELECT id FROM resources ORDER BY id")]
    loose = add_item(db, ids[0])[0]
    copy_resources(db, ids[1:3], reading.id)
    copy_resources(db, ids[3:], frontend.id)

    nodes = export_nodes(db, scope="workspace")

    assert [type(node) for node in nodes] == [ParsedItem, ParsedFolder]
    assert nodes[0].url == rows(db, "SELECT url FROM resources WHERE id = ?", (ids[0],))[0][0]
    assert nodes[0].added_at == loose.added_at
    folder = nodes[1]
    assert folder.name == "阅读"
    assert len([node for node in folder.children if isinstance(node, ParsedItem)]) == 2
    subfolder = folder.children[-1]
    assert (subfolder.name, len(subfolder.children)) == ("前端", len(ids) - 3)
    assert read_back(nodes) == nodes
    assert source_id  # the source is not part of the export


def test_a_folder_exports_under_its_own_name(make_db) -> None:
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
    subfolder = folder.children[-1]
    assert (subfolder.name, subfolder.children[0].url) == ("论文", "https://example.com/paper")


def test_selected_items_export_flat_in_the_given_order(make_db) -> None:
    db = make_db()
    first, _ = add_item(db, _resource(db, "https://example.com/1", "一"))
    second, _ = add_item(db, _resource(db, "https://example.com/2", "二"))

    nodes = export_nodes(db, scope="items", item_ids=[second.item_id, 999, first.item_id])

    assert nodes == [
        item("https://example.com/2", "二", second.added_at),
        item("https://example.com/1", "一", first.added_at),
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
