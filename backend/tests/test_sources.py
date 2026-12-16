"""Source import, replacement and removal, plus the mirror queries built on them."""

import json
import re
import sqlite3
import time
from pathlib import Path

import pytest

from app.db import Database
from app.errors import ApiError
from app.services.audit import clear_undo_stack, record
from app.services.backup import list_backups
from app.services.library import chrome_reader, sources
from app.services.library.chrome_reader import BrowserTarget
from app.services.library.resources import Resource, gc_orphan_resources, get_or_create_resource
from app.services.library.sources import (
    FolderNode,
    ImportReport,
    SourceInfo,
    collect_source_nodes,
    delete_source_rows,
    get_folder_paths,
    get_source,
    get_source_tree,
    import_browser_targets,
    import_html_files,
    import_parsed,
    list_sources,
    remove_source,
)
from app.services.library.types import ParsedFolder, ParsedItem, ParsedSource

CHROME_DEFAULT = "chrome_default.json"
CHROME_PROFILE1 = "chrome_profile1.json"
EDGE_DEFAULT = "edge_default.json"
LOCAL_STATE = "local_state.json"
CHROME_EXPORT = "chrome_export.html"
FIREFOX_EXPORT = "firefox_export.html"
GBK_EXPORT = "gbk_export.html"
EMPTY_EXPORT = (
    '<!DOCTYPE NETSCAPE-Bookmark-file-1>\n'
    '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">\n'
    "<TITLE>Bookmarks</TITLE><H1>Bookmarks</H1>\n<DL><p></DL><p>\n"
)

ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
DOCUMENT_URL = "https://example.org/docs?utm_source=bookmark&id=1"  # first spelling seen
DOCUMENT_URL_NORM = "https://example.org/docs?id=1"  # the same address after normalizing


def install_browsers(db: Database, make_browser, fixture_bytes) -> dict[str, Path]:
    base = db.settings.browser_base_dir
    return {
        "chrome": make_browser(
            base,
            "chrome",
            {"Default": fixture_bytes(CHROME_DEFAULT), "Profile 1": fixture_bytes(CHROME_PROFILE1)},
            json.loads(fixture_bytes(LOCAL_STATE)),
        ),
        "edge": make_browser(base, "edge", {"Default": fixture_bytes(EDGE_DEFAULT)}),
    }


def rows(db: Database, sql: str, params: tuple = ()) -> list[tuple]:
    conn = db.connect()
    try:
        return [tuple(row) for row in conn.execute(sql, params)]
    finally:
        conn.close()


def audit_rows(db: Database) -> list[tuple]:
    return rows(db, "SELECT actor, action, label, undo_json, undone_at FROM audit_log ORDER BY id")


def shape(nodes: list[FolderNode]) -> list[tuple]:
    return [
        (node.name, node.position, node.count, node.total, shape(node.children)) for node in nodes
    ]


def find(nodes: list[FolderNode], name: str) -> FolderNode | None:
    for node in nodes:
        if node.name == name:
            return node
        found = find(node.children, name)
        if found is not None:
            return found
    return None


def numbers(report: ImportReport) -> tuple:
    """Every report field except the timing."""
    return (
        report.source_id,
        report.kind,
        report.name,
        report.location,
        report.profile,
        report.replaced,
        report.folders,
        report.items,
        report.resources_new,
        report.resources_existing,
        report.skipped,
    )


def rewritten_chrome(fixture_bytes) -> bytes:
    """Chrome's file after the user renamed the bar, dropped a subtree and added a bookmark.

    The permanent roots get fresh GUIDs too: their fixed roles, not the GUIDs,
    must keep their local ids.
    """
    document = json.loads(fixture_bytes(CHROME_DEFAULT))
    for index, key in enumerate(("bookmark_bar", "other", "synced"), start=1):
        document["roots"][key]["guid"] = f"aaaaaaaa-0000-4000-8000-00000000000{index}"
    bar = document["roots"]["bookmark_bar"]
    bar["name"] = "书签栏（已改名）"
    bar["children"] = [
        bar["children"][0],
        {
            "date_added": "13344473612000000",
            "id": "99",
            "name": "新增的书签",
            "type": "url",
            "url": "https://new.example.org/",
        },
    ]
    return json.dumps(document, ensure_ascii=False).encode("utf-8")


def rows_in(path: Path, sql: str) -> list[tuple]:
    conn = sqlite3.connect(path)
    try:
        return [tuple(row) for row in conn.execute(sql)]
    finally:
        conn.close()


def import_chrome_and_edge(db: Database) -> list[ImportReport]:
    return import_browser_targets(
        db, [BrowserTarget("chrome", "Default"), BrowserTarget("edge", "Default")]
    )


# ---------------------------------------------------------------- importing


def test_reports_name_the_source_and_count_everything(
    make_db, make_browser, fixture_bytes
) -> None:
    db = make_db()
    dirs = install_browsers(db, make_browser, fixture_bytes)
    chrome, edge = import_chrome_and_edge(db)
    assert numbers(chrome) == (
        1,
        "chrome",
        "Chrome · 个人资料 1",
        str(dirs["chrome"]),
        "Default",
        False,
        7,  # folders (including the empty synced root)
        7,  # items (the edge:// bookmark is skipped)
        6,  # new resources
        0,  # existing resources
        {"unsupported_scheme": 1},
    )
    assert 0 <= chrome.duration_ms < 60_000 and 0 <= edge.duration_ms < 60_000


def test_sources_are_listed_with_their_counts(make_db, make_browser, fixture_bytes) -> None:
    db = make_db()
    dirs = install_browsers(db, make_browser, fixture_bytes)
    chrome, edge = import_chrome_and_edge(db)
    listing = list_sources(db)
    assert listing == [
        SourceInfo(
            id=1,
            kind="chrome",
            name="Chrome · 个人资料 1",
            location=str(dirs["chrome"]),
            profile="Default",
            imported_at=listing[0].imported_at,
            item_count=7,
            folder_count=7,
        ),
        SourceInfo(
            id=2,
            kind="edge",
            name="Edge · Default",
            location=str(dirs["edge"]),
            profile="Default",
            imported_at=listing[1].imported_at,
            item_count=3,
            folder_count=4,
        ),
    ]
    assert ISO_RE.match(listing[0].imported_at) and ISO_RE.match(listing[1].imported_at)
    assert get_source(db, chrome.source_id) == listing[0]
    assert get_source(db, edge.source_id) == listing[1]
    assert list_sources(make_db()) == []


def test_unknown_source_raises_source_not_found(make_db) -> None:
    db = make_db()
    with pytest.raises(ApiError) as exc_info:
        get_source(db, 99)
    assert (exc_info.value.status_code, exc_info.value.code) == (404, "source_not_found")


def test_same_named_folders_in_two_sources_stay_apart(
    make_db, make_browser, fixture_bytes
) -> None:
    db = make_db()
    install_browsers(db, make_browser, fixture_bytes)
    chrome, edge = import_chrome_and_edge(db)
    chrome_tree = get_source_tree(db, chrome.source_id)
    edge_tree = get_source_tree(db, edge.source_id)
    assert shape(chrome_tree) == [
        ("书签栏", 0, 2, 5, [("开发", 0, 2, 3, [("参考", 0, 1, 1, [])])]),
        ("其他书签", 1, 1, 2, [("开发", 0, 1, 1, []), ("空目录", 1, 0, 0, [])]),
        ("移动设备书签", 2, 0, 0, []),
    ]
    assert shape(edge_tree) == [
        ("收藏夹栏", 0, 1, 3, [("收藏夹", 0, 1, 1, []), ("开发", 1, 1, 1, [])]),
        ("其他收藏夹", 1, 0, 0, []),
    ]
    dev_chrome = find(chrome_tree, "开发")
    dev_other = find(chrome_tree[1].children, "开发")
    dev_edge = find(edge_tree, "开发")
    assert dev_chrome is not None and dev_other is not None and dev_edge is not None
    assert len({dev_chrome.id, dev_other.id, dev_edge.id}) == 3
    # Every "开发" hangs under its own parent: 书签栏, 其他书签, 收藏夹栏.
    assert rows(db, "SELECT source_id, parent_id FROM folders WHERE name = '开发' ORDER BY id") == [
        (1, 1),
        (1, 4),
        (2, 8),
    ]


