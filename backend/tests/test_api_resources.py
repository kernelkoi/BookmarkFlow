"""Resource endpoints (design §6.4): the library list, one resource, edits and the HTML export."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from app.db import Database
from app.services.library import html_parser
from tests.app_helpers import running_client


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with running_client(tmp_path) as test_client:
        yield test_client


def detail(response: Response) -> dict[str, Any]:
    return response.json()["detail"]


def make_resource(client: TestClient, url: str, title: str = "") -> dict[str, Any]:
    response = client.post("/api/resources", json={"url": url, "title": title})
    assert response.status_code == 201, response.text
    return response.json()


def make_folder(client: TestClient, name: str) -> int:
    response = client.post("/api/workspace/folders", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_the_library_starts_empty_and_lists_what_is_added(client: TestClient) -> None:
    empty = client.get("/api/resources").json()
    assert (empty["total"], empty["items"]) == (0, [])

    make_resource(client, "https://example.com/a", "甲")
    make_resource(client, "https://example.com/b", "乙")
    page = client.get("/api/resources").json()
    assert page["total"] == 2
    assert [row["title"] for row in page["items"]] == ["乙", "甲"]  # newest first
    assert set(page["items"][0]) >= {"id", "url", "display_title", "in_workspace"}


def test_a_rejected_address_is_a_bad_request_with_its_reason(client: TestClient) -> None:
    rejected = client.post("/api/resources", json={"url": "mailto:someone@example.com"})
    assert rejected.status_code == 400
    assert detail(rejected)["code"] == "unsupported_scheme"

    blank = client.post("/api/resources", json={"url": "   "})
    assert (blank.status_code, detail(blank)["code"]) == (400, "empty_url")


def test_a_known_address_is_refused_once_with_its_id(client: TestClient) -> None:
    first = make_resource(client, "https://example.com/same", "原名")
    again = client.post("/api/resources", json={"url": "https://example.com/same", "title": "新名"})
    assert again.status_code == 409
    assert detail(again)["code"] == "url_exists"
    assert detail(again)["id"] == first["id"]


def test_a_resource_can_start_out_filed_in_a_folder(client: TestClient) -> None:
    folder = make_folder(client, "开发")
    filed = client.post(
        "/api/resources",
        json={"url": "https://example.com/filed", "title": "入了目录", "folder_id": folder},
    )
    assert filed.status_code == 201
    assert filed.json()["in_workspace"] is True
    assert filed.json()["workspace_folder_ids"] == [folder]

    root_only = client.get("/api/resources", params={"in_workspace": "false"}).json()
    assert root_only["total"] == 0
    everything = client.get("/api/resources").json()
    assert [row["id"] for row in everything["items"]] == [filed.json()["id"]]


def test_keywords_sources_and_pages_filter_the_list(client: TestClient) -> None:
    make_resource(client, "https://example.com/alpha", "阿尔法")
    make_resource(client, "https://other.test/beta", "贝塔")

    def titles(**params: Any) -> list[str]:
        return [row["title"] for row in client.get("/api/resources", params=params).json()["items"]]

    assert titles(q="阿尔") == ["阿尔法"]
    assert titles(q="https://other") == ["贝塔"]
    page = client.get("/api/resources", params={"limit": 1, "offset": 1}).json()
    assert (page["total"], len(page["items"]), page["limit"], page["offset"]) == (2, 1, 1, 1)
    unknown_source = client.get("/api/resources", params={"source_id": 5})
    assert (unknown_source.status_code, detail(unknown_source)["code"]) == (404, "source_not_found")


def test_one_resource_is_read_and_its_title_can_be_locked(client: TestClient) -> None:
    # Created without a title, so nothing locks it yet.
    created = make_resource(client, "https://example.com/one")
    read = client.get(f"/api/resources/{created['id']}")
    assert read.status_code == 200
    assert read.json()["title"] == "" and read.json()["title_locked"] is False

    updated = client.patch(f"/api/resources/{created['id']}", json={"title": "新标题"})
    assert updated.status_code == 200
    assert updated.json()["title"] == "新标题" and updated.json()["title_locked"] is True

    missing = client.get("/api/resources/999")
    assert (missing.status_code, detail(missing)["code"]) == (404, "resource_not_found")

    empty = client.patch(f"/api/resources/{created['id']}", json={})
    assert (empty.status_code, detail(empty)["code"]) == (400, "empty_patch")


def test_an_edit_may_not_take_another_resources_address(client: TestClient) -> None:
    first = make_resource(client, "https://example.com/1", "一")
    second = make_resource(client, "https://example.com/2", "二")
    clash = client.patch(f"/api/resources/{second['id']}", json={"url": "https://example.com/1"})
    assert (clash.status_code, detail(clash)["code"]) == (409, "url_exists")
    assert detail(clash)["id"] == first["id"]


def test_deleting_a_resource_reports_what_it_took_with_it(client: TestClient) -> None:
    folder = make_folder(client, "开发")
    created = make_resource(client, "https://example.com/gone", "要删的")
    client.post("/api/workspace/items", json={"resource_id": created["id"], "folder_id": folder})

    removed = client.delete(f"/api/resources/{created['id']}")
    assert removed.status_code == 200
    body = removed.json()
    assert (body["workspace_items_removed"], body["resource_deleted"]) == (1, True)
    assert isinstance(body["audit_id"], int)
    assert client.get(f"/api/resources/{created['id']}").status_code == 404


def test_the_export_writes_importable_html_and_names_its_scope(client: TestClient) -> None:
    folder = make_folder(client, "开发")
    kept = make_resource(client, "https://example.com/kept", "保留的")
    client.post("/api/workspace/items", json={"resource_id": kept["id"], "folder_id": folder})

    response = client.post("/api/export/html", json={"scope": "workspace"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    disposition = response.headers["content-disposition"]
    assert disposition == 'attachment; filename="bookmarkflow-workspace.html"'
    # Only a source export reports substituted addresses; the workspace scopes never do.
    assert "X-BookmarkFlow-Original-URL-Missing" not in response.headers
    reparsed = html_parser.parse_bookmark_html(response.content)
    titles = []
    for node in reparsed.roots:
        _collect_titles(node, titles)
    assert "保留的" in titles

    one_folder = client.post("/api/export/html", json={"scope": "folder", "folder_id": folder})
    assert one_folder.status_code == 200
    assert 'filename="bookmarkflow-folder.html"' in one_folder.headers["content-disposition"]

    bad_scope = client.post("/api/export/html", json={"scope": "everything"})
    assert bad_scope.status_code == 422

    no_folder = client.post("/api/export/html", json={"scope": "folder"})
    assert (no_folder.status_code, detail(no_folder)["code"]) == (404, "folder_not_found")


def test_a_selection_export_reports_exported_and_skipped_counts(client: TestClient) -> None:
    """F02: tell the client how many selected entries went out, and how many were stale."""
    folder = make_folder(client, "开发")
    a = make_resource(client, "https://example.com/a", "A")
    b = make_resource(client, "https://example.com/b", "B")
    first = client.post(
        "/api/workspace/items", json={"resource_id": a["id"], "folder_id": folder}
    ).json()

    items = client.post(
        "/api/export/html", json={"scope": "items", "item_ids": [first["item_id"], 99999]}
    )
    assert items.status_code == 200
    assert items.headers["X-BookmarkFlow-Exported"] == "1"
    assert items.headers["X-BookmarkFlow-Skipped"] == "1"

    resources = client.post(
        "/api/export/html",
        json={"scope": "resources", "resource_ids": [a["id"], b["id"], 99999]},
    )
    assert resources.status_code == 200
    assert resources.headers["X-BookmarkFlow-Exported"] == "2"
    assert resources.headers["X-BookmarkFlow-Skipped"] == "1"
    # A workspace/tree export is not a selection: it carries no such headers.
    plain = client.post("/api/export/html", json={"scope": "workspace"})
    assert "X-BookmarkFlow-Exported" not in plain.headers


def test_source_scope_needs_its_id_and_old_scopes_reject_one(client: TestClient) -> None:
    no_source = client.post("/api/export/html", json={"scope": "source"})
    assert (no_source.status_code, detail(no_source)["code"]) == (400, "source_id_required")

    unknown = client.post("/api/export/html", json={"scope": "source", "source_id": 99})
    assert (unknown.status_code, detail(unknown)["code"]) == (404, "source_not_found")

    # The old scopes never knew a source_id: naming one is refused instead of
    # silently exporting something other than what the caller asked for.
    for body in (
        {"scope": "workspace", "source_id": 1},
        {"scope": "folder", "folder_id": 1, "source_id": 1},
        {"scope": "items", "item_ids": [], "source_id": 1},
    ):
        rejected = client.post("/api/export/html", json=body)
        assert (rejected.status_code, detail(rejected)["code"]) == (
            400,
            "source_id_requires_source_scope",
        )
    # Without a source_id the same requests are unchanged.
    plain = client.post("/api/export/html", json={"scope": "items", "item_ids": []})
    assert plain.status_code == 200
    assert "X-BookmarkFlow-Original-URL-Missing" not in plain.headers


def test_legacy_source_export_demands_explicit_degradation(
    client: TestClient, tmp_path: Path, fixture_bytes
) -> None:
    files = [("files", ("chrome_export.html", fixture_bytes("chrome_export.html"), "text/html"))]
    assert client.post("/api/sources/import-html", files=files).status_code == 200
    body: dict[str, Any] = {"scope": "source", "source_id": 1}
    database = Database(tmp_path / "data" / "bookmarkflow.db")
    conn = database.connect()
    try:
        folders = {row["name"]: row["id"] for row in conn.execute("SELECT name, id FROM folders")}
        resources = {row["url"]: row["id"] for row in conn.execute("SELECT url, id FROM resources")}
    finally:
        conn.close()

    # A source imported by this version knows every original address.
    clean = client.post("/api/export/html", json=body)
    assert clean.status_code == 200
    assert clean.headers["content-type"].startswith("text/html")
    assert clean.headers["content-disposition"] == 'attachment; filename="bookmarkflow-source.html"'
    assert clean.headers["X-BookmarkFlow-Original-URL-Missing"] == "0"
    assert sorted(_addresses(clean.content)) == sorted(resources)

    original = "https://example.org/docs"
    edited_url = "https://example.org/docs-edited"
    edited = client.patch(f"/api/resources/{resources[original]}", json={"url": edited_url})
    assert edited.status_code == 200 and edited.json()["url"] == edited_url

    # A v3 legacy row (original address unknown) can only come from the v2 migration,
    # so this test constructs that state directly instead of migrating a database.
    # One unknown inside "开发 & 工具", one outside it in "其他书签".
    conn = database.connect()
    try:
        for url in ("https://example.org/search?q=a&b=c", "https://example.net/page"):
            conn.execute(
                "UPDATE items SET original_url = NULL WHERE resource_id = ?", (resources[url],)
            )
    finally:
        conn.close()

    folder: dict[str, Any] = {**body, "folder_id": folders["开发 & 工具"]}
    refused = client.post("/api/export/html", json=folder)
    assert refused.status_code == 409
    assert detail(refused)["code"] == "source_fields_unknown"
    assert detail(refused)["missing_url_count"] == 1  # only the one inside that folder

    # Degrading is a choice: the count says how many addresses are the resource's current one.
    degraded = client.post("/api/export/html", json={**folder, "allow_incomplete": True})
    assert degraded.status_code == 200
    assert degraded.headers["X-BookmarkFlow-Original-URL-Missing"] == "1"
    addresses = _addresses(degraded.content)
    assert original in addresses  # the recorded address, not the edited resource address
    assert edited_url not in addresses
    assert "https://example.org/search?q=a&b=c" in addresses  # unknown: the resource's current one

    # The whole source counts both constructed unknowns, in any folder.
    whole = client.post("/api/export/html", json=body)
    assert whole.status_code == 409
    assert detail(whole)["missing_url_count"] == 2

    conn = database.connect()
    try:
        conn.execute("UPDATE items SET original_url = NULL")
        total = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        current = sorted(row[0] for row in conn.execute("SELECT url FROM resources"))
    finally:
        conn.close()
    assert total > 2

    all_refused = client.post("/api/export/html", json=body)
    assert detail(all_refused)["missing_url_count"] == total
    all_degraded = client.post("/api/export/html", json={**body, "allow_incomplete": True})
    assert all_degraded.status_code == 200
    assert all_degraded.headers["X-BookmarkFlow-Original-URL-Missing"] == str(total)
    assert sorted(_addresses(all_degraded.content)) == current


def test_list_resources_duplicates_only_matches_stats_and_composes(client: TestClient) -> None:
    source_a = (
        b"<!DOCTYPE NETSCAPE-Bookmark-file-1><DL>"
        b'<DT><A HREF="https://example.com/shared">Shared Guide</A>'
        b'<DT><A HREF="https://example.com/same-source-twice">Same Source First</A>'
        b'<DT><A HREF="https://example.com/same-source-twice">Same Source Second</A>'
        b'<DT><A HREF="https://example.com/unique-a">Unique A</A>'
        b"</DL>"
    )
    source_b = (
        b"<!DOCTYPE NETSCAPE-Bookmark-file-1><DL>"
        b'<DT><A HREF="https://example.com/shared">Shared Mirror</A>'
        b'<DT><A HREF="https://example.com/shared-filed">Shared Filed</A>'
        b"</DL>"
    )
    source_c = (
        b"<!DOCTYPE NETSCAPE-Bookmark-file-1><DL>"
        b'<DT><A HREF="https://example.com/shared-filed">Shared Filed Again</A>'
        b"</DL>"
    )
    for name, payload in (("a.html", source_a), ("b.html", source_b), ("c.html", source_c)):
        res = client.post(
            "/api/sources/import-html", files=[("files", (name, payload, "text/html"))]
        )
        assert res.status_code == 200 and res.json()["reports"][0]["ok"] is True

    all_dups = client.get("/api/resources", params={"duplicates_only": "true"}).json()
    stats = client.get("/api/stats").json()
    assert all_dups["total"] == stats["duplicates_cross_source"] == 2
    dup_urls = {row["url"] for row in all_dups["items"]}
    assert dup_urls == {"https://example.com/shared", "https://example.com/shared-filed"}

    # Put one duplicate into workspace and verify composition with in_workspace, q, and pagination.
    filed_id = next(
        row["id"] for row in all_dups["items"] if row["url"] == "https://example.com/shared-filed"
    )
    assert (
        client.post(
            "/api/workspace/items", json={"resource_id": filed_id, "folder_id": 0}
        ).status_code
        == 201
    )

    unfiled_dups = client.get(
        "/api/resources", params={"duplicates_only": "true", "in_workspace": "false"}
    ).json()
    assert unfiled_dups["total"] == 1
    assert [row["url"] for row in unfiled_dups["items"]] == ["https://example.com/shared"]

    searched_dups = client.get(
        "/api/resources", params={"duplicates_only": "true", "q": "Filed", "limit": 1, "offset": 0}
    ).json()
    assert searched_dups["total"] == 1
    assert [row["url"] for row in searched_dups["items"]] == ["https://example.com/shared-filed"]


def _collect_titles(node: Any, out: list[str]) -> None:
    """Everything bookmark-like under ``node``, for comparing an export with its source."""
    if hasattr(node, "url"):
        out.append(node.title)
        return
    for child in node.children:
        _collect_titles(child, out)


def _addresses(content: bytes) -> list[str]:
    """Every bookmark address in a Netscape document, in document order."""
    found: list[str] = []

    def walk(node: Any) -> None:
        if hasattr(node, "url"):
            found.append(node.url)
            return
        for child in node.children:
            walk(child)

    for root in html_parser.parse_bookmark_html(content).roots:
        walk(root)
    return found
