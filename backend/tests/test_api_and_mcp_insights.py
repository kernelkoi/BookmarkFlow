"""Stage E integration tests for REST insights endpoints and competition-mode MCP tools."""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from pathlib import Path

import httpx
import uvicorn
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.main import create_app
from app.services.web.fetcher import PinnedRequest, RawResponse, SafeFetcher
from app.settings import Settings

URL = "https://example.com/changelog"
PUBLIC_IP = "93.184.216.34"

HTML_V1 = (
    b"<title>Changelog</title><main>"
    b"<p>BookmarkFlow local SQLite engine release notes.</p>"
    b"<a href='/changelog/v1'>v1.0 initial</a>"
    b"</main>"
)
HTML_V2 = (
    b"<title>Changelog</title><main>"
    b"<p>BookmarkFlow local SQLite engine release notes.</p>"
    b"<a href='/changelog/v2'>v2.0 security fix</a>"
    b"<a href='/changelog/v1'>v1.0 initial</a>"
    b"</main>"
)


def test_v3_default_mode_hides_mcp_insights_tools_and_blocks_rest_writes(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "v3", settings=Settings(insights_enabled=False))
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        status = client.get("/api/insights/status")
        assert status.status_code == 200
        assert status.json() == {"enabled": False, "schema_version": 3}
        # Must not expose allowlists or internal configuration.
        assert "allowed_fetch_urls" not in status.text

        blocked = client.get("/api/insights/health")
        assert blocked.status_code == 409
        assert blocked.json()["detail"]["code"] == "insights_disabled"

    # Legacy MCP tool set stays strictly the original 5 read-only tools.
    tools = asyncio.run(app.state.mcp.list_tools())
    assert {t.name for t in tools} == {
        "list_sources",
        "list_folders",
        "list_children",
        "search_bookmarks",
        "get_bookmark",
    }


def test_v4_rest_and_mcp_end_to_end_without_implicit_fetches(tmp_path: Path) -> None:
    settings = Settings(
        data_dir=tmp_path / "v4",
        insights_enabled=True,
        allowed_fetch_urls=(URL,),
    )
    app = create_app(settings=settings)
    responses = [
        RawResponse(200, {"Content-Type": "text/html"}, HTML_V1),
        RawResponse(200, {"Content-Type": "text/html"}, HTML_V1),
        RawResponse(200, {"Content-Type": "text/html"}, HTML_V2),
    ]
    fetch_calls = 0

    def transport(_req: PinnedRequest) -> RawResponse:
        nonlocal fetch_calls
        fetch_calls += 1
        return responses.pop(0)

    app.state.fetcher = SafeFetcher(
        allowed_urls=(URL,),
        resolver=lambda _h, _p: [PUBLIC_IP],
        transport=transport,
    )

    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        assert client.get("/api/insights/status").json() == {"enabled": True, "schema_version": 4}

        # 1. Create a bookmark resource via existing REST API.
        created = client.post("/api/resources", json={"url": URL, "title": "Changelog"})
        assert created.status_code == 201
        res_id = created.json()["id"]

        # 2. Explicit fetch -> page status & health.
        fetched = client.post(f"/api/insights/resources/{res_id}/fetch", json={"force": True})
        assert fetched.status_code == 200
        assert fetched.json()["status"]["health_state"] == "healthy"
        assert fetched.json()["status"]["snapshot"]["title"] == "Changelog"

        page_resp = client.get(f"/api/insights/resources/{res_id}/page")
        assert page_resp.status_code == 200
        assert page_resp.json()["page"]["health_state"] == "healthy"

        health_resp = client.get("/api/insights/health")
        assert health_resp.status_code == 200
        assert len(health_resp.json()["items"]) == 1

        # 3. Generate offline excerpt card.
        card_resp = client.post(f"/api/insights/resources/{res_id}/cards", json={})
        assert card_resp.status_code == 200
        assert card_resp.json()["card"]["is_offline_excerpt"] is True
        assert len(card_resp.json()["card"]["evidence"]) >= 1

        # 4. Content keyword search.
        search_resp = client.get("/api/insights/search", params={"q": "SQLite"})
        assert search_resp.status_code == 200
        assert search_resp.json()["total"] == 1
        assert "SQLite" in search_resp.json()["hits"][0]["snippet"]

        # 5. Monitor task: create -> run baseline -> run diff -> events -> pause/resume.
        mon_resp = client.post(
            "/api/insights/monitors",
            json={"resource_id": res_id, "keyword": "security", "interval_seconds": 120},
        )
        assert mon_resp.status_code == 200
        task_id = mon_resp.json()["task"]["id"]

        run1 = client.post(f"/api/insights/monitors/{task_id}/run")
        assert run1.status_code == 200
        assert run1.json()["baseline_initialized"] is True

        run2 = client.post(f"/api/insights/monitors/{task_id}/run")
        assert run2.status_code == 200
        assert len(run2.json()["added_events"]) == 1
        assert run2.json()["added_events"][0]["url"] == "https://example.com/changelog/v2"

        ev_resp = client.get("/api/insights/monitors/events", params={"task_id": task_id})
        assert ev_resp.status_code == 200
        assert len(ev_resp.json()["items"]) == 1

        paused = client.post(f"/api/insights/monitors/{task_id}/pause")
        assert paused.status_code == 200 and paused.json()["task"]["paused"] is True
        resumed = client.post(f"/api/insights/monitors/{task_id}/resume")
        assert resumed.status_code == 200 and resumed.json()["task"]["paused"] is False

        # Generate card for the newest V2 snapshot after monitor updated it.
        card_v2 = client.post(f"/api/insights/resources/{res_id}/cards", json={})
        assert card_v2.status_code == 200
        assert card_v2.json()["card"]["is_offline_excerpt"] is True

    # 6. Competition-mode MCP read-only tools: all 9 present, all readOnlyHint=True,
    #    and calling every new tool performs ZERO outbound fetches.
    calls_before_mcp = fetch_calls
    tools = asyncio.run(app.state.mcp.list_tools())
    names = {t.name for t in tools}
    assert {
        "list_sources",
        "list_folders",
        "list_children",
        "search_bookmarks",
        "get_bookmark",
        "get_page_snapshot",
        "get_knowledge_cards",
        "search_page_content",
        "list_monitor_updates",
    } == names
    for t in tools:
        assert t.annotations is not None and t.annotations.readOnlyHint is True

    async def _call_all() -> None:
        snap = await app.state.mcp.call_tool("get_page_snapshot", {"resource_id": res_id})
        assert "Changelog" in str(snap)
        cards_out = await app.state.mcp.call_tool("get_knowledge_cards", {"resource_id": res_id})
        assert "离线摘录" in str(cards_out)
        search_out = await app.state.mcp.call_tool("search_page_content", {"query": "SQLite"})
        assert "SQLite" in str(search_out)
        mon_out = await app.state.mcp.call_tool("list_monitor_updates", {"task_id": task_id})
        assert "v2.0 security fix" in str(mon_out)

    asyncio.run(_call_all())
    assert fetch_calls == calls_before_mcp  # Strictly read-only, no implicit fetches.


