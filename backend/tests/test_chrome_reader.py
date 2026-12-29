"""Reading Chromium-based browser bookmarks: discovery, conversion and busy files."""

import ctypes
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from app.db import Database
from app.errors import ApiError
from app.services.library import chrome_reader
from app.services.library.chrome_reader import (
    BROWSERS,
    BrowserProfile,
    BrowserTarget,
    discover,
    read_bookmarks_json,
    read_browser_target,
    resolve_target,
    webkit_time_to_iso,
)
from app.services.library.sources import import_browser_targets
from app.services.library.types import ParsedFolder, ParsedNode

CHROME_DEFAULT = "chrome_default.json"
CHROME_PROFILE1 = "chrome_profile1.json"
EDGE_DEFAULT = "edge_default.json"
LOCAL_STATE = "local_state.json"

CHROME_DIR = Path("Google/Chrome/User Data")
EDGE_DIR = Path("Microsoft/Edge/User Data")


def fixture_json(fixture_bytes, name: str) -> dict[str, Any]:
    return json.loads(fixture_bytes(name).decode("utf-8"))


def urls(nodes: list[ParsedNode]) -> list[tuple[str, str | None]]:
    """(url, added_at) of every bookmark below ``nodes``, in file order."""
    rows: list[tuple[str, str | None]] = []
    for node in nodes:
        if isinstance(node, ParsedFolder):
            rows.extend(urls(node.children))
        else:
            rows.append((node.url, node.added_at))
    return rows


def describe(nodes: list[ParsedNode]) -> list[str]:
    """``"ParsedFolder:name"`` or ``"ParsedItem:title"`` for every node, in file order."""
    described: list[str] = []
    for node in nodes:
        own_name = node.name if isinstance(node, ParsedFolder) else node.title
        described.append(f"{type(node).__name__}:{own_name}")
    return described


def snapshot(root: Path) -> dict[str, tuple[int, int]]:
    return {
        str(path.relative_to(root)): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in sorted(root.rglob("*"))
    }


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("13344473600000000", "2023-11-14T22:13:20Z"),
        (13344473600000000, "2023-11-14T22:13:20Z"),
        (13344473619000000.0, "2023-11-14T22:13:39Z"),
        ("0", None),
        (0, None),
        (None, None),
        ("", None),
        ("abc", None),
        (-5, None),
        (float("inf"), None),
        ("99999999999999999999", None),
    ],
)
def test_webkit_time_conversion(value: object, expected: str | None) -> None:
    assert webkit_time_to_iso(value) == expected


def test_roots_keep_bar_other_synced_order_and_empty_roots_are_kept(fixture_bytes) -> None:
    source = read_bookmarks_json(fixture_bytes(CHROME_PROFILE1).decode("utf-8"))
    assert [root.name for root in source.roots] == [
        "Bookmarks bar",
        "Other bookmarks",
        "Mobile bookmarks",
    ]
    assert source.skipped == {}
    bar, other, mobile = source.roots
    assert other.name == "Other bookmarks" and not other.children
    assert isinstance(bar, ParsedFolder)
    assert bar.external_id == "20"
    assert bar.root_kind == "bookmark_bar"
    # The root is ten seconds older than its first bookmark.
    assert bar.added_at == "2023-11-14T22:13:10Z"
    assert [(child.url, child.title, child.added_at) for child in bar.children] == [
        ("https://EXAMPLE.com/#top", "Example Domain", "2023-11-14T22:13:32Z"),
        ("https://workboard.example.net/queue", "工作看板", "2023-11-14T22:13:33Z"),
    ]
    assert isinstance(mobile, ParsedFolder)
    assert mobile.external_id == "24"
    assert mobile.root_kind == "synced"
    assert urls([mobile]) == [("https://m.example.org/", "2023-11-14T22:13:34Z")]

    source = read_bookmarks_json('{"roots": {"bookmark_bar": {"children": [], "type": "folder"}}}')
    # An empty permanent root is kept (with its role), not dropped.
    assert [root.name for root in source.roots] == ["bookmark_bar"]
    assert source.roots[0].root_kind == "bookmark_bar"


def test_roots_come_out_in_bar_other_synced_order_whatever_the_file_order() -> None:
    def url(name: str) -> dict[str, str]:
        return {"type": "url", "id": name, "name": name, "url": f"https://example.com/{name}"}

    text = json.dumps(
        {
            "roots": {
                "synced": {"type": "folder", "name": "Mobile", "children": [url("m")]},
                "other": {"type": "folder", "name": "Other", "children": [url("o")]},
                "bookmark_bar": {"type": "folder", "name": "Bar", "children": [url("b")]},
            }
        }
    )
    source = read_bookmarks_json(text)
    assert [(root.name, urls([root])) for root in source.roots] == [
        ("Bar", [("https://example.com/b", None)]),
        ("Other", [("https://example.com/o", None)]),
        ("Mobile", [("https://example.com/m", None)]),
    ]


