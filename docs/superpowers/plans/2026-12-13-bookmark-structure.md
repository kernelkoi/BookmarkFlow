# BookmarkFlow 书签结构保真实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 保留来源原始混排、可取证字段和节点身份，提供能精确复制、移动、撤销和导出的有序工作区。

**Architecture:** 继续使用四张节点表和资源表；把同父目录的 `position` 变为两种节点共用的序号。共享节点模块负责顺序、作用域和经典接口投影；来源与工作区分别负责快照替换和编辑事务，REST、MCP、导出及 Vue 不重复业务规则。

**Tech Stack:** Python ≥3.12、SQLite/WAL、FastAPI、MCP SDK、pytest/ruff、Vue 3/TypeScript/Element Plus/Vite。

**Spec:** [已确认设计规格](../specs/2026-12-13-bookmark-structure-design.md)。基线 `5e5c27059a42`；本文件不授权执行。计划获批后只在合成数据或已批准的副本上开发和演练；真实库升级、提交和推送均需另行授权。

## Global Constraints

- 保留多来源隔离、来源只读、独立工作区、SQLite 分表和 REST/MCP 共享服务层。不重建数据层，不添加浏览器回写，不引入 Chromium 运行依赖。
- 作用域内的 `parent_id=0` 表示虚拟根，节点按 `{kind, id}` 区分，`resource_id` 只标识去重资源。有效作用域内同父的两张节点表共用从 0 开始的连续 `position`。
- 未知原地址是 `null`，不是空串或共享资源地址；工作区保真副本不依赖来源行存活。保留当前 URL 接受与安全规则，报告过滤项。
- 旧 `/tree`、`/items` 和 `PATCH position` 保留范围与同类型位置语义；普通新增重复仍返回 `409 already_in_folder`。既有 MCP 四个工具保持参数与结果兼容，不增加写工具。
- 旧数据不猜顺序、原字段或身份；升级备份独立保留，旧撤销记录只封存不复用，迁移失败完整回滚。拒绝未识别的库版本。
- 任务 1–6 之间不发布中间版本。不得用应用默认 `data/` 或默认用户浏览器路径做验证；运行前显式隔离 `BOOKMARKFLOW_DATA_DIR` 与 `BOOKMARKFLOW_BROWSER_BASE_DIR`。每任务通过门槛就停下来检查 diff，不自动执行 git add、commit 或 push。

## Review Focus

1. 有尚未 checkpoint 的 WAL 新数据，升级到一半失败：固定备份仍含那笔数据，原库版本和数据一起回滚（任务 1）。
2. `{}` 或所有 URL 都被过滤的快照替换非空镜像：必须拒绝且旧行、版本、历史不动；合法空快照另走显式确认（任务 2）。
3. 同值的目录 ID 与书签 ID 跨页出现，且旧列表搜索跳过前序节点：新列表不丢节点，旧位置字段不会按搜索结果重算（任务 3）。
4. 两条同资源收藏原结构复制后，归并再遇多个同名目的地：不得任取一个，也不得改变旧普通新增的 `409`（任务 4）。
5. 旧库来源导出没有原地址，资源当前地址又已被编辑：默认拒绝假装保真；显式允许降级才可导出，并报告替代数量（任务 5）。

## 文件和边界

| 模块 | 文件与责任 |
|---|---|
| 数据库升级 | `backend/app/db.py`、`backend/app/__main__.py`、`backend/app/services/backup.py`：v3 初始化、显式 v2 升级、固定备份与失败保护。 |
| 输入快照 | `backend/app/services/library/{types,chrome_reader,html_parser,sources}.py`：输入识别、原字段、节点身份、来源修订号、替换事务。 |
| 有序读取 | 新建 `backend/app/services/library/ordered_nodes.py`；`resources.py`、`schemas.py`、`api/{sources,workspace}.py`、`mcp/server.py`：共享读取和旧契约适配。 |
| 工作区写入 | `backend/app/services/library/workspace.py`、`services/audit.py`、`api/workspace.py`、`schemas.py`：节点移动、复制、同级重排、可撤销事务。 |
| 导出 | `backend/app/services/export.py`、`library/html_exporter.py`（位于 `services/` 下）、`api/resources.py`、`schemas.py`：按有序子树导出并报告降级。 |
| UI 与契约文档 | `frontend/src/views/ResourcesView.vue`、`frontend/src/api/{index,types}.ts`、`frontend/src/composables/basket.ts`、`frontend/src/components/ImportDialog.vue`；`docs/BookmarkFlow详细设计.md`、`docs/MCP接入指南.md`。沿用主题与现有组件。 |

