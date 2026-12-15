"""The MCP server, reached over a real HTTP server the way an Agent's client reaches it."""

import asyncio
import json
import logging
import re
import socket
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from anyio import BrokenResourceError, ClosedResourceError
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client

from app.mcp.server import STREAM_LOG, StreamCloseFilter
from tests.app_helpers import build_test_app

TOOL_NAMES = {
    "list_sources",
    "list_folders",
    "search_bookmarks",
    "get_bookmark",
    "list_children",
}
# The four tools that existed before the ordered-node layer: parameters and result shape.
LEGACY_CONTRACTS = {
    "list_sources": (set(), set(), {"result"}),
    "list_folders": ({"source_id", "limit", "offset"}, set(), {"result"}),
    "search_bookmarks": ({"query", "limit"}, {"query"}, {"result"}),
    "get_bookmark": ({"url_or_id"}, {"url_or_id"}, set()),
}
SOURCE_KEYS = {"id", "kind", "name", "item_count", "imported_at"}
FOLDER_KEYS = {"id", "name", "path", "bookmark_count", "source_id", "source_name"}
BOOKMARK_KEYS = {"id", "title", "url", "sources", "folders", "in_workspace", "added_at"}
CHROME_DEFAULT = "chrome_default.json"
CHROME_EXPORT = "chrome_export.html"
FIREFOX_EXPORT = "firefox_export.html"
LOCAL_STATE = "local_state.json"
ISO_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")