def test_nodes_are_converted_in_file_order_with_times(fixture_bytes) -> None:
    source = read_bookmarks_json(fixture_bytes(CHROME_DEFAULT).decode("utf-8"))
    assert [root.name for root in source.roots] == ["书签栏", "其他书签", "移动设备书签"]
    bar, other, synced = source.roots
    assert isinstance(bar, ParsedFolder)
    assert bar.external_id == "1"
    assert describe(bar.children) == [
        "ParsedItem:Example Domain",
        "ParsedFolder:开发",
        "ParsedItem:Example 文档（同一网址的第二次出现）",
    ]
    dev = bar.children[1]
    assert isinstance(dev, ParsedFolder)
    doc, reference, local_help = dev.children
    assert (doc.url, doc.title, doc.added_at) == (
        "https://example.org/docs?utm_source=bookmark&id=1",
        "Example 文档",
        "2023-11-14T22:13:22Z",
    )
    assert isinstance(reference, ParsedFolder)
    assert reference.name == "参考"
    # id 10 (edge://) sits between the two bookmarks below in the file and is skipped.
    assert [(child.url, child.title) for child in reference.children] == [
        ("http://example.net:80/Reference#top", "")
    ]
    assert (local_help.url, local_help.title, local_help.added_at) == (
        "file:///C:/Users/synthetic/help/index.html",
        "本地帮助",
        "2023-11-14T22:13:26Z",
    )
    assert urls([bar]) == [
        ("https://example.com/", "2023-11-14T22:13:20Z"),
        ("https://example.org/docs?utm_source=bookmark&id=1", "2023-11-14T22:13:22Z"),
        ("http://example.net:80/Reference#top", "2023-11-14T22:13:24Z"),
        ("file:///C:/Users/synthetic/help/index.html", "2023-11-14T22:13:26Z"),
        ("https://example.org/docs?id=1", "2023-11-14T22:13:27Z"),
    ]
    assert isinstance(other, ParsedFolder)
    assert describe(other.children) == [
        "ParsedItem:Example 社区",
        "ParsedFolder:开发",
        "ParsedFolder:空目录",
    ]
    assert isinstance(synced, ParsedFolder) and not synced.children
    assert synced.root_kind == "synced"
    assert source.skipped == {"unsupported_scheme": 1}


def test_unknown_node_types_and_bad_urls_are_counted() -> None:
    document = {
        "roots": {
            "bookmark_bar": {
                "type": "folder",
                "name": "Bar",
                "id": "1",
                "children": [
                    {"type": "separator", "id": "2"},
                    "not a node",
                    {"type": "url", "id": "3", "name": "A", "url": "https://example.com/a"},
                    {"type": "url", "id": "4", "name": "B", "url": ""},
                    {"type": "url", "id": "5", "name": "C", "url": "http://[::1"},
                ],
            }
        }
    }
    source = read_bookmarks_json(json.dumps(document))
    assert urls(source.roots) == [("https://example.com/a", None)]
    assert source.skipped == {"unknown_type": 2, "empty_url": 1, "invalid_url": 1}


def test_browsers_registry_matches_the_design() -> None:
    assert BROWSERS == {
        "chrome": ("Chrome", "Google/Chrome/User Data"),
        "edge": ("Edge", "Microsoft/Edge/User Data"),
        "brave": ("Brave", "BraveSoftware/Brave-Browser/User Data"),
        "chromium": ("Chromium", "Chromium/User Data"),
    }


def test_discover_lists_profiles_with_names_from_local_state(
    make_db, make_browser, fixture_bytes
) -> None:
    db = make_db()
    base = db.settings.browser_base_dir
    chrome_dir = make_browser(
        base,
        "chrome",
        {"Default": fixture_bytes(CHROME_DEFAULT), "Profile 1": fixture_bytes(CHROME_PROFILE1)},
        fixture_json(fixture_bytes, LOCAL_STATE),
    )
    edge_dir = make_browser(base, "edge", {"Default": fixture_bytes(EDGE_DEFAULT)})
    assert discover(db) == [
        BrowserProfile("chrome", "Chrome", str(chrome_dir), "Default", "个人资料 1", 8),
        BrowserProfile("chrome", "Chrome", str(chrome_dir), "Profile 1", "工作资料", 3),
        # Edge has no Local State here, so the directory name is the display name.
        BrowserProfile("edge", "Edge", str(edge_dir), "Default", "Default", 3),
    ]
    assert str(chrome_dir) == str(base / CHROME_DIR)
    assert str(edge_dir) == str(base / EDGE_DIR)