后端命令在 `backend/` 执行，前端命令在 `frontend/` 执行。下面的代码块是以后实现时的测试断言，不是本轮已完成的代码。每组测试先跑红，确认失败是行为缺失；再改生产代码并跑绿。

---

### 任务 1：v3 数据结构和显式安全迁移

**文件：** 修改 `backend/app/{db,__main__}.py`、`backend/app/services/backup.py`；修改 `backend/tests/{test_db,test_app_factory}.py`，新建 `backend/tests/fixtures/schema_v2.sql`（冻结基线 DDL，不用 v3 常量倒造 v2）。

**接口：** `Database.init_schema() -> None` 只允许空库建 v3、已有 v3 幂等开启；正常启动遇真 v2 返回 `migration_required`。新增 `Database.migrate_v2() -> Path` 返回独立固定备份路径；`python -m app --migrate-v2` 只运行迁移并退出，不启动服务器。旧 demo 库及未知版本仍拒绝。

- [ ] **写失败测试。** `test_v2_migration_keeps_ids_and_archives_legacy_undo` 用含混排的 v2 库验证：

  ```python
  assert before_ids == after_ids  # 资源、两套目录、两套条目均比较 ID
  assert migrated_positions == [("bookmark", 0), ("bookmark", 1), ("folder", 2)]
  assert original_url is None and source_order_origin == "legacy"
  assert historical_audit_ids == archived_audit_ids and undo_top is None
  ```

  `test_v2_migration_rolls_back_wal_data_and_schema_on_failure` 在 WAL 中提交一条哨兵数据，在 DDL 与数据重排之后、更新版本前注入异常；断言原库仍为 v2、旧位置及索引不变且译码可用；固定备份仍有 WAL 哨兵行和活动撤销数据。再测二次升级不重写备份和普通启动不自动升级。
- [ ] **跑红。**

  ```powershell
  uv run pytest tests/test_db.py -k "v2_migration or v2_requires_explicit_migration"
  ```

- [ ] **实现上述数据库接口。** 新增 `sources.order_origin`（`legacy` / `input`）、`sources.revision`（整数，从 1 开始）、`folders.root_kind` / `external_guid`、`items.original_url` / `external_id` / `external_guid`、`ws_items.original_title` / `original_url`；新增列对旧行保留 `NULL`（旧来源的 `order_origin` 为 `legacy`）。源表按来源/父/位置建立索引，工作区按父/位置建立索引。迁移按原来的「书签后接文件夹」得到确定、连续序号；保持 `resource_id`、目录 ID 和条目 ID。校验父关系、外键和循环，在锁内更新 `user_version=3`，遇失败回滚；活动 v2 `undo_json` 失效，旧审计行保留可读，备份保留旧 payload。固定备份采用 SQLite online backup，放到常规轮转目录之外，检查完整性且不覆盖旧备份。保留 `ws_items_unique` 到任务 4 一起完成判重切换：任务 4 修改**尚未发布**的 v3 DDL 和迁移，最终 v3 不保留此唯一索引；本计划不发布中间 schema。
- [ ] **跑绿并核对。**

  ```powershell
  uv run pytest tests/test_db.py tests/test_backup.py tests/test_app_factory.py
  ```

  期望全部通过；固定备份可通过 `PRAGMA integrity_check` 和 v2 引导测试。此时只验证副本／fixture，不执行实际库升级。

### 任务 2：来源导入保真、身份与安全替换

**文件：** 修改 `backend/app/services/library/{types,chrome_reader,html_parser,sources}.py`，`backend/app/api/sources.py`、`backend/app/schemas.py`；测试 `backend/tests/{test_chrome_reader,test_html_parser,test_sources,test_api_sources}.py`。

