# 架构说明

## 概览

BookmarkFlow 是模块化单体应用：人类用户通过 Vue 3 单页应用管理书签与网页洞察，AI Agent 通过 MCP 协议只读访问同一套业务数据。`app/api/` 与 `app/mcp/` 只做协议薄封装，所有 SQL 与业务规则集中在 `app/services/`。

## 技术栈

- 后端：Python 3.12、FastAPI、MCP SDK（Streamable HTTP）、SQLite（WAL）；uv、pytest、ruff。
- 前端：Vue 3.5 + TypeScript、Element Plus、vue-router、Vite。
- 质量门禁：`scripts/quality.ps1`（Quick / Full / Critical / Release / Risk）与 GitHub Actions。

## 目录结构

```text
backend/app/
├── api/            REST 薄入口（无 SQL）
├── mcp/            MCP 薄入口，只读工具
├── services/       业务规则与 SQL（web/ 为网页洞察子模块）
├── main.py         应用工厂、请求防护、前端静态托管
└── __main__.py     python -m app
frontend/src/
├── api/            REST 客户端与类型
├── components/     资源抽屉、洞察面板、目录选择器等
├── views/          工作区、资源、检索等页面
└── styles/         主题 token 与全局样式
scripts/            start.ps1、dev.ps1、quality.ps1、quality-risk.py
docs/               需求总纲、详细设计、用户手册、演示脚本、engineering/
```

## 运行时与数据流

1. 导入：浏览器书签文件（Chrome / Edge / Brave / Chromium）或导出的 HTML 经 `services/` 解析，按来源保存目录镜像，同一网址去重为一个资源。
2. 整理：工作区目录与条目独立于来源镜像；复制、移动、移出与导出均经服务层，编辑可撤销，删除、重导与恢复前自动备份。
3. 洞察（竞赛模式，默认关闭）：设置 `BOOKMARKFLOW_INSIGHTS_ENABLED=true` 后使用独立 v4 数据库，`SafeFetcher` 仅抓取 `BOOKMARKFLOW_ALLOWED_FETCH_URLS` 白名单内的公开 HTTPS 地址，保存页面快照、健康状态、知识卡片（默认离线摘录）与监控事件；`BOOKMARKFLOW_ALLOWED_FETCH_URLS` 为空时不外联。
4. MCP：默认 v3 模式暴露 5 个只读工具；竞赛模式（v4）额外注册 4 个只读工具，只读缓存数据，不触发抓取。
5. 运行时数据位于 `data/`（`bookmarkflow.db` 与 `backups/`），不入库。

## 安全与一致性不变量

- `api/` 与 `mcp/` 不直接写 SQL，由 `test_architecture.py` 约束。
- 仅接受 localhost / 127.0.0.1 / [::1] 的 Host；写请求校验 Origin。
- 重导保护：预检拒绝损坏或全部过滤的替换；合法空替换须用户再次确认；替换失败保持原状态。
- 证据核验：知识卡片的证据必须是快照正文的精确子串；离线摘录零模型调用。
- v3 与 v4 数据库双向隔离，不自动迁移。

## 开发与检查命令

```powershell
# 后端依赖与全量检查
cd backend; uv sync --locked
./scripts/quality.ps1 -Mode Full

# 前端依赖、类型检查与构建
cd frontend; npm ci
npm run build

# 前端交互回归
node --test frontend/tests/drawer.test.mjs

# 发布门禁（含临时生产构建与发布冒烟）
./scripts/quality.ps1 -Mode Release
```

详见 [工程质量门禁](engineering/quality-gate.md) 与 [参赛开发记录](engineering/competition-progress.md)。