def test_same_url_across_sources_is_one_resource_with_two_items(
    make_db, make_browser, fixture_bytes
) -> None:
    db = make_db()
    install_browsers(db, make_browser, fixture_bytes)
    chrome, edge = import_chrome_and_edge(db)
    assert rows(
        db,
        "SELECT r.id, r.title, i.source_id, i.original_title FROM resources r "
        "JOIN items i ON i.resource_id = r.id WHERE r.url_norm = 'https://example.com/' "
        "ORDER BY i.source_id",
    ) == [
        (1, "Example Domain", chrome.source_id, "Example Domain"),
        (1, "Example Domain", edge.source_id, "Example Domain（Edge 里的同一网址）"),
    ]
    assert rows(db, "SELECT COUNT(*) FROM resources") == [(8,)]  # 6 from Chrome, 2 more from Edge
    assert rows(db, "SELECT source_id, COUNT(*) FROM items GROUP BY source_id") == [(1, 7), (2, 3)]


def test_added_time_and_order_come_from_the_browser(
    make_db, make_browser, fixture_bytes
) -> None:
    db = make_db()
    install_browsers(db, make_browser, fixture_bytes)
    chrome = import_browser_targets(db, [BrowserTarget("chrome", "Default")])[0]
    assert rows(
        db,
        "SELECT id, parent_id, name, position, added_at, external_id FROM folders "
        "WHERE source_id = ? ORDER BY id",
        (chrome.source_id,),
    ) == [
        (1, 0, "书签栏", 0, "2023-11-14T22:13:10Z", "1"),
        (2, 1, "开发", 1, "2023-11-14T22:13:21Z", "6"),
        (3, 2, "参考", 1, "2023-11-14T22:13:23Z", "8"),
        (4, 0, "其他书签", 1, "2023-11-14T22:13:10Z", "2"),
        (5, 4, "开发", 1, "2023-11-14T22:13:29Z", "14"),
        (6, 4, "空目录", 2, "2023-11-14T22:13:31Z", "16"),
        (7, 0, "移动设备书签", 2, "2023-11-14T22:13:10Z", "3"),
    ]
    assert rows(
        db,
        "SELECT original_title, added_at, position, folder_id FROM items "
        "WHERE source_id = ? ORDER BY id",
        (chrome.source_id,),
    ) == [
        ("Example Domain", "2023-11-14T22:13:20Z", 0, 1),
        ("Example 文档", "2023-11-14T22:13:22Z", 0, 2),
        ("", "2023-11-14T22:13:24Z", 0, 3),
        ("本地帮助", "2023-11-14T22:13:26Z", 2, 2),
        ("Example 文档（同一网址的第二次出现）", "2023-11-14T22:13:27Z", 2, 1),
        ("Example 社区", "2023-11-14T22:13:28Z", 0, 4),
        ("Example 工具", "2023-11-14T22:13:30Z", 0, 5),
    ]


def test_html_files_are_imported_under_their_base_names(make_db, fixture_bytes) -> None:
    db = make_db()
    reports = import_html_files(
        db,
        [
            ("chrome_export.html", fixture_bytes(CHROME_EXPORT)),
            (r"C:\fakepath\firefox_export.html", fixture_bytes(FIREFOX_EXPORT)),
        ],
    )
    assert [numbers(report) for report in reports] == [
        (1, "html_file", "chrome_export.html", "chrome_export.html", "", False, 3, 4, 4, 0, {}),
        (2, "html_file", "firefox_export.html", "firefox_export.html", "", False, 3, 4, 3, 1, {}),
    ]
    assert ISO_RE.match(list_sources(db)[0].imported_at)
    # A name without a base part falls back to the default name.
    lone = import_html_files(db, [("", fixture_bytes(GBK_EXPORT))])[0]
    assert (lone.name, lone.location, lone.items, lone.folders) == (
        "bookmarks.html",
        "bookmarks.html",
        3,
        1,
    )


def test_duplicate_file_names_are_rejected_before_anything_is_written(
    make_db, fixture_bytes
) -> None:
    db = make_db()
    with pytest.raises(ApiError) as exc_info:
        import_html_files(
            db,
            [
                ("bookmarks.html", fixture_bytes(CHROME_EXPORT)),
                (r"C:\elsewhere\bookmarks.html", fixture_bytes(FIREFOX_EXPORT)),
            ],
        )
    assert (exc_info.value.status_code, exc_info.value.code) == (400, "duplicate_filename")
    assert "bookmarks.html" in exc_info.value.message
    assert list_sources(db) == []
    assert audit_rows(db) == []
    assert list_backups(db.backups_dir) == []


@pytest.mark.parametrize("reverse", [False, True])
def test_a_file_that_is_not_a_bookmark_export_rejects_the_whole_request(
    make_db, fixture_bytes, reverse: bool
) -> None:
    db = make_db()
    good = ("good.html", fixture_bytes(CHROME_EXPORT))
    bad = ("bad.html", b"<html><body><h1>Just a page</h1><p>no bookmarks here</p></body></html>")
    with pytest.raises(ApiError) as exc_info:
        import_html_files(db, [bad, good] if reverse else [good, bad])
    assert (exc_info.value.status_code, exc_info.value.code) == (400, "not_bookmarks_html")
    assert "bad.html" in exc_info.value.message
    assert list_sources(db) == []
    assert audit_rows(db) == []


def test_a_multi_file_import_preflights_every_file_before_writing(
    make_db, fixture_bytes
) -> None:
    db = make_db()
    import_html_files(
        db,
        [
            (CHROME_EXPORT, fixture_bytes(CHROME_EXPORT)),
            (FIREFOX_EXPORT, fixture_bytes(FIREFOX_EXPORT)),
        ],
    )
    items_before = rows(
        db, "SELECT id, folder_id, position, original_title FROM items ORDER BY id"
    )
    folders_before = rows(
        db, "SELECT id, parent_id, name, position FROM folders ORDER BY id"
    )
    sources_before = rows(
        db, "SELECT id, revision, item_count, imported_at FROM sources ORDER BY id"
    )
    audit_before = audit_rows(db)
    backups_before = [info.filename for info in list_backups(db.backups_dir)]

    # The first file would replace its mirror; the second needs confirmation.
    with pytest.raises(ApiError) as exc_info:
        import_html_files(
            db,
            [
                (CHROME_EXPORT, fixture_bytes(CHROME_EXPORT)),
                (FIREFOX_EXPORT, EMPTY_EXPORT.encode("utf-8")),
            ],
        )
    assert (exc_info.value.status_code, exc_info.value.code) == (
        409,
        "empty_replace_requires_confirmation",
    )
    assert rows(
        db, "SELECT id, folder_id, position, original_title FROM items ORDER BY id"
    ) == items_before
    assert rows(
        db, "SELECT id, parent_id, name, position FROM folders ORDER BY id"
    ) == folders_before
    assert rows(
        db, "SELECT id, revision, item_count, imported_at FROM sources ORDER BY id"
    ) == sources_before
    assert audit_rows(db) == audit_before
    assert [info.filename for info in list_backups(db.backups_dir)] == backups_before


def test_reimporting_a_file_name_replaces_its_mirror(make_db, fixture_bytes) -> None:
    db = make_db()
    first = import_html_files(db, [("bookmarks.html", fixture_bytes(CHROME_EXPORT))])[0]
    shared_before = rows(db, "SELECT id, title FROM resources WHERE url_norm = 'https://example.com/'")
    second = import_html_files(db, [("bookmarks.html", fixture_bytes(FIREFOX_EXPORT))])[0]
    assert (second.source_id, second.replaced, second.items, second.folders) == (
        first.source_id,
        True,
        4,
        3,
    )
    assert (second.resources_new, second.resources_existing) == (3, 1)
    assert [source.id for source in list_sources(db)] == [first.source_id]
    assert rows(
        db, "SELECT id, title FROM resources WHERE url_norm = 'https://example.com/'"
    ) == shared_before
    assert rows(db, "SELECT COUNT(*) FROM resources") == [(4,)]  # Chrome-only ones were collected
    backups = list_backups(db.backups_dir)
    assert [info.filename for info in backups] == [f"{backups[0].filename}"]
    assert backups[0].filename.endswith("-before-reimport.db")
    assert rows_in(db.backups_dir / backups[0].filename, "SELECT COUNT(*) FROM items") == [(4,)]
    assert rows_in(
        db.backups_dir / backups[0].filename, "SELECT original_title FROM items ORDER BY id"
    ) == [("Example Domain",), ('Search "a & b"',), ("Example 文档",), ("Example Page",)]