**接口：** `ParsedItem` 增可选 `original_url, external_id, external_guid`，现有 `url,title,added_at` 保持；`ParsedFolder` 增可选 `root_kind, external_guid`，保留 `external_id`。合法空快照仍返回 `ParsedSource`，结构错误直接拒绝。保留 `import_parsed` 原参数并加 `allow_empty_replace: bool = False`；Scan JSON 和 HTML multipart 同名参数可选，缺省 `false`。Chrome 原生域本期固定 `local`，由来源类型与本地 Profile 确定，不猜 account。

- [ ] **写失败测试。** `test_persist_mixed_sibling_order_and_per_item_fields` 按原审查双样例断言其两表跨类型位置分别是 `[A,F1,B,F2]` 与 `[F1,A,F2,B]`；同 `url_norm` 的两条地址原值不同但 `resource_id` 相同，更新资源不改变 `original_url`。`test_guids_in_one_store_reuse_only_unambiguous_nodes` 断言移动后的有效唯一 GUID 复用本地 ID，数字 ID 或标题变化不影响匹配；重复/缺失 GUID 和 HTML 不复用，另一个来源不匹配，工作区引用不变。`test_invalid_or_filtered_empty_replacement_does_not_touch_mirror` 对 `{}`、非法根结构、合法结构但所有 URL 被拒的输入验证旧行/历史/版本均不变；对真实空快照先断言 `409`，显式确认才替换。补普通空目录、空永久根、HTML 栏标记、空标题、带实体的原始 HREF 和重复空白测试。
- [ ] **跑红。**

  ```powershell
  uv run pytest tests/test_sources.py tests/test_api_sources.py -k "persist_mixed or guids_in_one_store or invalid_or_filtered_empty"
  ```

- [ ] **实现来源接口。** 按接受节点遍历每层只分配一个位置序列。HTML 保留实体解码后的输入文本与 HREF，规范化和显示另算；没有节点时只接受明确的 Netscape 导出结构作为空快照。Chromium 保存已知 `bookmark_bar/other/synced` 根及空根，不把不存在的根补造出来。检测输入快照内 GUID 全局冲突（同存储域两张表一起检查）；用 `(source, local, kind, GUID)` 匹配，明确的永久根按已知角色匹配；未匹配节点分配新 ID。继承备份、审计与孤儿资源规则，所有关系更新及 `revision` 增量在同一事务。确认合法空替换的错误码为 `empty_replace_requires_confirmation`；结构无效或只有受过滤 URL 不可用确认参数绕过。
- [ ] **跑绿。**

  ```powershell
  uv run pytest tests/test_chrome_reader.py tests/test_html_parser.py tests/test_sources.py tests/test_api_sources.py
  ```

  期望全部通过；更新那些明确锁定「丢空根／总更换节点 ID」的旧断言，保留来源隔离、报表、速度、备份与工作区引用测试。

### 任务 3：统一读取、旧契约投影和只读接口

**文件：** 新建 `backend/app/services/library/ordered_nodes.py`；修改 `backend/app/services/library/{types,sources,resources,workspace}.py`、`backend/app/api/{sources,workspace}.py`、`backend/app/schemas.py`、`backend/app/mcp/server.py`；新增 `backend/tests/test_ordered_nodes.py`，扩充 `backend/tests/{test_api_sources,test_api_workspace,test_mcp,test_architecture}.py`。

**接口：** 定义 `NodeRef(kind: Literal['folder','bookmark'], id: int)`、`NodeScope(kind: Literal['source','workspace'], source_id: int | None)`、`NodeRow(ref, parent_id, position, title, resource_id, original_title, original_url, url, added_at, root_kind)`（文件夹不适用字段为 `None`）、`ChildrenPage(items, total, limit, offset, order_fidelity, revision)`。实现 `list_children(db: Database, scope: NodeScope, parent_id: int = 0, *, q: str = '', limit: int = 50, offset: int = 0, expected_revision: int | None = None) -> ChildrenPage`；同事务读取用 `get_node(conn: sqlite3.Connection, scope: NodeScope, ref: NodeRef) -> NodeRow` 或 `read_subtree(conn: sqlite3.Connection, scope: NodeScope, parent_id: int = 0) -> list[ParsedNode]`。`read_subtree` 从指定父目录读取全部直属节点并递归，读出的 `ParsedItem` 带 `resource_id: int | None`，从外部解析时缺省 `None`；复制不得再按 URL 推导资源。`order_fidelity` 为 `original/legacy/workspace`；来源才有整数 `revision`。需要原字段的调用方读节点快照，不回查资源字段冒充原值。

