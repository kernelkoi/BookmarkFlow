"""End-to-end and security-boundary tests for opt-in MCP workspace tools."""

import asyncio
import socket
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client

from app.mcp.workspace_tools import MAX_MCP_WRITE_BATCH
from app.settings import load_settings
from tests.app_helpers import build_test_app

READONLY_TOOLS = {
    "list_sources",
    "list_folders",
    "list_children",
    "search_bookmarks",
    "get_bookmark",
}
WORKSPACE_READ_TOOLS = {
    "list_workspace_folders",
    "list_workspace_children",
}
WORKSPACE_ORGANIZE_TOOLS = {
    "copy_source_folder_to_workspace",
    "copy_resources_to_workspace",
    "create_workspace_folder",
    "rename_workspace_folder",
    "move_workspace_folder",
    "move_workspace_items",
}
WORKSPACE_DESTRUCTIVE_TOOLS = {
    "remove_workspace_items",
    "delete_workspace_folder",
}
ALL_WORKSPACE_TOOLS = WORKSPACE_READ_TOOLS | WORKSPACE_ORGANIZE_TOOLS | WORKSPACE_DESTRUCTIVE_TOOLS

SYNTHETIC_HTML = b"""<!DOCTYPE NETSCAPE-Bookmark-file-1>
<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">
<TITLE>Bookmarks</TITLE>
<H1>Bookmarks</H1>
<DL><p>
  <DT><H3>TempInbox</H3>
  <DL><p>
    <DT><A HREF="https://example.com/keep-python" ADD_DATE="1700000001">Python Docs</A>
    <DT><A HREF="https://example.com/drop-old" ADD_DATE="1700000002">Old Draft</A>
    <DT><A HREF="https://example.com/keep-rust" ADD_DATE="1700000003">Rust Guide</A>
  </DL><p>
  <DT><A HREF="https://example.com/root-link" ADD_DATE="1700000004">Root Link</A>
</DL><p>
"""


