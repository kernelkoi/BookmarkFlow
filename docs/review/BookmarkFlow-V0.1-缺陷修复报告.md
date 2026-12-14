# BookmarkFlow V0.1 缺陷修复报告

- 依据：`docs/review/BookmarkFlow-V0.1-审查报告.md`（F01–F12）
- 修复日期：2026-12-14
- 范围：仅修复已知缺陷、建立稳定基线；未开发 V0.2，未提交 Git，未推送，未执行真人验收判定
- 状态口径：已修复并自动化验证 / 已修复待真人验证 / 原本已修复 / 部分修复 / 暂缓 / 需要用户决策

## 一、修复前 Git 状态

- 分支 `main`，基线提交 `661feff fix: 清理终审遗留的 6 项小问题`。
- 工作区已有未提交改动（含用户此前自行编辑的导出范围选择、`提交资料/` 删除等），本次修复在其上增量进行，未覆盖、未回退这些改动。
- `提交资料/` 虽已从磁盘移除，但仍有大量文件被 Git 索引跟踪，状态显示为 `D`（已删除未暂存）。
- `docs/review/` 为未跟踪目录，已存在审查报告一份。
- 未做任何 history 重写、reset 或 force-push。

## 二、修复后 Git 状态

- 修改文件 29 个 + `.gitignore`，`git diff --shortstat`：`29 files changed, 848 insertions(+), 115 deletions(-)`；另有 `docs/review/` 未跟踪（本报告新增）。
- `提交资料/` 的 2xx 个路径已执行 `git rm -r --cached -- 提交资料`，索引中跟踪数归零，暂存为 `D` 删除；磁盘目录保持用户删除后的状态，未恢复、未重建。
- 根 `.gitignore` 增加 `/提交资料/`，防止后续误提交。
- 全部改动停留工作区，**未提交、未推送**，等待用户确认。

## 三、缺陷处理总览

| 编号 | 缺陷 | 状态 |
| --- | --- | --- |
| F01 | 导出丢书签结构快照 | 已修复并自动化验证 |
| F02 | 购物车/选择集导出与计数不一致 | 部分修复：后端选择集导出与计数已自动化验证；前端计数提示、购物车清理待真人验证 |
| F03 | 来源分页未携带 revision，翻页混入新数据 | 已修复待真人验证（前端行为，无前端自动化测试） |
| F04 | 结构复制误拒空标题/超长名称并整体失败 | 已修复并自动化验证 |
| F05 | 比赛交付资料 | 暂缓（待比赛版本冻结后处理） |
| F06 | 多来源导入部分失败拖垮整批 | 已修复并自动化验证（后端）；前端失败态展示待真人验证 |
| F07 | 备份/恢复无校验、README 数据路径错误 | 已修复并自动化验证（含 CLI 实测） |
| F08 | MCP 信任边界 | 原本已修复（Host/Origin/无 location 泄露均已实现并测试），本次仅补充文档说明 |
| F09 | MCP 搜索 N+1、folders 无上限 | 已修复并自动化验证 |
| F10 | 前端异步竞态（抽屉/移动/删除） | 部分修复：竞态守卫已加，待真人验证 |
| F11 | 导入 O(N²)、子树导出整源读取、批量删除逐条 | 部分修复：导入已线性化并测试；后两项暂缓，需用户决策 |
| F12 | 文档与构建一致性 | 部分修复：路径/工具数已更正；构建分包暂缓；用户手册存在超前章节，需用户决策 |

## 四、逐项修复说明

### F01 导出保真（已修复并自动化验证）
- 根因：导出 SQL 直接取 `resources` 当前标题/URL，丢失工作区节点的 `original_title`/`original_url` 快照。
- 改动：`backend/app/services/export.py` 的 `_ITEMS_SQL` 改为 `COALESCE(w.original_title, r.title)`、`COALESCE(w.original_url, r.url)`；`export_nodes` 文档说明「条目=快照，资源=去重后的当前值」。
- 验证：`backend/tests/test_export.py` 新增 `test_selected_items_export_keeps_the_snapshot_like_the_whole_tree`。

### F02 选择集导出与计数（部分修复）
- 根因：导出只支持整棵树；选择集导出缺少「已导出/跳过」反馈；导入替换来源后购物车残留旧条目。
- 改动：
  - `backend/app/api/resources.py`：导出响应新增 `X-BookmarkFlow-Exported`、`X-BookmarkFlow-Skipped` 头。
  - `frontend/src/api/index.ts`：`exportHtml` 解析两个计数。
  - `frontend/src/views/ResourcesView.vue`：菜单同时提供「所选工作区条目」「所选去重资源」，导出后提示实际导出/跳过数。
  - `frontend/src/composables/basket.ts` 新增 `removeSource(sourceId)`；`ImportDialog.vue` 与 `WorkspaceView.vue` 在成功替换/删除来源后清理购物车。
