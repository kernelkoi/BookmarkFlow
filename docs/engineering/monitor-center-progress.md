# BookmarkFlow 网站监控中心开发记录（阶段 1–2）

## 1. 现状核实（开发前）

在分支 `feat/monitor-center`（基于最新 `main` `111127b`）开发前，逐项核实了代码现状：

1. **`MonitorScheduler` 未接入生命周期**：已核实。`backend/app/services/web/monitors.py` 存在 `MonitorScheduler` 类，但 `backend/app/main.py` 的 `lifespan` 未创建或启动该调度器，定时监控不会自动执行。
2. **授权网站与检测频率仅靠环境变量**：已核实。`SafeFetcher` 仅读取启动时的 `BOOKMARKFLOW_ALLOWED_FETCH_URLS`；前端 `InsightsPanel.vue` 保存监控写死 300 秒间隔，无编辑/删除/独立网址入口。
3. **监控局限于收藏抽屉且模式单一**：已核实。原实现仅有新增链接+关键词过滤，缺少独立「网站监控」中心及其他 6 种确定性监控模式。
4. **v3/v4 数据库隔离与完整 DDL 校验**：已核实。`db.py` 通过 `PRAGMA user_version` 严格隔离 v3 与 v4，并在启动和备份恢复时执行完整 DDL 与外键/代次关系校验。

## 2. R3 实现契约摘要

- **目标**：完成第一阶段（调度器生命周期接入、动态授权白名单、失败重试上限与退避、完整任务 CRUD、运行日志增强）与第二阶段（独立 `/monitors` 网站监控中心、7 种确定性监控模式、变化前后对比 Diff）。
- **非目标**：本轮不自动迁移真实 v3 数据库；不引入 Playwright 或付费 AI 服务；不实现第三阶段外部通知渠道与第四阶段 Tauri 2 桌面封装；不改动既有书签管理、导出、撤销与 MCP 工具契约。
- **数据不变量与安全边界**：
  - 默认 v3 模式完全不受影响（5 个只读 MCP 工具，`/api/insights/status` 返回 `{"enabled": false, "schema_version": 3}`）。
  - 所有外联抓取均经 `SafeFetcher`：公开 HTTPS、标准 443 端口、无查询串/凭据、逐跳重定向白名单校验、公网 IP 固定（TLS SNI 保持原主机名）、禁用代理/Cookie/压缩。
  - 备份恢复 `reset_permissions` 同时暂停全部 `monitor_tasks`、清除 `page_targets.shared` 并禁用全部数据库 `fetch_allowlist` 条目。
  - 删除监控任务仅清理 `monitor_events` / `monitor_runs` / `monitor_tasks`，绝不删除底层书签资源。
  - 所有网络 IO 与解析均在 SQLite 事务外执行；提交前在短事务内重验 `paused` / `generation` / `resource_id` / `url` 绑定。
- **回滚方案**：本分支全部改动严格隔离于 `feat/monitor-center` 及独立 v4 数据库，未触碰 v3 库。回退只需切回 `main` 或停用 `BOOKMARKFLOW_INSIGHTS_ENABLED`，并完整保留 v4 目录与备份。

## 3. 架构评估结论

### 3.1 v3 / v4 数据库隔离与后续迁移评估
- **当前决策**：继续保持 v3（默认）与 v4（显式启用独立目录）严格隔离，**不自动迁移**用户真实 v3 库。
- **原因**：v3 恢复校验严格比对完整 DDL，直接向 v3 写入监控表会破坏旧版恢复校验；此外监控功能涉及外联授权与定时调度，需用户显式开启。
- **后续安全迁移路径（待第三/四阶段桌面产品化前实施）**：复用 `migrate_v2` 的模式，提供显式命令行/向导 `python -m app --migrate-v3-to-v4`，在 `BEGIN IMMEDIATE` 锁下先写入独立固定备份（`backups-migration/`），再在单事务内追加 v4 表与触发器并将 `user_version` 升至 4，失败全量回滚且原备份哈希不变。

### 3.2 动态网页与 Playwright 评估
- 本轮 7 种监控模式（可用性、新增链接、关键词、全页正文、CSS 选择器、JSON API、RSS/Atom）全部基于 Python 标准库与确定性解析实现，**零额外常驻进程、零浏览器内存开销**，适合 7×24 小时后台低功耗运行。
- 对于纯客户端渲染（SPA）的动态网页，建议在后续阶段作为**按任务显式开启的可选 L2 访问策略**按需启动无头浏览器，严禁默认对所有任务启用 Playwright。

## 4. R3 独立复审与修复记录

`Independent R3 Reviewer` 对初始提交（`ef5bc36`、`3131776`）执行全量安全/并发/数据完整性复审，给出 **3 High、4 Medium、3 Low** 意见，本轮已全部修复 High/Medium 及 UI 闪烁项并补充回归测试：

