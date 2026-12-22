# 更新日志

本文件记录 BookmarkFlow 的主要变更。

## [Unreleased]

## [0.3.0] - 2026-12-22

> 桌面安装包版本 `0.3.0`，后端服务版本 `0.2.0`，数据库 `schema_version=4`（默认 Web 模式保持 `schema_version=3` 隔离）。

### Added
- 现代桌面工具视觉体系：清透中性灰白浅色与石墨深色主题、无衬线字体与等宽数字、紧凑状态提示条；已导入来源但工作区为空时显示「破冰引导」，可先浏览全部书签或把左侧来源目录拖入工作区。
- 冗余页面融合与检索闭环：`/search` 并入资源页（全部资源支持「全部 / 待整理 / 跨来源重复」筛选及书签 / 网页正文检索切换，子目录搜空可一键扩搜全库），`/notifications` 并入监控页「更新动态」视图，旧路由平滑重定向；后端 `GET /api/resources` 向后兼容新增 `duplicates_only` 过滤。
- 命令面板（`CommandPalette`）、统一设置弹窗（`SettingsDialog`）、监控更新面板（`MonitorUpdatesPanel`）、资源表格 / 树侧栏拆分组件与共享 `useInsightsStatus` 状态单例。
- 默认关闭的 MCP 写权限（`BOOKMARKFLOW_MCP_WRITE_ENABLED=true` 时在 `/agent/mcp` 额外注册工作区整理工具，仅改工作区、记录 mcp 审计并支持撤销）。
- 可选隔离浏览器渲染，用于显式开启的监控任务。
- 桌面端导出能力（引入 `tauri-plugin-dialog`）。
- 显式本机回环抓取代理配置，并接入桌面端配置卡片。
- 新品牌图标（桌面端 PNG/ICO 与安装包图标，主色 `#F2764F`）；应用内更换品牌标记并移除原生黑色标题栏，将拖拽区与窗口控制按钮集成到顶部栏。

### Changed
- 切断业务代码对 `element-plus` 根包的运行时引用，Vite 转换模块数由 1827 降至 1305。
- 将 `monitors` 服务按职责拆分为模型、预览与调度子模块。

### Fixed
- 为独立 Sidecar 打包 `certifi` 根证书束，修复 TLS 校验失败。

## [0.2.1] - 2026-12-19

> 桌面安装包版本 `0.2.1`，后端服务版本 `0.2.0`，数据库 `schema_version=4`（默认 Web 模式保持 `schema_version=3` 隔离）。

### Added
- 监控基础设施（第一阶段）：将 `MonitorScheduler` 接入 FastAPI 应用生命周期（自动启动/优雅停止/异常恢复/重启补跑）；新增数据库持久化授权抓取白名单（`fetch_allowlist` 表与 REST CRUD，`SafeFetcher` 动态合并，备份恢复时自动禁用）；完善监控任务新建（支持已有书签或直接输入新网址）、编辑、删除、暂停、恢复、立即检查与失败重试上限控制。
- 独立网站监控中心（第二阶段）：新增前端 `/monitors`「网站监控」页面（暖纸浅色/深色主题、后台调度状态、搜索/筛选/排序、新建/编辑任务弹窗、授权网站白名单管理弹窗、变化详情前后对比 Diff 视图与历史运行日志）；新增 7 种确定性监控模式（可用性/HTTP状态、新增链接、关键词、全页正文、CSS 选择器区域、JSON API 字段、RSS/Atom 更新）；支持监控试抓预览（`POST /api/insights/monitors/preview`）与从书签一键快捷创建监控。
- 统一通知系统（第三阶段）：新增应用内消息中心（`/notifications` 页面与顶栏未读角标），支持未读/已读管理、变化详情前后对比、跳转原站、自定义通知条件（开关、事件类型、关键词过滤、免打扰时段）、基于唯一键的通知去重，以及 Windows 原生通知 / Webhook / 飞书机器人渠道扩展接口（含敏感信息打码与恢复时自动禁用外部渠道）。
- 桌面产品化与安全升级（第四阶段）：新增显式 `python -m app --migrate-v3-to-v4` 升级命令（`BEGIN IMMEDIATE` 锁下先生成独立固定备份 `*-v3.db`，原子升级并可回退）；新增 `desktop/src-tauri/` Tauri 2 桌面工程（单实例、系统托盘、关闭窗口后台运行、开机自启、Windows 原生桌面通知、Sidecar 后端进程管理与崩溃退避重启、保留 MCP 接入）、前端桌面运行状态卡片（`DesktopRuntimeCard.vue`）及一键打包脚本 `scripts/build-desktop.ps1`。
- UX 与性能打磨：工作台新增轮换备份查看器与桌面数据目录一键复制、防抖即时搜索与最近查询、URL 清理、路由懒加载与 Element Plus 按需引入（全站 JS+CSS gzip 体积下降约 39.3%）。
- 工程文档与回归测试：新增 `backend/tests/test_monitor_center.py`、`backend/tests/test_notifications.py`、`frontend/tests/desktop.test.mjs`、`frontend/tests/elementPlus.test.mjs`、`frontend/tests/monitorPreview.test.mjs` 及 `docs/engineering/monitor-center-progress.md`、`docs/engineering/desktop-acceptance-0.2.1.md`、`docs/engineering/monitor-preview-review.md`。

### Fixed
- 修复 Tauri WebView2 启用原生 `dragDropEnabled` 导致 HTML5 目录树拖拽失效的问题，以及来源树/工作区树拖拽目标校验与状态一致性。
- 修复桌面端 IPC 就绪判定、健康接口 `schema_version` 报告口径与 NSIS 打包防遗漏前端产物检查。

## [2026-12-17]

### Added
- 阶段 A–F：重导安全、网页洞察（受控抓取、快照与健康、持续监控、知识卡片与证据核验、正文检索）、REST/MCP/UI 接入；竞赛模式默认关闭，独立 v4 数据库，v4 下 MCP 共 9 个只读工具。
- 阶段 G：统一明暗主题、Ctrl+K 快捷键、跨页面状态与竞态防护。
- 仓库规范：MIT 许可证、`.env.example`、安全策略、贡献指南、行为准则、架构说明、Issue/PR 模板与 Dependabot 配置。

### Changed
- README 进度与目录结构按实际已实现能力更新。
- 质量门禁（`scripts/quality.ps1`）与 GitHub Actions CI 覆盖后端与前端检查。

## [2026-12-12]

### Added
- 阶段 0–1 资源底座：多来源导入、工作区整理、导出、撤销与备份、只读 MCP 工具。
- 书签结构保真与有序工作区。