def test_reimport_refreshes_the_source_name(make_db, fixture_bytes) -> None:
    db = make_db()
    parsed = sources.parse_bookmark_html(fixture_bytes(CHROME_EXPORT))
    first = import_parsed(
        db, parsed, kind="chrome", name="Chrome · 旧名", location="C:/User Data", profile="Default"
    )
    second = import_parsed(
        db, parsed, kind="chrome", name="Chrome · 新名", location="C:/User Data", profile="Default"
    )
    assert (second.source_id, second.replaced) == (first.source_id, True)
    assert get_source(db, first.source_id).name == "Chrome · 新名"
    assert rows(db, "SELECT id, name FROM sources") == [(first.source_id, "Chrome · 新名")]


def test_browser_targets_are_all_read_before_anything_is_written(
    make_db, make_browser, fixture_bytes
) -> None:
    db = make_db()
    install_browsers(db, make_browser, fixture_bytes)
    with pytest.raises(ApiError) as exc_info:
        import_browser_targets(
            db, [BrowserTarget("chrome", "Default"), BrowserTarget("edge", "Missing")]
        )
    assert (exc_info.value.status_code, exc_info.value.code) == (404, "profile_not_found")
    assert list_sources(db) == []
    assert audit_rows(db) == []

    def deny(path: Path) -> str:
        raise PermissionError(13, "locked")

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(chrome_reader, "_read_text", deny)
    try:
        with pytest.raises(ApiError) as exc_info:
            import_browser_targets(db, [BrowserTarget("edge", "Default")])
        assert (exc_info.value.status_code, exc_info.value.code) == (409, "browser_busy")
    finally:
        monkeypatch.undo()
    assert list_sources(db) == []


def test_browser_targets_forward_allow_empty_replace(
    make_db, make_browser, fixture_bytes, monkeypatch
) -> None:
    db = make_db()
    install_browsers(db, make_browser, fixture_bytes)
    seen: list[bool] = []
    sentinel = object()

    def fake_import_parsed(db_arg, parsed, **kwargs):
        seen.append(kwargs["allow_empty_replace"])
        return sentinel

    monkeypatch.setattr(sources, "import_parsed", fake_import_parsed)
    reports = import_browser_targets(
        db, [BrowserTarget("chrome", "Default")], allow_empty_replace=True
    )
    assert reports == [sentinel]
    assert seen == [True]


def test_duplicate_browser_targets_are_rejected(make_db) -> None:
    db = make_db()
    with pytest.raises(ApiError) as exc_info:
        import_browser_targets(
            db, [BrowserTarget("edge", "Default"), BrowserTarget("edge", "Default")]
        )
    assert (exc_info.value.status_code, exc_info.value.code) == (400, "duplicate_target")


def test_import_parsed_rejects_unknown_kinds_and_counts_rejected_nodes(make_db) -> None:
    db = make_db()
    with pytest.raises(ApiError) as exc_info:
        import_parsed(db, ParsedSource(), kind="opera", name="x", location="x")
    assert (exc_info.value.status_code, exc_info.value.code) == (400, "invalid_source_kind")
    assert list_sources(db) == []

    parsed = ParsedSource(
        roots=[
            ParsedItem(url="place:sort=1", title="gone"),
            ParsedItem(url="https://example.com/ok", title="OK"),
        ],
        skipped={"unsupported_scheme": 2},
    )
    report = import_parsed(db, parsed, kind="html_file", name="n", location="n")
    assert (report.items, report.skipped) == (1, {"unsupported_scheme": 3})
    assert rows(db, "SELECT original_title, added_at FROM items") == [("OK", None)]


def test_import_of_5000_items_is_one_transaction_and_fast(make_db, monkeypatch) -> None:
    db = make_db()
    transactions: list[int] = []
    real_transaction = db.transaction

    def counting_transaction():
        transactions.append(1)
        return real_transaction()

    monkeypatch.setattr(db, "transaction", counting_transaction)
    folders = [
        ParsedFolder(
            name=f"Folder {number}",
            children=[
                ParsedItem(
                    url=f"https://site{number}.example.org/page/{index}?id={index}",
                    title=f"Synthetic {number}-{index}",
                    added_at="2023-11-14T22:13:20Z",
                )
                for index in range(100)
            ],
        )
        for number in range(50)
    ]
    source = ParsedSource(roots=folders)
    started = time.perf_counter()
    report = import_parsed(db, source, kind="html_file", name="big.html", location="big.html")
    elapsed = time.perf_counter() - started
    print(f"\n5000 条导入耗时 {elapsed:.3f}s（报告记录 {report.duration_ms} ms）")
    assert transactions == [1]
    assert (report.folders, report.items, report.resources_new) == (50, 5000, 5000)
    assert elapsed < 10
    assert rows(
        db,
        "SELECT (SELECT COUNT(*) FROM items), (SELECT COUNT(*) FROM folders), "
        "(SELECT COUNT(*) FROM resources)",
    ) == [(5000, 50, 5000)]
    assert get_source(db, report.source_id).item_count == 5000

    ids_before = rows(db, "SELECT id FROM resources ORDER BY id")
    started = time.perf_counter()
    again = import_parsed(db, source, kind="html_file", name="big.html", location="big.html")
    print(f"5000 条重新导入耗时 {time.perf_counter() - started:.3f}s")
    assert again.replaced is True and again.resources_existing == 5000
    assert rows(db, "SELECT id FROM resources ORDER BY id") == ids_before


# ---------------------------------------------------------------- undo stack


def test_a_new_source_import_is_undoable(make_db, make_browser, fixture_bytes) -> None:
    db = make_db()
    install_browsers(db, make_browser, fixture_bytes)
    report = import_browser_targets(db, [BrowserTarget("chrome", "Default")])[0]
    assert audit_rows(db) == [
        (
            "user",
            "source.import",
            "导入来源 Chrome · 个人资料 1（7 条）",
            '{"version": 1, "source_id": 1}',
            None,
        )
    ]
    assert rows(db, "SELECT created_at FROM audit_log")[0][0].endswith("Z")

    # Undoing = removing the source inside the undo transaction.
    with db.transaction() as conn:
        removed = delete_source_rows(conn, report.source_id)
        record(conn, action="undo", label="撤销")
    assert [resource.id for resource in removed] == [1, 2, 3, 4, 5, 6]
    assert removed[0] == Resource(
        id=1,
        url="https://example.com/",
        url_norm="https://example.com/",
        title="Example Domain",
        title_locked=0,
        created_at=removed[0].created_at,
        updated_at=removed[0].updated_at,
    )
    assert ISO_RE.match(removed[0].created_at)
    assert rows(
        db,
        "SELECT (SELECT COUNT(*) FROM sources), (SELECT COUNT(*) FROM folders), "
        "(SELECT COUNT(*) FROM items), (SELECT COUNT(*) FROM resources)",
    ) == [(0, 0, 0, 0)]
    with db.transaction() as conn:
        assert delete_source_rows(conn, report.source_id) == []  # already gone: nothing to do