- 验证：`test_api_resources.py::test_a_selection_export_reports_exported_and_skipped_counts`；前端计数与购物车清理需真人点击验证。

### F03 来源分页 revision（已修复待真人验证）
- 根因：前端来源子级分页未传 `expected_revision`，翻页期间来源被重扫会混入新数据。
- 改动：`frontend/src/views/ResourcesView.vue` 的 `fetchChildPage(offset, expectedRevision)` 携带期望版本；`loadRows` 遇 409 `source_snapshot_changed` 时提示并整表刷新。
- 验证：依赖真人操作（导入→翻页→重扫来源）。后端冲突语义已有测试覆盖。

### F04 结构复制保真（已修复并自动化验证）
- 根因：结构复制复用了手动创建/重命名的名称校验，空标题或超长名称会 422 并整批回滚；而结构复制本应原样保留浏览器书签的名称。
- 改动：`backend/app/services/library/workspace.py` 新增 `MAX_FAITHFUL_LENGTH = 4096`、`_faithful_name`、`_faithful_title`；结构复制（含文件夹引用路径与 `_copy_exact_nodes`）改用保真校验，仅拒绝病理级超长（>4096）输入；手动创建/重命名仍走原 `_checked_name`。
- 验证：`test_workspace.py` 以 `test_exact_copy_keeps_blank_and_long_names_and_titles_verbatim`、`test_exact_copy_refuses_only_a_pathological_length` 替换原 422 断言测试（属规格变更，非降低标准）。

### F06 导入部分成功（已修复并自动化验证）
- 根因：单个来源写入失败抛异常，整批导入中断，已成功的来源也拿不到报告。
- 改动：`ImportReport` 与 `ImportReportOut` 新增 `ok`/`error`/`error_code`；`sources.py` 新增 `_import_or_report`、`_failed_report(source_id=0)`，逐来源捕获 `ApiError`（保留错误码）与其他异常（`import_failed`）；前端 `ImportDialog.vue` 显示失败行与「部分成功 X 成功 / Y 失败」，`format.ts` 渲染失败文案。
- 验证：`test_sources.py` 更新 `test_a_failure_while_writing_the_mirror_changes_nothing`，新增 `test_a_failed_source_does_not_sink_the_batch_and_retry_is_safe`；`test_api_sources.py` 契约补 `ok/error/error_code`；前端展示待真人验证。

### F07 备份/恢复与路径（已修复并自动化验证）
- 根因：恢复入口缺失完整性/库身份校验，可能恢复错文件或覆盖运行中的库；README 写的 `backend/data/` 与实际 `data/` 不符。
- 改动：`backend/app/services/backup.py` 新增 `_integrity_ok`、`_looks_like_library`、`restore_backup`（拒绝缺失/非本库/自身；检测到未合并 `-wal` 时拒绝；恢复前自动留 `before-restore` 安全副本；先暂存再替换并清理旧 `-wal/-shm`）；`backend/app/__main__.py` 新增 `--restore` 并在 `main()` 中先于 schema 初始化执行。
- 验证：`test_backup.py` 新增 3 个恢复测试；CLI 实测 `python -m app --restore data/backups/does-not-exist.db` 输出「恢复失败：备份文件不存在」并以退出码 1 结束；README 路径已更正为 `data/bookmarkflow.db`、`data/backups/`。

### F08 MCP 信任边界（原本已修复）
- 现状确认：`backend/app/main.py` 已做 loopback Host 校验与写请求 Origin 校验；`list_sources` 返回字段不含 `location`。相关行为在 `test_api_system.py`、`test_mcp.py` 已有断言。
- 本次仅更新 README/详细设计中的 MCP 说明（五个工具、关键词而非向量检索），未改代码。

### F09 MCP 规模问题（已修复并自动化验证）
- 根因：`search_bookmarks` 对每条结果逐个 `get_resource`（N+1）；`list_folders` 无分页上限。
- 改动：`services/library/resources.py` 新增批量 `get_resource_details(db, ids)`（资源、出现位置、工作区目录、文件夹路径均批量查询）；`mcp/server.py` 的 `_search_rows` 改用批量详情；`list_folders` 新增可选 `limit`/`offset`（默认全量、上限 500，向后兼容），同步更新工具描述。
- 验证：`test_resources.py::test_batch_details_match_one_by_one`；`test_mcp.py::test_list_folders_supports_bounded_paging`；原契约测试参数表更新为 `{"source_id","limit","offset"}`。

