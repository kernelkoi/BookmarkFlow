"""Source endpoints (design §6.2): list, discover, import, folder tree and removal."""

import json
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from app.services.library import sources
from tests.app_helpers import running_client

type FixtureBytes = Callable[[str], bytes]
type MakeBrowser = Callable[..., Path]

CHROME_DEFAULT = "chrome_default.json"
CHROME_PROFILE1 = "chrome_profile1.json"
EDGE_DEFAULT = "edge_default.json"
LOCAL_STATE = "local_state.json"
CHROME_EXPORT = "chrome_export.html"
FIREFOX_EXPORT = "firefox_export.html"
EMPTY_EXPORT = (
    b'<!DOCTYPE NETSCAPE-Bookmark-file-1>\n'
    b'<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">\n'
    b"<TITLE>Bookmarks</TITLE>\n<H1>Bookmarks</H1>\n<DL><p>\n</DL><p>\n"
)
ISO_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
REPORT_COUNTS = (
    "source_id",
    "kind",
    "name",
    "replaced",
    "folders",
    "items",
    "resources_new",
    "resources_existing",
    "skipped",
)
REPORT_KEYS = set(REPORT_COUNTS) | {"duration_ms", "ok", "error", "error_code"}


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    """A client of a started application over an empty database."""
    with running_client(tmp_path) as test_client:
        yield test_client


def detail(response: Response) -> dict[str, Any]:
    return response.json()["detail"]


def counts(report: dict[str, Any]) -> tuple[Any, ...]:
    """What a report says became of its file, without the timing."""
    return tuple(report[name] for name in REPORT_COUNTS)


def upload(fixture_bytes: FixtureBytes, *names: str) -> list[tuple[str, tuple[str, bytes, str]]]:
    """The multipart ``files`` fields that carry the named fixture files."""
    return [("files", (name, fixture_bytes(name), "text/html")) for name in names]


def install_browsers(
    client: TestClient, make_browser: MakeBrowser, fixture_bytes: FixtureBytes
) -> dict[str, Path]:
    """Two Chrome profiles (one named in Local State) and one Edge profile, as on a real machine."""
    base: Path = client.app.state.settings.browser_base_dir
    return {
        "chrome": make_browser(
            base,
            "chrome",
            {
                "Default": fixture_bytes(CHROME_DEFAULT),
                "Profile 1": fixture_bytes(CHROME_PROFILE1),
            },
            json.loads(fixture_bytes(LOCAL_STATE)),
        ),
        "edge": make_browser(base, "edge", {"Default": fixture_bytes(EDGE_DEFAULT)}),
    }


def walk(nodes: list[Any]) -> list[dict[str, Any]]:
    """A folder tree in reading order: a folder, then its own subfolders."""
    flat: list[dict[str, Any]] = []
    for node in nodes:
        flat.append(node)
        flat.extend(walk(node["children"]))
    return flat


def shape(nodes: list[Any]) -> list[tuple]:
    return [
        (node["name"], node["position"], node["count"], node["total"], shape(node["children"]))
        for node in nodes
    ]


# ------------------------------------------------------------------- list, discover


def test_sources_are_empty_before_any_import(client: TestClient) -> None:
    response = client.get("/api/sources")
    assert response.status_code == 200
    assert response.json() == []


def test_discover_groups_profiles_by_browser_and_leaves_out_the_others(
    client: TestClient, make_browser: MakeBrowser, fixture_bytes: FixtureBytes
) -> None:
    assert client.get("/api/sources/discover").json() == {"browsers": []}
    install_browsers(client, make_browser, fixture_bytes)
    response = client.get("/api/sources/discover")
    assert response.status_code == 200
    assert response.json() == {
        "browsers": [
            {
                "kind": "chrome",
                "label": "Chrome",
                "profiles": [
                    {"profile": "Default", "profile_name": "个人资料 1", "bookmark_count": 8},
                    {"profile": "Profile 1", "profile_name": "工作资料", "bookmark_count": 3},
                ],
            },
            {
                "kind": "edge",
                "label": "Edge",
                "profiles": [
                    {"profile": "Default", "profile_name": "Default", "bookmark_count": 3}
                ],
            },
        ]
    }


# ------------------------------------------------------------------------ importing


def test_unexpected_import_error_does_not_expose_private_details(
    client: TestClient, fixture_bytes: FixtureBytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args, **kwargs):
        raise OSError("synthetic-private-path/bookmarkflow.db")

    monkeypatch.setattr(sources, "import_parsed", fail)
    response = client.post("/api/sources/import-html", files=upload(fixture_bytes, CHROME_EXPORT))
    assert response.status_code == 200
    [report] = response.json()["reports"]
    assert set(report) == REPORT_KEYS
    assert not report["ok"] and report["source_id"] == 0
    assert report["error_code"] == "import_failed" and report["error"]
    assert "synthetic-private-path" not in response.text
    assert client.get("/api/sources").json() == []


