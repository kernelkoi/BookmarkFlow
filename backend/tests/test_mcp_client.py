"""D7: Real Agent end-to-end verification via the official MCP client SDK.

Simulates what a real MCP client (Claude Desktop / Cursor) does:
connect -> initialize -> tools/list -> natural-language style tool calls.

Run: python tests/test_mcp_client.py
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mcp import ClientSession  # noqa: E402
from mcp.client.streamable_http import streamablehttp_client  # noqa: E402

URL = "http://127.0.0.1:8000/agent/mcp"


async def main() -> None:
    async with streamablehttp_client(URL) as (read, write, _):
        async with ClientSession(read, write) as session:
            # 1. handshake (what every real client does first)
            init = await session.initialize()
            server = init.serverInfo
            print(f"[handshake] server: {server.name} | version: {server.version}")

            # 2. discover tools
            tools = await session.list_tools()
            names = [t.name for t in tools.tools]
            print(f"[tools/list] {names}")
            assert {"search_bookmark", "get_bookmark", "list_folders"} <= set(names)

            # 3. natural-language style workflows an Agent would run

            # Q1: "帮我找收藏夹里 all sites about example" -> search
            res = await session.call_tool("search_bookmark", {"query": "example.com"})
            results = res.structuredContent or {}
            print(f"[agent Q1] search 'example.com' -> {len(results.get('result', []))} hits")

            # Q2: "Show me the full details of Site A" -> get_bookmark
            res = await session.call_tool("get_bookmark", {"url": "https://a.example.com"})
            detail = res.structuredContent or {}
            print(f"[agent Q2] get 'Site A' -> title={detail.get('title')!r}, folder={detail.get('folder')!r}")

            # Q3: "What folders do I have?" -> list_folders
            res = await session.call_tool("list_folders", {})
            tree = res.structuredContent or {}
            folders = tree.get("result", [])
            print(f"[agent Q3] folders -> {[(f['path'], f['bookmark_count']) for f in folders]}")

            print("AGENT E2E: ALL CHECKS DONE")


if __name__ == "__main__":
    asyncio.run(main())