# BookmarkFlow

**面向 AI Agent 的个人互联网资源管理与智能感知系统**

以浏览器书签为切入点，把静态收藏转化为可检索、可整理、可被 Agent 调用的个人网络知识库。两类使用主体共用同一套业务服务层：人类用户通过可视化界面管理，Agent 通过 MCP 协议只读访问。

> 本项目同时是学科竞赛（计算机系统与程序设计竞赛）参赛作品。
> 需求基准见 [产品需求与总体设计说明书](docs/BookmarkFlow产品需求与总体设计说明书.md)（V0.1）。本 README 描述**当前已实现**的部分，未实现模块以说明书为准，不在此夸大。

## 当前进度：v0.3.0 体验重塑与性能优化已完成

已落地 M01「多来源资源管理」核心闭环、只读 MCP 工具、竞赛阶段 A–G 的网页洞察能力，以及独立网站监控中心（7 种确定性模式 + 试抓预览）、统一消息中心与 Tauri 2 Windows 桌面客户端（当前桌面安装包 `0.3.0`，后端服务 `0.2.0`）；本版完成全栈体验重塑（页面融合、命令面板、视觉体系）与性能优化。

网页洞察在 Web 模式下默认关闭（`schema_version=3`），需设置 `BOOKMARKFLOW_INSIGHTS_ENABLED=true` 开启（`schema_version=4`），或通过 `python -m app --migrate-v3-to-v4` 在自动备份后显式升级；桌面端默认使用独立 `data-v4` 数据目录并启用监控调度。外联抓取支持通过环境变量 `BOOKMARKFLOW_ALLOWED_FETCH_URLS` 或页面「授权网站白名单」管理公开 HTTPS 地址。

已实现：

- **多来源导入**：读取 Chrome / Edge / Brave / Chromium 的书签（按配置文件发现，不改动原始书签），导入浏览器导出的 HTML 文件；同名目录不合并，同一网址只建一个资源，保留每处来源的目录路径。
- **工作区整理**：目录增删改移（拖拽、排序）、把资源复制 / 移动 / 移出工作区、从来源目录整体复制、URL 清理与重复定位；一处资源可同时存在于多个来源与多个工作区目录。
- **导出、撤销与备份**：把整个工作区、单个目录或选定条目导出为浏览器可导入的 HTML；可撤销编辑按后进先出处理；来源替换与移除先自动备份并清空撤销栈；工作台提供轮换备份查看器与离线恢复指引。
- **REST + MCP 共用服务层**：`app/api/` 与 `app/mcp/` 都只做薄封装，所有 SQL 与业务规则集中在 `app/services/`。
- **网页洞察（v4）**：受控 HTTPS 抓取（仅允许白名单内的公开 HTTPS 地址，拒绝内网/回环地址，逐跳校验重定向并固定公网 IP）；页面快照与健康状态（TTL 缓存、304 复用、失败保留上次成功快照，多次 404/410 仅标记疑似失效、不自动删除书签）。
- **独立网站监控中心（`/monitors`）**：后台 `MonitorScheduler` 随应用生命周期自动运行（单实例、异常恢复与重启补跑）；支持 7 种确定性监控模式（可用性/HTTP 状态、新增链接、关键词、全页正文、CSS 选择器区域、JSON API 字段、RSS/Atom 更新）、监控试抓预览、动态授权白名单管理、变化前后对比 Diff、历史运行日志及从书签一键创建监控。
- **统一消息中心（`/notifications`）**：应用内未读/已读管理、顶栏未读角标、变化 Diff 详情、通知条件（开关、事件类型、关键词过滤、免打扰时段）与去重；支持 Windows 原生桌面通知，并预留 Webhook / 飞书渠道扩展接口（恢复备份时自动禁用外部渠道，外部网络投递待专项安全评审后开启）。
- **知识卡片与正文检索**：默认生成零模型调用的离线摘录，所有证据须为正文精确原文子串；检索页支持书签/正文切换、防抖即时搜索与最近查询记录，不改动原有书签检索排序。
- **Windows 桌面客户端（`desktop/`，Tauri 2）**：内嵌前端与 Python Sidecar 后端（完整保留本机 `/agent/mcp`），支持单实例、系统托盘、关窗后台运行、开机自启、Windows 原生通知、Sidecar 崩溃退避重启与 NSIS 一键安装/升级。

尚未执行或待后续评审：真实外部 Webhook/飞书网络投递、真实外部付费模型调用、全新机器干净副本安装签收、正式录屏与比赛提交，详见[参赛开发记录](docs/engineering/competition-progress.md)与[监控试抓与打包验收](docs/engineering/monitor-preview-review.md)。

## 技术栈

- 后端：Python 3.12、FastAPI、MCP SDK（Streamable HTTP）、SQLite（WAL）；uv、pytest、ruff。
- 前端：Vue 3.5 + TypeScript、Element Plus（按需引入）、vue-router、Vite。
- 桌面端：Tauri 2（Rust 2021）、WebView2、NSIS 安装器 + PyInstaller 独立 Python Sidecar。
- 架构：模块化单体。Vue 3 单页应用 + FastAPI（REST、MCP 两个薄入口）+ 服务层 + SQLite。

## 目录结构

