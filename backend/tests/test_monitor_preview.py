"""Real REST + SafeFetcher, with DNS and transport replaced by local fixtures only."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.services.web.allowlist import active_db_allowlist
from app.services.web.fetcher import FetchError, PinnedRequest, RawResponse, SafeFetcher
from tests.app_helpers import BASE_URL, build_test_app

URL = "https://example.com/news"
API = "/api/insights/monitors/preview"
HTML = b"<title>News</title><main><p id='tag'>Release 4</p><a href='/next'>Next</a></main>"


@pytest.fixture
def preview(tmp_path: Path):
    app = build_test_app(tmp_path, insights_enabled=True, monitor_scheduler_enabled=False)
    db = app.state.db
    calls: list[PinnedRequest] = []
    queue: list[RawResponse | FetchError] = []
    ips = ["93.184.216.34"]

    def transport(request: PinnedRequest) -> RawResponse:
        calls.append(request)
        response = queue.pop(0)
        if isinstance(response, FetchError):
            raise response
        return response

    app.state.fetcher = SafeFetcher(
        extra_allowlist_provider=lambda: active_db_allowlist(db),
        resolver=lambda *_: ips,
        transport=transport,
    )
    with TestClient(app, base_url=BASE_URL) as client:
        yield client, calls, queue, ips


def snapshot(client: TestClient) -> list[str]:
    with client.app.state.db.read_snapshot() as conn:
        return list(conn.iterdump())


def grant(client: TestClient) -> int:
    response = client.post("/api/insights/allowlist", json={"url": URL})
    assert response.status_code == 200
    return response.json()["entry"]["id"]


@pytest.mark.parametrize(
    ("mode", "fields", "response", "sample", "matched"),
    [
        (
            "links",
            {"keyword": "NEXT"},
            RawResponse(200, {"Content-Type": "text/html"}, HTML),
            "Next",
            True,
        ),
        (
            "keyword",
            {"keyword": "release"},
            RawResponse(200, {"Content-Type": "text/html"}, HTML),
            "Release 4",
            True,
        ),
        (
            "keyword",
            {"keyword": "none"},
            RawResponse(200, {"Content-Type": "text/html"}, HTML),
            "",
            False,
        ),
        (
            "selector",
            {"config": {"selector": "main > #tag"}},
            RawResponse(200, {"Content-Type": "text/html"}, HTML),
            "Release 4",
            True,
        ),
        (
            "selector",
            {"config": {"selector": ".absent"}},
            RawResponse(200, {"Content-Type": "text/html"}, HTML),
            "",
            False,
        ),
        (
            "page_text",
            {},
            RawResponse(200, {"Content-Type": "text/html"}, b"x" * 1200),
            "x" * 499 + "…",
            True,
        ),
        (
            "json_api",
            {"config": {"json_path": "items[0].v"}},
            RawResponse(200, {"Content-Type": "application/json"}, b'{"items":[{"v":false}]}'),
            "false",
            True,
        ),
        (
            "json_api",
            {"config": {"json_path": "v"}},
            RawResponse(200, {"Content-Type": "application/json"}, b'{"v":"  "}'),
            "",
            True,
        ),
        ("availability", {"config": {"expected_status": 404}}, RawResponse(404, {}), "", True),
        ("availability", {}, RawResponse(503, {}), "", False),
        (
            "rss",
            {"keyword": "notes"},
            RawResponse(
                200,
                {"Content-Type": "application/rss+xml"},
                b"<rss><channel><item><title>Update</title><description>Notes</description>"
                b"<link>https://example.com/new</link></item></channel></rss>",
            ),
            "Update",
            True,
        ),
    ],
)
def test_preview_modes_without_writes(preview, mode, fields, response, sample, matched):
    client, calls, queue, _ = preview
    grant(client)
    before = snapshot(client)
    queue.append(response)
    result = client.post(API, json={"mode": mode, "url": URL, **fields})
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "no-store"
    assert result.json()["http_status"] == response.status_code
    assert result.json()["matched"] is matched
    assert result.json()["sample"] == sample
    assert [call.url for call in calls] == [URL]
    assert snapshot(client) == before


def test_preview_never_grants_and_honors_revocation_and_redirects(preview):
    client, calls, queue, ips = preview
    body = {"url": URL}
    before = snapshot(client)
    assert client.post(API, json=body).status_code == 403
    assert client.post(API, json={**body, "authorize_url": True}).status_code == 422
    assert snapshot(client) == before

    entry = grant(client)
    before = snapshot(client)
    ips.append("127.0.0.1")
    blocked = client.post(API, json=body)
    assert blocked.json()["detail"]["code"] == "blocked_address"
    ips.pop()
    assert not calls
    queue.append(RawResponse(302, {"Location": "/private"}))
    assert client.post(API, json=body).status_code == 403
    assert snapshot(client) == before
    assert client.patch(f"/api/insights/allowlist/{entry}", json={"enabled": False}).is_success
    assert client.post(API, json=body).status_code == 403
    assert [call.url for call in calls] == [URL]


def test_preview_existing_resource_failure_and_success_preserve_task(preview):
    client, calls, queue, _ = preview
    created = client.post("/api/insights/monitors", json={"url": URL, "authorize_url": True})
    body = {"resource_id": created.json()["task"]["resource_id"], "mode": "json_api", "url": URL}
    before = snapshot(client)
    stale = client.post(API, json={**body, "url": URL + "/old"})
    assert stale.status_code == 409 and not calls
    queue.extend(
        [
            FetchError("timeout", "请求超时"),
            RawResponse(200, {"Content-Type": "application/json"}, b"{}"),
            RawResponse(200, {"Content-Type": "application/json"}, b'{"v":123}'),
        ]
    )
    assert client.post(API, json=body).status_code == 502
    body["config"] = {"json_path": "v"}
    missing = client.post(API, json=body)
    assert missing.status_code == 422
    assert missing.json()["detail"]["code"] == "json_path_not_found"
    assert client.post(API, json=body).json()["sample"] == "123"
    assert [call.url for call in calls] == [URL] * 3
    assert snapshot(client) == before


def test_creation_rejects_stale_bookmark_before_task_or_grant(preview):
    client, calls, _, _ = preview
    created = client.post("/api/insights/monitors", json={"url": URL})
    resource = created.json()["task"]["resource_id"]
    before = snapshot(client)
    response = client.post(
        "/api/insights/monitors",
        json={"resource_id": resource, "url": URL + "/old", "authorize_url": True, "name": "new"},
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "resource_url_changed"
    assert not calls
    assert snapshot(client) == before
    assert not active_db_allowlist(client.app.state.db)
    saved = client.post(
        "/api/insights/monitors", json={"resource_id": resource, "url": URL, "authorize_url": True}
    )
    assert saved.is_success
    assert active_db_allowlist(client.app.state.db) == {URL}


def test_preview_invalid_inputs_do_not_fetch(preview):
    client, calls, _, _ = preview
    grant(client)
    before = snapshot(client)
    for fields in [
        {"url": URL + "?secret=x"},
        {"url": URL, "mode": "keyword"},
        {"url": URL, "mode": "selector"},
        {"url": URL, "mode": "json_api", "config": {"json_path": "items..v"}},
    ]:
        assert client.post(API, json=fields).status_code == 400
    assert client.post(API, json={"resource_id": 123, "url": URL}).status_code == 404
    assert client.post(API, json={"resource_id": 123}).status_code == 422
    assert not calls
    assert snapshot(client) == before


def test_preview_disabled_on_v3(tmp_path: Path):
    app = build_test_app(tmp_path, insights_enabled=False)
    with TestClient(app, base_url=BASE_URL) as client:
        assert client.post(API, json={"url": URL}).status_code == 409
