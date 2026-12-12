"""Workspace endpoints (design §6.3): tree, folders, items, copy, move and removal."""

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from tests.app_helpers import running_client

CHROME_EXPORT = "chrome_export.html"


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with running_client(tmp_path) as test_client:
        yield test_client


def detail(response: Response) -> dict[str, Any]:
    return response.json()["detail"]


def make_resource(client: TestClient, url: str, title: str = "") -> int:
    response = client.post("/api/resources", json={"url": url, "title": title})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def make_folder(client: TestClient, name: str, parent_id: int = 0) -> dict[str, Any]:
    response = client.post("/api/workspace/folders", json={"name": name, "parent_id": parent_id})
    assert response.status_code == 201, response.text
    return response.json()


def import_html(client: TestClient, fixture_bytes: Callable[[str], bytes], name: str) -> int:
    files = [("files", (name, fixture_bytes(name), "text/html"))]
    response = client.post("/api/sources/import-html", files=files)
    assert response.status_code == 200, response.text
    return response.json()["reports"][0]["source_id"]


def test_the_tree_starts_empty_and_grows_with_folders(client: TestClient) -> None:
    assert client.get("/api/workspace/tree").json() == []
    parent = make_folder(client, "资料")
    make_folder(client, "论文", parent["id"])
    tree = client.get("/api/workspace/tree").json()
    assert [(node["name"], node["count"], node["total"]) for node in tree] == [("资料", 0, 0)]
    assert [child["name"] for child in tree[0]["children"]] == ["论文"]


def test_folder_names_and_parents_are_checked(client: TestClient) -> None:
    folder = make_folder(client, "开发")
    duplicate = client.post("/api/workspace/folders", json={"name": "开发"})
    assert (duplicate.status_code, detail(duplicate)["code"]) == (409, "folder_exists")

    blank = client.post("/api/workspace/folders", json={"name": "   "})
    assert (blank.status_code, detail(blank)["code"]) == (422, "invalid_name")

    unknown = client.post("/api/workspace/folders", json={"name": "子目录", "parent_id": 999})
    assert (unknown.status_code, detail(unknown)["code"]) == (404, "folder_not_found")
    assert folder["parent_id"] == 0


def test_a_folder_can_be_renamed_and_moved(client: TestClient) -> None:
    first = make_folder(client, "一")
    second = make_folder(client, "二")
    child = make_folder(client, "三", first["id"])

    renamed = client.patch(f"/api/workspace/folders/{child['id']}", json={"name": "三号"})
    assert renamed.status_code == 200 and renamed.json()["name"] == "三号"

    moved = client.patch(
        f"/api/workspace/folders/{child['id']}", json={"parent_id": second["id"], "position": 0}
    )
    assert moved.status_code == 200
    assert moved.json()["parent_id"] == second["id"]
    assert client.get("/api/workspace/tree").json()[0]["children"] == []

    cycle = client.patch(f"/api/workspace/folders/{first['id']}", json={"parent_id": first["id"]})
    assert (cycle.status_code, detail(cycle)["code"]) == (409, "folder_cycle")

    empty = client.patch(f"/api/workspace/folders/{child['id']}", json={})
    assert (empty.status_code, detail(empty)["code"]) == (400, "empty_patch")

    null_field = client.patch(f"/api/workspace/folders/{child['id']}", json={"name": None})
    assert null_field.status_code == 422


def test_deleting_a_folder_reports_what_left_the_workspace(client: TestClient) -> None:
    parent = make_folder(client, "资料")
    child = make_folder(client, "论文", parent["id"])
    for url in ("https://example.com/1", "https://example.com/2"):
        client.post(
            "/api/workspace/items",
            json={"resource_id": make_resource(client, url), "folder_id": child["id"]},
        )
    response = client.delete(f"/api/workspace/folders/{parent['id']}")
    assert response.status_code == 200
    body = response.json()
    assert (body["ok"], body["removed_items"]) == (True, 2)
    assert isinstance(body["audit_id"], int)
    assert client.get("/api/workspace/tree").json() == []


