# BookmarkFlow 全栈体验重塑与性能优化设计规格（2026-12-20）

## 1. 背景与目标

基于当前工作区（`main@30d24b8` + GPT 已推进的两轮未提交改动），本设计围绕**“普通人第一眼看得懂、零心智负担上手，且体积与响应更轻量”**进行三阶段收敛：

1. **阶段 1（债务清零 + 现代桌面工具视觉 + 新手心智破冰）**：清理 GPT 拆分 `ResourcesView.vue` 留下的重复样式与死引用，抽离导出逻辑并补齐单测；将泛黄暖纸 + Windows 锯齿宋体升级为现代无衬线桌面工具视觉体系；消灭“导入书签后默认进入空工作区以为导入失败”的头号体验断层；收敛重复的 `/api/insights/status` 请求。
2. **阶段 2（冗余页面融合 + 全库/正文统一检索 + 重复与待整理排查闭环）**：后端 `GET /api/resources` 向后兼容新增 `duplicates_only` 过滤；将孤岛页 `/search` 收编进 `/resources`（`全部资源` 视图支持 `全部 / 待整理 / 跨来源重复` 一键筛选及 `书签 / 已缓存网页正文` 检索模式切换，子目录搜空支持一键扩搜全库）；将 `/notifications` 合流为 `/monitors` 的 `更新动态` 视图；在默认离线轻量模式（`insightsEnabled !== true`）下自动隐藏顶栏无效入口；原 `/search` 与 `/notifications` 路由平滑重定向。
3. **阶段 3（前端分包瘦身 + 全量 R3 门禁与独立复审验收）**：切断业务代码对 `element-plus` 根组件桶的运行时引用，精简 `vendor-element-plus.js`；通过 `Critical` 质量门禁、Playwright `ui_smoke` 端到端冒烟与 R3 独立子代理复审。

### 非目标
- 不变更 SQLite 数据库表结构或版本号（v3 / v4 零 Schema 迁移）。
- 不变更备份与恢复格式、审计栈回滚语义、MCP 工具列表及出入参契约。
- 不放宽 `SafeFetcher` 白名单、TLS 校验、本机回环绑定等任何安全边界。
- 不操作本机真实浏览器数据或用户生产数据库（所有测试与冒烟均使用临时目录与合成书签）。

---

## 2. 规格与自动化契约兼容约束

经核对 `docs/BookmarkFlow详细设计.md`（§6.4、§8）、`docs/用户手册.md` 与 `frontend/tests/ui-smoke.mjs`，采取**内聚融合 + 契约兼容（方案 A）**，严格保留以下外部锚点与契约：

- **顶栏可见导航文案**：保持 `工作台`（`/workspace`）、`资源管理`（`/resources`）；当且仅当 `insightsEnabled === true` 时显示 `网站监控`（`/monitors`）与消息铃铛按钮。
- **关键交互文本与 DOM 选择器**（`ui-smoke.mjs` 强断言项）：
  - 按钮名称：`导入`、`导出`、`所选去重资源（N）`、`保存修改`、`加载更多`、`查看来源`、`重新导入`、`取消`、`替换并导入`、`清空并替换`。
  - 选择器：`.res-title[title="..."]`、`.res-basket`、`[data-node-key="ws"]`、`[data-node-key="all"]`、`[data-node-key="src-<id>"]`、`.kind-source-folder`、`.import-profile .el-checkbox`。
- **路由向后兼容**：
  - `/search`（含 `?q=<kw>`）重定向至 `/resources?view=all&q=<kw>`。
  - `/notifications` 重定向至 `/monitors?tab=updates`。

---

## 3. 详细设计

### 3.1 现代桌面工具视觉体系（`tokens.css` & `theme.css`）

1. **字体排印**：
   - 主界面字体 `--font-sans`：`"Inter", "PingFang SC", "Microsoft YaHei UI", "Microsoft YaHei", "Noto Sans SC", system-ui, -apple-system, "Segoe UI", sans-serif`。
   - 将 `--font-serif` 对齐至 `--font-sans`，消除未安装思源宋体的 Windows 环境回退至 `SimSun`（中易宋体）产生的笔画锯齿与陈旧感。
   - 所有统计数值、条目计数、相对时间统一启用 `font-variant-numeric: tabular-nums`。
