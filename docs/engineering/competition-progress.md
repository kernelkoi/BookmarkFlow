# BookmarkFlow 参赛开发记录

## 2026-12-16 接手

初始分支 `main`，HEAD、origin/main、GitHub HEAD 与 GitHub main 均为 `8031d462a729e122aa2749e55b5b4b4d7e37937b`。暂存区、工作区和未跟踪清单为空。保留原有本地环境与忽略文件，所有验收使用临时库、合成来源和独立浏览器上下文。未授权提交、推送、替换真实库或联网处理收藏。

任务编号与[总纲](../BookmarkFlow产品需求与总体设计说明书.md)分开使用。任务 M01/M02 对应总纲 M04/M08 的网页读取、缓存和动态访问，M03 对应总纲 M05 分析，M04 对应总纲 M03 检索，M05 对应总纲 M06 健康，M06 对应总纲 M07 监控，M07 对应总纲 M02 工具。阶段顺序为 A 底座、B 读取、C 监控、D 卡片、E 接入、F 验收。

### A 实现契约（R2）

- 修复导入报告、选择篮、来源分页和详情抽屉的一致性。限前端工作台、导入对话框、资源列表、详情及测试文档。不改变 REST、MCP、数据库、审计、备份、删除及权限行为。
- 保持每批先预检、写入按来源返回报告。只有成功替换才清理对应镜像选择。失败或空结果不得提示成功或刷新为已导入。全部失败与部分成功分开呈现。
- 来源续页锁定首屏 revision。快照过期时丢弃旧行、旧选择和缓存，重读目录和第一页。目录消失时回来源根，来源消失时回工作区。拒绝混入新旧页，避免冲突无限重试。旧库无 revision 时至少比较返回版本。
- 抽屉保存与加入工作区按打开序号隔离。慢响应不能覆盖后开的资源或新编辑，重复点击不能重复发写请求。写成功发刷新信号，失败保留编辑。
- 验收使用失败注入、合成多页重导、切换抽屉和选区导出，另跑 Full。回退只需恢复本轮涉及的前端源码并重建。无数据迁移。若需改变服务器安全或存储契约，停在 R3 设计审查。
- 基线 Risk 退出 0，Full 6 项通过（507 个 pytest），按模式跳过 Critical 与 Release。Node 24.21.0，Python 3.12.16。Vite 主包 1,349.65 kB，保留体积警告。

### A 重导安全专项（R3）

独立复核 audit 用公开服务与合成数据复现 9 项失败，risk_review 完成设计复审，要求补齐解析证据、双向隔离身份、分批上限和整库回滚证明。用户于 2026-12-16 确认修复，并明确采用[结构规格 §4](../superpowers/specs/2026-12-13-bookmark-structure-design.md)的清空前确认规则，取代旧测试中不询问即清空的行为。

- 仅修改来源解析、替换保护、身份匹配、批量清理、REST 报告和前端确认，不更改 schema、原文件、撤销粒度及备份策略。
- 预检拒绝损坏或全部过滤的替换，即使已确认。合法空结构替换有书签的旧镜像必须先返回 409，再由用户明确允许。保留 Netscape 空导出的保护。前端列明重复来源，空导入另行确认，取消不重试。
- 永久根仅按角色认领，普通目录仅按非根唯一 GUID 认领，同一 ID 至多一次。清理旧行按参数上限分批，始终同一事务。意外写入异常不将底层路径返回 REST。
- 修前回滚已验证。4 个临时库分别经历 HTML 全过滤、Chromium 全过滤、损坏 children、根与子目录身份冲突，使用原恢复服务从 before-reimport 还原，重启后完整 SQL 转储一致，外键与完整性通过，原备份哈希不变，before-restore 保留异常状态。32,766 条旧书签重导触发参数超限，事务回滚前后转储相同。修后须再跑专项、Critical、回滚和独立增量复审。回退代码时停用重导入口，先保留现库与备份，再按用户手册离线恢复，禁止覆盖真实数据。

### A 交付记录

