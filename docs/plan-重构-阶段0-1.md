# 重构计划：阶段 0–1（资源底座）

> 执行方式：主代理负责拆解、决策和验收，实现由执行子代理按任务完成，每个任务换一个新的子代理。
> 接口、数据结构和约定以 [BookmarkFlow详细设计.md](BookmarkFlow详细设计.md) 为准，本文件不重复。

| 项 | 内容 |
| --- | --- |
| **Goal** | 按说明书 §6.1 做出可用的多来源资源底座：导入 Chrome / Edge / HTML，来源可辨，工作区可整理、可导出、可撤销、可备份；REST 与 MCP 共用服务层 |
| **Architecture** | 模块化单体：Vue 3 SPA + FastAPI（REST、MCP 两个薄入口）+ 服务层 + SQLite（设计 §1） |
| **Tech Stack** | Python 3.12、FastAPI、MCP SDK 1.30（Streamable HTTP）、SQLite；Vue 3.5、TypeScript、Element Plus、Vite；uv、pytest、ruff |
| **Spec** | [产品需求与总体设计说明书](BookmarkFlow产品需求与总体设计说明书.md) §6.1、§6.6、§7.3 工作台与资源管理、§8.1、§11.1 |
| **基线** | demo 原貌在提交 `a67eef9`（`main`）；本阶段在分支 `rebuild/stage-0-1` |
| **Review Focus** | 分层边界（`api/`、`mcp/` 里没有 SQL）；来源镜像与工作区互不影响；撤销的后进先出与数据可重建；导出再解析数据一致；测试实例相互隔离 |

## 全局约束

- 不提交：子代理不执行任何 `git` 写操作，提交由主代理在用户授权后进行。
- 不动：`提交资料/`、两份基准文档（说明书、技术选型）和其余既有文档；阶段 6 再统一重写。
- 测试数据全部合成，放在 `backend/tests/fixtures/`；不读取、不复制用户真实书签。
- 标识符和注释用英文，界面文字和文档用中文。
- 完成标准：`pytest` 全绿、`ruff check app tests` 零告警、`vue-tsc --noEmit` 零错误、`vite build` 成功。
- 每个子代理只改自己名下的文件，两个并行任务目录不重叠。

## 环境

```
Python   E:/xitonghuanjinbianliang/uv/envs/bookmarkflow/Scripts/python.exe（在 backend/ 下运行）
测试     python -X utf8 -m pytest
检查     python -m ruff check app tests
前端     在 frontend/ 下：npx vue-tsc --noEmit && npx vite build
```

## 任务

### A. 后端底座与来源导入

**文件**：`app/__init__.py`、`app/settings.py`、`app/errors.py`、`app/db.py`、`app/services/library/{__init__,types,urls,chrome_reader,html_parser,resources,sources}.py`、`app/services/{audit,backup}.py`、`tests/conftest.py`、`tests/fixtures/*`、`tests/test_{urls,html_parser,chrome_reader,sources,backup}.py`

**接口**：设计 §3（建表）、§4（URL）、§5 开头的解析类型、§5.1（来源服务）。

- [x] `settings.py`、`errors.py`、`db.py`：`Database`、建表、`user_version`、旧库拒绝启动
- [x] `urls.py`：规范化与分类
- [x] `html_parser.py` 重写：目录嵌套、空标题、添加时间、编码探测、跳过计数
- [x] `chrome_reader.py`：浏览器登记表、`discover`、WebKit 时间换算、配置文件被占用时的错误
- [x] `resources.py` 的 `get_or_create_resource`、`gc_orphan_resources`；`audit.record`；`backup.py`
- [x] `sources.py`：导入、替换、移除、目录树、目录路径、取子树
- [x] 测试与合成 fixture

### B1. 工作区、资源、检索、导出、撤销

**文件**：`app/services/library/{workspace,html_exporter}.py`、`app/services/library/resources.py`（补齐 CRUD 与列表）、`app/services/{search,export,stats}.py`、`app/services/audit.py`（补齐历史与撤销）、`tests/test_{workspace,resources,search,export,history}.py`

**接口**：设计 §5.2–§5.5、§5.4 的撤销数据表。