2. **色彩 Token**：
   - **浅色模式（清透中性灰白 + 克制钴蓝强调）**：
     - 画布层级：`--bg: #f5f6f8`（侧栏与底板）、`--bg-elev: #ffffff`（主工作画布与卡片）、`--bg-subtle: #eceef2`、`--bg-muted: #e2e5eb`、`--selected: #e8eefc`。
     - 文本层级：`--text: #14161a`、`--text-2: #525866`、`--text-3: #7b818f`、`--text-4: #a3a9b6`。
     - 边框与焦点：`--border: rgba(20, 22, 26, 0.085)`、`--border-strong: rgba(20, 22, 26, 0.15)`、`--border-focus: rgba(37, 99, 235, 0.45)`、`--focus-ring: rgba(37, 99, 235, 0.38)`。
     - 品牌强调：`--brand: #2563eb`、`--brand-strong: #1d4ed8`、`--tint-brand: rgba(37, 99, 235, 0.10)`、`--tint-brand-strong: rgba(37, 99, 235, 0.18)`。
   - **深色模式（高可读石墨深色）**：
     - 画布层级：`--bg: #111315`、`--bg-elev: #181a1e`、`--bg-subtle: #202329`、`--bg-muted: #2a2e36`、`--selected: rgba(79, 134, 247, 0.16)`。
     - 文本层级：`--text: #ecedef`、`--text-2: #a9b0bc`、`--text-3: #7c8492`、`--text-4: #565d6a`。
     - 品牌强调：`--brand: #4f86f7`、`--brand-strong: #6b9bff`、`--tint-brand: rgba(79, 134, 247, 0.18)`、`--tint-brand-strong: rgba(79, 134, 247, 0.28)`。
3. **布局降噪**：
   - 将 `ResourcesView.vue` 顶部的多条大型 `el-alert` 替换为紧凑型单行内联提示条（`.res-status-strip`），把首屏垂直空间还给书签列表。

### 3.2 心智引导与空状态设计（阶段 1）

1. **已导入来源但工作区为空时的破冰引导**（`ResourceTable.vue` / `ResourcesView.vue`）：
   - 触发条件：`rowContext === 'workspace' && rows.length === 0 && !keyword && sourceCount > 0`。
   - 呈现文案：
     - 标题：`整理目录还是空的`
     - 说明：`已导入 ${sourceCount} 个浏览器来源（共 ${allCount} 条书签），原书签安全保存在左侧只读来源中。你可以先浏览全部书签，或将左侧来源目录拖入此处自由整理。`
     - 操作按钮：主按钮 `查看全部书签 (${allCount})`（切换选中左侧 `all` 节点）、次按钮 `导入书签`（打开导入弹窗）。
2. **目录内筛选无结果时的跨库扩搜出口**：
   - 触发条件：`view.kind !== 'all' && rows.length === 0 && keyword.trim().length > 0`。
   - 操作按钮：除 `清空筛选` 外，并列提供主按钮 `在全部书签中搜索「${keyword.trim()}」`（切换至 `all` 视图并保留当前搜索词立即检索）。
3. **界面文案去底层术语化**：
   - 左侧树分组与徽标：保持节点键不变，将生硬技术词汇在辅助说明中转化为直白表达（工作区提示“自由归档，不影响原浏览器”，来源提示“原浏览器只读备份，可拖入工作区”）；工作台“按栈撤销”改为“可逐步撤销最近修改”。
4. **共享 `useInsightsStatus` 状态单例**（`frontend/src/composables/insights.ts`）：
   - 统一缓存 `/api/insights/status` 请求 Promise，`App.vue`、`WorkspaceView.vue`、`ResourcesView.vue`、`MonitorsView.vue`、`CommandPalette.vue`、`SettingsDialog.vue` 共享同一份响应式状态，消除路由切换重复请求与初始闪烁。

### 3.3 GPT 遗留拆分收口（阶段 1）

1. **`ResourcesView.vue` 与 `ResourceTable.vue` 样式解耦**：
   - 将行悬停显示拖拽手柄与操作按钮规则（`:deep(.el-table__row:hover) .res-handle`、`:deep(.el-table__row:hover) .res-row-actions`、`:deep(.el-table__row:focus-within) .res-row-actions`）内聚进 `ResourceTable.vue`。
   - 删除 `ResourcesView.vue` 中已迁移到 `ResourceTable.vue` / `ResourceTreeSidebar.vue` 的 ~190 行重复 scoped CSS 及死 import（`formatRelativeTime`、`rowFromNode`、`rowFromResource`、`SourceMeta`）。
2. **导出职责抽离**：
   - 新建 `frontend/src/composables/resourceExport.ts`（`useResourceExport`），封装工作区/目录/所选条目/去重资源/来源快照导出及 `source_fields_unknown` 409 降级确认流程。
3. **工作区与单元测试补齐**：
   - 删除临时差异快照 `work/current-working-tree.diff`（及空目录 `work/`），统一受影响文件的换行符。
   - 新增 `frontend/tests/formatAndResources.test.mjs`，覆盖 `format.ts` 新增纯函数（`formatShortUrl`、`urlMonogram`、`computeDiffLines`、`formatRelativeDate`）及 `useResourceList` / `useResourceExport` 核心竞态与降级分支。