- F01、F04 已核实快照导出和原样复制，见 export.py、workspace.py 及其回归。F02、F03、F06、F10 这轮修复工作台重扫、导入结果、旧选择、旧目录、续页冲突和详情迟到响应。保留旧五个 MCP 工具。
- F07 实际恢复走独占锁、独立快照和 SQLite 备份事务。F08 为本机回环、Host/Origin 和只读保护，仍无应用级客户端鉴权。F09 搜索共用读快照，目录默认 50、最多 500，来源清单仍无分页。F11 修复大量旧节点清理，子树导出仍读整源，批量删除仍逐项备份、撤销。F12 用户手册的超前章节已不在当前版本，体积警告保留。F05 冻结源包、手工演示与正式提交留到 F。
- 代码位于 backend/app/api/sources.py、services/library 下 sources.py 和 chrome_reader.py，前端 ImportDialog、ResourceDrawer、ResourcesView、WorkspaceView 及 utils/importConfirmation.ts。更新 test_sources、test_api_sources，新增 test_reimport_safety、ui_smoke、frontend/tests 下两项脚本。文档涉及 README、用户手册、详细设计和本记录。
- Full、Critical 各 533 项 pytest 通过；Critical 另跑 128 项。独立复审 risk_review 通过，复跑来源相关测试 143 项。32,766 条旧书签替换至 1 条并恢复至 32,766 条，完整转储、备份哈希、完整性和外键检查通过。隔离 Chrome 生产构建实测选区下载、续页 409、失效目录、保存中继续编辑、预检与失败反馈、合成浏览器重扫、取消、两个 HTML 同批空替换的二次确认与仅重试一次。没有手工实拖、真人验收或真实库验收。
- 前端专项从项目根运行 node --test frontend/tests/drawer.test.mjs（7 项），另在 backend 使用 Python 3.12 执行 python -m pytest -s tests/ui_smoke.py。后者须有可从 Node 解析的 playwright 包和 Chrome，可用 NODE_PATH 指向已安装位置。测试自行构建临时产物并启动临时回环服务。默认 Full 不包含这两项。

### B 开工

用户已确认 [B–E 实施契约](insights-contract.md)，包括隔离 v4 默认关闭外联、仅允许完整 HTTPS 目标、可选本机模型及仅离线验收。独立设计复审要求启动前核对完整 DDL、双向跨版拒绝、恢复后暂停与取消共享、改址或删除时原子停权、任务与卡片只能访问有效代次。首次授权范围不含迁移真实库、实网验证、真实模型调用或付费。

### B 交付记录

- **纯离线 HTML 解析（R2）**：实现 `backend/app/services/web/content.py`（`extract_page`、`PageContent`、`PageLink`、`ContentError`、`normalize_public_https_url`），支持有界字节/标题/正文/链接/深度/标记事件上限（超限明确报 `content_too_large` 不静默截断）、优先提取 `<main>`/`<article>`、忽略不可见元素与 `<base>`、安全链接过滤与保序去重、多编码严格解码与稳定 SHA-256 指纹。
- **隔离 v4 数据层与备份恢复（R3）**：接入 `settings.py`（默认 `insights_enabled=False`、`allowed_fetch_urls=()`）、`db.py`（`INSIGHTS_SCHEMA_VERSION=4`，双向跨版打开与恢复拒绝，启动前及恢复前核对完整 DDL、外键与跨表代次关系）、`backup.py` 与 `__main__.py`（v4 恢复在暂存副本上原子执行 `reset_permissions`，暂停全部监控任务并取消共享，原备份文件字节与哈希不变）。
- **受控 HTTPS 抓取（R3）**：实现 `backend/app/services/web/fetcher.py`（`SafeFetcher`），默认关闭外联，严格匹配标准化公开 HTTPS 白名单、拒绝非公网/内网/回环/NAT64/过渡隧道 IP、逐跳校验重定向并固定连接到已验证公网 IP（TLS SNI 与 Host 保持原主机名）、禁用代理/Cookie/压缩/自动重定向、强制总耗时/字节/并发/重定向预算。
- **缓存、健康与代次安全持久化（R3）**：实现 `backend/app/services/web/pages.py`（`fetch_resource_page`、`get_resource_page`、`list_page_health`），网络与解析完全在事务外执行，提交前在短事务内重验 `(resource_id, url, request_seq)` 并丢弃迟到/失效结果；支持 TTL 缓存、304 复用、`(target_id, digest)` 去重、429 退避、失败保留最后成功快照、多次 404/410 标记 `suspected_dead` 且绝不自动删除书签；本地策略拒绝与并发限流不污染健康状态或顶掉在途抓取。
- **独立复审与门禁**：`R3 Independent Reviewer` 复审给出 3 条 Medium、4 条 Low 意见，已全部修复并补充回归测试（`test_page_content.py` 40 项、`test_insights_db.py` 7 项、`test_web_fetcher.py` 23 项、`test_web_pages.py` 6 项，共 76 项阶段 B 专项）。`./scripts/quality.ps1 -Mode Critical` 7 项全通过（609 项 pytest、128 项 Critical 专项、Ruff、TypeScript、Vite 临时构建）。未执行实网抓取、真实库迁移或 UI 接入（UI/API/MCP 接入留到阶段 E）。