def test_discover_ignores_profiles_without_usable_bookmarks(
    make_db, make_browser, fixture_bytes
) -> None:
    db = make_db()
    base = db.settings.browser_base_dir
    make_browser(base, "chrome", {"Default": fixture_bytes(CHROME_DEFAULT)})
    user_data = base / CHROME_DIR
    (user_data / "Profile 2").mkdir()
    (user_data / "Profile 2" / "Preferences").write_text("{}", encoding="utf-8")
    (user_data / "Profile 3").mkdir()
    (user_data / "Profile 3" / "Bookmarks").write_text("{not json", encoding="utf-8")
    (user_data / "Profile 4").mkdir()
    (user_data / "Profile 4" / "Bookmarks").write_text(
        '{"roots": {"bookmark_bar": {"children": [], "type": "folder", "name": "Bar"}}}',
        encoding="utf-8",
    )
    (user_data / "Bookmarks.bak").write_text("{}", encoding="utf-8")
    (base / "Chromium").mkdir()
    assert [profile.profile for profile in discover(db)] == ["Default"]


def test_discover_without_any_browser_returns_empty(make_db) -> None:
    assert discover(make_db()) == []


def test_reading_never_writes_into_the_browser_directory(
    make_db, make_browser, fixture_bytes
) -> None:
    db = make_db()
    base = db.settings.browser_base_dir
    make_browser(
        base,
        "chrome",
        {"Default": fixture_bytes(CHROME_DEFAULT), "Profile 1": fixture_bytes(CHROME_PROFILE1)},
        fixture_json(fixture_bytes, LOCAL_STATE),
    )
    before = snapshot(base)
    assert discover(db)
    for profile in ("Default", "Profile 1"):
        read_browser_target(db, BrowserTarget("chrome", profile))
    resolve_target(db, BrowserTarget("chrome", "Default"))
    assert snapshot(base) == before


def test_resolve_target_builds_the_source_name(make_db, make_browser, fixture_bytes) -> None:
    db = make_db()
    base = db.settings.browser_base_dir
    edge_dir = make_browser(base, "edge", {"Default": fixture_bytes(EDGE_DEFAULT)})
    assert resolve_target(db, BrowserTarget("edge", "Default")) == (
        "Edge · Default",
        str(edge_dir),
        "Default",
    )
    chrome_dir = make_browser(
        base,
        "chrome",
        {"Default": fixture_bytes(CHROME_DEFAULT), "Profile 1": fixture_bytes(CHROME_PROFILE1)},
        fixture_json(fixture_bytes, LOCAL_STATE),
    )
    assert resolve_target(db, BrowserTarget("chrome", "Profile 1")) == (
        "Chrome · 工作资料",
        str(chrome_dir),
        "工作资料",
    )


def test_missing_profile_raises_profile_not_found(make_db, make_browser, fixture_bytes) -> None:
    db = make_db()
    make_browser(
        db.settings.browser_base_dir, "chrome", {"Default": fixture_bytes(CHROME_DEFAULT)}
    )
    for profile in ("Missing", "", ".", "..", "..\\..\\x", "Default\\..\\Default", "Default:x"):
        with pytest.raises(ApiError) as exc_info:
            read_browser_target(db, BrowserTarget("chrome", profile))
        assert (exc_info.value.status_code, exc_info.value.code) == (404, "profile_not_found")
        assert "Chrome" in exc_info.value.message


def test_missing_browser_directory_raises_profile_not_found(make_db) -> None:
    db = make_db()
    with pytest.raises(ApiError) as exc_info:
        read_browser_target(db, BrowserTarget("edge", "Default"))
    assert (exc_info.value.status_code, exc_info.value.code) == (404, "profile_not_found")


def test_unreadable_file_raises_browser_busy(
    make_db, make_browser, fixture_bytes, monkeypatch
) -> None:
    db = make_db()
    make_browser(db.settings.browser_base_dir, "chrome", {"Default": fixture_bytes(CHROME_DEFAULT)})

    def deny(path: Path) -> str:
        raise PermissionError(13, "The process cannot access the file")

    monkeypatch.setattr(chrome_reader, "_read_text", deny)
    with pytest.raises(ApiError) as exc_info:
        read_browser_target(db, BrowserTarget("chrome", "Default"))
    assert (exc_info.value.status_code, exc_info.value.code) == (409, "browser_busy")
    assert "Chrome" in exc_info.value.message
    assert discover(db) == []  # discovery quietly leaves it out