def test_empty_chromium_root_requires_confirmation_and_preserves_file(
    client: TestClient, make_browser: MakeBrowser, fixture_bytes: FixtureBytes
) -> None:
    root = install_browsers(client, make_browser, fixture_bytes)["chrome"]
    target = {"targets": [{"kind": "chrome", "profile": "Default"}]}
    first = client.post("/api/sources/scan", json=target).raise_for_status().json()["reports"][0]
    assert first["items"] > 0
    path = root / "Default" / "Bookmarks"
    raw = json.dumps({"roots": {"bookmark_bar": {"type": "folder", "children": []}}}).encode()
    path.write_bytes(raw)
    before = client.get("/api/sources/1/children").json()
    refused = client.post("/api/sources/scan", json=target)
    assert refused.status_code == 409
    assert detail(refused)["code"] == "empty_replace_requires_confirmation"
    assert client.get("/api/sources/1/children").json() == before
    assert client.get("/api/backups").json() == []
    accepted = client.post("/api/sources/scan", json={**target, "allow_empty_replace": True})
    [report] = accepted.raise_for_status().json()["reports"]
    assert report["ok"] and report["replaced"] and report["items"] == 0
    assert report["folders"] == 1
    assert client.get("/api/sources/1/children").json()["revision"] == before["revision"] + 1
    assert len(client.get("/api/backups").json()) == 1
    assert path.read_bytes() == raw


def test_import_html_reports_what_each_file_became(
    client: TestClient, fixture_bytes: FixtureBytes
) -> None:
    files = upload(fixture_bytes, CHROME_EXPORT, FIREFOX_EXPORT)
    response = client.post("/api/sources/import-html", files=files)
    assert response.status_code == 200
    reports = response.json()["reports"]
    assert [set(report) for report in reports] == [REPORT_KEYS, REPORT_KEYS]
    assert [counts(report) for report in reports] == [
        (1, "html_file", "chrome_export.html", False, 3, 4, 4, 0, {}),
        (2, "html_file", "firefox_export.html", False, 3, 4, 3, 1, {}),  # one address is shared
    ]
    assert all(report["duration_ms"] >= 0 for report in reports)
    assert [source["id"] for source in client.get("/api/sources").json()] == [1, 2]


def test_sources_are_listed_with_their_counts(
    client: TestClient, make_browser: MakeBrowser, fixture_bytes: FixtureBytes
) -> None:
    dirs = install_browsers(client, make_browser, fixture_bytes)
    targets = [{"kind": "chrome", "profile": "Default"}, {"kind": "edge", "profile": "Default"}]
    assert client.post("/api/sources/scan", json={"targets": targets}).status_code == 200

    response = client.get("/api/sources")
    assert response.status_code == 200
    sources = response.json()
    imported_at = [source.pop("imported_at") for source in sources]
    assert all(ISO_TIME.match(stamp) for stamp in imported_at)
    assert sources == [
        {
            "id": 1,
            "kind": "chrome",
            "name": "Chrome · 个人资料 1",
            "location": str(dirs["chrome"]),
            "profile": "Default",
            "item_count": 7,
            "folder_count": 7,
        },
        {
            "id": 2,
            "kind": "edge",
            "name": "Edge · Default",
            "location": str(dirs["edge"]),
            "profile": "Default",
            "item_count": 3,
            "folder_count": 4,
        },
    ]


def test_an_empty_export_needs_confirmation_before_it_replaces_a_source(
    client: TestClient, fixture_bytes: FixtureBytes
) -> None:
    files = upload(fixture_bytes, CHROME_EXPORT)
    assert client.post("/api/sources/import-html", files=files).status_code == 200
    empty = [("files", (CHROME_EXPORT, EMPTY_EXPORT, "text/html"))]

    response = client.post("/api/sources/import-html", files=empty)
    assert response.status_code == 409
    assert detail(response)["code"] == "empty_replace_requires_confirmation"
    assert client.get("/api/sources/1/tree").json() != []

    response = client.post(
        "/api/sources/import-html", files=empty, data={"allow_empty_replace": "true"}
    )
    assert response.status_code == 200
    assert counts(response.json()["reports"][0])[5] == 0
    assert client.get("/api/sources/1/tree").json() == []