def test_a_failure_while_writing_the_mirror_changes_nothing(
    make_db, make_browser, fixture_bytes, monkeypatch
) -> None:
    db = make_db()
    install_browsers(db, make_browser, fixture_bytes)
    chrome, _ = import_chrome_and_edge(db)
    resources_before = rows(db, "SELECT id, url_norm, title FROM resources ORDER BY id")
    audit_before = audit_rows(db)

    def broken_write(conn: sqlite3.Connection, source_id: int, parsed: ParsedSource) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(sources, "_write_mirror", broken_write)
    # F06: a failing source is reported, not raised, and the batch/DB stay consistent.
    failed_new = import_browser_targets(db, [BrowserTarget("chrome", "Profile 1")])[0]
    failed_replaced = import_browser_targets(db, [BrowserTarget("chrome", "Default")])[0]
    monkeypatch.undo()
    assert (failed_new.ok, failed_new.error_code, failed_new.source_id) == (
        False,
        "import_failed",
        0,
    )
    assert (failed_replaced.ok, failed_replaced.error_code) == (False, "import_failed")
    assert "disk I/O error" in (failed_new.error or "")
    assert [source.id for source in list_sources(db)] == [1, 2]
    assert get_source(db, chrome.source_id).item_count == 7
    assert rows(db, "SELECT id, url_norm, title FROM resources ORDER BY id") == resources_before
    assert audit_rows(db) == audit_before
    assert shape(get_source_tree(db, chrome.source_id))[0][0] == "书签栏"
    assert rows(db, "SELECT COUNT(*) FROM items") == [(10,)]
    # The backup taken before the failed replacement is left behind; it shows the
    # state the database still has, so it is merely redundant.
    backups = list_backups(db.backups_dir)
    assert len(backups) == 1 and backups[0].filename.endswith("-before-reimport.db")
    assert rows_in(db.backups_dir / backups[0].filename, "SELECT COUNT(*) FROM items") == [(10,)]


def test_replacement_and_removal_clear_the_undo_stack(
    make_db, make_browser, fixture_bytes
) -> None:
    db = make_db()
    install_browsers(db, make_browser, fixture_bytes)
    chrome, edge = import_chrome_and_edge(db)
    with db.transaction() as conn:
        record(conn, action="ws_folder.create", label="新建目录", undo={"folder_id": 1})
    assert [row[3] for row in audit_rows(db)] == [
        '{"version": 1, "source_id": 1}',
        '{"version": 1, "source_id": 2}',
        '{"folder_id": 1}',
    ]

    replaced = import_browser_targets(db, [BrowserTarget("chrome", "Default")])[0]
    assert replaced.source_id == chrome.source_id
    assert [(row[1], row[2], row[3], row[4]) for row in audit_rows(db)] == [
        ("source.import", "导入来源 Chrome · 个人资料 1（7 条）", None, None),
        ("source.import", "导入来源 Edge · Default（3 条）", None, None),
        ("ws_folder.create", "新建目录", None, None),
        ("source.import", "重新导入来源 Chrome · 个人资料 1（7 条）", None, None),
    ]

    # Importing another new source does not touch the undo stack.
    import_browser_targets(db, [BrowserTarget("chrome", "Profile 1")])
    assert [row[3] for row in audit_rows(db)][-1] == '{"version": 1, "source_id": 3}'

    remove_source(db, edge.source_id)
    assert [row[3] for row in audit_rows(db)] == [None] * 6
    assert audit_rows(db)[-1][:3] == ("user", "source.remove", "移除来源 Edge · Default（3 条）")


# ---------------------------------------------------------------- replacing


def mixed_siblings():
    """Two mixed sibling orders across one folder, both folders under a root folder."""
    return [
        ParsedFolder(
            name="Root",
            children=[
                ParsedItem(url="https://example.org/a", title="A"),
                ParsedFolder(name="F1", children=[]),
                ParsedItem(url="https://example.org/b", title="B"),
                ParsedFolder(name="F2", children=[]),
            ],
        )
    ]


def test_persist_mixed_sibling_order_and_per_item_fields(make_db) -> None:
    """Folders and items share one position sequence per parent; per-item originals survive."""
    db = make_db()
    report = import_parsed(
        db,
        ParsedSource(roots=mixed_siblings()),
        kind="html_file",
        name="mixed",
        location="mixed",
    )
    source_id = report.source_id
    assert rows(
        db, "SELECT order_origin, revision FROM sources WHERE id = ?", (source_id,)
    ) == [("input", 1)]
    root_id = rows(
        db, "SELECT id FROM folders WHERE source_id = ? AND name = 'Root'", (source_id,)
    )[0][0]
    folder_positions = [
        (name, position)
        for name, position in rows(
            db,
            "SELECT name, position FROM folders WHERE source_id = ? AND parent_id = ? "
            "ORDER BY position",
            (source_id, root_id),
        )
    ]
    item_positions = [
        (original_title, position)
        for original_title, position in rows(
            db,
            "SELECT original_title, position FROM items "
            "WHERE source_id = ? AND folder_id = ? ORDER BY position",
            (source_id, root_id),
        )
    ]
    # Folders and items of one parent share one position sequence.
    assert folder_positions == [("F1", 1), ("F2", 3)]
    assert item_positions == [("A", 0), ("B", 2)]

    # The mirrored sample: folder first, item second.
    other = import_parsed(
        db,
        ParsedSource(
            roots=[
                ParsedFolder(
                    name="Root",
                    children=[
                        ParsedFolder(name="F1", children=[]),
                        ParsedItem(url="https://example.org/a", title="A"),
                        ParsedFolder(name="F2", children=[]),
                        ParsedItem(url="https://example.org/b", title="B"),
                    ],
                )
            ]
        ),
        kind="html_file",
        name="mixed-folders-first",
        location="mixed-folders-first",
    )
    other_root_id = rows(
        db, "SELECT id FROM folders WHERE source_id = ? AND name = 'Root'", (other.source_id,)
    )[0][0]
    assert rows(
        db,
        "SELECT name, position FROM folders WHERE source_id = ? AND parent_id = ? "
        "ORDER BY position",
        (other.source_id, other_root_id),
    ) == [("F1", 0), ("F2", 2)]
    assert rows(
        db,
        "SELECT original_title, position FROM items WHERE source_id = ? AND folder_id = ? "
        "ORDER BY position",
        (other.source_id, other_root_id),
    ) == [("A", 1), ("B", 3)]

    # Same resource, different original spellings: one resource_id, two originals.
    resource_id = rows(
        db, "SELECT resource_id FROM items WHERE source_id = ? LIMIT 1", (source_id,)
    )[0][0]
    chrome_url = "https://example.org/a"
    html_url = "HTTPS://EXAMPLE.ORG/A#top"
    report = import_parsed(
        db,
        ParsedSource(
            roots=[
                ParsedFolder(
                    name="Root",
                    children=[
                        ParsedItem(
                            url=chrome_url,
                            title="A",
                            original_url=chrome_url,
                            external_guid="11111111-0000-4000-8000-000000000001",
                        ),
                        ParsedItem(
                            url=html_url,
                            title="A'",
                            original_url=html_url,
                            external_guid="11111111-0000-4000-8000-000000000002",
                        ),
                    ],
                )
            ]
        ),
        kind="html_file",
        name="mixed",
        location="mixed",
    )
    originals = rows(
        db,
        "SELECT i.original_title, i.original_url FROM items i WHERE i.source_id = ? "
        "ORDER BY i.position",
        (resource_id and report.source_id,),
    )
    assert originals == [
        ("A", chrome_url),
        ("A'", html_url),
    ]
    resource_rows = rows(
        db,
        "SELECT COUNT(*) FROM resources WHERE url_norm = 'https://example.org/a'",
    )
    assert resource_rows == [(1,)]
    assert rows(
        db, "SELECT order_origin, revision FROM sources WHERE id = ?", (report.source_id,)
    ) == [("input", 2)]


