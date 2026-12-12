"""History endpoints (design §6.1, §5.4): the log of writes and undoing the newest of them."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from tests.app_helpers import running_client


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with running_client(tmp_path) as test_client:
        yield test_client


def detail(response: Response) -> dict[str, Any]:
    return response.json()["detail"]


def make_folder(client: TestClient, name: str) -> int:
    response = client.post("/api/workspace/folders", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_a_fresh_database_has_no_history(client: TestClient) -> None:
    page = client.get("/api/history").json()
    assert page == {"items": [], "undo_top_id": None}


def test_writes_are_listed_newest_first_with_one_undo_candidate(client: TestClient) -> None:
    first = make_folder(client, "一")
    make_folder(client, "二")
    client.patch(f"/api/workspace/folders/{first}", json={"name": "一号"})

    page = client.get("/api/history").json()
    assert [entry["action"] for entry in page["items"]] == [
        "ws_folder.rename",
        "ws_folder.create",
        "ws_folder.create",
    ]
    assert all(entry["undoable"] for entry in page["items"])
    assert page["undo_top_id"] == page["items"][0]["id"]
    assert page["items"][0]["label"] and page["items"][0]["undone_at"] is None


def test_undoing_the_newest_step_turns_it_and_only_it_off_the_stack(client: TestClient) -> None:
    folder = make_folder(client, "开发")
    client.patch(f"/api/workspace/folders/{folder}", json={"name": "研发"})
    top = client.get("/api/history").json()["items"][0]["id"]

    undone = client.post(f"/api/history/{top}/undo")
    assert undone.status_code == 200
    body = undone.json()
    assert (body["ok"], body["undone_action"]) == (True, "ws_folder.rename")

    page = client.get("/api/history").json()
    renamed = next(entry for entry in page["items"] if entry["id"] == top)
    assert renamed["undone_at"] is not None and renamed["undoable"] is False
    assert page["undo_top_id"] == page["items"][1]["id"]
    assert client.get("/api/workspace/tree").json()[0]["name"] == "开发"


def test_only_the_top_and_only_a_known_entry_can_be_undone(client: TestClient) -> None:
    make_folder(client, "一")
    make_folder(client, "二")
    entries = client.get("/api/history").json()["items"]
    older, newer = entries[1]["id"], entries[0]["id"]

    skipped = client.post(f"/api/history/{older}/undo")
    assert (skipped.status_code, detail(skipped)["code"]) == (409, "undo_not_top")

    client.post(f"/api/history/{newer}/undo")
    twice = client.post(f"/api/history/{newer}/undo")
    assert (twice.status_code, detail(twice)["code"]) == (409, "undo_unavailable")

    missing = client.post("/api/history/9999/undo")
    assert (missing.status_code, detail(missing)["code"]) == (404, "audit_not_found")


def test_an_import_is_recorded_and_its_undo_removes_the_source(
    client: TestClient, fixture_bytes
) -> None:
    files = [("files", ("chrome_export.html", fixture_bytes("chrome_export.html"), "text/html"))]
    imported = client.post("/api/sources/import-html", files=files)
    assert imported.status_code == 200
    source_id = imported.json()["reports"][0]["source_id"]

    page = client.get("/api/history").json()
    assert page["items"][0]["action"] == "source.import"
    assert page["undo_top_id"] == page["items"][0]["id"]

    undone = client.post(f"/api/history/{page['items'][0]['id']}/undo")
    assert undone.status_code == 200
    assert client.get("/api/sources").json() == []
    assert client.get("/api/resources").json()["total"] == 0
    assert source_id >= 1


def test_a_removed_source_cannot_have_its_import_undone(client: TestClient, fixture_bytes) -> None:
    files = [("files", ("chrome_export.html", fixture_bytes("chrome_export.html"), "text/html"))]
    imported = client.post("/api/sources/import-html", files=files)
    source_id = imported.json()["reports"][0]["source_id"]
    client.delete(f"/api/sources/{source_id}")
    # Removing a source clears the undo stack, so the import is no longer a candidate at all.
    page = client.get("/api/history").json()
    assert page["undo_top_id"] is None
    assert all(not entry["undoable"] for entry in page["items"])