### 3.4 冗余页面融合与跨库筛选闭环（阶段 2）

1. **后端 `GET /api/resources` 原生重复项过滤**：
   - 在 `backend/app/api/resources.py` 与 `backend/app/services/library/resources.py::list_resources` 增加可选布尔参数 `duplicates_only: bool = False`（默认 `False`，完全向后兼容）。
   - 当 `duplicates_only=True` 时，向 `search_resource_page` 追加子句：
     ```sql
     r.id IN (
         SELECT i.resource_id FROM items i
         GROUP BY i.resource_id
         HAVING COUNT(DISTINCT i.source_id) > 1
     )
     ```
     该定义与 `backend/app/services/stats.py` 的 `duplicates_cross_source` 严格一致，确保工作台卡片数字与筛选列表 `total` 100% 吻合。
   - 同步更新 `docs/BookmarkFlow详细设计.md` §6.4 参数表及前端 `api.resources.list` 类型签名。
2. **收编 `/search` 进入 `/resources`（`全部资源` 视图增强）**：
   - URL 查询参数支持：`?view=all`、`?filter=all|unfiled|duplicates`、`?mode=bookmarks|content`、`?q=<keyword>`（读取后保持或按需同步，且不破坏既有 `?source=<id>` 一次性消费行为）。
   - 当 `view.kind === 'all'` 时，工具栏展示分段筛选胶囊：
     - `全部`（默认）
     - `待整理`（请求 `in_workspace: false`）
     - `跨来源重复`（请求 `duplicates_only: true`）
   - 当 `view.kind === 'all' && insightsEnabled` 时，搜索框旁提供 `搜书签 | 搜网页正文` 切换：
     - `搜书签`：走现有 `ResourceTable`（可直接勾选进选择篮、批量加入工作区、导出、打开内联详情抽屉）。
     - `搜网页正文`：复用安全纯文本高亮分段渲染 `ContentSearchHit` 列表（绝不使用 `v-html`），点击条目直接在右侧内联 `ResourceDrawer` 打开对应 `resource_id` 详情。
   - `WorkspaceView.vue` 四张统计卡精确联动：
     - `资源总数` → `/resources?view=all`
     - `工作区条目` → `/resources`
     - `跨来源重复` → `/resources?view=all&filter=duplicates`
   - 路由 `/search` 重定向到 `/resources` 对应查询参数，移除孤岛视图 `SearchView.vue`。
3. **收编 `/notifications` 进入 `/monitors`（`网站监控` 双视图合流）**：
   - 抽离原 `NotificationsView.vue` 主体为 `frontend/src/components/MonitorUpdatesPanel.vue`。
   - 在 `MonitorsView.vue` 顶部标题栏加入分段视图切换：`监控任务`（`tab=tasks`） | `更新动态`（`tab=updates`，带未读徽标）。
   - `App.vue` 顶栏消息铃铛、`WorkspaceView.vue` 最新网页动态卡片统一跳转 `/monitors?tab=updates`；在 `MonitorUpdatesPanel` 点击“查看监控任务”直接切回同一页 `tab=tasks` 并选中目标 `taskId`。
   - 路由 `/notifications` 重定向到 `/monitors?tab=updates`，移除重复页面 `NotificationsView.vue`。

### 3.5 前端分包瘦身与 R3 门禁验收（阶段 3）

1. **切断 Element Plus 全量组件桶**：
   - 将 `frontend/src/**` 中所有运行时的 `import { ElMessage, ElMessageBox } from 'element-plus'` 替换为精确 ESM 子路径（`element-plus/es/components/message/index.mjs`、`element-plus/es/components/message-box/index.mjs`；`import type` 类型导入不产生运行时代码）。
   - 移除 `frontend/vite.config.ts` 中将 `^element-plus$` 指向全量桶 `element-plus/es/components/index.mjs` 的别名，确保 Rollup 仅打包 `elementPlus.ts` 显式注册的 25 个组件，彻底剔除未使用的重型组件（DatePicker、ColorPicker、Cascader、Calendar、Transfer、Slider 等）。
   - 更新 `frontend/tests/elementPlus.test.mjs`，新增源码扫描断言：禁止 `src/` 内出现非 `import type` 的 `'element-plus'` 根包导入，防止全量桶回潮；记录构建前后 `vendor-element-plus.js` 体积对比。