- **High #1（非 ASCII 编码绕过 XML DOCTYPE 检查 + JSON/XML 深度递归崩溃）**：改为在解码后的 `xml_text` 上同步校验 `<!DOCTYPE`/`<!ENTITY`，对 JSON 与 XML 均加入迭代式嵌套深度/元素数量上限校验，并捕获 `RecursionError` 返回 `content_too_large`。
- **High #2（CSS 选择器后代组合指数级回溯 DoS）**：限制选择器层级 `<= 16` 级，并在 `_matches_chain` 中加入 `(stack_idx, step_idx)` 记忆化，将最坏复杂度降至 $O(\text{depth} \times \text{steps})$。
- **High #3（非 HTML 模式收到意外 HTTP 304 触发 AssertionError + 单任务异常饿死队列）**：显式将意外 304 转为 `unexpected_not_modified` 错误；在 `run_due_monitors` 中按任务隔离捕获并记录异常。
- **Medium #4（`availability` 模式非 200 期望状态码失效）**：匹配 `raw_fetch_error.status_code == expected_status` 判为正常可用。
- **Medium #5（状态回退事件 `A→B→A→B` 被唯一键静默丢弃）**：在 `page_text`/`keyword`/`selector`/`json_api` 的 `event_key` 中加入时间戳。
- **Medium #6（`max_retries` 未生效及前置校验缺失）**：在 `create_monitor_for_url` 写入前校验 `max_retries`，连续失败达到上限时自动暂停任务并记录日志。
- **Medium #7 & Low #10（前端 `loadAll` 轮询竞态与 v3 初始闪烁）**：为 `loadAll` 增加单调 `listSeq` 防竞态守卫，并使用 `v-else-if="insightsEnabled === true"` 消除初始闪烁。

## 5. 第三阶段：统一通知系统（阶段 3）

- **数据层与安全边界**：在 v4 `insights_schema.py` 新增 `notifications`、`notification_rules`、`notification_channels` 表；`notifications.dedup_key` 唯一约束保证重复通知严格去重；`reset_permissions` 在备份恢复时自动禁用全部外部通知渠道（`channel_type <> 'in_app'`）。
- **服务与渠道扩展接口**：在 `backend/app/services/web/notifications.py` 实现应用内通知生成、自定义规则评估（全局/单任务开关、事件类型、关键词过滤、跨午夜免打扰时段）、`NotificationChannel` 协议与 `NotificationDispatcher` 注册表（预留 `windows_toast`、`webhook`、`feishu` 适配接口，外部渠道分发严格在 SQLite 事务提交后执行且单渠道异常隔离，接口返回对凭据/URL 自动打码）。
- **前端消息中心**：新增 `/notifications`「消息中心」页面（`NotificationsView.vue`）、通知规则与渠道扩展弹窗（`NotificationSettingsDialog.vue`）及顶栏未读计数角标（仅 v4 模式请求，零 `v-html`）。

## 6. 第四阶段：桌面产品化与安全升级（阶段 4）

- **显式安全 `v3 → v4` 迁移**：在 `backend/app/db.py`、`backup.py`、`__main__.py` 新增 `migrate_v3_to_v4()` 与 `--migrate-v3-to-v4` CLI 选项；在 `BEGIN IMMEDIATE` 锁下校验 v3 结构与外键完整性、创建独立固定备份 `bookmarkflow-YYYYmmdd-HHMMSS-v3.db`、事务内安装 v4 对象并验证完整 DDL；已通过 `test_explicit_v3_to_v4_migration_preserves_data_and_supports_rollback` 验证数据保留、幂等拒绝与原备份哈希不变回滚。
- **Tauri 2 桌面端（`desktop/src-tauri/`）**：独立 Rust Crate 复用既有 Vue 前端（`frontend/dist`）与 Python 后端 Sidecar（保留 `/agent/mcp` 接入）；实现单实例（`tauri-plugin-single-instance`）、系统托盘（`TrayIconBuilder`）、关闭窗口最小化后台运行、可配置开机自启（`tauri-plugin-autostart`）、Windows 原生通知（`tauri-plugin-notification` + 10 秒低开销未读轮询去重）、后端进程守护与指数退避崩溃自动重启及退出清理。已通过 `scripts/build-desktop.ps1 -CheckOnly`（`vue-tsc` + `vite build` + `cargo check` 0 警告 0 错误）。
- **打包脚本与前端桥接**：新增 `scripts/build-desktop.ps1`、`frontend/src/utils/desktop.ts` 与 `frontend/src/components/DesktopRuntimeCard.vue`（仅在 Tauri 桌面环境中显示，普通浏览器访问零额外依赖与布局变化）。

## 7. 最终发布验收与 Windows 安装包构建证据

- **全量 Release 门禁**（`./scripts/quality.ps1 -Mode Release`）：**8 passed, 0 failed, 0 skipped (53.54s)** — 覆盖 Backend lock、Python 3.12.16、Ruff、640 项 pytest、128 项 Critical 回归、TypeScript、Vite 生产构建及 Release 冒烟（真实 ASGI 生命周期 + 静态托管 + 合成书签导入/工作区/导出/重导去重）。
- **临时 v4 回环实机联调**：独立临时目录启动 `python -m app`（`BOOKMARKFLOW_INSIGHTS_ENABLED=true`），确认 `schema_version=4`、`MonitorScheduler` 自动运行、`/monitors` 与 `/notifications` SPA 路由返回 200，验证后彻底清理临时目录与子进程。
- **独立 Python Sidecar 打包与冒烟**：通过 `uv run --project backend --with pyinstaller` 生成单文件 `desktop/src-tauri/binaries/bookmarkflow-backend.exe`（21.6 MB，不污染 `pyproject.toml`/`uv.lock`），修复空 stdio 下 Uvicorn 日志配置问题后脱离 Python/uv 独立启动冒烟通过（`/api/health=ok`、`schema=4`、`scheduler_running=True`、Tauri CORS 预检 `204 No Content`）。
- **独立 Windows NSIS 安装包**：通过 `scripts/build-desktop.ps1`（Tauri 2 Release + NSIS，内嵌前端静态产物与 `bookmarkflow-backend.exe`）构建出独立安装程序 `desktop/src-tauri/target/release/bundle/nsis/BookmarkFlow_0.2.0_x64-setup.exe`（**23.13 MiB**，已由 `.gitignore` 忽略，不入库）。