def test_guids_in_one_store_reuse_only_unambiguous_nodes(make_db) -> None:
    """A moved node with a unique GUID keeps its id; unmatched ones get new ids."""
    db = make_db()
    source = ParsedSource(
        roots=[
            ParsedFolder(
                name="Root",
                children=[
                    ParsedItem(
                        url="https://example.org/a",
                        title="A",
                        external_id="1",
                        external_guid="11111111-0000-4000-8000-000000000010",
                    ),
                    ParsedFolder(
                        name="F1",
                        external_guid="22222222-0000-4000-8000-000000000020",
                        children=[
                            ParsedItem(
                                url="https://example.org/inner",
                                title="Inner",
                                external_guid="33333333-0000-4000-8000-000000000030",
                            )
                        ],
                    ),
                ],
            )
        ]
    )
    first = import_parsed(db, source, kind="html_file", name="g", location="g")
    sid = first.source_id
    item_id = rows(
        db,
        "SELECT id FROM items WHERE source_id = ? AND original_title = 'A'",
        (sid,),
    )[0][0]
    folder_rows = {
        name: rows(
            db, "SELECT id FROM folders WHERE source_id = ? AND name = ?", (sid, name)
        )[0][0]
        for name in ("Root", "F1")
    }
    inner_id = rows(
        db, "SELECT id FROM items WHERE source_id = ? AND original_title = 'Inner'", (sid,)
    )[0][0]

    # Same GUIDs, but F1 moved under a new parent and renamed; its id must be reused.
    moved = ParsedSource(
        roots=[
            ParsedFolder(
                name="Root",
                children=[
                    ParsedItem(
                        url="https://example.org/a",
                        title="A renamed",
                        external_id="999",
                        external_guid="11111111-0000-4000-8000-000000000010",
                    ),
                    ParsedFolder(
                        name="Other",
                        children=[
                            ParsedFolder(
                                name="F1-renamed",
                                external_guid="22222222-0000-4000-8000-000000000020",
                                children=[
                                    ParsedItem(
                                        url="https://example.org/inner2",
                                        title="Inner2",
                                        external_guid="33333333-0000-4000-8000-000000000030",
                                    )
                                ],
                            )
                        ],
                    ),
                ],
            )
        ]
    )
    second = import_parsed(db, moved, kind="html_file", name="g", location="g")
    assert second.source_id == sid
    assert rows(
        db,
        "SELECT id, name FROM folders WHERE source_id = ? AND name = 'F1-renamed'",
        (sid,),
    ) == [(folder_rows["F1"], "F1-renamed")]
    assert rows(
        db,
        "SELECT id FROM items WHERE source_id = ? AND original_title = 'Inner2'",
        (sid,),
    ) == [(inner_id,)]
    assert rows(
        db,
        "SELECT id, original_title FROM items "
        "WHERE source_id = ? AND original_title = 'A renamed'",
        (sid,),
    ) == [(item_id, "A renamed")]

    # A node without a GUID gets a new id on re-import even at the same place.
    guidless = ParsedSource(
        roots=[ParsedItem(url="https://example.org/a", title="A")]
    )
    guidless_first = import_parsed(db, guidless, kind="html_file", name="g2", location="g2")
    n1 = rows(db, "SELECT id FROM items WHERE source_id = ?", (guidless_first.source_id,))
    guidless_second = import_parsed(db, guidless, kind="html_file", name="g2", location="g2")
    n2 = rows(db, "SELECT id FROM items WHERE source_id = ?", (guidless_second.source_id,))
    assert len(n1) == len(n2) == 1 and n1 != n2
    assert rows(
        db, "SELECT revision FROM sources WHERE id = ?", (guidless_second.source_id,)
    ) == [(2,)]

    # Conflicting GUIDs within one snapshot are rejected.
    conflict = ParsedSource(
        roots=[
            ParsedItem(
                url="https://example.org/x",
                title="X",
                external_guid="44444444-0000-4000-8000-000000000040",
            ),
            ParsedItem(
                url="https://example.org/y",
                title="Y",
                external_guid="44444444-0000-4000-8000-000000000040",
            ),
        ]
    )
    with pytest.raises(ApiError) as exc_info:
        import_parsed(db, conflict, kind="html_file", name="g3", location="g3")
    assert exc_info.value.code == "invalid_source_structure"

    # Same GUID in a different source does not match.
    other = ParsedItem(
        url="https://example.org/a",
        title="A elsewhere",
        external_guid="11111111-0000-4000-8000-000000000010",
    )
    import_parsed(db, ParsedSource(roots=[other]), kind="html_file", name="g4", location="g4")
    new_source = rows(db, "SELECT MAX(id) FROM sources")[0][0]
    new_item = rows(db, "SELECT id FROM items WHERE source_id = ?", (new_source,))[0][0]
    assert new_item != item_id

    # Workspace references survive every re-import.
    ws_resource = rows(db, "SELECT id FROM resources WHERE url_norm = 'https://example.org/a'")[0][0]
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO ws_items (folder_id, resource_id, position) VALUES (0, ?, 0)",
            (ws_resource,),
        )
    import_parsed(db, moved, kind="html_file", name="g", location="g")
    assert rows(db, "SELECT COUNT(*) FROM ws_items") == [(1,)]


def test_invalid_or_filtered_empty_replacement_does_not_touch_mirror(
    make_db, fixture_bytes
) -> None:
    """Invalid structure, `{}`, or all-URLs-filtered input never replaces the mirror."""
    db = make_db()
    report = import_parsed(
        db,
        ParsedSource(
            roots=[
                ParsedItem(url="https://example.org/kept", title="Kept"),
                ParsedFolder(name="Folder", children=[]),
            ]
        ),
        kind="html_file",
        name="keep",
        location="keep",
    )
    source_id = report.source_id
    rows_before = rows(
        db,
        "SELECT id, position, original_title FROM items WHERE source_id = ?",
        (source_id,),
    )
    audit_before = audit_rows(db)
    revision_before = rows(
        db, "SELECT revision, item_count FROM sources WHERE id = ?", (source_id,)
    )[0]
    folders_before = rows(
        db, "SELECT id, name, position FROM folders WHERE source_id = ?", (source_id,)
    )

    # 1. `{}` (no Doctype, no nodes) is not a valid snapshot; the mirror is untouched.
    with pytest.raises(ApiError) as exc_info:
        import_parsed(
            db,
            ParsedSource(roots=[]),
            kind="html_file",
            name="keep",
            location="keep",
        )
    assert exc_info.value.code in {
        "invalid_source_structure",
        "empty_replace_requires_confirmation",
    }
    assert rows(
        db,
        "SELECT id, position, original_title FROM items WHERE source_id = ?",
        (source_id,),
    ) == rows_before
    assert audit_rows(db) == audit_before
    # 2. Valid structure but every URL is filtered out.
    with pytest.raises(ApiError) as exc_info:
        import_parsed(
            db,
            ParsedSource(
                roots=[
                    ParsedFolder(
                        name="AllFiltered",
                        children=[
                            ParsedItem(url="chrome://settings", title="x"),
                            ParsedItem(url="", title="y"),
                        ],
                    )
                ]
            ),
            kind="html_file",
            name="keep",
            location="keep",
            allow_empty_replace=True,
        )
    assert exc_info.value.code == "invalid_source_structure"
    assert rows(
        db, "SELECT id, position, original_title FROM items WHERE source_id = ?", (source_id,)
    ) == rows_before
    assert rows(
        db, "SELECT id, name, position FROM folders WHERE source_id = ?", (source_id,)
    ) == folders_before
    assert audit_rows(db) == audit_before
    assert rows(
        db, "SELECT revision, item_count FROM sources WHERE id = ?", (source_id,)
    ) == [revision_before]
    # 3. Explicit confirmation on a genuinely empty Netscape export replaces.
    empty = (
        '<!DOCTYPE NETSCAPE-Bookmark-file-1>\n'
        '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">\n'
        "<TITLE>Bookmarks</TITLE><H1>Bookmarks</H1>\n<DL><p></DL><p>\n"
    )
    replaced = import_parsed(
        db,
        sources.parse_bookmark_html(empty),
        kind="html_file",
        name="keep",
        location="keep",
        allow_empty_replace=True,
    )
    assert replaced.replaced is True
    assert rows(db, "SELECT COUNT(*) FROM items WHERE source_id = ?", (source_id,)) == [(0,)]
    assert rows(db, "SELECT COUNT(*) FROM folders WHERE source_id = ?", (source_id,)) == [(0,)]
    rev_after = rows(db, "SELECT revision FROM sources WHERE id = ?", (source_id,))[0][0]
    assert rev_after == revision_before[0] + 1
    assert rows(
        db, "SELECT item_count FROM sources WHERE id = ?", (source_id,)
    ) == [(0,)]
    # Without confirmation the same empty export is refused.
    db2 = make_db()
    first = import_parsed(
        db2,
        ParsedSource(roots=[ParsedItem(url="https://example.org/one", title="One")]),
        kind="html_file",
        name="src2",
        location="src2",
    )
    with pytest.raises(ApiError) as exc_info:
        import_parsed(
            db2,
            ParsedSource(roots=[], is_netscape_export=True),
            kind="html_file",
            name="src2",
            location="src2",
        )
    assert exc_info.value.code == "empty_replace_requires_confirmation"
    assert rows(db2, "SELECT id FROM items WHERE source_id = ?", (first.source_id,)) != []