GB18030_DOC = {
    "checksum": 12345,
    "roots": {
        "bookmark_bar": {
            "type": "folder",
            "name": "书签栏",
            "children": [
                {
                    "type": "url",
                    "url": "https://example.org/gbk/",
                    "name": "GBK 书签",
                    "date_added": "13344473600000000",
                }
            ],
        }
    },
}
# Neither valid UTF-8 nor a valid GB18030 sequence.
UNDCODED_BYTES = b"\x81\x30\x81\x30\x81\x30"


def test_gbk_bookmarks_file_is_decoded_and_imported(
    make_db, make_browser, fixture_bytes
) -> None:
    db = make_db()
    make_browser(
        db.settings.browser_base_dir,
        "chrome",
        {"Default": json.dumps(GB18030_DOC, ensure_ascii=False).encode("gb18030")},
        {"profile": {"info_cache": {"Default": {"name": "GBK 资料"}}}},
    )
    discovered = discover(db)
    assert [profile.bookmark_count for profile in discovered] == [1]
    assert discovered[0].skip_reason is None
    assert discovered[0].profile_name == "GBK 资料"
    parsed = read_browser_target(db, BrowserTarget("chrome", "Default"))
    assert describe(parsed.roots[0].children)[0].endswith("GBK 书签")
    [report] = import_browser_targets(db, [BrowserTarget("chrome", "Default")])
    assert report.ok and report.items == 1 and report.folders == 1


def test_undecodable_bookmarks_file_is_reported_not_silently_skipped(
    make_db, make_browser, fixture_bytes
) -> None:
    db = make_db()
    make_browser(
        db.settings.browser_base_dir,
        "chrome",
        {"Default": UNDCODED_BYTES, "Profile 1": fixture_bytes(CHROME_DEFAULT)},
        {
            "profile": {
                "info_cache": {
                    "Default": {"name": "坏编码"},
                    "Profile 1": {"name": "好资料"},
                }
            }
        },
    )
    discovered = discover(db)
    assert [profile.profile for profile in discovered] == ["Default", "Profile 1"]
    assert discovered[0].skip_reason == "encoding_failed"
    assert discovered[0].bookmark_count == 0
    assert discovered[0].profile_name == "坏编码"
    assert discovered[1].skip_reason is None
    assert discovered[1].bookmark_count == 8


@pytest.mark.skipif(sys.platform != "win32", reason="exclusive sharing is Windows specific")
def test_file_locked_by_another_process_raises_browser_busy(
    make_db, make_browser, fixture_bytes
) -> None:
    db = make_db()
    user_data_dir = make_browser(
        db.settings.browser_base_dir, "chrome", {"Default": fixture_bytes(CHROME_DEFAULT)}
    )
    bookmarks = user_data_dir / "Default" / "Bookmarks"
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    generic_read, open_existing = 0x80000000, 3
    handle = kernel32.CreateFileW(str(bookmarks), generic_read, 0, None, open_existing, 0, None)
    assert handle not in (None, ctypes.c_void_p(-1).value)
    try:
        assert bookmarks.is_file()  # visible, but nobody else may open it
        with pytest.raises(ApiError) as exc_info:
            read_browser_target(db, BrowserTarget("chrome", "Default"))
        assert (exc_info.value.status_code, exc_info.value.code) == (409, "browser_busy")
    finally:
        kernel32.CloseHandle(handle)
    # Once the browser lets go, the same call succeeds.
    assert len(read_browser_target(db, BrowserTarget("chrome", "Default")).roots) == 3


def test_incomplete_file_raises_browser_busy(make_db, make_browser) -> None:
    db = make_db()
    make_browser(db.settings.browser_base_dir, "chrome", {"Default": b'{"roots": {"bookm'})
    with pytest.raises(ApiError) as exc_info:
        read_browser_target(db, BrowserTarget("chrome", "Default"))
    assert (exc_info.value.status_code, exc_info.value.code) == (409, "browser_busy")
    assert discover(db) == []


def test_unsupported_browser_kind_raises_invalid(make_db) -> None:
    db: Database = make_db()
    with pytest.raises(ApiError) as exc_info:
        read_browser_target(db, BrowserTarget("opera", "Default"))
    assert (exc_info.value.status_code, exc_info.value.code) == (400, "unsupported_browser")