def test_official_mcp_client_over_streamable_http_in_v4_mode(tmp_path: Path) -> None:
    """End-to-end verification over a real loopback uvicorn server with the official MCP client."""
    settings = Settings(
        data_dir=tmp_path / "v4-e2e",
        insights_enabled=True,
        allowed_fetch_urls=(URL,),
    )
    app = create_app(settings=settings)
    responses = [
        RawResponse(200, {"Content-Type": "text/html"}, HTML_V1),
        RawResponse(200, {"Content-Type": "text/html"}, HTML_V2),
    ]
    fetch_calls = 0

    def transport(_req: PinnedRequest) -> RawResponse:
        nonlocal fetch_calls
        fetch_calls += 1
        return responses.pop(0)

    app.state.fetcher = SafeFetcher(
        allowed_urls=(URL,),
        resolver=lambda _h, _p: [PUBLIC_IP],
        transport=transport,
    )

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    host, port = sock.getsockname()
    origin = f"http://{host}:{port}"
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started

        with httpx.Client(base_url=origin, timeout=10.0) as client:
            res_id = client.post("/api/resources", json={"url": URL, "title": "Changelog"}).json()[
                "id"
            ]
            task_id = client.post(
                "/api/insights/monitors",
                json={"resource_id": res_id, "keyword": "security", "interval_seconds": 120},
            ).json()["task"]["id"]
            assert client.post(f"/api/insights/monitors/{task_id}/run").status_code == 200
            assert client.post(f"/api/insights/monitors/{task_id}/run").status_code == 200
            card_res = client.post(f"/api/insights/resources/{res_id}/cards", json={})
            assert card_res.status_code == 200

        calls_before_mcp = fetch_calls

        async def _verify_mcp_session() -> None:
            async with streamable_http_client(f"{origin}/agent/mcp") as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    names = {t.name for t in listed.tools}
                    assert len(names) == 9
                    assert {
                        "get_page_snapshot",
                        "get_knowledge_cards",
                        "search_page_content",
                        "list_monitor_updates",
                    } <= names

                    snap = await session.call_tool("get_page_snapshot", {"resource_id": res_id})
                    assert "Changelog" in str(snap)
                    cards_out = await session.call_tool(
                        "get_knowledge_cards", {"resource_id": res_id}
                    )
                    assert "离线摘录" in str(cards_out)
                    search_out = await session.call_tool(
                        "search_page_content", {"query": "SQLite"}
                    )
                    assert "SQLite" in str(search_out)
                    mon_out = await session.call_tool(
                        "list_monitor_updates", {"task_id": task_id}
                    )
                    assert "v2.0 security fix" in str(mon_out)

        asyncio.run(_verify_mcp_session())
        assert fetch_calls == calls_before_mcp
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive()