### C 交付记录

- **持续监控核心（R3）**：实现 `backend/app/services/web/monitors.py`，由单一执行函数 `run_monitor_task` 统一处理立即检查（`manual=True`）与单实例定时检查（`run_due_monitors` + `MonitorScheduler`）。持久化 `monitor_tasks`、`monitor_runs`、`monitor_events`。
- **关键不变量**：首轮非空快照仅建基线不发事件；首轮或后续空结果绝不建空基线、绝不覆盖旧基线；按稳定 URL 键识别新增，条目顺序重排不通知；数据库 `UNIQUE(task_id, url)` 防止重复通知；支持关键词过滤、暂停/恢复、指数退避（含 429 `retry_at`）及重启后合并补跑（每个到期任务只补跑一次）。
- **独立复审与门禁**：`Stage C R3 Reviewer` 复审发现 1 项 High（并发 `run_monitor_task` 需在 Phase 1 原子推进 `generation` 以防旧运行覆盖新基线）、3 项 Medium（首轮空链接不建空基线、暂停时同步推进 `page_targets.request_seq` 防止晚到快照写入、补齐并发/改址/空首轮边界测试）及 Low 项，已全部修复并新增 `test_web_monitors.py`（8 项 R3 专项全过）。`./scripts/quality.ps1 -Mode Critical` 7 项全通过（617 项 pytest、128 项 Critical 专项、Ruff、TypeScript、Vite 临时构建）。未执行实网监控或 UI/API 接入（留到阶段 E）。

### D 交付记录

- **知识卡片与证据核验（R2/R3）**：实现 `backend/app/services/web/cards.py`（`generate_knowledge_card`、`list_resource_cards`、`verify_evidence`、`build_offline_excerpt`）。按 `(snapshot_id, method, version)` 标记与缓存卡片；默认离线摘录（`method='offline_excerpt'`, `is_offline_excerpt=True`, `[离线摘录]` 前缀）零模型调用；模型模式须显式 `model_authorized=True` 且仅传入 `ModelInput(title, body)`（无 Cookie/配置/请求头）；所有证据均校验为正文精确原文子串，伪造证据与裸字符串绕过均直接拒绝且不落库；事务外执行并在提交前重验有效代次。
- **正文关键词检索（R2）**：实现 `backend/app/services/web/content_search.py`（`search_page_content`），仅检索绑定有效资源且 URL 一致的当前快照，转义 `LIKE` 通配符，返回带上下文的原文片段 `snippet` 及去重原始来源列表 `sources`，完全不改动旧 `search.py` 排序。
- **独立复审与门禁**：`Stage D R3 Reviewer` 复审发现 1 项 Medium（`verify_evidence`/`_validate_draft` 需拒绝裸 `str`/`bytes` 防止单字符迭代绕过）及 Low 项，已全部修复并补齐测试（`test_web_cards.py` 5 项、`test_web_content_search.py` 2 项）。`./scripts/quality.ps1 -Mode Critical` 7 项全通过（624 项 pytest、128 项 Critical 专项、Ruff、TypeScript、Vite 临时构建）。未调用真实外部模型，API/MCP/UI 接入留到阶段 E。

### E 交付记录

- **REST 接入**：新增 `backend/app/api/insights.py` 并注册至 `api_router`，`main.py` 与 `deps.py` 挂载可注入的 `SafeFetcher`。所有路由严格复用 `app.services.web.*`，不含 SQL（已通过 `test_architecture.py`）。`GET /api/insights/status` 仅返回 `enabled` 与 `schema_version`，不泄露白名单或配置；默认 v3 模式下其余接口统一返回 `409 insights_disabled`。
- **MCP 接入**：在 `backend/app/mcp/server.py` 保留旧 5 个工具签名与结果不变；仅当 `insights_enabled=True` 时显式注册 4 个只读工具（`get_page_snapshot`、`get_knowledge_cards`、`search_page_content`、`list_monitor_updates`），均标 `readOnlyHint=True`，限定正文截断 4000 字符与列表上限 50 条，绝不隐式抓取或返回配置。
- **前端 UI 接入**：更新 `frontend/src/api/types.ts` 与 `frontend/src/api/index.ts`，新增独立组件 `frontend/src/components/InsightsPanel.vue` 挂载至 `ResourceDrawer.vue`（仅竞赛模式可见，展示缓存时间、健康状态、错误、离线摘录卡片与原文证据、监控状态与变化列表），并在 `SearchView.vue` 增加竞赛模式可选的「书签检索 / 正文检索」切换（默认保持旧书签搜索不变）。
- **验证与门禁**：新增 `backend/tests/test_api_and_mcp_insights.py`（v3 隔离 + v4 全链路 REST & MCP 只读集成测试）。`./scripts/quality.ps1 -Mode Critical` 7 项全通过（626 项 pytest、128 项 Critical 专项、Ruff、TypeScript、Vite 临时构建），`node --test frontend/tests/drawer.test.mjs` 7 项全通过。最终 `Release` 门禁与端到端演示验收留到阶段 F。