- [x] `workspace.py`：目录增改删移、复制、从来源复制、移动合并、移除、序号重排
- [x] `resources.py`：增改删查与三种列表
- [x] `audit.py`：历史、栈顶、撤销、来源替换后清栈
- [x] `html_parser.py` 补齐（回环测试未暴露缺口，无需改动）
- [x] `search.py`、`export.py`、`stats.py`
- [x] 测试，含“重新导入后工作区条目仍在”和“导出再解析相等”

### B2. REST 路由、MCP 工具、应用工厂

**文件**：`app/schemas.py`、`app/api/*`、`app/mcp/server.py`、`app/main.py`、`app/__main__.py`、`tests/test_{api,mcp,architecture}.py`

**接口**：设计 §6（全部端点与 JSON 结构）、§7（四个只读工具）、§9（Host 与 Origin 防护、前端托管）。

- [x] B2a：`create_app(data_dir)`（生命周期、防护、错误响应、静态文件与单页回退）、`__main__.py`、`schemas.py`、系统与来源路由、MCP 骨架及测试
- [x] B2b：工作区、资源、历史、导出路由，来源条目列表，`search_bookmarks` 与 `get_bookmark`
- [x] 契约测试、Host 与 Origin 测试、分层测试、MCP 测试（真实 uvicorn 服务 + 官方客户端 SDK）

B2 分两步执行，文件不重叠：B2a 做应用工厂、请求防护、`schemas.py`、系统与来源路由、MCP 骨架（`list_sources`、`list_folders`），可与 B1 并行；B2b 在 B1 完成后补工作区、资源、历史、导出路由和另外两个工具。

### C. 前端

**文件**：`frontend/src/**`（整体重写）、`frontend/package.json`、`vite.config.ts`、`index.html`

**接口**：设计 §6（契约类型与之逐一对应）、§8（页面与交互）。

- [x] `api/client.ts`、`api/types.ts`、`api/index.ts`；注册 Element Plus 与全部图标
- [x] 选择篮与撤销两个 store；`App.vue` 布局、路由
- [x] 资源管理页：树、表格、分页、工具栏、行内操作、拖拽、快捷键
- [x] 导入对话框、目录选择器、资源详情抽屉
- [x] 工作台、检索页
- [x] `vue-tsc` 与 `vite build` 通过（依赖后端的交互留到任务 D 联调）

### D. 集成（主代理）

- [x] `scripts/start.ps1`、`scripts/dev.ps1`、`.claude/launch.json`
- [x] 用真实后端联调：导入 → 整理 → 导出 → 撤销 → 重新导入
- [x] `README.md` 按实际实现更新

## 验收（阶段 1 完成标志）

| 项 | 口径 |
| --- | --- |
| 多来源导入 | 实机扫描 Chrome 与 Edge，再导入 2 份 HTML；同名目录不合并，同一网址只建一个资源（只看统计数字） |
| 导出 | 工作区导出为 HTML 后重新解析，目录结构、地址、标题、添加时间一致 |
| 整理 | 复制、移动、移出、改名可用；撤销能还原；重新导入后工作区不变 |
| 回归 | 导出文件损坏、无法移回未整理、同名目录合并、添加时间丢失、`/api/health` 被遮蔽，各有测试 |
| MCP | `tools/list` 返回四个只读工具，`search_bookmarks` 能按标题找到指定书签 |
| 质量 | pytest、ruff、vue-tsc、vite build 全部通过 |

## 执行记录

