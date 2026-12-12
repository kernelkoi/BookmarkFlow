"""MCP Streamable HTTP end-to-end test for BookmarkFlow.

Run: python tests/test_mcp.py  (backend must be running on 127.0.0.1:8000)
"""

import json
import sys

import httpx

BASE = "http://127.0.0.1:8000/agent/mcp"
HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


def send(client: httpx.Client, headers: dict, payload: dict):
    """Send a JSON-RPC message; return (parsed_json_or_None, response)."""
    resp = client.post(BASE, headers=headers, json=payload)
    resp.raise_for_status()
    text = resp.text
    for line in text.splitlines():
        if line.startswith("data:"):
            data = line[5:].strip()
            if data and data != "[DONE]":
                return json.loads(data), resp
    try:
        return resp.json(), resp
    except Exception:
        return None, resp


def tool_result(r: dict):
    """Extract tool result payload from a tools/call response."""
    if not r:
        return None
    result = r.get("result", {})
    # Prefer structuredContent (MCP >= 1.25), fall back to content[0].text
    sc = result.get("structuredContent")
    if sc is not None:
        inner = sc.get("result", sc)
        if isinstance(inner, str):
            try:
                return json.loads(inner)
            except json.JSONDecodeError:
                return inner
        return inner
    content = result.get("content", [])
    if content and isinstance(content[0], dict):
        text = content[0].get("text", "")
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text
    return None


def main() -> None:
    client = httpx.Client(timeout=10)
    headers = dict(HEADERS)

    # 1. initialize
    r, init_resp = send(client, headers, {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0.1"},
        },
    })
    init = client.post(BASE, headers=headers, json={
        "jsonrpc": "2.0",
        "method": "notifications/initialized",
    })
    sid = init_resp.headers.get("mcp-session-id") or None
    if sid:
        headers["mcp-session-id"] = sid
    print("[initialize] server:", r.get("result", {}).get("serverInfo", {}).get("name"),
          "| session:", sid)

    # 2. tools/list
    r, _ = send(client, headers, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    tools = [t["name"] for t in r.get("result", {}).get("tools", [])]
    print("[tools/list]", tools)
    assert set(tools) >= {"search_bookmark", "get_bookmark", "list_folders"}, tools

    # 3. search_bookmark (keyword that exists in DB)
    r, _ = send(client, headers, {
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "search_bookmark", "arguments": {"query": "example.com"}},
    })
    data = tool_result(r)
    if not isinstance(data, list):
        print("[search_bookmark] RAW RESPONSE:", json.dumps(r, ensure_ascii=False)[:400])
    assert isinstance(data, list), f"search result must be a list, got {type(data)}"
    print("[search_bookmark example.com]", f"{len(data)} hits:",
          [d.get("title") for d in data][:5])
    assert any("example" in d.get("url", "") for d in data), "search should hit example.com"

    # 4. get_bookmark (found)
    r, _ = send(client, headers, {
        "jsonrpc": "2.0", "id": 4, "method": "tools/call",
        "params": {"name": "get_bookmark", "arguments": {"url": "https://a.example.com"}},
    })
    got = tool_result(r)
    print("[get_bookmark found]", got.get("title"), "| folder:", got.get("folder"),
          "| error" if got.get("error") else "")
    assert got.get("title") == "Site A", got

    # 5. get_bookmark (not found)
    r, _ = send(client, headers, {
        "jsonrpc": "2.0", "id": 5, "method": "tools/call",
        "params": {"name": "get_bookmark", "arguments": {"url": "https://no.such.site"}},
    })
    got = tool_result(r)
    print("[get_bookmark missing]", got.get("error"))
    assert got.get("error") == "not found", got

    # 6. list_folders
    r, _ = send(client, headers, {"jsonrpc": "2.0", "id": 6, "method": "tools/call",
                                  "params": {"name": "list_folders"}})
    folders = tool_result(r)
    assert isinstance(folders, list), f"folders must be a list, got {type(folders)}"
    print("[list_folders]", [(f.get("path"), f.get("bookmark_count")) for f in folders])

    print("MCP E2E: ALL CHECKS DONE")


if __name__ == "__main__":
    sys.exit(main())