def _start_server(tmp_path: Path, **overrides: Any) -> Iterator[str]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    host, port = sock.getsockname()
    server = uvicorn.Server(
        uvicorn.Config(build_test_app(tmp_path, **overrides), log_level="warning")
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert server.started, "the server did not start"
    yield f"http://{host}:{port}"
    server.should_exit = True
    thread.join(timeout=10)
    assert not thread.is_alive()


@pytest.fixture
def origin_default(tmp_path: Path) -> Iterator[str]:
    yield from _start_server(tmp_path)


@pytest.fixture
def origin_write(tmp_path: Path) -> Iterator[str]:
    yield from _start_server(tmp_path, mcp_write_enabled=True)


def _in_session[T](
    origin: str, steps: Callable[[types.InitializeResult, ClientSession], Awaitable[T]]
) -> T:
    async def main() -> T:
        async with streamable_http_client(f"{origin}/agent/mcp") as (read, write, _):
            async with ClientSession(read, write) as session:
                return await steps(await session.initialize(), session)

    return asyncio.run(main())


def _call(origin: str, name: str, arguments: dict[str, Any] | None = None) -> types.CallToolResult:
    return _in_session(origin, lambda _, s: s.call_tool(name, arguments or {}))


def _import_synthetic(origin: str) -> None:
    files = [("files", ("bookmarks.html", SYNTHETIC_HTML, "text/html"))]
    httpx.post(f"{origin}/api/sources/import-html", files=files).raise_for_status()


def test_settings_mcp_write_env_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BOOKMARKFLOW_MCP_WRITE_ENABLED", raising=False)
    assert load_settings().mcp_write_enabled is False
    monkeypatch.setenv("BOOKMARKFLOW_MCP_WRITE_ENABLED", "true")
    assert load_settings().mcp_write_enabled is True


def test_default_mode_does_not_expose_workspace_tools(origin_default: str) -> None:
    init_res, tools = _in_session(
        origin_default, lambda init, s: _gather_init_and_tools(init, s)
    )
    names = {tool.name for tool in tools}
    assert names == READONLY_TOOLS
    assert names.isdisjoint(ALL_WORKSPACE_TOOLS)
    assert "confirm=True" not in (init_res.instructions or "")


def test_write_mode_registers_tools_with_accurate_annotations(origin_write: str) -> None:
    init_res, tools = _in_session(
        origin_write,
        lambda init, s: _gather_init_and_tools(init, s),
    )
    assert "confirm=True" in (init_res.instructions or "")
    by_name = {tool.name: tool for tool in tools}
    assert set(by_name) == READONLY_TOOLS | ALL_WORKSPACE_TOOLS

    for name in READONLY_TOOLS | WORKSPACE_READ_TOOLS:
        assert by_name[name].annotations is not None
        assert by_name[name].annotations.readOnlyHint is True

    for name in WORKSPACE_ORGANIZE_TOOLS:
        assert by_name[name].annotations is not None
        assert by_name[name].annotations.readOnlyHint is False
        assert by_name[name].annotations.destructiveHint is False

    for name in WORKSPACE_DESTRUCTIVE_TOOLS:
        assert by_name[name].annotations is not None
        assert by_name[name].annotations.readOnlyHint is False
        assert by_name[name].annotations.destructiveHint is True


async def _gather_init_and_tools(
    init: types.InitializeResult, session: ClientSession
) -> tuple[types.InitializeResult, list[types.Tool]]:
    return init, (await session.list_tools()).tools


def test_workspace_organize_audit_backup_and_undo_flow(origin_write: str) -> None:
    _import_synthetic(origin_write)

    # Read source and locate TempInbox
    sources = _call(origin_write, "list_sources").structuredContent["result"]
    source_id = sources[0]["id"]
    source_folders_before = _call(
        origin_write, "list_folders", {"source_id": source_id}
    ).structuredContent["result"]
    temp_folder = next(f for f in source_folders_before if f["name"] == "TempInbox")

    # Create TempInbox in workspace and copy source TempInbox contents into it
    ws_temp_created = _call(
        origin_write, "create_workspace_folder", {"name": "TempInbox", "parent_id": 0}
    )
    assert ws_temp_created.isError is False, ws_temp_created
    ws_temp_id = ws_temp_created.structuredContent["folder"]["id"]

    copied = _call(
        origin_write,
        "copy_source_folder_to_workspace",
        {
            "source_id": source_id,
            "folder_id": temp_folder["id"],
            "target_folder_id": ws_temp_id,
        },
    )
    assert copied.isError is False, copied
    assert copied.structuredContent["added_count"] == 3

    # Verify workspace tree and children
    ws_tree = _call(origin_write, "list_workspace_folders").structuredContent["result"]
    assert len(ws_tree) == 1
    assert ws_tree[0]["id"] == ws_temp_id
    assert ws_tree[0]["name"] == "TempInbox"
    assert ws_tree[0]["total"] == 3

    children = _call(
        origin_write, "list_workspace_children", {"parent_id": ws_temp_id}
    ).structuredContent
    assert children["total"] == 3
    by_title = {item["title"]: item for item in children["items"]}

    # Create target folder, rename it, and create a parent folder to test move_workspace_folder
    created = _call(origin_write, "create_workspace_folder", {"name": "Dev", "parent_id": 0})
    assert created.isError is False, created
    dev_id = created.structuredContent["folder"]["id"]

    renamed = _call(
        origin_write, "rename_workspace_folder", {"folder_id": dev_id, "name": "Engineering"}
    )
    assert renamed.isError is False, renamed
    assert renamed.structuredContent["folder"]["name"] == "Engineering"

    archive = _call(origin_write, "create_workspace_folder", {"name": "Archive", "parent_id": 0})
    archive_id = archive.structuredContent["folder"]["id"]
    moved_folder = _call(
        origin_write,
        "move_workspace_folder",
        {"folder_id": dev_id, "new_parent_id": archive_id},
    )
    assert moved_folder.isError is False, moved_folder
    assert moved_folder.structuredContent["folder"]["parent_id"] == archive_id

    # Move kept items into Engineering
    keep_item_ids = [
        by_title["Python Docs"]["ref"]["id"],
        by_title["Rust Guide"]["ref"]["id"],
    ]
    moved_items = _call(
        origin_write,
        "move_workspace_items",
        {"item_ids": keep_item_ids, "target_folder_id": dev_id},
    )
    assert moved_items.isError is False, moved_items
    assert moved_items.structuredContent["moved_count"] == 2

    # Copy root-link resource directly by resource_id
    found_root = _call(
        origin_write, "search_bookmarks", {"query": "Root Link"}
    ).structuredContent["result"]
    copied_res = _call(
        origin_write,
        "copy_resources_to_workspace",
        {"resource_ids": [found_root[0]["id"]], "target_folder_id": dev_id},
    )
    assert copied_res.isError is False, copied_res
    assert copied_res.structuredContent["added_count"] == 1

    # Remove unwanted item with confirm=True
    drop_item_id = by_title["Old Draft"]["ref"]["id"]
    removed = _call(
        origin_write,
        "remove_workspace_items",
        {"item_ids": [drop_item_id], "confirm": True},
    )
    assert removed.isError is False, removed
    assert removed.structuredContent["removed"] == 1

    # Delete now-empty TempInbox folder with confirm=True
    deleted = _call(
        origin_write,
        "delete_workspace_folder",
        {"folder_id": ws_temp_id, "confirm": True},
    )
    assert deleted.isError is False, deleted
    delete_audit_id = deleted.structuredContent["audit_id"]
    assert delete_audit_id is not None

    # Verify backups were created for destructive operations
    backups = httpx.get(f"{origin_write}/api/backups").json()
    backup_names = [b["filename"] for b in backups]
    assert any("before-remove-items" in name for name in backup_names)
    assert any("before-delete-folder" in name for name in backup_names)

    # Verify all MCP writes were audited under actor="mcp", while REST stays actor="user"
    rest_folder = httpx.post(
        f"{origin_write}/api/workspace/folders", json={"name": "RestFolder", "parent_id": 0}
    )
    assert rest_folder.status_code == 201, rest_folder.text
    rest_audit_id = httpx.get(f"{origin_write}/api/history").json()["items"][0]["id"]
    assert httpx.get(f"{origin_write}/api/history").json()["items"][0]["actor"] == "user"
    assert httpx.post(f"{origin_write}/api/history/{rest_audit_id}/undo").status_code == 200

    history = httpx.get(f"{origin_write}/api/history").json()
    entries = history["items"]
    mcp_entries = [entry for entry in entries if entry["actor"] == "mcp"]
    assert len(mcp_entries) == 10
    assert history["undo_top_id"] == delete_audit_id
    assert entries[1]["id"] == delete_audit_id
    assert entries[1]["actor"] == "mcp"
    assert entries[1]["undoable"] is True

    # Verify LIFO undo restores the deleted workspace folder
    undo_resp = httpx.post(f"{origin_write}/api/history/{delete_audit_id}/undo")
    assert undo_resp.status_code == 200, undo_resp.text
    ws_tree_after_undo = _call(origin_write, "list_workspace_folders").structuredContent["result"]
    assert any(node["id"] == ws_temp_id for node in ws_tree_after_undo)

    # Verify source mirror remained untouched throughout
    source_folders_after = _call(
        origin_write, "list_folders", {"source_id": source_id}
    ).structuredContent["result"]
    assert source_folders_after == source_folders_before


def test_destructive_guards_and_input_validation(origin_write: str) -> None:
    _import_synthetic(origin_write)
    sources = _call(origin_write, "list_sources").structuredContent["result"]
    source_id = sources[0]["id"]

    # Copy whole source so TempInbox is created as a workspace folder
    _call(
        origin_write,
        "copy_source_folder_to_workspace",
        {"source_id": source_id, "folder_id": None, "target_folder_id": 0},
    )
    ws_tree = _call(origin_write, "list_workspace_folders").structuredContent["result"]
    ws_temp_id = next(node["id"] for node in ws_tree if node["name"] == "TempInbox")
    children = _call(
        origin_write, "list_workspace_children", {"parent_id": ws_temp_id}
    ).structuredContent["items"]
    first_item_id = children[0]["ref"]["id"]

    backups_before = httpx.get(f"{origin_write}/api/backups").json()
    history_before = httpx.get(f"{origin_write}/api/history").json()

    # confirm omitted, False, or non-bool lax values must reject without side effects
    for bad_confirm_args in (
        {"item_ids": [first_item_id]},
        {"item_ids": [first_item_id], "confirm": False},
        {"item_ids": [first_item_id], "confirm": 1},
        {"item_ids": [first_item_id], "confirm": "true"},
        {"item_ids": [first_item_id], "confirm": "yes"},
    ):
        assert _call(origin_write, "remove_workspace_items", bad_confirm_args).isError is True

    for bad_delete_args in (
        {"folder_id": ws_temp_id},
        {"folder_id": ws_temp_id, "confirm": False},
        {"folder_id": ws_temp_id, "confirm": 1},
        {"folder_id": ws_temp_id, "confirm": "true"},
        {"folder_id": ws_temp_id, "confirm": "yes"},
        {"folder_id": True, "confirm": True},
        {"folder_id": -1, "confirm": True},
        {"folder_id": 0, "confirm": True},
        {"folder_id": 99999, "confirm": True},
    ):
        assert _call(origin_write, "delete_workspace_folder", bad_delete_args).isError is True

    # StrictInt rejects bool/string coercion and invalid batch inputs without side effects
    assert _call(origin_write, "copy_resources_to_workspace", {"resource_ids": []}).isError is True
    assert (
        _call(
            origin_write,
            "copy_resources_to_workspace",
            {"resource_ids": [1], "target_folder_id": False},
        ).isError
        is True
    )
    assert _call(origin_write, "move_workspace_items", {"item_ids": [0]}).isError is True
    assert _call(origin_write, "move_workspace_items", {"item_ids": [True]}).isError is True
    assert _call(origin_write, "move_workspace_items", {"item_ids": ["1"]}).isError is True
    assert (
        _call(
            origin_write,
            "remove_workspace_items",
            {"item_ids": [True], "confirm": True},
        ).isError
        is True
    )
    assert (
        _call(
            origin_write,
            "remove_workspace_items",
            {"item_ids": ["1"], "confirm": True},
        ).isError
        is True
    )
    oversized = list(range(1, MAX_MCP_WRITE_BATCH + 2))
    assert (
        _call(
            origin_write,
            "remove_workspace_items",
            {"item_ids": oversized, "confirm": True},
        ).isError
        is True
    )

    # Non-existent item_ids with confirm=True leaves backups and history untouched
    noop_remove = _call(
        origin_write, "remove_workspace_items", {"item_ids": [99999], "confirm": True}
    )
    assert noop_remove.isError is False
    assert noop_remove.structuredContent == {"removed": 0, "audit_id": None}

    # Moving a folder into itself must fail cleanly
    cycle_err = _call(
        origin_write,
        "move_workspace_folder",
        {"folder_id": ws_temp_id, "new_parent_id": ws_temp_id},
    )
    assert cycle_err.isError is True

    # Assert zero side effects from all rejected calls
    assert httpx.get(f"{origin_write}/api/backups").json() == backups_before
    assert httpx.get(f"{origin_write}/api/history").json() == history_before
    children_after = _call(
        origin_write, "list_workspace_children", {"parent_id": ws_temp_id}
    ).structuredContent
    assert children_after["total"] == 3