def test_malformed_chromium_root_is_rejected_before_any_write(
    make_db, make_browser, fixture_bytes
) -> None:
    """A known root that is not a folder is a broken document, never an empty snapshot."""
    db = make_db()
    dirs = install_browsers(db, make_browser, fixture_bytes)
    source_id = import_browser_targets(db, [BrowserTarget("chrome", "Default")])[0].source_id
    bookmarks = dirs["chrome"] / "Default" / "Bookmarks"
    items_before = rows(
        db,
        "SELECT id, original_title FROM items WHERE source_id = ? ORDER BY id",
        (source_id,),
    )
    folders_before = rows(
        db, "SELECT id, name FROM folders WHERE source_id = ? ORDER BY id", (source_id,)
    )
    revision_before = rows(db, "SELECT revision FROM sources WHERE id = ?", (source_id,))
    # A root that is a bookmark, one that is not an object at all, and one with no type.
    for roots in (
        {"bookmark_bar": {"type": "url", "id": "1", "name": "R", "url": "https://example.com/"}},
        {"bookmark_bar": ["not", "an", "object"]},
        {"bookmark_bar": {"id": "1", "name": "No type", "children": []}},
        # One usable root and one broken one: the broken root must not be dropped
        # while the rest of the document is written.
        {
            "bookmark_bar": {"type": "url", "id": "1", "name": "R", "url": "https://example.com/"},
            "other": {"type": "folder", "id": "2", "name": "其他书签", "children": []},
        },
    ):
        bookmarks.write_text(json.dumps({"roots": roots}), encoding="utf-8")
        with pytest.raises(ApiError) as exc_info:
            import_browser_targets(
                db, [BrowserTarget("chrome", "Default")], allow_empty_replace=True
            )
        assert (exc_info.value.status_code, exc_info.value.code) == (
            400,
            "invalid_source_structure",
        )
        assert rows(
            db,
            "SELECT id, original_title FROM items WHERE source_id = ? ORDER BY id",
            (source_id,),
        ) == items_before
        assert rows(
            db, "SELECT id, name FROM folders WHERE source_id = ? ORDER BY id", (source_id,)
        ) == folders_before
        assert rows(
            db, "SELECT revision FROM sources WHERE id = ?", (source_id,)
        ) == revision_before


def test_empty_chromium_document_never_clears_a_mirror(
    make_db, make_browser, fixture_bytes
) -> None:
    """No permanent root at all is not a legitimately-empty Chromium snapshot either."""
    db = make_db()
    dirs = install_browsers(db, make_browser, fixture_bytes)
    source_id = import_browser_targets(db, [BrowserTarget("chrome", "Default")])[0].source_id
    bookmarks = dirs["chrome"] / "Default" / "Bookmarks"
    for document in ({}, {"roots": {}}):
        bookmarks.write_text(json.dumps(document), encoding="utf-8")
        with pytest.raises(ApiError) as exc_info:
            import_browser_targets(
                db, [BrowserTarget("chrome", "Default")], allow_empty_replace=True
            )
        assert exc_info.value.code == "invalid_source_structure"
        assert rows(db, "SELECT COUNT(*) FROM items WHERE source_id = ?", (source_id,)) != [(0,)]
    # Empty permanent roots are valid, but replacing existing bookmarks needs confirmation.
    bookmarks.write_text(
        json.dumps(
            {"roots": {"bookmark_bar": {"id": "1", "name": "书签栏", "type": "folder",
                                        "children": []}}}
        ),
        encoding="utf-8",
    )
    before = rows(db, "SELECT * FROM items ORDER BY id")
    before_audit = audit_rows(db)
    with pytest.raises(ApiError) as exc_info:
        import_browser_targets(db, [BrowserTarget("chrome", "Default")])
    assert (exc_info.value.status_code, exc_info.value.code) == (
        409,
        "empty_replace_requires_confirmation",
    )
    assert "Chrome · 个人资料 1" in exc_info.value.message
    assert str(dirs["chrome"]) not in exc_info.value.message
    assert rows(db, "SELECT * FROM items ORDER BY id") == before
    assert audit_rows(db) == before_audit
    assert list_backups(db.backups_dir) == []
    replaced = import_browser_targets(
        db, [BrowserTarget("chrome", "Default")], allow_empty_replace=True
    )[0]
    assert (replaced.replaced, replaced.folders, replaced.items) == (True, 1, 0)


def test_reimport_replaces_the_mirror_but_keeps_resource_ids_and_backs_up(
    make_db, make_browser, fixture_bytes
) -> None:
    db = make_db()
    dirs = install_browsers(db, make_browser, fixture_bytes)
    first = import_browser_targets(db, [BrowserTarget("chrome", "Default")])[0]
    ids_before = dict(rows(db, "SELECT url_norm, id FROM resources"))
    roots_before = rows(
        db,
        "SELECT root_kind, id FROM folders WHERE source_id = ? AND root_kind IS NOT NULL "
        "ORDER BY root_kind",
        (first.source_id,),
    )
    (dirs["chrome"] / "Default" / "Bookmarks").write_bytes(rewritten_chrome(fixture_bytes))

    second = import_browser_targets(db, [BrowserTarget("chrome", "Default")])[0]
    assert (second.source_id, second.replaced) == (first.source_id, True)
    assert (second.folders, second.items, second.resources_new, second.resources_existing) == (
        5,
        4,
        1,
        3,
    )
    assert dict(rows(db, "SELECT url_norm, id FROM resources")) == {
        "https://example.com/": ids_before["https://example.com/"],
        "https://example.com/community": ids_before["https://example.com/community"],
        "https://example.org/tools/": ids_before["https://example.org/tools/"],
        "https://new.example.org/": max(ids_before.values()) + 1,
    }
    source = get_source(db, first.source_id)
    assert (source.name, source.item_count, source.folder_count) == ("Chrome · 个人资料 1", 4, 5)
    assert [node.name for node in get_source_tree(db, first.source_id)] == [
        "书签栏（已改名）",
        "其他书签",
        "移动设备书签",
    ]
    assert rows(
        db,
        "SELECT root_kind, id FROM folders WHERE source_id = ? AND root_kind IS NOT NULL "
        "ORDER BY root_kind",
        (first.source_id,),
    ) == roots_before

    backups = list_backups(db.backups_dir)
    assert len(backups) == 1
    assert backups[0].filename.endswith("-before-reimport.db")
    old = db.backups_dir / backups[0].filename
    assert rows_in(old, "SELECT name, item_count FROM sources") == [("Chrome · 个人资料 1", 7)]
    assert rows_in(old, "SELECT COUNT(*) FROM items") == [(7,)]
    assert rows_in(old, "SELECT id FROM folders ORDER BY id") == [(n,) for n in range(1, 8)]


def test_reimport_leaves_workspace_items_and_their_resources_alone(
    make_db, make_browser, fixture_bytes
) -> None:
    db = make_db()
    dirs = install_browsers(db, make_browser, fixture_bytes)
    import_browser_targets(db, [BrowserTarget("chrome", "Default")])
    with db.transaction() as conn:
        docs = conn.execute(
            "SELECT id FROM resources WHERE url_norm = ?", (DOCUMENT_URL_NORM,)
        ).fetchone()["id"]
        conn.execute(
            "INSERT INTO ws_items (folder_id, resource_id, added_at, position) VALUES (0, ?, ?, 0)",
            (docs, "2023-11-14T22:13:22Z"),
        )
    (dirs["chrome"] / "Default" / "Bookmarks").write_bytes(rewritten_chrome(fixture_bytes))

    import_browser_targets(db, [BrowserTarget("chrome", "Default")])
    assert rows(db, "SELECT resource_id, added_at FROM ws_items") == [
        (docs, "2023-11-14T22:13:22Z")
    ]
    kept = rows(db, "SELECT id FROM resources WHERE url_norm = ?", (DOCUMENT_URL_NORM,))
    assert kept == [(docs,)]


# ---------------------------------------------------------------- removing