def test_scan_accepts_the_allow_empty_replace_flag(
    client: TestClient, make_browser: MakeBrowser, fixture_bytes: FixtureBytes
) -> None:
    install_browsers(client, make_browser, fixture_bytes)
    targets = [{"kind": "chrome", "profile": "Default"}]
    response = client.post(
        "/api/sources/scan",
        json={"targets": targets, "allow_empty_replace": True},
    )
    assert response.status_code == 200
    assert [counts(report)[:2] for report in response.json()["reports"]] == [
        (1, "chrome")
    ]


def test_a_duplicate_file_name_rejects_the_whole_upload(
    client: TestClient, fixture_bytes: FixtureBytes
) -> None:
    files = upload(fixture_bytes, CHROME_EXPORT, CHROME_EXPORT)
    response = client.post("/api/sources/import-html", files=files)
    assert response.status_code == 400
    assert detail(response)["code"] == "duplicate_filename"
    assert client.get("/api/sources").json() == []


def test_a_file_that_is_not_a_bookmark_export_rejects_the_whole_upload(
    client: TestClient, fixture_bytes: FixtureBytes
) -> None:
    files = [
        *upload(fixture_bytes, CHROME_EXPORT),
        ("files", ("notes.txt", b"not a bookmark file", "text/plain")),
    ]
    response = client.post("/api/sources/import-html", files=files)
    assert response.status_code == 400
    assert detail(response)["code"] == "not_bookmarks_html"
    assert client.get("/api/sources").json() == []


def test_an_upload_over_the_limit_is_refused(tmp_path: Path, fixture_bytes: FixtureBytes) -> None:
    with running_client(tmp_path, max_upload_mb=0) as client:
        # Small enough to be parsed: the limit is applied to the sizes the parser reports.
        files = upload(fixture_bytes, CHROME_EXPORT)
        response = client.post("/api/sources/import-html", files=files)
        assert response.status_code == 413
        assert detail(response)["code"] == "payload_too_large"

        # Larger than the whole request may be: refused from its Content-Length, unread.
        page = b'<DT><A HREF="https://example.org/">Example</A>\n' * 3000  # well over 64 KiB
        response = client.post("/api/sources/import-html", files=[("files", ("big.html", page))])
        assert response.status_code == 413
        assert detail(response)["code"] == "payload_too_large"

        assert client.get("/api/sources").json() == []


def test_an_upload_without_files_is_a_bad_request(client: TestClient) -> None:
    response = client.post("/api/sources/import-html")
    assert response.status_code == 400
    assert detail(response)["code"] == "no_files"


# --------------------------------------------------------------------------- scan


def test_scan_imports_the_asked_profiles(
    client: TestClient, make_browser: MakeBrowser, fixture_bytes: FixtureBytes
) -> None:
    install_browsers(client, make_browser, fixture_bytes)
    targets = [{"kind": "chrome", "profile": "Default"}, {"kind": "edge", "profile": "Default"}]
    response = client.post("/api/sources/scan", json={"targets": targets})
    assert response.status_code == 200
    reports = response.json()["reports"]
    assert [counts(report) for report in reports] == [
        (1, "chrome", "Chrome · 个人资料 1", False, 7, 7, 6, 0, {"unsupported_scheme": 1}),
        (2, "edge", "Edge · Default", False, 4, 3, 2, 1, {}),
    ]
    assert [source["id"] for source in client.get("/api/sources").json()] == [1, 2]


UNDCODED_BYTES = b"\x81\x30\x81\x30\x81\x30"


def test_scan_reports_an_undecodable_file_without_500(
    client: TestClient, make_browser: MakeBrowser, fixture_bytes: FixtureBytes
) -> None:
    install_browsers(client, make_browser, fixture_bytes)
    root = client.app.state.settings.browser_base_dir / "Google/Chrome/User Data"
    (root / "Bad" / "Bookmarks").parent.mkdir(parents=True)
    (root / "Bad" / "Bookmarks").write_bytes(UNDCODED_BYTES)
    targets = [{"kind": "chrome", "profile": "Bad"}, {"kind": "chrome", "profile": "Default"}]
    response = client.post("/api/sources/scan", json={"targets": targets})
    assert response.status_code == 200
    reports = response.json()["reports"]
    assert [report["ok"] for report in reports] == [False, True]
    [bad, good] = reports
    assert bad["source_id"] == 0
    assert bad["error_code"] == "import_failed"
    assert "编码无法识别" in bad["error"] and "Chrome · Bad" in bad["error"]
    assert "写入来源失败" not in bad["error"]
    assert good["items"] == 7
    assert [source["id"] for source in client.get("/api/sources").json()] == [good["source_id"]]