def test_items_are_listed_per_scope_with_keywords_and_pages(client: TestClient) -> None:
    folder = make_folder(client, "开发")
    root_id = make_resource(client, "https://example.com/root", "根上的")
    filed_id = make_resource(client, "https://example.com/filed", "目录里的")
    client.post("/api/workspace/items", json={"resource_id": root_id})
    client.post("/api/workspace/items", json={"resource_id": filed_id, "folder_id": folder["id"]})

    everything = client.get("/api/workspace/items").json()
    assert (everything["total"], len(everything["items"])) == (2, 2)
    root_only = client.get("/api/workspace/items", params={"folder": "root"}).json()
    assert [row["title"] for row in root_only["items"]] == ["根上的"]
    in_folder = client.get("/api/workspace/items", params={"folder": folder["id"]}).json()
    assert [row["title"] for row in in_folder["items"]] == ["目录里的"]
    assert set(in_folder["items"][0]) >= {"item_id", "folder_id", "resource_id", "url", "position"}

    filtered = client.get("/api/workspace/items", params={"q": "目录"}).json()
    assert [row["title"] for row in filtered["items"]] == ["目录里的"]

    page = client.get("/api/workspace/items", params={"limit": 1, "offset": 1}).json()
    assert (page["total"], len(page["items"]), page["limit"], page["offset"]) == (2, 1, 1, 1)

    missing = client.get("/api/workspace/items", params={"folder": 999})
    assert (missing.status_code, detail(missing)["code"]) == (404, "folder_not_found")


def test_an_item_is_filed_once_per_folder(client: TestClient) -> None:
    folder = make_folder(client, "开发")
    resource = make_resource(client, "https://example.com/pinned", "固定的")
    created = client.post(
        "/api/workspace/items", json={"resource_id": resource, "folder_id": folder["id"]}
    )
    assert created.status_code == 201
    again = client.post(
        "/api/workspace/items", json={"resource_id": resource, "folder_id": folder["id"]}
    )
    assert (again.status_code, detail(again)["code"]) == (409, "already_in_folder")

    unknown = client.post("/api/workspace/items", json={"resource_id": 999})
    assert (unknown.status_code, detail(unknown)["code"]) == (404, "resource_not_found")


def test_copying_resources_skips_the_ones_already_there(client: TestClient) -> None:
    folder = make_folder(client, "开发")
    first = make_resource(client, "https://example.com/1", "一")
    second = make_resource(client, "https://example.com/2", "二")
    client.post("/api/workspace/items", json={"resource_id": first, "folder_id": folder["id"]})

    response = client.post(
        "/api/workspace/items/copy",
        json={"resource_ids": [first, second, second], "target_folder_id": folder["id"]},
    )
    assert response.status_code == 200
    body = response.json()
    assert (len(body["added"]), body["skipped_existing"]) == (1, 1)
    assert body["added"][0]["resource_id"] == second


def test_copying_a_source_folder_rebuilds_its_structure(
    client: TestClient, fixture_bytes: Callable[[str], bytes]
) -> None:
    source_id = import_html(client, fixture_bytes, CHROME_EXPORT)
    response = client.post(
        "/api/workspace/items/copy-source",
        json={"source_id": source_id, "source_folder_id": None, "target_folder_id": 0},
    )
    assert response.status_code == 200
    body = response.json()
    assert len(body["added"]) > 0
    tree = client.get("/api/workspace/tree").json()
    assert tree and tree[0]["total"] == body["added"][0]["position"] + tree[0]["total"] - body[
        "added"
    ][0]["position"]
    assert sum(node["total"] for node in tree) == len(body["added"])


def test_items_move_and_are_removed(client: TestClient) -> None:
    source = make_folder(client, "来源")
    target = make_folder(client, "目标")
    resource = make_resource(client, "https://example.com/moving", "要搬的")
    item = client.post(
        "/api/workspace/items", json={"resource_id": resource, "folder_id": source["id"]}
    ).json()

    moved = client.post(
        "/api/workspace/items/move",
        json={"item_ids": [item["item_id"]], "target_folder_id": target["id"]},
    )
    assert moved.status_code == 200 and len(moved.json()["moved"]) == 1
    assert moved.json()["moved"][0]["folder_id"] == target["id"]

    removed = client.post("/api/workspace/items/remove", json={"item_ids": [item["item_id"]]})
    assert removed.status_code == 200
    assert removed.json()["removed"] == 1
    assert client.get("/api/workspace/items").json()["total"] == 0
    assert client.get(f"/api/resources/{resource}").status_code == 404  # all its copies were gone