def test_remove_source_collects_orphan_resources_and_backs_up(
    make_db, make_browser, fixture_bytes
) -> None:
    db = make_db()
    install_browsers(db, make_browser, fixture_bytes)
    chrome, edge = import_chrome_and_edge(db)
    with db.transaction() as conn:
        clear_undo_stack(conn)
    backup_name = remove_source(db, chrome.source_id)
    assert backup_name is not None and backup_name.endswith("-before-remove-source.db")
    backup = db.backups_dir / backup_name
    assert backup.is_file()
    assert rows_in(backup, "SELECT COUNT(*) FROM sources") == [(2,)]
    assert rows_in(backup, "SELECT COUNT(*) FROM items") == [(10,)]
    assert rows_in(backup, "SELECT COUNT(*) FROM resources") == [(8,)]

    assert [source.id for source in list_sources(db)] == [edge.source_id]
    assert rows(db, "SELECT COUNT(*) FROM items") == [(3,)]
    assert rows(db, "SELECT COUNT(*) FROM folders") == [(4,)]
    assert rows(db, "SELECT id, url_norm FROM resources ORDER BY id") == [
        (1, "https://example.com/"),  # still bookmarked in Edge, so it stays with its id
        (7, "https://pics.example.org/list?sort=desc"),
        (8, "https://developer.example.com/"),
    ]
    last = audit_rows(db)[-1]
    assert last[1:4] == ("source.remove", "移除来源 Chrome · 个人资料 1（7 条）", None)


def test_remove_source_keeps_resources_that_are_in_the_workspace(
    make_db, make_browser, fixture_bytes
) -> None:
    db = make_db()
    install_browsers(db, make_browser, fixture_bytes)
    chrome = import_browser_targets(db, [BrowserTarget("chrome", "Default")])[0]
    with db.transaction() as conn:
        docs = conn.execute(
            "SELECT id FROM resources WHERE url_norm = ?", (DOCUMENT_URL_NORM,)
        ).fetchone()["id"]
        conn.execute("INSERT INTO ws_items (folder_id, resource_id) VALUES (0, ?)", (docs,))
    assert remove_source(db, chrome.source_id) is not None
    assert rows(db, "SELECT id FROM resources") == [(docs,)]
    assert rows(db, "SELECT COUNT(*) FROM ws_items") == [(1,)]


def test_removing_an_unknown_source_changes_nothing(make_db) -> None:
    db = make_db()
    with pytest.raises(ApiError) as exc_info:
        remove_source(db, 42)
    assert (exc_info.value.status_code, exc_info.value.code) == (404, "source_not_found")
    assert audit_rows(db) == []
    assert not db.backups_dir.exists()


# ---------------------------------------------------------------- reading the mirror


def test_folder_paths_are_joined_with_slash_and_space(make_db, make_browser, fixture_bytes) -> None:
    db = make_db()
    install_browsers(db, make_browser, fixture_bytes)
    chrome, edge = import_chrome_and_edge(db)
    tree = get_source_tree(db, chrome.source_id)
    bar, other, _mobile = tree
    dev = bar.children[0]
    reference = dev.children[0]
    assert reference.name == "参考" and reference.added_at == "2023-11-14T22:13:23Z"
    edge_dev = find(get_source_tree(db, edge.source_id), "开发")
    assert edge_dev is not None
    other_dev = other.children[0]
    assert other_dev.name == "开发"
    asked = [reference.id, bar.id, other_dev.id, edge_dev.id, 0, 9999, reference.id]
    assert get_folder_paths(db, asked) == {
        0: "",
        bar.id: "书签栏",
        reference.id: "书签栏 / 开发 / 参考",
        other_dev.id: "其他书签 / 开发",
        edge_dev.id: "收藏夹栏 / 开发",
    }
    assert get_folder_paths(db, []) == {}
    assert get_folder_paths(db, [reference.id]) == {reference.id: "书签栏 / 开发 / 参考"}


def test_collect_source_nodes_rebuilds_titles_and_times(
    make_db, make_browser, fixture_bytes
) -> None:
    db = make_db()
    install_browsers(db, make_browser, fixture_bytes)
    chrome = import_browser_targets(db, [BrowserTarget("chrome", "Default")])[0]
    tree = get_source_tree(db, chrome.source_id)
    dev = tree[0].children[0]
    whole = collect_source_nodes(db, chrome.source_id)
    assert [node.name for node in whole] == ["书签栏", "其他书签", "移动设备书签"]
    assert isinstance(whole[0], ParsedFolder) and whole[0].external_id == "1"
    # Folders and bookmarks keep the mixed order of the mirror; every item keeps its
    # own title, time and resource.
    assert [
        (
            type(node).__name__,
            node.title if isinstance(node, ParsedItem) else node.name,
            node.added_at,
            getattr(node, "resource_id", None),
        )
        for node in whole[0].children
    ] == [
        ("ParsedItem", "Example Domain", "2023-11-14T22:13:20Z", 1),
        ("ParsedFolder", "开发", "2023-11-14T22:13:21Z", None),
        ("ParsedItem", "Example 文档（同一网址的第二次出现）", "2023-11-14T22:13:27Z", 2),
    ]
    first, folder, second = whole[0].children
    assert isinstance(first, ParsedItem) and first.url == "https://example.com/"
    assert isinstance(second, ParsedItem) and second.url == DOCUMENT_URL
    assert isinstance(folder, ParsedFolder) and folder.external_id == "6"
    assert folder.added_at == "2023-11-14T22:13:21Z"
    dev_nodes = collect_source_nodes(db, chrome.source_id, dev.id)
    assert [
        (
            type(node).__name__,
            node.title if isinstance(node, ParsedItem) else node.name,
            node.added_at,
            getattr(node, "resource_id", None),
        )
        for node in dev_nodes
    ] == [
        ("ParsedItem", "Example 文档", "2023-11-14T22:13:22Z", 2),
        ("ParsedFolder", "参考", "2023-11-14T22:13:23Z", None),
        ("ParsedItem", "本地帮助", "2023-11-14T22:13:26Z", 4),
    ]
    document, reference, help_page = dev_nodes
    assert isinstance(document, ParsedItem) and document.url == DOCUMENT_URL
    assert isinstance(help_page, ParsedItem)
    assert help_page.url == "file:///C:/Users/synthetic/help/index.html"
    assert isinstance(reference, ParsedFolder) and reference.external_id == "8"
    [edge] = reference.children
    assert isinstance(edge, ParsedItem)
    assert (edge.url, edge.title, edge.added_at, edge.resource_id) == (
        "http://example.net:80/Reference#top",
        "",
        "2023-11-14T22:13:24Z",
        3,
    )
    assert collect_source_nodes(db, chrome.source_id, 0) == []  # nothing loose in the root

    gbk = import_html_files(db, [("gbk.html", fixture_bytes(GBK_EXPORT))])[0]
    [loose] = collect_source_nodes(db, gbk.source_id, 0)
    assert isinstance(loose, ParsedItem)
    assert (loose.url, loose.title, loose.added_at) == (
        "https://example.net/gbk",
        "根层书签",
        "2023-11-14T22:13:43Z",
    )
    assert loose.resource_id is not None
    # The whole tree is in stored mixed order, folder first here.
    assert [type(node).__name__ for node in collect_source_nodes(db, gbk.source_id)] == [
        "ParsedFolder",
        "ParsedItem",
    ]


def test_mirror_queries_report_missing_sources_and_folders(
    make_db, make_browser, fixture_bytes
) -> None:
    db = make_db()
    install_browsers(db, make_browser, fixture_bytes)
    chrome = import_browser_targets(db, [BrowserTarget("chrome", "Default")])[0]
    for call in (
        lambda: get_source_tree(db, 99),
        lambda: collect_source_nodes(db, 99),
        lambda: collect_source_nodes(db, chrome.source_id, 9999),
    ):
        with pytest.raises(ApiError) as exc_info:
            call()
        assert exc_info.value.status_code == 404
    assert collect_source_nodes(db, chrome.source_id, 9999 - 9999) == []


def test_tree_of_a_source_without_folders_is_empty(make_db) -> None:
    db = make_db()
    report = import_parsed(
        db,
        ParsedSource(roots=[ParsedItem(url="https://example.com/only", title="Only")]),
        kind="html_file",
        name="flat",
        location="flat",
    )
    assert get_source_tree(db, report.source_id) == []
    assert get_source(db, report.source_id).folder_count == 0


# ---------------------------------------------------------------- resources and audit