### F10 前端竞态（部分修复）
- 根因：快速切换抽屉/移动/删除时，旧请求晚到会覆盖新状态；移动/复制入口无并发闸门。
- 改动：
  - `ResourceDrawer.vue`：`openSeq` 序号，`show(resource, seq?)` 丢弃过期响应。
  - `ResourcesView.vue`：`dropRow`/`moveRow` 入口加 `acting` 守卫与锁，`finally` 释放；`dropRow` 仅在真实移动分支置锁，保证「拖拽复制」不被误拦。
- 验证：`vue-tsc` 与 `vite build` 通过；交互时序需真人验证（快速连续操作）。

### F11 性能（部分修复）
- 已修复：导入 `_write_mirror` 的文件夹 GUID/根类型每节点重扫（O(N²)）→ 一次性预读并在插入时增量维护；`test_sources.py::test_wide_and_deep_trees_import_in_linear_time` 覆盖。
- 暂缓（需用户决策）：
  1. 子树导出仍按整源节点读取后再筛子树——改为递归 CTE 会改动导出 SQL 结构与边界语义（重复 URL、多根），需确认后实施。
  2. 批量删除仍逐条执行并逐条备份——改成单事务/单备份会改变撤销粒度与备份策略，涉及数据安全语义，不宜未经确认变更。

### F12 文档与构建（部分修复）
- 已更正：README 目录树移除 `提交资料/`、数据路径改为 `data/`、MCP 工具数改为五个并注明关键词检索、备份/恢复命令；`详细设计` 存储行注明「LIKE 关键词，当前无 FTS5/向量」；`用户手册` 数据库路径。
- 暂缓：Vite 构建主包 >500 kB 的告警（`index.js 1,349.65 kB / gzip 437.24 kB`）——拆包属构建策略调整，本次不做。
- 需要用户决策：`docs/用户手册.md` 的「资源健康与监控」「LLM 配置」「语义检索」章节描述的是 V0.2 规划能力，与比赛版实际功能不符；整章删除还是标注「规划中」，由用户决定。

## 五、新增/修改的测试

- 新增：`test_export.py::test_selected_items_export_keeps_the_snapshot_like_the_whole_tree`；`test_sources.py::test_a_failed_source_does_not_sink_the_batch_and_retry_is_safe`、`::test_wide_and_deep_trees_import_in_linear_time`；`test_workspace.py` 两个保真复制测试；`test_api_resources.py::test_a_selection_export_reports_exported_and_skipped_counts`；`test_backup.py` 三个恢复测试；`test_resources.py::test_batch_details_match_one_by_one`；`test_mcp.py::test_list_folders_supports_bounded_paging`。
- 更新：`test_api_sources.py`（报告契约）、`test_sources.py`（失败语义）、`test_mcp.py`（list_folders 参数契约）。
- 未删除任何仍然有效的测试；唯一替换是 F04 的旧 422 断言测试，属规格变更。

## 六、自动化验证结果

| 检查 | 命令 | 结果 |
| --- | --- | --- |
| 后端全量测试 | `cd backend && uv run python -X utf8 -m pytest` | **462 passed, 1 warning**，约 67s（warning 为 Starlette TestClient/httpx 弃用提示，非失败） |
| 后端静态检查 | `uv run ruff check app tests` | 全部通过，无告警 |
| 前端类型检查 | `cd frontend && npx vue-tsc --noEmit` | 通过（无输出） |
| 前端生产构建 | `npx vite build` | 成功：`index.js 1,349.65 kB (gzip 437.24 kB)`、CSS 395.80 kB；仅 chunk 体积提示 |
| 恢复 CLI 冒烟 | `uv run python -X utf8 -m app --restore data/backups/does-not-exist.db` | 正确拒绝，退出码 1 |

未执行：真实浏览器全流程自动化、真实用户书签库上的操作。测试全部使用临时数据库与合成数据，未触碰真实库。

## 七、暂缓项与原因

- **F05 比赛交付资料**：按任务要求等比赛版本冻结后再处理；`提交资料/` 不恢复、不重建。
- **F11 子树导出 SQL 化、批量删除单事务化**：改变导出/撤销语义与备份策略，需用户确认后实施。
- **F12 构建分包**：非缺陷，属构建优化。
- **用户手册超前章节**：涉及产品口径，需用户决定。

## 八、需要真人验收的项目