- [ ] **写失败测试。** `test_mixed_pages_and_legacy_ranks_do_not_alias_node_ids` 让同值的文件夹和书签 ID 分别跨页返回，断言 `(kind,id)` 均存在；对旧 `/items?q=...` 验证返回第二条的同类型位置仍为 `1`，而不是 `0` 或混合位置。`test_wrong_scope_and_stale_source_revision_are_rejected` 断言跨来源目录 ID 返回 `404`、重导入后旧 `expected_revision` 返回 `409 source_snapshot_changed`，即使该 GUID 的节点 ID 尚存。为新 MCP 工具与 REST 对比同一来源同一父节点；快照测试锁定四个旧工具契约，测试新增工具仍为只读。
- [ ] **跑红。**

  ```powershell
  uv run pytest tests/test_ordered_nodes.py tests/test_api_sources.py tests/test_mcp.py
  ```

- [ ] **实现共享读取与适配。** 在同一 SQLite 读快照中做父作用域校验、检查源版本、统计和 `UNION ALL` 排序分页，查询不能先按类型分页。`/api/sources/{source_id}/children` 和 `/api/workspace/children` 使用此接口；新增只读 MCP `list_children(source_id, parent_id=0, limit=50, offset=0, expected_revision=None)`，不增加工作区写入口。旧目录／条目接口里 `position` 是原来类型的未过滤排名；投影先排名再应用 `q` 和分页。保留旧 API 的根／全来源规则和错误外壳。旧 `collect_source_nodes` 的 `folder_id=0` 仍只取散落书签、`None` 仍为全树；正常子树和全树内部重建切到规范混排。旧归并复制如需旧遍历顺序，显式使用兼容投影，不让严格路径依赖旧分组。
- [ ] **跑绿。**

  ```powershell
  uv run pytest tests/test_ordered_nodes.py tests/test_sources.py tests/test_resources.py tests/test_api_sources.py tests/test_api_workspace.py tests/test_mcp.py tests/test_architecture.py
  ```

  期望通过；明确更新旧测试中曾锁定读回按类型拼接的部分，不能取消类型投影与原位置的兼容断言。

### 任务 4：工作区混排写入、复制、移动及撤销

**文件：** 修改 `backend/app/db.py` 的最终 v3 DDL 和迁移、`backend/app/services/library/{workspace,resources}.py`、`backend/app/services/audit.py`、`backend/app/api/workspace.py`、`backend/app/schemas.py`；测试 `backend/tests/{test_db,test_workspace,test_resources,test_history,test_api_workspace}.py`。

**接口：** `move_node(db: Database, node: NodeRef, *, destination: Literal['before','after','inside'], anchor: NodeRef | None, expected_parent_id: int, target_parent_id: int) -> int | None` 返回 `audit_id` 或无操作的 `None`。`inside` 的无锚点请求只用于虚拟根；其余锚点的现存父关系必须正确。`copy_source_structure(db: Database, source_id: int, source_ref: NodeRef | None, target_parent_id: int, *, expected_revision: int) -> StructureCopyResult`，结果为 `StructureCopyResult(added: list[WsItemRow], folder_ids: list[int], audit_id: int | None)`，复制纯空目录仍返回目录 ID，不影响旧 `CopyResult`。空引用代表整个来源的内容，具体文件夹引用复制该文件夹连同其内容，书签引用复制一次出现。`update_folder(db: Database, folder_id: int, *, name: str | None, parent_id: int | None, position: int | None) -> tuple[WsFolder, int | None]` 处理旧 PATCH。