### F 最终验收与交付记录

- **官方 MCP 客户端端到端链路**：在 `backend/tests/test_api_and_mcp_insights.py` 新增 `test_official_mcp_client_over_streamable_http_in_v4_mode`，通过真实回环 `uvicorn.Server` 与官方 `mcp.client.streamable_http.streamable_http_client` + `ClientSession` 连接 `/agent/mcp`，实测竞赛 v4 模式暴露全部 9 个只读工具，调用 `get_page_snapshot`、`get_knowledge_cards`、`search_page_content`、`list_monitor_updates` 返回预期快照/离线摘录证据/正文片段/新增监控事件，且断言 0 次隐式外联抓取。
- **全量 Release 门禁**：`./scripts/quality.ps1 -Mode Release` **8 passed, 0 failed, 0 skipped**（71.40s）：Backend lock、Python 3.12.16、Ruff、全量 pytest（**627 passed**）、Critical regressions（**128 passed**）、TypeScript、Vite 临时构建（保留既有包体积警告）、Release smoke（ASGI 生命周期 + 生产静态资源 + 合成书签导入/工作区/导出/重导去重，1 passed）。
- **其他已运行门禁**：`node --test frontend/tests/drawer.test.mjs`（7 passed）；`./scripts/quality.ps1 -Mode Risk`（exit=3，标记出 A–E 阶段的 R3 路径候选，其中阶段 A/B/C/D 的 R3 改动均已完成独立复审、缺陷修复与回归验证）。
- **明确未执行项（按授权边界保留）**：未执行真实公网抓取、未调用真实外部/付费模型、未操作真实用户库或真实浏览器资料、未执行全新机器干净副本安装与手工浏览器演示录制、未执行 `git commit` 或 `git push`。

## 2026-12-17 阶段 G · 视觉与交互验收

### 范围与约束

在 `main` 的 `2841c7a` 上复核已有的 8 个前端文件。按 R2 验收跨页面状态和快捷键，另修复共享目录选择器的名称映射。保留原有 Vue 3、Element Plus 和服务层。数据库结构、REST、MCP 签名、写入与撤销语义保持不变。默认 v3 仍有 5 个只读工具，独立 v4 有 9 个。

### 界面与交互

- `frontend/src/styles/tokens.css`、`styles/theme.css`、`App.vue` 统一浅色和深色主题、状态徽章与 44 px 顶栏。Ctrl+K 在资源页聚焦列表筛选，在其他页面聚焦检索。弹窗打开时保留其键盘焦点。
- `views/WorkspaceView.vue` 展示四项指标、来源、历史和可复制的 MCP 配置。模式查询失败显示“模式未确认”，不推断客户端连接状态。展开 JSON 后指标和配置均可见。
- `views/ResourcesView.vue` 区分工作区和只读镜像。批量栏保留独立空间，滚到末行仍可操作。Esc 依次处理弹窗或下拉菜单、内联详情、选择篮。顶栏提示不再拦截详情关闭按钮。
- `components/FolderPicker.vue` 将树节点标签映射到 `name`，恢复“未整理”和自建目录名称。`components/ResourceDrawer.vue` 在资源页内联，检索页保留抽屉。长来源名可悬停查看。撤销、切换资源或复制后的迟到响应不会覆盖当前详情和未保存输入。读取期间发现版本变化只重读详情与目录，复制只提交一次。
- `components/InsightsPanel.vue` 中文显示健康、监控与异常状态。离线摘录明确标注“非 AI 生成”。证据与当前快照绑定，改址后不沿用旧卡片和事件。已暂停、结果过期、空页面保留基线分别提示。
- `views/SearchView.vue` 支持书签与缓存正文的关键词检索。正文使用纯文本分段高亮，最多 200 个字符、每页 100 条。从书签每页 200 条切换时按正文上限重查，避免 422。失败时清除旧结果。

