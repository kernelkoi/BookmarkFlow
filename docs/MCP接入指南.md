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

BookmarkFlow 默认注册 **5 个只读工具**（浏览来源与检索书签），实现见 `backend/app/mcp/server.py`：

| 工具 | 参数 | 返回 |
| --- | --- | --- |
| `list_sources` | 无 | 每个来源一条：`id`、`kind`（chrome/edge/brave/chromium/html_file）、`name`、`item_count`、`imported_at`（UTC，`YYYY-MM-DDTHH:MM:SSZ`），按导入顺序 |
| `list_folders` | `source_id`（可选；省略则列出全部来源的目录）、`limit`（可选，默认 50，最大 500，超过 500 按 500 截断）、`offset`（默认 0，负数按 0） | 按显示顺序、父目录在子目录之前：`id`、`name`、`path`（如「书签栏 / 开发」）、`bookmark_count`（含子目录，不含来源根直属书签）、`source_id`、`source_name`；跨来源按 `source_id` 升序；未知来源报错（即使请求空页） |
| `list_children` | `source_id`（必填）、`parent_id`（默认 0，即来源根）、`limit`（1–500，默认 50）、`offset`（默认 0）、`expected_revision`（可选，来源修订号变化则报错） | `items`：目录与书签混合、按存储顺序，每项含 `ref`（`{kind, id}`）、`parent_id`、`position`、`title`、`resource_id`、`original_title`、`original_url`、`url`、`added_at`、`root_kind`（仅来源根一层有值：Chromium 的 `bookmark_bar`/`other`/`synced`，以及带 `PERSONAL_TOOLBAR_FOLDER="true"` 标记的 HTML 目录；更深层级为 null）；另有 `total`、`limit`、`offset`、`order_fidelity`（`original`/`legacy`）、`revision`（可为 null） |
| `search_bookmarks` | `query`（空格分隔的关键词，空串按最新优先）、`limit`（1–50，默认 10） | 每条书签：`id`（资源 id）、`title`（无标题时用地址）、`url`、`sources`（来源名）、`folders`（最多 3 条路径）、`in_workspace` |
| `get_bookmark` | `url_or_id`（书签地址或 `search_bookmarks` 返回的数字 id） | 同上的单条完整字段，另加 `added_at`（UTC 或 null）；找不到返回 `{"error": "not found"}` |

**Web 端默认（`insights_enabled=False`）就是上面这 5 个只读工具，没有任何写工具**：MCP 端不新增、移动、删除或导入书签。

**开启网页洞察（`insights_enabled=True`）后额外注册 4 个只读工具**（均不触发外联抓取、不返回服务端配置）：

| 工具 | 参数 | 返回 |
| --- | --- | --- |
| `get_page_snapshot` | `resource_id`（必填） | 该书签资源的缓存网页快照与访问健康状态；没有活跃快照返回 `{"error": "not found"}` |
| `get_knowledge_cards` | `resource_id`（必填） | 该资源活跃快照的已验证知识卡片：方法（如 `offline_excerpt`）、摘要、标签与原文引用 |
| `search_page_content` | `query`（关键词）、`limit`（1–50，默认 10） | 缓存的网页标题与正文关键词命中片段，并附每条书签的原始来源 |
| `list_monitor_updates` | `task_id`（可选）、`limit`（1–50，默认 20） | 活跃监控任务与最近变更事件 |

**桌面应用**：sidecar 固定注入 `BOOKMARKFLOW_INSIGHTS_ENABLED=true`（`desktop/src-tauri/src/backend.rs`），因此桌面版基础连接即注册上表全部 **9 个只读工具**；Web 端需自行开启网页洞察才有这 4 个。

**写工具**：由 `mcp_write_enabled` 控制，**默认关闭**，默认状态下 Agent 不可写（注册工作区整理类写工具需显式开启）。

`list_folders` 默认只返回前 50 个目录，`limit` 超过 500 时按 500 截断；`limit <= 0` 返回空列表，`offset` 为负按 0 处理，`offset` 超出 SQLite 整数范围返回空页。每次调用独立读取当前快照，多次翻页**不保证是同一修订**：翻页期间来源重新导入或目录变化可能使后续页的行移动或遗漏，需要稳定视图时请重新从 `offset=0` 读取，或改用带 `expected_revision` 的 `list_children`。

## 四、验证

MCP 的自动化测试在 `backend/tests/test_mcp.py`，它会在临时目录里启动一个真实的 HTTP 服务，
用官方 MCP 客户端的 Streamable HTTP 传输连接 `/agent/mcp`，检查 `initialize`、`tools/list`
与默认五个只读工具（开启网页洞察后合计九个只读工具）的参数/返回结构。
该测试只证明**服务端协议契约**；真实 Cursor、Claude Desktop 等 MCP 客户端的连接与使用
**未验证**。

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
`http://127.0.0.1:8000/agent/mcp` 配给客户端即可；Web 默认连接后客户端应能看到五个只读工具，
桌面应用（sidecar 固定开启网页洞察）应能看到全部九个只读工具；真实客户端的实际连接**未验证**。

## 五、比赛演示建议流程

1. 打开 Claude Desktop 对话：「我收藏夹里有哪些跟前端相关的资料？」
2. Agent 调用 `search_bookmarks` 返回结果，向用户展示
3. 「把 Site A 的详细信息给我」→ `get_bookmark` 返回完整详情
4. 「我的书签是怎么组织的」→ `list_sources` 选来源，再 `list_folders` 展示目录树
5. 「这个目录里按浏览器原来的顺序有什么」→ `list_children` 分页返回目录与书签的混合顺序

要点：全程只读工具，Agent 检索到的是用户真实收藏，体现「Agent Native」设计理念。