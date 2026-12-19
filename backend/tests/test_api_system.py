"""System endpoints (design §6.1) and the request guard around the whole application."""

import asyncio
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response
from starlette.datastructures import Headers
from starlette.routing import Route

from app import __version__
from app.main import BODY_SLACK_BYTES, guard_problem
from app.settings import Settings
from tests.app_helpers import BASE_URL, build_test_app, running_client

FOREIGN_ORIGIN = "http://evil.example"
SCAN = "/api/sources/scan"
NO_TARGETS = {"targets": []}
"""A write that is accepted and changes nothing, to see a write request through."""
MB = 1024 * 1024
ISO_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
BACKUP_NAME = re.compile(r"bookmarkflow-\d{8}-\d{6}-[a-z-]+\.db\Z")


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    """A client of a started application over an empty database."""
    with running_client(tmp_path) as test_client:
        yield test_client


def detail(response: Response) -> dict[str, Any]:
    return response.json()["detail"]


# ------------------------------------------------------------------ health and backups


def test_health_answers_the_version_and_needs_no_database(tmp_path: Path) -> None:
    app = build_test_app(tmp_path)
    response = TestClient(app, base_url=BASE_URL).get("/api/health")  # never started: no schema
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__, "schema_version": 3}
    assert not app.state.db.path.exists()


def test_health_reports_v4_before_and_after_startup(tmp_path: Path) -> None:
    app = build_test_app(tmp_path, insights_enabled=True)
    expected = {"status": "ok", "version": __version__, "schema_version": 4}
    response = TestClient(app, base_url=BASE_URL).get("/api/health")
    assert response.status_code == 200
    assert response.json() == expected
    assert not app.state.db.path.exists()

    with TestClient(app, base_url=BASE_URL) as client:
        assert app.state.db.path.exists()
        response = client.get("/api/health")
        assert response.status_code == 200
        assert response.json() == expected
        assert client.get("/api/insights/status").json()["schema_version"] == 4


def test_backups_are_listed_newest_first_with_size_and_time(
    client: TestClient, fixture_bytes
) -> None:
    assert client.get("/api/backups").json() == []
    upload = [("files", ("chrome_export.html", fixture_bytes("chrome_export.html"), "text/html"))]
    for _ in range(2):  # the second import replaces the first, after backing the database up
        assert client.post("/api/sources/import-html", files=upload).status_code == 200
    assert client.delete("/api/sources/1").status_code == 200  # backs up once more

    response = client.get("/api/backups")
    assert response.status_code == 200
    backups = response.json()
    names = [backup["filename"] for backup in backups]
    tags = [name.split("-", 3)[3] for name in names]  # after "bookmarkflow-<date>-<time>-"
    assert tags == ["before-remove-source.db", "before-reimport.db"]
    assert all(BACKUP_NAME.match(name) for name in names)
    for backup in backups:
        assert set(backup) == {"filename", "size_bytes", "created_at"}
        assert backup["size_bytes"] > 0
        assert ISO_TIME.match(backup["created_at"])
    assert backups[0]["created_at"] > backups[1]["created_at"]


# ---------------------------------------------------------------------- host guard

LOCAL_HOSTS = ["localhost", "localhost:8000", "LOCALHOST:8000", "127.0.0.1", "127.0.0.1:8000"]
FOREIGN_HOSTS = [
    "evil.example",
    "evil.example:8000",
    "localhost.evil.example",
    "127.0.0.1.evil.example",
    "localhost:evil",
    "localhost:",
    "0.0.0.0",
    "127.0.0.2",
]


def refusal(
    method: str, headers: Headers, settings: Settings | None = None
) -> tuple[int, str] | None:
    """Status and code the guard answers, or ``None`` when it lets the request pass."""
    problem = guard_problem(method, headers, settings if settings is not None else Settings())
    return None if problem is None else (problem.status_code, problem.code)


@pytest.mark.parametrize("host", LOCAL_HOSTS)
def test_this_machine_is_the_allowed_host(host: str) -> None:
    assert refusal("GET", Headers({"host": host})) is None
    assert refusal("GET", Headers({"host": host.upper()})) is None


@pytest.mark.parametrize("host", FOREIGN_HOSTS)
def test_any_other_host_is_refused(host: str) -> None:
    assert refusal("GET", Headers({"host": host})) == (403, "invalid_host")


def test_an_ipv6_loopback_address_is_local() -> None:
    for host in ("[::1]", "[::1]:8000", "::1"):
        assert refusal("GET", Headers({"host": host})) is None, host
    assert refusal("GET", Headers({"host": "[::1].evil.example"})) == (403, "invalid_host")


def test_a_request_without_a_host_header_is_refused(tmp_path: Path) -> None:
    assert refusal("GET", Headers({})) == (400, "missing_host")
    status, body = call_without_headers(build_test_app(tmp_path))
    assert status == 400
    assert json.loads(body) == {"detail": {"code": "missing_host", "message": "请求缺少 Host 头"}}


def test_the_host_guard_runs_before_any_endpoint(tmp_path: Path) -> None:
    app = build_test_app(tmp_path)
    client = TestClient(app, base_url=BASE_URL)
    response = client.get("/api/health", headers={"host": "evil.example"})
    assert response.status_code == 403  # answered by the guard: the application was never started
    assert detail(response)["code"] == "invalid_host"