### 验收证据

- `./scripts/quality.ps1 -Mode Risk -BaseRef origin/main` 返回 0。独立复核后用延迟响应复现首次加载和复制刷新期间的撤销问题，在 v3、v4 修复回归中确认数据一致、草稿保留、无重复提交。
- `./scripts/quality.ps1 -Mode Release` 最终 **8 通过、0 失败、0 跳过**，耗时 106.01 秒。后端锁、Python 3.12.16、Ruff、627 项 pytest、128 项 Critical 专项、TypeScript、临时生产构建与 1 项 Release 冒烟全部通过。
- `node --test frontend/tests/drawer.test.mjs` 7 项通过。在 `backend` 执行 `python -m pytest -s tests/ui_smoke.py` 1 项通过。覆盖选择导出、版本冲突、保存中编辑、合成浏览器重扫、重导取消和合法空替换的再次确认。
- 另用临时 Playwright 脚本检查 1366×768、1440×900、1920×1080 的布局及明暗主题。1366×768 三栏宽度依次为 248、722、396 px。拖拽与撤销、末行可见性、弹窗快捷键、正文高亮、快照更新、暂停恢复、v3/v4 隔离通过，未捕获页面异常。补充脚本和截图位于临时目录，不计入仓库自动化门禁。
- 经确认执行 `npm --prefix frontend run build`，更新本机忽略目录 `frontend/dist`。逐字节核对回环服务返回的 HTML、`index-BUJ0wbLW.js` 和 `index-D4YR8sHB.css` 与磁盘文件一致。Vite 仍提示主包超过 500 kB，未调整告警阈值。

### 隔离演示

使用临时启动器调用项目的 `create_app`，仅绑定 `127.0.0.1`。新建 v4 库、合成浏览器资料和专用 Chrome 窗口分别使用独立目录。通过现有导入入口读取合成 Chrome、Edge 和 HTML 三个来源，得到 24 条去重资源、7 条跨来源重复、3 个工作区目录和 10 个工作区条目。网页使用本地合成响应，按真实服务流程生成 9 份快照、6 张离线摘录卡片和 18 段可在原文核对的证据。

1. 打开“技术阅读 · 离线演示.html”中的“SQLite 技术周刊”，查看首轮基线后的新增记录“用倒排索引找回读过的文章”。
2. 点击“立即检查”读取下一版本。页面变化后可重新生成离线摘录，核对新版证据。样例版本有限，内容不变时不重复新增。
3. 在“智能检索”切换到正文，搜索“倒排索引”。初始演示数据命中 2 份快照。
4. 使用官方 MCP 客户端经本机 Streamable HTTP 列出 9 个工具，实测 `search_bookmarks`、`get_page_snapshot`、`get_knowledge_cards`、`search_page_content`、`list_monitor_updates`，未增加网页读取次数。

上述样例和启动器只用于本次演示。未访问真实书签库、个人浏览器资料或公网网页，未调用真实模型。尚未执行干净机器安装验收、正式录屏和比赛提交。本轮未暂存、提交或推送。

### 接手收尾记录（2026-12-17）

- 清理 `BookmarkFlow-G-1fe9e040ef` 遗留演示后台进程（确认残留 0 个）。
- 复跑 `./scripts/quality.ps1 -Mode Risk -BaseRef origin/main`（exit=0）、`./scripts/quality.ps1 -Mode Full`（6 通过、0 失败，627 项 pytest + Ruff + TypeScript + Vite 构建）与 `node --test frontend/tests/drawer.test.mjs`（7 项通过）。
- 提交阶段 G 全部 10 个改动文件至 `main`（`5e24570`）。
- 在独立临时目录执行 `./scripts/start.ps1 -Rebuild -NoBrowser -Port 18000` 一键启动验收：`/api/health`（v3）、`/`、`/api/stats`、`/api/insights/status`（`enabled=false, schema_version=3`）与 `/api/sources` 均正常返回，验收后已停止进程并清理临时目录。
- 按当前已实现能力重写 `docs/演示脚本.md`，移除旧版超前/失效步骤。仍待人工完成项：正式录屏、全新机器干净副本安装签收及比赛压缩包提交。