def test_discover_shows_the_encoding_failure_of_a_profile(
    client: TestClient, make_browser: MakeBrowser, fixture_bytes: FixtureBytes
) -> None:
    install_browsers(client, make_browser, fixture_bytes)
    root = client.app.state.settings.browser_base_dir / "Google/Chrome/User Data"
    (root / "Bad" / "Bookmarks").parent.mkdir(parents=True)
    (root / "Bad" / "Bookmarks").write_bytes(UNDCODED_BYTES)
    response = client.get("/api/sources/discover")
    assert response.status_code == 200
    browsers = response.json()["browsers"]
    assert [profile["profile"] for profile in browsers[0]["profiles"]] == [
        "Bad",
        "Default",
        "Profile 1",
    ]
    assert browsers[0]["profiles"][0] == {
        "profile": "Bad",
        "profile_name": "Bad",
        "bookmark_count": 0,
        "skip_reason": "encoding_failed",
    }
    assert "skip_reason" not in browsers[0]["profiles"][1]


def test_scan_without_targets_changes_nothing(client: TestClient) -> None:
    response = client.post("/api/sources/scan", json={"targets": []})
    assert response.status_code == 200
    assert response.json() == {"reports": []}


def test_scan_of_an_unknown_profile_is_404_and_imports_nothing(
    client: TestClient, make_browser: MakeBrowser, fixture_bytes: FixtureBytes
) -> None:
    install_browsers(client, make_browser, fixture_bytes)
    targets = [{"kind": "chrome", "profile": "Default"}, {"kind": "chrome", "profile": "Missing"}]
    response = client.post("/api/sources/scan", json={"targets": targets})
    assert response.status_code == 404
    assert detail(response)["code"] == "profile_not_found"
    assert client.get("/api/sources").json() == []


def test_scan_of_an_unknown_browser_is_a_bad_request(client: TestClient) -> None:
    targets = [{"kind": "opera", "profile": "Default"}]
    response = client.post("/api/sources/scan", json={"targets": targets})
    assert response.status_code == 400
    assert detail(response)["code"] == "unsupported_browser"


# ---------------------------------------------------------------------------- tree


def test_tree_is_nested_in_stored_order_with_counts(
    client: TestClient, make_browser: MakeBrowser, fixture_bytes: FixtureBytes
) -> None:
    install_browsers(client, make_browser, fixture_bytes)
    targets = [{"kind": "chrome", "profile": "Default"}]
    assert client.post("/api/sources/scan", json={"targets": targets}).status_code == 200

    response = client.get("/api/sources/1/tree")
    assert response.status_code == 200
    tree = response.json()
    assert shape(tree) == [
        ("书签栏", 0, 2, 5, [("开发", 0, 2, 3, [("参考", 0, 1, 1, [])])]),
        ("其他书签", 1, 1, 2, [("开发", 0, 1, 1, []), ("空目录", 1, 0, 0, [])]),
        ("移动设备书签", 2, 0, 0, []),
    ]
    nodes = walk(tree)
    assert {frozenset(node) for node in nodes} == {
        frozenset({"id", "name", "position", "added_at", "count", "total", "children"})
    }
    assert len({node["id"] for node in nodes}) == len(nodes)
    assert all(node["added_at"] is None or ISO_TIME.match(node["added_at"]) for node in nodes)


def test_tree_of_an_unknown_source_is_404(client: TestClient) -> None:
    response = client.get("/api/sources/99/tree")
    assert response.status_code == 404
    assert detail(response) == {"code": "source_not_found", "message": "来源不存在（id = 99）"}


# -------------------------------------------------------------------------- remove


def test_removing_a_source_reports_its_backup_and_removes_it(
    client: TestClient, fixture_bytes: FixtureBytes
) -> None:
    files = upload(fixture_bytes, CHROME_EXPORT)
    assert client.post("/api/sources/import-html", files=files).status_code == 200

    response = client.delete("/api/sources/1")
    assert response.status_code == 200
    assert set(response.json()) == {"ok", "backup"}
    assert response.json()["ok"] is True
    backup = response.json()["backup"]
    assert backup is not None and backup.endswith("-before-remove-source.db")

    assert client.get("/api/sources").json() == []
    assert client.get("/api/sources/1/tree").status_code == 404
    assert [entry["filename"] for entry in client.get("/api/backups").json()] == [backup]