def test_the_guard_covers_the_mcp_endpoint_too(client: TestClient) -> None:
    response = client.post("/agent/mcp", headers={"host": "evil.example"})
    assert response.status_code == 403
    assert detail(response)["code"] == "invalid_host"
    response = client.post("/agent/mcp", headers={"origin": FOREIGN_ORIGIN})
    assert response.status_code == 403
    assert detail(response)["code"] == "invalid_origin"


def call_without_headers(app: FastAPI) -> tuple[int, bytes]:
    """Send one GET through ``app`` with no header at all, as old HTTP/1.0 clients do."""
    messages: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        messages.append(message)

    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/health",
        "raw_path": b"/api/health",
        "root_path": "",
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8000),
    }
    asyncio.run(app(scope, receive, send))
    start = next(message for message in messages if message["type"] == "http.response.start")
    body = b"".join(
        message.get("body", b"") for message in messages if message["type"] == "http.response.body"
    )
    return start["status"], body


# -------------------------------------------------------------------- origin guard

SAME_ORIGINS = ["http://127.0.0.1:8000", "http://localhost:5173", "http://127.0.0.1:5173"]
FOREIGN_ORIGINS = ["http://evil.example", "https://127.0.0.1:8000", "null"]


@pytest.mark.parametrize("origin", SAME_ORIGINS)
def test_a_write_from_the_same_or_the_development_origin_passes(
    client: TestClient, origin: str
) -> None:
    response = client.post(SCAN, json=NO_TARGETS, headers={"origin": origin})
    assert response.status_code == 200
    assert response.json() == {"reports": []}


@pytest.mark.parametrize("origin", FOREIGN_ORIGINS)
def test_a_write_from_another_origin_is_refused(client: TestClient, origin: str) -> None:
    response = client.post(SCAN, json=NO_TARGETS, headers={"origin": origin})
    assert response.status_code == 403
    assert detail(response)["code"] == "invalid_origin"


def test_a_write_without_an_origin_passes(client: TestClient) -> None:
    response = client.post(SCAN, json=NO_TARGETS)
    assert response.status_code == 200


@pytest.mark.parametrize("method", ["post", "patch", "put", "delete"])
def test_every_writing_method_is_guarded(client: TestClient, method: str) -> None:
    response = getattr(client, method)(SCAN, headers={"origin": FOREIGN_ORIGIN})
    assert response.status_code == 403
    assert detail(response)["code"] == "invalid_origin"


def test_reads_may_come_from_any_origin_but_are_not_readable_from_there(
    client: TestClient,
) -> None:
    response = client.get("/api/sources", headers={"origin": FOREIGN_ORIGIN})
    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers


# ------------------------------------------------------------------- body size limit


def test_a_body_over_the_upload_limit_is_refused_before_it_is_read() -> None:
    settings = Settings(max_upload_mb=1)
    edge = 1 * MB + BODY_SLACK_BYTES

    def answer(content_length: int) -> tuple[int, str] | None:
        headers = Headers({"host": "127.0.0.1", "content-length": str(content_length)})
        return refusal("POST", headers, settings)

    assert answer(edge) is None
    assert answer(edge + 1) == (413, "payload_too_large")


# ----------------------------------------------------------------------- error shape


def test_an_invalid_path_parameter_names_the_field_in_chinese(client: TestClient) -> None:
    response = client.get("/api/sources/0/tree")
    assert response.status_code == 422
    assert detail(response) == {
        "code": "validation_error",
        "message": "请求参数不合法：路径参数 source_id 不能小于 1",
    }


def test_an_invalid_body_names_the_field_and_its_place(client: TestClient) -> None:
    response = client.post(SCAN, json={"targets": [{"kind": "chrome"}]})
    assert response.status_code == 422
    assert detail(response) == {
        "code": "validation_error",
        "message": "请求参数不合法：请求体.targets[0].profile 缺少必填项",
    }
    response = client.post(SCAN, json={"targets": "chrome/Default"})
    assert "请求体.targets 必须是列表" in detail(response)["message"]
    response = client.post(SCAN, content=b"{not json", headers={"content-type": "application/json"})
    assert detail(response)["message"] == "请求参数不合法：请求体 不是合法的 JSON"


def test_an_unknown_api_address_is_404_json(client: TestClient) -> None:
    response = client.get("/api/xyz")
    assert response.status_code == 404
    assert detail(response)["code"] == "not_found"


def test_an_unsupported_method_keeps_its_allow_header(client: TestClient) -> None:
    response = client.post("/api/sources")
    assert response.status_code == 405
    assert detail(response)["code"] == "method_not_allowed"
    assert "GET" in response.headers["allow"]


def test_a_business_error_keeps_its_own_code_and_message(client: TestClient) -> None:
    response = client.get("/api/sources/99/tree")
    assert response.status_code == 404
    assert detail(response) == {"code": "source_not_found", "message": "来源不存在（id = 99）"}


def test_an_unexpected_failure_is_json_too_and_hides_its_detail(tmp_path: Path) -> None:
    app = build_test_app(tmp_path)

    async def broken() -> None:
        raise RuntimeError("a private detail of the failure")

    # Before the catch-all routes of /api, which would otherwise answer 404 for this address.
    app.router.routes.insert(0, Route("/api/broken", broken, methods=["GET"]))
    # The failure is raised again after the response was sent, as a server logs it.
    with TestClient(app, base_url=BASE_URL, raise_server_exceptions=False) as client:
        response = client.get("/api/broken")
    assert response.status_code == 500
    assert detail(response) == {
        "code": "internal_error",
        "message": "服务器内部错误，详情见后台日志",
    }
    assert "private detail" not in response.text
