# BookmarkFlow

**面向 AI Agent 的个人互联网资源管理与智能感知系统**

以浏览器书签为切入点，把静态收藏转化为可检索、可整理、可被 Agent 调用的个人网络知识库。两类使用主体共用同一套业务服务层：人类用户通过可视化界面管理，Agent 通过 MCP 协议只读访问。

> 本项目同时是学科竞赛（计算机系统与程序设计竞赛）参赛作品。
> 需求基准见 [产品需求与总体设计说明书](docs/BookmarkFlow产品需求与总体设计说明书.md)（V0.1）。本 README 描述**当前已实现**的部分，未实现模块以说明书为准，不在此夸大。

## 当前进度：阶段 0–1（资源底座）

已落地的是 M01「多来源资源管理」的核心闭环，以及 M02 的一部分（只读 MCP 工具）。M03–M12 尚未开始。

已实现：

- **多来源导入**：读取 Chrome / Edge / Brave / Chromium 的书签（按配置文件发现，不改动原始书签），导入浏览器导出的 HTML 文件；同名目录不合并，同一网址只建一个资源，保留每处来源的目录路径。
- **工作区整理**：目录增删改移（拖拽、排序）、把资源复制 / 移动 / 移出工作区、从来源目录整体复制；一处资源可同时存在于多个来源与多个工作区目录。
- **导出**：把整个工作区、单个目录或选定条目导出为浏览器可导入的 HTML。
- **撤销与备份**：可撤销编辑按后进先出处理。来源替换与移除会先备份并清空撤销栈。用空快照清除旧书签须再次确认。
- **REST + MCP 共用服务层**：`app/api/` 与 `app/mcp/` 都只做薄封装，所有 SQL 与业务规则集中在 `app/services/`。

## 技术栈

- 后端：Python 3.12、FastAPI、MCP SDK（Streamable HTTP）、SQLite（WAL）；uv、pytest、ruff。
- 前端：Vue 3.5 + TypeScript、Element Plus、vue-router、Vite。
- 架构：模块化单体。Vue 3 单页应用 + FastAPI（REST、MCP 两个薄入口）+ 服务层 + SQLite。

## 目录结构

```
BookmarkFlow/
├── backend/
│   ├── app/
│   │   ├── api/            REST 薄入口（无 SQL）
│   │   ├── mcp/            MCP 薄入口，只读工具
│   │   ├── services/       服务层：所有 SQL 与业务规则
│   │   ├── main.py         应用工厂、请求防护、前端托管
│   │   └── __main__.py     python -m app
│   ├── tests/              合成数据测试
│   ├── pyproject.toml
│   └── uv.lock
├── frontend/
│   └── src/{api,components,composables,views,utils}
├── scripts/{start.ps1,dev.ps1}
├── docs/
│   ├── BookmarkFlow产品需求与总体设计说明书.md   需求与设计总纲
│   ├── 技术选型与开发排期.md
│   ├── BookmarkFlow详细设计.md                 本阶段的实现契约
│   └── plan-重构-阶段0-1.md                    执行计划与记录
```

运行时数据默认在 `data/`：`bookmarkflow.db`（主库）、`backups/`（删除、重导和恢复前的自动备份）。旧 demo 的数据库已改名为 `bookmarkflow.demo.bak`，不再使用。

## 快速开始

依赖 Python 3.12、[uv](https://docs.astral.sh/uv/)、Node.js 18+。

一键启动（自动装依赖、缺前端产物时构建、起服务、打开浏览器）：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start.ps1
```

开发模式（后端热重载 + Vite，界面在 http://localhost:5173，代理 `/api` 与 `/agent`）：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\dev.ps1
```

默认地址 http://127.0.0.1:8000（`start.ps1` 支持 `-Port`、`-DataDir`、`-Rebuild`、`-NoBrowser`）。
本机依赖目录等设置写在仓库根目录的 `.env.ps1`（已 git 忽略），例如 `UV_PROJECT_ENVIRONMENT`、`UV_CACHE_DIR`。

备份与恢复（**先停止服务并关闭打开该库的 SQLite 工具**）：用 `--restore` 时传入备份绝对路径，且恢复命令必须使用与启动时相同的数据目录。参见[用户手册的撤销、备份与恢复](docs/用户手册.md#六撤销备份与恢复)中的命令和回滚方式。

## 接口

### REST（`/api`）

| 分组 | 端点 |
| --- | --- |
| 系统 | `GET /health`、`GET /stats`、`GET /backups`、`GET /history`、`POST /history/{id}/undo` |
| 来源 | `GET /sources`、`GET /sources/discover`、`POST /sources/import-html`、`POST /sources/scan`、`GET /sources/{id}/tree`、`GET /sources/{id}/items`、`DELETE /sources/{id}` |
| 工作区 | `GET /workspace/tree`、`POST/PATCH/DELETE /workspace/folders`、`GET/POST /workspace/items`、`POST /workspace/items/{copy,copy-source,move,remove}` |
| 资源 | `GET/POST /resources`、`GET/PATCH/DELETE /resources/{id}`、`POST /export/html` |

完整字段与错误码见 [详细设计](docs/BookmarkFlow详细设计.md) §6。错误统一为 `{"detail": {"code", "message"}}`。

### MCP（`/agent/mcp`）

五个只读工具，供 Claude Desktop / Claude Code 等客户端接入：`list_sources`、`list_folders`、`list_children`、`search_bookmarks`、`get_bookmark`。

`search_bookmarks` 是按标题／地址里出现的关键词检索（`LIKE` 多词匹配），**不是向量或正文全文搜索**；返回按标题命中的排在前面，并限制条数。

## 安全

- 只读浏览器书签，不改动原文；不联网抓取。
- Host 只接受 localhost / 127.0.0.1 / [::1]；写请求校验 Origin；请求体超限在读之前拒绝。
- 所有数据本地存储，删除前自动备份并可撤销。

## 质量检查

安装锁定依赖后，从仓库根目录执行：

```powershell
./scripts/quality.ps1 -Mode Quick
```

推送前用 `-Mode Full`；关键改动和发布分别用 `Critical` 与 `Release`。环境准备、风险分级、发布验收及 GitHub 必需检查配置见 [工程质量门禁](docs/engineering/quality-gate.md)。

## 文档索引

- 需求与设计总纲：[docs/BookmarkFlow产品需求与总体设计说明书.md](docs/BookmarkFlow产品需求与总体设计说明书.md)
- 技术选型与排期：[docs/技术选型与开发排期.md](docs/技术选型与开发排期.md)
- 本阶段实现契约：[docs/BookmarkFlow详细设计.md](docs/BookmarkFlow详细设计.md)
- 参赛开发记录与验收结果：[docs/engineering/competition-progress.md](docs/engineering/competition-progress.md)