- [ ] **写失败测试。** `test_exact_copy_preserves_both_same_named_folders_and_duplicate_nodes` 断言两个同名文件夹和重复节点的 ID 都不同但 `resource_id` 相同、空目录保留，普通 ADD 仍 `409`；有多个同名目标时旧归并返回 `409 folder_conflict` 且不留下部分数据。`test_anchor_moves_first_last_and_rejects_stale_or_cyclic_target` 断言首尾及跨目录节点序列、目标过期返回 `409 workspace_order_changed`、循环拒绝且 ID 不变。`test_delete_undo_restores_older_child_and_full_sibling_order` 对比撤销前后混合顺序及 ID；`test_combined_patch_conflict_leaves_name_and_parent_unchanged` 断言 PATCH 返回错误后未提交改名。补 `test_copy_with_stale_source_revision_does_not_add_any_workspace_rows` 与旧资源编辑/删除影响工作区多次收藏的回归。
- [ ] **跑红。**

  ```powershell
  uv run pytest tests/test_workspace.py tests/test_history.py tests/test_api_workspace.py -k "exact_copy or anchor_moves or older_child or combined_patch or stale_source_revision"
  ```

- [ ] **实现工作区接口。** 增加 `POST /api/workspace/nodes/move`、`POST /api/workspace/nodes/copy-source`，薄适配到上述模块。普通添加、资源创建时归档、归并复制/移动保留原判重语义，将唯一索引换成普通索引并在事务内判重；保真复制允许重复，只使用来源 `resource_id` 与条目快照，不以 URL 重新找资源。统一新建、追加、删除、资源删除、同父和跨父移动后的混合重排；旧 `PATCH position` 转成移除后同类型锚点。新移动校验选中节点原父和目标锚点当前父；同父锚点的当前相对位置是操作语义，不依赖前端计算的数值。一次写入一个版本化逆操作，恢复必要行和受影响父目录的顺序，目录恢复父先子后；组合 PATCH 先验证最终状态再在一笔事务改名和移动。
- [ ] **跑绿。**

  ```powershell
  uv run pytest tests/test_db.py tests/test_workspace.py tests/test_resources.py tests/test_history.py tests/test_api_workspace.py
  ```

  期望通过；验证全新 v3 与 v2 迁移所得的最终表/索引一致。

### 任务 5：按混合顺序导出并明确缺失字段

**文件：** 修改 `backend/app/services/export.py`、`backend/app/services/library/html_exporter.py`（栏标记仅对适用的来源根）、`backend/app/api/resources.py`、`backend/app/schemas.py`；测试 `backend/tests/{test_export,test_api_resources}.py`。

**接口：** 保留现有 `export_nodes` 参数和返回 `list[ParsedNode]`。增加 `export_source_nodes(db: Database, source_id: int, *, folder_id: int | None = None, expected_revision: int | None = None, allow_incomplete: bool = False) -> tuple[list[ParsedNode], int]`（第二项为使用资源当前 URL 的降级条数）。`POST /api/export/html` 新增 `scope='source'` 与 `source_id`、可选 `folder_id/expected_revision/allow_incomplete`；旧范围本身及下载契约不变，但旧范围同时给出 `source_id` 时返回 400 `source_id_requires_source_scope`（不静默忽略）。

- [ ] **写失败测试。** `test_workspace_html_roundtrip_mixed_nodes_and_exact_copy_fields` 对比结构复制后的有序输出、重复、同名、实体和空目录；验证普通工作区条目仍使用当前资源标题。`test_legacy_source_export_demands_explicit_degradation` 默认 `409 source_fields_unknown`，允许降级时 `200` 且 `X-BookmarkFlow-Original-URL-Missing` 为实际替代数量，明确知道 URL 不再是原值。保留 `test_selected_items_export_flat_in_the_given_order`。
- [ ] **跑红。**

  ```powershell
  uv run pytest tests/test_export.py tests/test_api_resources.py -k "roundtrip_mixed or legacy_source_export or flat_in_the_given_order"
  ```

- [ ] **实现导出接口。** 工作区整树、单目录和来源快照使用 `read_subtree`，单目录导出保留包装目录；优先写已知快照值，原字段未知时走显式降级与提示。仅给确认的来源书签栏写标准标记；不把工作区目录或所有 HTML 文件夹当永久根。继续做好 HTML 属性和文本转义；浏览器导入不是身份还原，不在写入器中承诺完整恢复。
- [ ] **跑绿。**

  ```powershell
  uv run pytest tests/test_export.py tests/test_api_resources.py tests/test_html_parser.py
  ```

  期望通过；BookmarkFlow 自身回读采用语义比较，不要求字节一致。

