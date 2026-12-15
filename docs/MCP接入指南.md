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
「帮我在收藏夹里找找 GitHub 相关的网站」→ Agent 自动调用 `search_bookmarks`。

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

五个工具全部只读，实现见 `backend/app/mcp/server.py`。

| 工具 | 参数 | 返回 |
| --- | --- | --- |
| `list_sources` | 无 | 每个来源一条：`id`、`kind`（chrome/edge/brave/chromium/html_file）、`name`、`item_count`、`imported_at`（UTC，`YYYY-MM-DDTHH:MM:SSZ`），按导入顺序 |
| `list_folders` | `source_id`（可选；省略则列出全部来源的目录）、`limit`（可选，默认 50，最大 500，超过 500 按 500 截断）、`offset`（默认 0，负数按 0） | 按显示顺序、父目录在子目录之前：`id`、`name`、`path`（如「书签栏 / 开发」）、`bookmark_count`（含子目录，不含来源根直属书签）、`source_id`、`source_name`；跨来源按 `source_id` 升序；未知来源报错（即使请求空页） |
| `list_children` | `source_id`（必填）、`parent_id`（默认 0，即来源根）、`limit`（1–500，默认 50）、`offset`（默认 0）、`expected_revision`（可选，来源修订号变化则报错） | `items`：目录与书签混合、按存储顺序，每项含 `ref`（`{kind, id}`）、`parent_id`、`position`、`title`、`resource_id`、`original_title`、`original_url`、`url`、`added_at`、`root_kind`（仅来源根一层有值：Chromium 的 `bookmark_bar`/`other`/`synced`，以及带 `PERSONAL_TOOLBAR_FOLDER="true"` 标记的 HTML 目录；更深层级为 null）；另有 `total`、`limit`、`offset`、`order_fidelity`（`original`/`legacy`）、`revision`（可为 null） |
| `search_bookmarks` | `query`（空格分隔的关键词，空串按最新优先）、`limit`（1–50，默认 10） | 每条书签：`id`（资源 id）、`title`（无标题时用地址）、`url`、`sources`（来源名）、`folders`（最多 3 条路径）、`in_workspace` |
| `get_bookmark` | `url_or_id`（书签地址或 `search_bookmarks` 返回的数字 id） | 同上的单条完整字段，另加 `added_at`（UTC 或 null）；找不到返回 `{"error": "not found"}` |

没有写工具：MCP 端不新增、移动、删除或导入书签。

`list_folders` 默认只返回前 50 个目录，`limit` 超过 500 时按 500 截断；`limit <= 0` 返回空列表，`offset` 为负按 0 处理，`offset` 超出 SQLite 整数范围返回空页。每次调用独立读取当前快照，多次翻页**不保证是同一修订**：翻页期间来源重新导入或目录变化可能使后续页的行移动或遗漏，需要稳定视图时请重新从 `offset=0` 读取，或改用带 `expected_revision` 的 `list_children`。

## 四、验证

MCP 的自动化测试在 `backend/tests/test_mcp.py`，它会在临时目录里启动一个真实的 HTTP 服务，
用官方 MCP 客户端的 Streamable HTTP 传输连接 `/agent/mcp`，检查 `initialize`、`tools/list`
与五个工具的参数/返回结构。

```bash
cd E:\code_project\claude\BookmarkFlow\backend
E:\xitonghuanjinbianliang\uv\envs\bookmarkflow\Scripts\python.exe -m pytest tests\test_mcp.py -q
```

全部通过时 pytest 以 `passed` 结束；失败会给出具体断言。

手动确认端点可达：

```bash
curl http://127.0.0.1:8000/api/health
```

返回 `{"status":"ok",...}` 后，把上面「二、AI Agent 接入配置」里的
`http://127.0.0.1:8000/agent/mcp` 配给客户端即可；客户端刷新后应能看到五个只读工具。

## 五、比赛演示建议流程

1. 打开 Claude Desktop 对话：「我收藏夹里有哪些跟前端相关的资料？」
2. Agent 调用 `search_bookmarks` 返回结果，向用户展示
3. 「把 Site A 的详细信息给我」→ `get_bookmark` 返回完整详情
4. 「我的书签是怎么组织的」→ `list_sources` 选来源，再 `list_folders` 展示目录树
5. 「这个目录里按浏览器原来的顺序有什么」→ `list_children` 分页返回目录与书签的混合顺序

要点：全程只读工具，Agent 检索到的是用户真实收藏，体现「Agent Native」设计理念。