@pytest.fixture
def origin(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> Iterator[str]:
    """Where a server over a database in ``tmp_path`` listens, in a thread of this process.

    When the server has stopped, no session's end may be left in the log as an error.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    host, port = sock.getsockname()
    server = uvicorn.Server(uvicorn.Config(build_test_app(tmp_path), log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert server.started, "the server did not start"
    with caplog.at_level(logging.WARNING, logger="mcp"):
        yield f"http://{host}:{port}"
    server.should_exit = True
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert "standalone SSE writer" not in caplog.text


def in_session[T](
    origin: str, steps: Callable[[types.InitializeResult, ClientSession], Awaitable[T]]
) -> T:
    """Run ``steps`` in one MCP session with the server at ``origin``, after the handshake."""

    async def main() -> T:
        async with streamable_http_client(f"{origin}/agent/mcp") as (read, write, _):
            async with ClientSession(read, write) as session:
                return await steps(await session.initialize(), session)

    return asyncio.run(main())


def import_html(origin: str, fixture_bytes: Callable[[str], bytes], *names: str) -> None:
    files = [("files", (name, fixture_bytes(name), "text/html")) for name in names]
    httpx.post(f"{origin}/api/sources/import-html", files=files).raise_for_status()


def import_chrome(
    tmp_path: Path,
    origin: str,
    make_browser: Callable[..., Path],
    fixture_bytes: Callable[[str], bytes],
) -> None:
    """A Chrome profile whose folders go three levels deep."""
    make_browser(
        tmp_path / "browsers",
        "chrome",
        {"Default": fixture_bytes(CHROME_DEFAULT)},
        json.loads(fixture_bytes(LOCAL_STATE)),
    )
    targets = [{"kind": "chrome", "profile": "Default"}]
    httpx.post(f"{origin}/api/sources/scan", json={"targets": targets}).raise_for_status()


def folders(origin: str, source_id: int | None) -> list[dict[str, Any]]:
    """What ``list_folders`` answers for ``source_id``, as the tool's structured result."""
    result = in_session(
        origin,
        lambda _, session: session.call_tool("list_folders", {"source_id": source_id}),
    )
    assert result.isError is False, result
    rows: list[dict[str, Any]] = result.structuredContent["result"]
    assert all(set(row) == FOLDER_KEYS for row in rows)
    return rows


def texts_of(result: types.CallToolResult) -> list[Any]:
    """What a client reads that ignores the structured result: one JSON text per row."""
    assert all(isinstance(block, types.TextContent) for block in result.content)
    return [json.loads(block.text) for block in result.content]


def all_tools(origin: str) -> list[types.Tool]:
    """Every tool the server lists in one session."""
    return in_session(origin, lambda _, session: session.list_tools()).tools


def contract(tool: types.Tool) -> tuple[set[str], set[str], set[str]]:
    """A tool's contract as ``(parameter names, required names, result fields)``."""
    return (
        set(tool.inputSchema.get("properties", {})),
        set(tool.inputSchema.get("required", [])),
        set((tool.outputSchema or {}).get("properties", {})),
    )


def test_a_client_initializes_and_sees_only_the_read_only_tools(origin: str) -> None:
    async def steps(
        initialized: types.InitializeResult, session: ClientSession
    ) -> tuple[types.InitializeResult, list[types.Tool]]:
        return initialized, (await session.list_tools()).tools

    initialized, tools = in_session(origin, steps)
    assert initialized.serverInfo.name == "BookmarkFlow"
    assert "list_sources" in (initialized.instructions or "")
    assert {tool.name for tool in tools} == TOOL_NAMES
    for tool in tools:
        assert tool.description, tool.name
        assert tool.outputSchema, tool.name  # structured output, not only text
        # Sent as it is written: a paragraph must not begin with the code's own indentation.
        assert not any(part.startswith(" ") for part in tool.description.split("\n\n")), tool.name


def test_the_four_original_tools_keep_their_contracts(origin: str) -> None:
    tools = {tool.name: tool for tool in all_tools(origin)}
    assert set(tools) == TOOL_NAMES
    assert {name: contract(tool) for name, tool in tools.items() if name in LEGACY_CONTRACTS} == (
        LEGACY_CONTRACTS
    )
    # The one added tool is the ordered children page, and it is marked read-only.
    added = tools["list_children"]
    assert (added.annotations is not None) and added.annotations.readOnlyHint is True


def test_without_imports_both_tools_answer_empty_lists(origin: str) -> None:
    result = in_session(origin, lambda _, session: session.call_tool("list_sources", {}))
    assert result.isError is False
    assert result.structuredContent == {"result": []}
    assert folders(origin, None) == []
    found = in_session(
        origin, lambda _, session: session.call_tool("search_bookmarks", {"query": "x"})
    )
    assert found.structuredContent == {"result": []}
    missing = in_session(
        origin, lambda _, session: session.call_tool("get_bookmark", {"url_or_id": "nope"})
    )
    assert missing.structuredContent == {"error": "not found"}


def test_search_finds_bookmarks_and_get_returns_one_in_full(
    origin: str, fixture_bytes: Callable[[str], bytes]
) -> None:
    import_html(origin, fixture_bytes, CHROME_EXPORT, FIREFOX_EXPORT)

    async def steps(
        _initialized: types.InitializeResult, session: ClientSession
    ) -> tuple[types.CallToolResult, types.CallToolResult, types.CallToolResult]:
        found = await session.call_tool("search_bookmarks", {"query": "example"})
        one = await session.call_tool("get_bookmark", {"url_or_id": "https://example.com/"})
        by_id = await session.call_tool(
            "get_bookmark", {"url_or_id": str(one.structuredContent["id"])}
        )
        return found, one, by_id

    found, one, by_id = in_session(origin, steps)
    assert found.isError is False
    rows: list[dict[str, Any]] = found.structuredContent["result"]
    assert rows and all(set(row) == BOOKMARK_KEYS for row in rows)
    assert len(rows) <= 10
    # example.com is in both exports, so it lists both source names.
    shared = [row for row in rows if row["url"] == "https://example.com/"]
    assert shared and shared[0]["sources"] == ["chrome_export.html", "firefox_export.html"]
    assert one.structuredContent == by_id.structuredContent
    assert set(one.structuredContent) == BOOKMARK_KEYS
    assert one.structuredContent["title"] == "Example Domain"
    assert ISO_TIME.match(one.structuredContent["added_at"])

    # The REST detail and MCP projection must agree on the shared resource and its origins.
    bookmark = one.structuredContent
    rest = httpx.get(f"{origin}/api/resources/{bookmark['id']}").raise_for_status().json()
    for field in ("id", "url", "title", "in_workspace"):
        assert bookmark[field] == rest[field]
    rest_sources = list(dict.fromkeys(row["source_name"] for row in rest["occurrences"]))
    assert bookmark["sources"] == rest_sources


def test_search_respects_its_limit_and_an_unknown_address_is_not_an_error(origin: str) -> None:
    result = in_session(
        origin,
        lambda _, session: session.call_tool("search_bookmarks", {"query": "example", "limit": 1}),
    )
    assert len(result.structuredContent["result"]) <= 1
    missing = in_session(
        origin,
        lambda _, session: session.call_tool("get_bookmark", {"url_or_id": "https://nope.example/"}),
    )
    assert missing.isError is False
    assert missing.structuredContent == {"error": "not found"}


def test_list_sources_returns_the_imported_sources(
    origin: str,
    fixture_bytes: Callable[[str], bytes],
) -> None:
    import_html(origin, fixture_bytes, CHROME_EXPORT, FIREFOX_EXPORT)
    result = in_session(origin, lambda _, session: session.call_tool("list_sources", {}))
    assert result.isError is False
    rows: list[dict[str, Any]] = result.structuredContent["result"]
    assert [set(row) for row in rows] == [SOURCE_KEYS, SOURCE_KEYS]
    assert [(row["id"], row["kind"], row["name"], row["item_count"]) for row in rows] == [
        (1, "html_file", "chrome_export.html", 4),
        (2, "html_file", "firefox_export.html", 4),
    ]
    assert all(ISO_TIME.match(row["imported_at"]) for row in rows)
    assert texts_of(result) == rows


def test_list_folders_gives_paths_and_counts_of_one_source(
    tmp_path: Path,
    origin: str,
    make_browser: Callable[..., Path],
    fixture_bytes: Callable[[str], bytes],
) -> None:
    import_chrome(tmp_path, origin, make_browser, fixture_bytes)
    rows = folders(origin, 1)
    assert [(row["name"], row["path"], row["bookmark_count"]) for row in rows] == [
        ("书签栏", "书签栏", 5),
        ("开发", "书签栏 / 开发", 3),
        ("参考", "书签栏 / 开发 / 参考", 1),
        ("其他书签", "其他书签", 2),
        ("开发", "其他书签 / 开发", 1),
        ("空目录", "其他书签 / 空目录", 0),
        ("移动设备书签", "移动设备书签", 0),
    ]
    assert {row["source_id"] for row in rows} == {1}
    assert {row["source_name"] for row in rows} == {"Chrome · 个人资料 1"}


def test_list_folders_without_a_source_lists_every_source_in_its_order(
    tmp_path: Path,
    origin: str,
    make_browser: Callable[..., Path],
    fixture_bytes: Callable[[str], bytes],
) -> None:
    import_chrome(tmp_path, origin, make_browser, fixture_bytes)
    import_html(origin, fixture_bytes, CHROME_EXPORT)
    rows = folders(origin, None)
    assert [row["source_id"] for row in rows] == [1] * 7 + [2] * 3
    assert [row["source_name"] for row in rows[-3:]] == ["chrome_export.html"] * 3


def test_list_folders_supports_bounded_paging(
    tmp_path: Path,
    origin: str,
    make_browser: Callable[..., Path],
    fixture_bytes: Callable[[str], bytes],
) -> None:
    """F09: an optional limit/offset bounds a large folder list without breaking the shape."""
    import_chrome(tmp_path, origin, make_browser, fixture_bytes)
    full = folders(origin, 1)
    result = in_session(
        origin,
        lambda _, session: session.call_tool(
            "list_folders", {"source_id": 1, "limit": 2, "offset": 1}
        ),
    )
    assert result.isError is False
    page: list[dict[str, Any]] = result.structuredContent["result"]
    assert page == full[1:3]
    assert all(set(row) == FOLDER_KEYS for row in page)


def test_list_children_matches_the_rest_children_page(
    tmp_path: Path,
    origin: str,
    make_browser: Callable[..., Path],
    fixture_bytes: Callable[[str], bytes],
) -> None:
    import_chrome(tmp_path, origin, make_browser, fixture_bytes)
    params = {"parent_id": 1, "limit": 2, "offset": 1}
    rest = httpx.get(f"{origin}/api/sources/1/children", params=params).json()
    result = in_session(
        origin,
        lambda _, session: session.call_tool("list_children", {"source_id": 1, **params}),
    )
    assert result.isError is False
    assert result.structuredContent == rest
    assert result.structuredContent["order_fidelity"] == "original"


def test_list_children_is_read_only(
    tmp_path: Path,
    origin: str,
    make_browser: Callable[..., Path],
    fixture_bytes: Callable[[str], bytes],
) -> None:
    import_chrome(tmp_path, origin, make_browser, fixture_bytes)
    before = httpx.get(f"{origin}/api/sources/1/children", params={"parent_id": 1}).json()
    history_before = httpx.get(f"{origin}/api/history").json()
    result = in_session(
        origin,
        lambda _, session: session.call_tool(
            "list_children", {"source_id": 1, "parent_id": 1, "limit": 2}
        ),
    )
    assert result.isError is False
    assert result.structuredContent["total"] == 3
    # Nothing was written: the page and the history are as they were.
    assert httpx.get(f"{origin}/api/sources/1/children", params={"parent_id": 1}).json() == (
        before
    )
    assert httpx.get(f"{origin}/api/history").json() == history_before


def test_list_children_reports_an_unknown_source_as_a_tool_error(origin: str) -> None:
    result = in_session(
        origin, lambda _, session: session.call_tool("list_children", {"source_id": 999})
    )
    assert result.isError is True
    [message] = result.content
    assert isinstance(message, types.TextContent)
    assert "来源不存在（id = 999）" in message.text


def test_an_unknown_source_is_a_tool_error_and_the_session_goes_on(origin: str) -> None:
    async def steps(
        initialized: types.InitializeResult, session: ClientSession
    ) -> tuple[types.CallToolResult, types.CallToolResult]:
        failed = await session.call_tool("list_folders", {"source_id": 999})
        return failed, await session.call_tool("list_sources", {})

    failed, followed = in_session(origin, steps)
    assert failed.isError is True
    [message] = failed.content
    assert isinstance(message, types.TextContent)
    assert "来源不存在（id = 999）" in message.text
    assert "list_sources" in message.text  # told what to do about it
    assert followed.isError is False
    assert followed.structuredContent == {"result": []}


def test_an_invalid_argument_is_a_tool_error(origin: str) -> None:
    result = in_session(
        origin, lambda _, session: session.call_tool("list_folders", {"source_id": "abc"})
    )
    assert result.isError is True


def test_the_request_guard_covers_the_agent_endpoint(origin: str) -> None:
    refused = httpx.post(f"{origin}/agent/mcp", json={}, headers={"Origin": "http://evil.example"})
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "invalid_origin"
    refused = httpx.post(f"{origin}/agent/mcp", json={}, headers={"Host": "evil.example"})
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "invalid_host"


def test_an_unknown_address_under_the_agent_prefix_is_404_json(origin: str) -> None:
    response = httpx.get(f"{origin}/agent/nope")
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "not_found"


def log_record(function: str, error: BaseException) -> logging.LogRecord:
    """An error record as ``logger.exception`` writes it from ``function``."""
    record = logging.LogRecord(
        STREAM_LOG, logging.ERROR, __file__, 1, "Error in standalone SSE writer", (), None
    )
    record.funcName = function
    record.exc_info = (type(error), error, None)
    return record


def test_only_the_error_of_a_session_ending_is_dropped_from_the_stream_log() -> None:
    drop = [
        log_record("standalone_sse_writer", error)
        for error in (ClosedResourceError(), BrokenResourceError())
    ]
    keep = [
        log_record("handle_request", ClosedResourceError()),  # same error, another cause
        log_record("standalone_sse_writer", ValueError("boom")),  # same place, a real error
    ]
    assert not any(StreamCloseFilter().filter(record) for record in drop)
    assert all(StreamCloseFilter().filter(record) for record in keep)