### 任务 6：目录树、混合列表和可安全验证的界面

**文件：** 修改 `frontend/src/views/ResourcesView.vue`、`frontend/src/api/{index,types}.ts`、`frontend/src/composables/basket.ts`、`frontend/src/components/ImportDialog.vue`、`docs/BookmarkFlow详细设计.md`、`docs/MCP接入指南.md`。仅需要时把视图的纯节点/拖放映射拆为 `frontend/src/views/resourceNodes.ts`，不新增 UI 或测试框架依赖。

**接口：** `api.sources.children`、`api.workspace.children` 调任务 3；`api.workspace.moveNode`、`api.workspace.copySourceStructure` 调任务 4；`NodeRef` 用 `kind: 'folder' | 'bookmark'` 判别。来源列表行键至少包含 `sourceId` 和节点 `kind/id`；全资源视图继续按 `resource_id` 归并。工作区按节点 `kind/id` 选择，结构复制与普通加入资源分开。

- [ ] **先记录预期失败的预览场景。** 在隔离预览导入两个样例，同目录包含 `A → 空目录 → B → 同名目录`，`A` 与 `B` 共享资源但原地址不同。右表应四行交错，点选 `A` 后 `B` 未选中；双击目录后面包屑与左树一致，退回后父目录选择状态可区分。工作区拖动尾部到首位应保持到刷新，撤销后顺序复原；搜索或非默认排序时不能做相对重排。对旧顺序标志、原地址未知的导出提示、同名 HTML 替换和合法空快照再确认各记录一个场景。
- [ ] **用预览工具跑红。** 使用 `preview_start` 管理隔离的应用预览，用 `preview_snapshot` 检查混合顺序/节点身份，实际执行点击、双击、拖放与撤销；断言失败点和截图记录在任务笔记。预览后端必须显式使用独立数据与空的浏览器根，绑定本机端口，不连接任何真实浏览器配置。未实现任务 6 时不得用浏览器控制台临时改业务代码。
- [ ] **实现视图和接口绑定。** 左树保持目录投影，右表改用混合子节点并按节点维护面包屑和选择；目录双击／Enter 导航，窗口窄时保留返回入口。来源只读，拖入工作区按结构复制；工作区提供拖放锚点和「移动到」，变更后以服务层结果刷新。明确显示「原始顺序未知」和复制/导出降级提示；旧「全部资源」仍保持平面浏览。沿用现有主题变量；修订详细设计中的旧分组顺序、`409 already_in_folder` 口径和 MCP 指南。
- [ ] **跑绿和浏览器复核。**

  ```powershell
  npm run build
  ```

  期望 Vue 类型检查和 Vite 打包均通过。隔离预览重跑上述场景，检查桌面与窄窗口、控制台和 REST 响应；保存能证明混排、独立选择及撤销结果的预览证据。未能自动化的拖动需明确记录实际验证方式，不把类型检查当作交互通过。

### 发布前验收门槛（不含真实库升级）

- [ ] 在 `backend/` 执行全部 pytest 与 Ruff；不得跳过 [共享层规则测试](../../../backend/tests/test_architecture.py) 或 [5,000 条导入基准](../../../backend/tests/test_sources.py)。

  ```powershell
  uv run python -X utf8 -m pytest
  ```

  ```powershell
  uv run ruff check app tests
  ```

- [ ] 在 `frontend/` 执行构建并复查预览证据；检查产品外行为（未扩展受支持浏览器、不引入写 MCP、不经原地址导航执行书签脚本）。

  ```powershell
  npm run build
  ```

- [ ] 在合成 v2 副本上用显式迁移入口演练：先停写，识别 v2，验证固定备份含 WAL、行数/ID/引用保持、已知未知字段不伪造、旧撤销历史可读；再在另一副本注入失败并确认版本不变。最后用基线程序打开升级前副本，验证回退可用。记下备份路径、摘要和试验结果，不改真实数据目录。
- [ ] 汇总最终工作树、通过/失败/未验证项和迁移影响。只有完整验收且用户另行同意，才能对实际数据库择期迁移；回退时保留 v3 原库及升级后新增结果，不原地降级。不启动或修改用户的原始浏览器配置。