def test_get_or_create_resource_fills_titles_only_when_empty_and_unlocked(make_db) -> None:
    db = make_db()
    with db.transaction() as conn:
        created, was_created = get_or_create_resource(conn, "HTTPS://Example.com:443/a#x")
        assert was_created is True
        assert (created.id, created.url, created.url_norm, created.title, created.title_locked) == (
            1,
            "HTTPS://Example.com:443/a#x",
            "https://example.com/a",
            "",
            0,
        )
        assert created.created_at == created.updated_at and ISO_RE.match(created.created_at)

        filled, was_created = get_or_create_resource(conn, "https://example.com/a", "Filled in")
        assert was_created is False
        assert (filled.id, filled.title) == (1, "Filled in")
        assert filled.updated_at >= created.updated_at

        kept, was_created = get_or_create_resource(conn, "https://EXAMPLE.com/a", "Not this one")
        assert (was_created, kept.title) == (False, "Filled in")  # a title is never overwritten

        conn.execute("UPDATE resources SET title = '用户改过', title_locked = 1 WHERE id = 1")
        locked, was_created = get_or_create_resource(conn, "https://example.com/a", "导入的标题")
        assert (was_created, locked.title, locked.title_locked) == (False, "用户改过", 1)

        blank, _ = get_or_create_resource(conn, "https://example.com/a", "")  # nothing to fill
        assert blank.title == "用户改过"

        script, was_created = get_or_create_resource(conn, "  javascript:void(0)  ", "脚本")
        assert (was_created, script.url, script.url_norm, script.title) == (
            True,
            "javascript:void(0)",
            "javascript:void(0)",
            "脚本",
        )

        for bad, code in (
            ("place:sort=8", "unsupported_scheme"),
            ("", "empty_url"),
            ("http://[::1", "invalid_url"),
        ):
            with pytest.raises(ApiError) as exc_info:
                get_or_create_resource(conn, bad, "title")
            assert (exc_info.value.status_code, exc_info.value.code) == (400, code)
            assert exc_info.value.message.strip()
    assert rows(db, "SELECT COUNT(*) FROM resources") == [(2,)]


def test_get_or_create_resource_does_not_let_a_blank_title_occupy_the_name(make_db) -> None:
    db = make_db()
    with db.transaction() as conn:
        blank, was_created = get_or_create_resource(conn, "https://example.com/blank", "   ")
        assert (was_created, blank.title) == (True, "")
        named, was_created = get_or_create_resource(conn, "https://example.com/blank", "真正的标题")
        assert (was_created, named.title) == (False, "真正的标题")


def test_gc_orphan_resources_returns_what_it_deleted(make_db) -> None:
    db = make_db()
    with db.transaction() as conn:
        loose, _ = get_or_create_resource(conn, "https://example.org/loose")
        mirrored, _ = get_or_create_resource(conn, "https://example.org/mirrored")
        filed, _ = get_or_create_resource(conn, "https://example.org/filed")
        conn.execute(
            "INSERT INTO sources (kind, name, location, imported_at) "
            "VALUES ('html_file', 'n', 'n', 'x')"
        )
        conn.execute("INSERT INTO items (source_id, resource_id) VALUES (1, ?)", (mirrored.id,))
        conn.execute("INSERT INTO ws_items (resource_id) VALUES (?)", (filed.id,))
        assert gc_orphan_resources(conn) == [loose]
        assert gc_orphan_resources(conn) == []
        conn.execute("DELETE FROM ws_items")
        conn.execute("DELETE FROM items WHERE resource_id = ?", (mirrored.id,))
        assert gc_orphan_resources(conn) == [mirrored, filed]  # id order, for undo data
        assert gc_orphan_resources(conn) == []
    assert rows(db, "SELECT COUNT(*) FROM resources") == [(0,)]


def test_audit_record_and_clear_undo_stack(make_db) -> None:
    db = make_db()
    with db.transaction() as conn:
        first = record(conn, action="ws_item.add", label="加入 2 条", undo={"item_ids": [1, 2]})
        second = record(conn, action="ws_item.move", label="移动", actor="agent")
        third = record(conn, action="x", label="稍后被撤销的记录", undo={"a": 1})
        assert (first, second, third) == (1, 2, 3)
        conn.execute("UPDATE audit_log SET undone_at = '2023-11-14T22:13:20Z' WHERE id = 3")
    columns = "actor, action, label, undo_json, undone_at, created_at"
    before = rows(db, f"SELECT {columns} FROM audit_log ORDER BY id")
    assert before[0][:5] == ("user", "ws_item.add", "加入 2 条", '{"item_ids": [1, 2]}', None)
    assert ISO_RE.match(before[0][5])
    assert before[1][:5] == ("agent", "ws_item.move", "移动", None, None)

    with db.transaction() as conn:
        clear_undo_stack(conn)
    assert rows(db, "SELECT id, undo_json, undone_at FROM audit_log ORDER BY id") == [
        (1, None, None),  # cleared
        (2, None, None),
        (3, '{"a": 1}', "2023-11-14T22:13:20Z"),  # already undone before: history kept as is
    ]

    # A record written in a transaction that fails afterwards goes down with it.
    with pytest.raises(RuntimeError, match="boom"), db.transaction() as conn:
        record(conn, action="ws_item.add", label="没提交的记录")
        raise RuntimeError("boom")
    assert rows(db, "SELECT COUNT(*) FROM audit_log") == [(3,)]


def test_a_failed_source_does_not_sink_the_batch_and_retry_is_safe(
    make_db, fixture_bytes, monkeypatch
) -> None:
    """F06: one failing source reports itself and leaves the others intact; a retry is safe."""
    db = make_db()
    real = sources.import_parsed

    def flaky(db_, parsed, *, kind, name, location, profile="", allow_empty_replace=False):
        if location == "b.html":
            raise ApiError(500, "import_failed", "模拟写入失败")
        return real(
            db_,
            parsed,
            kind=kind,
            name=name,
            location=location,
            profile=profile,
            allow_empty_replace=allow_empty_replace,
        )

    monkeypatch.setattr(sources, "import_parsed", flaky)
    reports = sources.import_html_files(
        db,
        [("a.html", fixture_bytes(CHROME_EXPORT)), ("b.html", fixture_bytes(FIREFOX_EXPORT))],
    )

    assert [report.ok for report in reports] == [True, False]
    assert reports[0].source_id != 0
    assert reports[1].ok is False
    assert (reports[1].error_code, reports[1].source_id) == ("import_failed", 0)
    assert "模拟写入失败" in (reports[1].error or "")
    # Only the successful source exists; the failed one left nothing behind.
    assert [source.name for source in sources.list_sources(db)] == ["a.html"]

    # Retry once the failure is gone: b.html imports, a.html is untouched (no duplicate).
    monkeypatch.setattr(sources, "import_parsed", real)
    retry = sources.import_html_files(db, [("b.html", fixture_bytes(FIREFOX_EXPORT))])
    assert [report.ok for report in retry] == [True]
    assert sorted(source.name for source in sources.list_sources(db)) == ["a.html", "b.html"]


def test_wide_and_deep_trees_import_in_linear_time(make_db) -> None:
    """F11: a wide/deep tree must not re-scan the source once per folder (was O(N²))."""
    db = make_db()
    wide = ParsedSource(
        roots=[
            ParsedFolder(
                f"F{n}",
                [
                    ParsedItem(f"https://w{n}.example.org/{i}", f"t{n}-{i}")
                    for i in range(5)
                ],
            )
            for n in range(200)
        ]
    )
    started = time.perf_counter()
    report = import_parsed(db, wide, kind="html_file", name="wide.html", location="wide.html")
    wide_seconds = time.perf_counter() - started
    assert (report.folders, report.items) == (200, 1000)
    assert wide_seconds < 10

    leaf: ParsedFolder = ParsedFolder("leaf")
    for level in range(300):
        leaf = ParsedFolder(f"L{level}", [leaf])
    started = time.perf_counter()
    deep = import_parsed(
        db,
        ParsedSource(roots=[leaf]),
        kind="html_file",
        name="deep.html",
        location="deep.html",
    )
    deep_seconds = time.perf_counter() - started
    assert deep.folders == 301
    assert deep_seconds < 10