| 时间 | 事项 |
| --- | --- |
| 2026-12-12 | 基线提交 `a67eef9`；旧 demo 后端代码与测试移除；旧库改名 `bookmarkflow.demo.bak`；依赖补全并锁定（71 个包） |
| 2026-12-12 | 裁定一：不另开 worktree，直接在分支 `rebuild/stage-0-1` 上改。理由是单人单任务，并行任务目录不重叠 |
| 2026-12-12 | 裁定二：基线之后不再提交，等用户授权。进度用本文件的复选框和本表跟踪 |
| 2026-12-12 | 裁定三：原计划的后端任务 B 拆成 B1（服务层）和 B2（接入层），先后执行，保证接入层写测试时服务层已可用 |
| 2026-12-12 | 任务 A 完成：pytest 163 通过、ruff 无告警；5000 条导入实测 0.2 秒。主代理复跑确认，并处理三处：删掉旧目录下残留的两个 demo 解析文件；`discover` 归 `chrome_reader.py`（设计文档已改）；重新导入时刷新来源显示名（补了测试） |
| 2026-12-12 | 任务 C 完成：`vue-tsc` 无错误、`vite build` 成功、源码无 `v-html`（主代理复跑确认）。依赖后端的交互全部未测，留到任务 D |
| 2026-12-12 | 已知取舍：前端整包 1.3 MB（Element Plus 全量注册）；选择篮在撤销或删除目录后可能残留失效条目；批量删除资源是逐个请求 |
| 2026-12-12 | 裁定四：任务 B2 再拆成 B2a 和 B2b。B2a 只依赖任务 A，与 B1 并行；B2b 等 B1 完成后做。MCP 测试改为「后台线程起真实 uvicorn 服务 + 官方客户端 SDK」，比用 TestClient 更接近 Claude Desktop 和 Claude Code 的实际用法 |
| 2026-12-12 16:00 | 任务 B1 的子代理运行 32 分钟后被用户停止，留下 `types.py`（116 行）和 `resources.py`（673 行）两个半成品，没有测试。主代理检查：两个文件能导入、没有可疑调用，任务 A 的 163 个测试仍通过，ruff 有 5 条告警 |
| 2026-12-12 | 用户选择「继续派子代理」。被停止的子代理无法恢复，改派一个新的子代理接手：先对照规格审查两个半成品，再补完其余部分 |
| 2026-12-12 | 任务 B2a 完成：6 个测试文件 96 条通过，ruff 无告警，真实启动验证通过（健康检查、来源导入、前端页面、MCP 握手与两个工具）。主代理复跑确认，并补了「未预期的异常也返回 JSON 500」及测试。接受的三处增量：`list_folders` 每行带 `source_id` 和 `source_name`；`/api`、`/agent` 及其下的未知路径返回 JSON 404；请求体明显超限时在读之前就拒绝 |
| 2026-12-12 | B1 接手的子代理在写完 52 条测试后额度耗尽（HTTP 429「Start Plan 余额不足」），无法再派子代理。主代理接手收尾：补齐 `test_export.py`（14 条回环）、`test_history.py`（23 条撤销）、`test_stats.py`（7 条），删掉 11 字节的占位文件。后端此时 356 条通过、ruff 无告警 |
| 2026-12-12 | 任务 B2b 完成（主代理直接写）：工作区/资源/导出/历史路由、来源条目列表、`search_bookmarks` 与 `get_bookmark`。新增 `test_api_{workspace,resources,history}.py` 共 24 条；订正 `test_mcp.py` 的搜索与按 id 查询断言。后端全量 **382 条通过**，ruff 无告警。期间发现并确认的既有口径（非缺陷）：资源列表按创建时间倒序；`javascript:` 与 `file:` 属白名单、`mailto:` 才算不支持；带斜杠与不带斜杠是两个规范化地址；显式标题在建资源时即锁定；未知 `source_id` 返回 404 |
| 2026-12-12 | 未做：任务 D（脚本、README、真实前后端联调）与独立代码评审尚未开始；B2b 之后的提交需用户授权 |
| 2026-12-12 | 任务 D 完成：`start.ps1`/`dev.ps1`/`launch.json` 定稿（删掉临时沙箱配置），`README.md` 按实际实现重写。真实联调（临时库、只打印计数）：实机 `discover` 只发现 Edge 1 个配置文件（416 条），扫描得到 1 个来源 415 个资源（Chrome 本机无书签配置文件）；合成流程 导入 2 份 → 7 个资源，整源复制，导出再解析得 3 目录/4 条目且与 `/api/stats` 一致，撤销后工作区清空，重新导入后来源仍 2、资源仍 7（同一网址去重）。`vue-tsc` 0 错误、`vite build` 成功（整包 1.3 MB，已知取舍）。临时脚本已删 |
| 2026-12-12 | 已知：本机只探测到 Edge，未探测到 Chrome 配置文件，故“Chrome + Edge 双浏览器实机扫描”只覆盖 Edge；Chrome 路径已在上游单测用合成 fixture 覆盖 |