1. F02：选择集导出计数提示、导入替换后购物车清理、资源视图导出菜单两项范围。
2. F03：来源翻页过程中触发重扫，确认 409 提示与自动刷新。
3. F06：构造一个坏文件 + 若干好文件混合导入，确认「部分成功」与失败行展示。
4. F07：按 README 命令做一次真实恢复（先停服务），确认安全副本生成与数据可用。
5. F10：快速连续切换资源抽屉、连续拖动移动/复制、快速删除，确认无错位与重复操作。
6. 全链路：启动 → 导入 → 工作区整理 → 导出 HTML → MCP 客户端调用五个工具。

## 九、当前启动命令

```powershell
# 一键启动（自动装依赖、缺前端产物时构建、起服务、打开浏览器）
powershell -ExecutionPolicy Bypass -File scripts\start.ps1

# 开发模式（后端热重载 + Vite，http://localhost:5173）
powershell -ExecutionPolicy Bypass -File scripts\dev.ps1
```

- 默认地址 `http://127.0.0.1:8000`；`start.ps1` 支持 `-Port`、`-DataDir`、`-Rebuild`、`-NoBrowser`。
- 后端也可直接：`cd backend && uv run python -m app`，支持 `--host`、`--port`、`--reload`、`--restore <备份文件>`。
- 环境变量：`BOOKMARKFLOW_DATA_DIR`、`BOOKMARKFLOW_HOST`、`BOOKMARKFLOW_PORT`、`BOOKMARKFLOW_MAX_UPLOAD_MB`、`BOOKMARKFLOW_BACKUP_KEEP`。
- 前端：`cd frontend && npm run dev`（Vite 端口 5173，代理 `/api`、`/agent`）。

## 十、隔离验收环境命令

使用独立数据目录，不触碰真实库：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start.ps1 -Port 8001 -DataDir E:\code_project\claude\BookmarkFlow\.tmp-acceptance-data
```

或直接用环境变量：

```powershell
$env:BOOKMARKFLOW_DATA_DIR = "E:\code_project\claude\BookmarkFlow\.tmp-acceptance-data"
cd E:\code_project\claude\BookmarkFlow\backend
uv run python -X utf8 -m app --port 8001
```

配合开发前端时，将 Vite 代理目标指向 8001 或直接用 `http://127.0.0.1:8001` 的 REST 接口验收。验收结束后删除 `.tmp-acceptance-data` 即可，真实库不受影响。

## 十一、真实数据库与备份位置

- 主库：`E:\code_project\claude\BookmarkFlow\data\bookmarkflow.db`（含 WAL/SHM）。
- 自动备份：`E:\code_project\claude\BookmarkFlow\data\backups\`（当前保留 `before-reimport`、`before-remove-source` 等副本）。
- 迁移备份：`E:\code_project\claude\BookmarkFlow\data\backups-migration\`。
- `backend/data\` 下仅有旧的 `bookmarkflow.demo.bak`，不是运行库，未改动。

## 十二、提交资料 Git 追踪处理结果

- 磁盘目录保持用户删除后的状态，未恢复、未从历史取回。
- 执行 `git rm -r --cached -- 提交资料`：索引中跟踪文件数为 0，删除已暂存。
- 根 `.gitignore` 新增 `/提交资料/`。
- 未改写历史、未 force-push。
- 全仓检查：README、启动脚本、开发文档对 `提交资料/` 无运行依赖；仅 `docs/plan-重构-阶段0-1.md` 存留一处历史性提及，属历史记录，不影响运行。

## 十三、风险与兼容性说明

- **数据库结构未变**，无迁移；现有真实库可直接使用。
- **API 契约**：导入报告新增可选字段 `ok/error/error_code`；`list_folders` 新增可选 `limit/offset`，旧客户端不传参数行为不变。均为向后兼容扩展。
- **行为变更**：结构复制不再因空标题/长名称整体 422，仅拒绝 >4096 的病理输入——这是 F04 的修复目标，已有测试固定。
- **导入失败语义**：单个来源失败改为报告 `ok=false` 而非抛错中断批次；调用方需读取报告判断，API 状态码仍为成功。
- **恢复操作**：检测到未合并 `-wal` 会拒绝恢复，需先停服务；恢复前自动生成 `before-restore` 备份，可回退。
- **未验证边界**：前端交互类修复（F02/F03/F06 展示/F10）无前端自动化测试，仅通过类型检查与构建；真实 Chrome 书签目录的极端结构、超大库导出性能未做实测。
- 本次未提交、未推送、未开发 V0.2；等待用户确认后再决定提交与后续。
