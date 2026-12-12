# BookmarkFlow MCP 接入指南

BookmarkFlow 在 FastAPI 进程内挂载了 MCP Server（Streamable HTTP 传输），
AI Agent（Claude Desktop、Cursor 等）直接连接即可检索你的收藏书签。

## 一、启动后端

```bash
cd E:\code_project\claude\BookmarkFlow\backend
E:\xitonghuanjinbianliang\uv\envs\bookmarkflow\Scripts\python.exe -m uvicorn app.main:app --port 8000
```

健康检查：`curl http://127.0.0.1:8000/api/health` 应返回 `{"status":"ok"}`。

## 二、AI Agent 接入配置

### Claude Desktop

编辑 `%APPDATA%\Claude\claude_desktop_config.json`，加入：

```json
{
  "mcpServers": {
    "BookmarkFlow": {
      "url": "http://127.0.0.1:8000/agent/mcp"
    }
  }
}
```

重启 Claude Desktop，对话中即可检索书签，例如：
「帮我在收藏夹里找找 GitHub 相关的网站」→ Agent 自动调用 `search_bookmark`。

### Cursor

设置 → MCP → Add new MCP Server：

```json
{
  "mcpServers": {
    "BookmarkFlow": {
      "url": "http://127.0.0.1:8000/agent/mcp"
    }
  }
}
```

### Claude Code（CLI）

```bash
claude mcp add --transport http bookmarkflow http://127.0.0.1:8000/agent/mcp
```

## 三、可用工具

| 工具 | 参数 | 说明 |
| --- | --- | --- |
| `search_bookmark` | `query`（关键词）、`limit`（默认 10，上限 50） | 按标题/URL 检索，标题命中优先排序 |
| `get_bookmark` | `url`（书签 URL 或数字 ID 字符串） | 单条完整详情（含文件夹路径），找不到返回 `{"error": "not found"}` |
| `list_folders` | `folder_name`（可选，按名称过滤） | 目录树，附带每个文件夹的书签数 |

## 四、验证

```bash
E:\xitonghuanjinbianliang\uv\envs\bookmarkflow\Scripts\python.exe tests\test_mcp.py
E:\xitonghuanjinbianliang\uv\envs\bookmarkflow\Scripts\python.exe tests\test_mcp_client.py
```

两个脚本分别走原始 JSON-RPC/SSE 层和官方 MCP 客户端 SDK，
预期输出以 `MCP E2E: ALL CHECKS DONE` / `AGENT E2E: ALL CHECKS DONE` 结束。

## 五、比赛演示建议流程

1. 打开 Claude Desktop 对话：「我收藏夹里有哪些跟前端相关的资料？」
2. Agent 调用 `search_bookmark` 返回结果，向用户展示
3. 「把 Site A 的详细信息给我」→ `get_bookmark` 返回完整详情
4. 「我的书签是怎么组织的」→ `list_folders` 展示目录树

要点：全程只读工具，Agent 检索到的是用户真实收藏，体现「Agent Native」设计理念。