2. **全量门禁与 R3 独立复审**：
   - 运行 `./scripts/quality.ps1 -Mode Critical`（覆盖迁移、备份恢复、WAL、事务回滚、数据完整性、Host/Origin 与审计撤销全部专项）。
   - 在合成书签与临时数据库上运行 Playwright 端到端冒烟测试（`ui-smoke.mjs`）。
   - 启动独立只读 `research` 子代理对相对 `HEAD` 的完整 diff 执行 R3 安全、数据不变量与前端竞态复审，修复所有 High/Medium 问题后再交付。

---

## 4. R3 风险边界与回滚预案

- **允许修改范围**：`frontend/src/**`、`frontend/vite.config.ts`、`frontend/tests/**`、`backend/app/api/resources.py`、`backend/app/services/library/resources.py`（及复核 GPT 已修改的 `audit.py`、`sources.py`、`stats.py`）、`backend/tests/**`、`docs/BookmarkFlow详细设计.md`（§6.4 / §8 同步说明）、`docs/engineering/**`。
- **禁止触碰范围**：`backend/app/db.py` Schema/迁移、`backend/app/services/backup.py`、`backend/app/mcp/server.py`、`backend/app/services/web/fetcher.py`、`desktop/src-tauri/**`。
- **异常与竞态边界**：
  - `duplicates_only` 与 `in_workspace`、`source_id`、`q` 任意组合时，`COUNT(*)` 与分页行列表在同一 `db.read_snapshot()` 内执行，总数与分页严格一致。
  - 快速切换 `全部 / 待整理 / 跨来源重复` 或 `搜书签 / 搜网页正文` 时，通过单调递增 `seq` 丢弃过期响应，绝不串页覆盖。
  - `insightsEnabled === false` 时手工输入 `/monitors` 或 `/notifications` URL 仍保留友善的未开启说明卡片与返回工作台按钮，不出现空白页或控制台报错。
- **回滚方案**：全程零数据库结构变更、零真实用户数据接触；任何阶段异常均可通过 Git 按文件无损回退至 `main@30d24b8`。


---

## 5. 实施与门禁验收记录（2026-12-20）

### 5.1 门禁执行结果
- **`./scripts/quality.ps1 -Mode Critical`**（`UV_PROJECT_ENVIRONMENT=E:\xitonghuanjinbianliang\uv\envs\bookmarkflow`）：**8 通过 / 0 失败**（`Backend lock`、`Python 3.12`、`Ruff`、**666 项 pytest**、**176 项 Critical 回归**、`TypeScript`、**32 项前端单测**、`Vite build`）。
- **Playwright 端到端 UI 冒烟**（`uv run --project backend --no-sync pytest backend/tests/ui_smoke.py -q`）：**1 passed**（覆盖合成书签导入、所选导出、409 快照冲突恢复、抽屉并发保存、浏览器扫描空导入确认与树拖拽复制）。
- **前端构建与体积指标**：
  - Vite 转换模块数由 `1827` 降至 `1305`（-522 个未用 Element Plus 桶模块），构建耗时由 `13.00s` 降至 `8.56s`。
  - 消除独立 `SearchView` 与 `NotificationsView` 路由分包，新增 `elementPlus.test.mjs` 守卫单测禁止业务代码再引入 `'element-plus'` 根包运行时导入。

### 5.2 独立 R3 复审结论与处置
独立只读子代理（`Independent R3 Reviewer`）对相对 `HEAD` 的全部工作区改动完成审计，所有问题已全部清零（**0 High / 0 Medium / 0 未解决 Low**，R3 独立复审通过）：
- **High**：0 项（后端单快照一致性、`duplicates_only` SQL 静态安全与统计口径一致、零 `v-html` XSS、异步 `seq` 守卫、离线 v3 回退与 `ui-smoke.mjs` 契约全部通过）。
- **Medium（1 项，已清零）**：已回退 GPT 先前在 `frontend/package.json` / `frontend/package-lock.json` 中引入的 `"playwright": "^1.66.1"` 开发依赖（CI 与干净安装均不需要，`ui_smoke.py` 保持按需外部运行），消除依赖膨胀风险。
- **Low（4 项，已全部清零）**：
  1. `MonitorFormDialog.vue::searchBookmarks` 补齐 `searchSeq` 防竞态守卫（已修复）。
  2. `composables/insights.ts::ensureInsightsStatus` 补齐 `statusSeq` 防止强制刷新被旧请求覆盖（已修复）。
  3. `composables/resourceExport.ts::exportScope` 补齐 `if (exporting.value) return` 重入守卫（已修复）。
  4. 将 `.antigravityignore` 写入 `.git/info/exclude` 保持本机索引优化有效且不污染 Git 状态与风险扫描（已处理）。

### 5.3 未验证项
- `Release` 模式的干净安装与人工桌面视觉走查（浅色/深色主题观感、窗口缩放与桌面托盘交互）待用户本地启动预览后确认。
