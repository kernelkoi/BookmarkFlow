"""Request models of ``app.schemas`` that no route of task B2a binds yet.

They are the contract task B2b binds its routes to: omitted versus null, and the aliases of the
list queries. The routes below exist only to see how FastAPI fills the models.
"""

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.main import validation_error_handler
from app.schemas import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    CopySourceIn,
    CreateResourceIn,
    FolderQuery,
    ItemRowOut,
    LimitQuery,
    OffsetQuery,
    Page,
    ResourceDetailOut,
    UpdateFolderIn,
    UpdateResourceIn,
)

ITEM = {
    "item_id": 3,
    "folder_id": 0,
    "resource_id": 7,
    "url": "https://example.org/docs",
    "title": "Docs",
    "original_title": "Docs",
    "display_title": "Docs",
    "added_at": None,
    "position": 0,
    "other_source_count": 0,
    "workspace_folder_count": 1,
}


@pytest.fixture
def probe() -> Iterator[TestClient]:
    """A client of an application whose two routes only report what became of the request."""
    app = FastAPI()
    app.add_exception_handler(RequestValidationError, validation_error_handler)

    @app.post("/patch")
    def patch(body: UpdateFolderIn) -> dict[str, Any]:
        return body.changes()

    @app.get("/items")
    def items(
        folder: FolderQuery = None, limit: LimitQuery = DEFAULT_PAGE_SIZE, offset: OffsetQuery = 0
    ) -> dict[str, Any]:
        return {"folder": folder, "limit": limit, "offset": offset}

    with TestClient(app) as client:
        yield client


def problem(response) -> dict[str, Any]:
    return response.json()["detail"]


# ------------------------------------------------------------------ PATCH bodies


def test_an_absent_patch_field_is_left_alone(probe: TestClient) -> None:
    assert probe.post("/patch", json={}).json() == {}
    response = probe.post("/patch", json={"name": "工作", "position": 2})
    assert response.json() == {"name": "工作", "position": 2}


@pytest.mark.parametrize(
    "body, named",
    [
        ({"name": None}, "name"),
        ({"name": "工作", "parent_id": None}, "parent_id"),
        ({"name": None, "position": None}, "name, position"),
    ],
)
def test_an_explicit_null_in_a_patch_is_refused_and_named(
    probe: TestClient, body: dict[str, Any], named: str
) -> None:
    response = probe.post("/patch", json=body)
    assert response.status_code == 422
    assert problem(response) == {
        "code": "validation_error",
        "message": f"请求参数不合法：请求体 这些字段不能显式传 null（不想修改就不要传）：{named}",
    }


def test_the_patch_bases_agree_on_null() -> None:
    with pytest.raises(ValidationError):
        UpdateResourceIn.model_validate({"title": None})
    assert UpdateResourceIn.model_validate({"url": "https://example.org"}).changes() == {
        "url": "https://example.org"
    }
    with pytest.raises(ValidationError):
        UpdateFolderIn.model_validate({"parent_id": None})


# --------------------------------------------------------------------- list queries


def test_list_queries_default_and_translate_root(probe: TestClient) -> None:
    assert probe.get("/items").json() == {"folder": None, "limit": DEFAULT_PAGE_SIZE, "offset": 0}
    assert probe.get("/items", params={"folder": "root"}).json()["folder"] == 0
    assert probe.get("/items", params={"folder": "ROOT"}).json()["folder"] == 0
    assert probe.get("/items", params={"folder": "12", "limit": 500, "offset": "40"}).json() == {
        "folder": 12,
        "limit": MAX_PAGE_SIZE,
        "offset": 40,
    }


@pytest.mark.parametrize(
    "query, expected",
    [
        ({"limit": "0"}, "查询参数 limit 不能小于 1"),
        ({"limit": str(MAX_PAGE_SIZE + 1)}, f"查询参数 limit 不能大于 {MAX_PAGE_SIZE}"),
        ({"limit": "many"}, "查询参数 limit 必须是整数"),
        ({"offset": "-1"}, "查询参数 offset 不能小于 0"),
        ({"folder": "rooted"}, "查询参数 folder 必须是整数"),
    ],
)
def test_an_impossible_list_query_is_refused_and_named(
    probe: TestClient, query: dict[str, str], expected: str
) -> None:
    response = probe.get("/items", params=query)
    assert response.status_code == 422
    assert problem(response)["message"] == f"请求参数不合法：{expected}"


# ------------------------------------------------------- folders that may be absent


def test_a_new_resource_tells_an_absent_folder_from_a_null_and_from_the_root() -> None:
    with pytest.raises(ValidationError):
        CreateResourceIn.model_validate({})
    url = {"url": "https://example.org"}
    absent = CreateResourceIn.model_validate(url)
    explicit = CreateResourceIn.model_validate({**url, "folder_id": None})
    root = CreateResourceIn.model_validate({**url, "folder_id": 0})

    assert (absent.folder_id, explicit.folder_id, root.folder_id) == (None, None, 0)
    assert absent.title == ""
    assert "folder_id" not in absent.model_fields_set
    assert "folder_id" in explicit.model_fields_set
    assert "folder_id" in root.model_fields_set


def test_a_copy_from_a_source_must_name_its_folder_even_to_mean_all_of_it() -> None:
    with pytest.raises(ValidationError):
        CopySourceIn.model_validate({"source_id": 1})
    whole = CopySourceIn.model_validate({"source_id": 1, "source_folder_id": None})
    root = CopySourceIn.model_validate({"source_id": 1, "source_folder_id": 0})

    assert whole.source_folder_id is None
    assert root.source_folder_id == 0
    assert whole.target_folder_id == 0
    assert "source_folder_id" in whole.model_fields_set


# ------------------------------------------------------------------ output models


def test_output_models_read_service_objects_and_turn_flags_into_booleans() -> None:
    page: Page[ItemRowOut] = Page[ItemRowOut].model_validate(
        SimpleNamespace(total=1, items=[SimpleNamespace(**ITEM)], limit=50, offset=0)
    )
    assert page.total == 1
    assert page.items[0].display_title == "Docs"
    assert page.items[0].added_at is None
    assert '"display_title":"Docs"' in page.model_dump_json()

    detail = ResourceDetailOut.model_validate(
        SimpleNamespace(
            id=7,
            url="https://example.org/docs",
            title="Docs",
            title_locked=1,  # an integer in the database and in the service layer
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-02T03:04:05Z",
            in_workspace=False,
        )
    )
    assert detail.title_locked is True
    assert detail.model_dump() == {
        "id": 7,
        "url": "https://example.org/docs",
        "title": "Docs",
        "title_locked": True,
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-02T03:04:05Z",
        "in_workspace": False,
        "occurrences": [],
        "workspace_folder_ids": [],
    }