```
BookmarkFlow/
├── backend/
│   ├── app/
│   │   ├── api/            REST 薄入口（无 SQL）
│   │   ├── mcp/            MCP 薄入口，只读工具
│   │   ├── services/       服务层：所有 SQL 与业务规则（web/ 为网页洞察与监控子模块）
│   │   ├── main.py         应用工厂、请求防护、调度器生命周期、前端托管
│   │   └── __main__.py     python -m app（含 --restore 与 --migrate-v3-to-v4）
│   ├── tests/              合成数据测试（含发布冒烟与 UI 冒烟）
│   ├── pyproject.toml
│   └── uv.lock
├── frontend/
│   ├── src/{api,components,composables,views,utils,styles}
│   └── tests/              前端交互与桌面契约回归测试
├── desktop/
│   └── src-tauri/          Tauri 2 桌面壳（托盘、单实例、自启、原生通知、Sidecar 守护）
├── scripts/
│   ├── start.ps1 / dev.ps1 一键启动与开发模式
│   ├── build-desktop.ps1   Windows 桌面 Sidecar + 前端 + NSIS 安装包构建脚本
│   └── quality.ps1 / quality-risk.py   质量门禁与风险分级
├── .github/workflows/quality.yml       CI（后端 + 前端 + 桌面 Rust）
├── .env.example            环境变量示例（复制为 .env 或本机 uv-local.ps1）
├── docs/
│   ├── BookmarkFlow产品需求与总体设计说明书.md   需求与设计总纲
│   ├── BookmarkFlow详细设计.md                 实现契约
│   ├── 用户手册.md / 演示脚本.md               使用与演示
│   └── engineering/        竞赛进度、监控中心记录、桌面验收、质量门禁与报告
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
本机依赖目录等设置写在仓库根目录的 `uv-local.ps1`（已 git 忽略），例如 `UV_PROJECT_ENVIRONMENT`、`UV_CACHE_DIR`。全部可用环境变量见 [.env.example](.env.example)。

备份与恢复（**先停止服务并关闭打开该库的 SQLite 工具**）：用 `--restore` 时传入备份绝对路径，且恢复命令必须使用与启动时相同的数据目录。参见[用户手册的撤销、备份与恢复](docs/用户手册.md#六撤销备份与恢复)中的命令和回滚方式。

## 接口

### REST（`/api`）

| 分组 | 端点 |
| --- | --- |
| 系统 | `GET /health`、`GET /stats`、`GET /backups`、`GET /history`、`POST /history/{id}/undo` |
| 来源 | `GET /sources`、`GET /sources/discover`、`POST /sources/import-html`、`POST /sources/scan`、`GET /sources/{id}/tree`、`GET /sources/{id}/items`、`DELETE /sources/{id}` |
| 工作区 | `GET /workspace/tree`、`POST/PATCH/DELETE /workspace/folders`、`GET/POST /workspace/items`、`POST /workspace/items/{copy,copy-source,move,remove}` |
| 资源 | `GET/POST /resources`、`GET/PATCH/DELETE /resources/{id}`、`POST /export/html` |
| 洞察与监控（v4） | `GET /insights/status`、`GET/POST /insights/allowlist`、`GET /insights/resources/{id}/page`、`POST /insights/resources/{id}/fetch`、`GET/POST /insights/resources/{id}/cards`、`GET /insights/health`、`GET /insights/search`、`GET/POST/PATCH/DELETE /insights/monitors`、`POST /insights/monitors/preview`、`GET /insights/monitors/events`、`POST /insights/monitors/{id}/{run,pause,resume}`、`GET /insights/monitors/{id}/runs`、`GET/POST /insights/notifications` 与规则/渠道接口 |

完整字段与错误码见 [详细设计](docs/BookmarkFlow详细设计.md) §6。错误统一为 `{"detail": {"code", "message"}}`。

### MCP（`/agent/mcp`）

默认（v3）暴露五个只读工具，供 Claude Desktop / Claude Code 等客户端接入：`list_sources`、`list_folders`、`list_children`、`search_bookmarks`、`get_bookmark`。

`search_bookmarks` 是按标题／地址里出现的关键词检索（`LIKE` 多词匹配），**不是向量或正文全文搜索**；返回按标题命中的排在前面，并限制条数。

开启竞赛模式（v4）后额外注册四个只读工具：`get_page_snapshot`、`get_knowledge_cards`、`search_page_content`、`list_monitor_updates`，共九个；这些工具只读缓存数据，不触发抓取。

## 安全

- 只读浏览器书签，不改动原文；默认不联网，开启竞赛模式后仅抓取白名单内的公开 HTTPS 地址。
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
- 实现契约：[docs/BookmarkFlow详细设计.md](docs/BookmarkFlow详细设计.md)
- 洞察能力契约：[docs/engineering/insights-contract.md](docs/engineering/insights-contract.md)
- 工程质量门禁：[docs/engineering/quality-gate.md](docs/engineering/quality-gate.md)
- 参赛开发记录与验收结果：[docs/engineering/competition-progress.md](docs/engineering/competition-progress.md)
- 架构说明：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- 贡献指南与安全策略：[CONTRIBUTING.md](CONTRIBUTING.md)、[SECURITY.md](SECURITY.md)
- 许可证：[MIT](LICENSE)