def test_removing_a_source_twice_is_404_the_second_time(
    client: TestClient, fixture_bytes: FixtureBytes
) -> None:
    client.post("/api/sources/import-html", files=upload(fixture_bytes, CHROME_EXPORT))
    assert client.delete("/api/sources/1").status_code == 200
    response = client.delete("/api/sources/1")
    assert response.status_code == 404
    assert detail(response)["code"] == "source_not_found"


# ------------------------------------------------------------------------ children

MIXED_HTML = b"""<!DOCTYPE NETSCAPE-Bookmark-file-1>
<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">
<TITLE>Bookmarks</TITLE>
<H1>Bookmarks</H1>
<DL><p>
    <DT><A HREF="https://alpha.example/" ADD_DATE="1700000001">Alpha</A>
    <DT><H3 ADD_DATE="1700000002">Middleware</H3>
    <DL><p>
    </DL><p>
    <DT><A HREF="https://beta.example/" ADD_DATE="1700000003">Beta</A>
</DL><p>
"""
CHILDREN_KEYS = {
    "ref",
    "parent_id",
    "position",
    "title",
    "resource_id",
    "original_title",
    "original_url",
    "url",
    "added_at",
    "root_kind",
}


def import_mixed(client: TestClient) -> None:
    files = [("files", ("mixed.html", MIXED_HTML, "text/html"))]
    assert client.post("/api/sources/import-html", files=files).status_code == 200


def test_children_lists_mixed_nodes_with_fidelity_and_revision(client: TestClient) -> None:
    import_mixed(client)
    response = client.get("/api/sources/1/children")
    assert response.status_code == 200
    body = response.json()
    assert (body["total"], body["limit"], body["offset"]) == (3, 50, 0)
    assert (body["order_fidelity"], body["revision"]) == ("original", 1)
    assert all(set(row) == CHILDREN_KEYS for row in body["items"])
    assert [(row["ref"], row["position"], row["title"]) for row in body["items"]] == [
        ({"kind": "bookmark", "id": 1}, 0, "Alpha"),
        ({"kind": "folder", "id": 1}, 1, "Middleware"),
        ({"kind": "bookmark", "id": 2}, 2, "Beta"),
    ]
    alpha, folder, _beta = body["items"]
    assert (alpha["resource_id"], alpha["original_title"], alpha["original_url"]) == (
        1,
        "Alpha",
        "https://alpha.example/",
    )
    assert (alpha["url"], alpha["added_at"]) == (
        "https://alpha.example/",
        "2023-11-14T22:13:21Z",
    )
    assert (folder["resource_id"], folder["original_title"], folder["url"]) == (None, None, None)
    assert folder["root_kind"] is None

    # The filter runs over the mixed list; positions stay the stored mixed positions.
    filtered = client.get("/api/sources/1/children", params={"q": "beta"}).json()
    assert (
        filtered["total"],
        [(row["ref"]["kind"], row["ref"]["id"]) for row in filtered["items"]],
    ) == (1, [("bookmark", 2)])
    page = client.get("/api/sources/1/children", params={"limit": 1, "offset": 1}).json()
    assert [(row["ref"]["kind"], row["ref"]["id"]) for row in page["items"]] == [("folder", 1)]


def test_children_rejects_wrong_scopes_and_stale_snapshots(
    client: TestClient, fixture_bytes: FixtureBytes
) -> None:
    files = upload(fixture_bytes, CHROME_EXPORT, FIREFOX_EXPORT)
    assert client.post("/api/sources/import-html", files=files).status_code == 200
    chrome_folders = walk(client.get("/api/sources/1/tree").json())
    firefox_folders = walk(client.get("/api/sources/2/tree").json())
    foreign = firefox_folders[0]["id"]
    assert foreign not in {node["id"] for node in chrome_folders}

    unknown_source = client.get("/api/sources/99/children")
    assert (unknown_source.status_code, detail(unknown_source)["code"]) == (
        404,
        "source_not_found",
    )
    foreign_parent = client.get("/api/sources/1/children", params={"parent_id": foreign})
    assert (foreign_parent.status_code, detail(foreign_parent)["code"]) == (
        404,
        "node_not_found",
    )
    missing_parent = client.get("/api/sources/1/children", params={"parent_id": 999})
    assert (missing_parent.status_code, detail(missing_parent)["code"]) == (
        404,
        "node_not_found",
    )

    assert client.post("/api/sources/import-html", files=[files[0]]).status_code == 200
    stale = client.get("/api/sources/1/children", params={"expected_revision": 1})
    assert (stale.status_code, detail(stale)["code"]) == (409, "source_snapshot_changed")
    current = client.get("/api/sources/1/children", params={"expected_revision": 2})
    assert current.status_code == 200 and current.json()["revision"] == 2
