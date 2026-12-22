# BookmarkFlow 详细设计

**版本** V0.2（重构） · **日期** 2026-12-12
**依据** [产品需求与总体设计说明书](BookmarkFlow产品需求与总体设计说明书.md) V0.1（基准）、[技术选型与开发排期](技术选型与开发排期.md)

本文件维护说明书第 20 章划出来的内容：接口定义、数据库结构、代码规范、部署流程。
说明书是基准，本文件与它冲突时改本文件；代码与两者都不一致时以实测为准，并在执行计划里写明。

demo 原貌保存在基线提交 `a67eef9`（分支 `main`）。重构在分支 `rebuild/stage-*` 上进行。
本版把阶段 0–1（资源底座）写到可直接实现的粒度，阶段 2–5 只列预留（第 12 节）。

## 1. 分层与代码结构

模块化单体（说明书 §8.3）：REST 与 MCP 是两个薄入口，调用同一份服务层。

```
交互层   frontend/  Vue 3 + TypeScript + Element Plus
接入层   app/api/   REST 路由      app/mcp/  MCP 工具
                    只做参数校验、权限检查、结果封装；不出现 SQL
服务层   app/services/            业务逻辑与 SQL，人类与 Agent 共用
存储层   SQLite（业务表；搜索用 LIKE 关键词，当前无 FTS5 / 向量）  data/bookmarkflow.db
基础设施 app/settings.py  app/db.py  services/audit.py  services/backup.py
```

```
backend/
  pyproject.toml                 依赖、pytest、ruff；uv.lock 锁定
  app/
    __init__.py                  __version__
    __main__.py                  python -m app 启动服务
    main.py                      create_app()：生命周期、中间件、路由、MCP、前端静态文件
    settings.py                  Settings：数据目录、端口、浏览器目录、备份保留数
    db.py                        Database：连接、事务、建表、schema 版本
    errors.py                    业务异常 → HTTP 状态
    schemas.py                   REST 出入参的 pydantic 模型
    api/                         system / sources / workspace / resources / history / export
    mcp/server.py                build_mcp_server(db)
    services/
      library/                   M01 多来源资源管理
        types.py  urls.py  chrome_reader.py  html_parser.py  html_exporter.py
        sources.py  resources.py  workspace.py
      search.py                  M03（阶段 1 仅标题/URL 关键词）
      audit.py  backup.py  stats.py  export.py
  tests/                         pytest；fixtures/ 下是合成数据，不放真实书签
frontend/
  src/api/       client.ts（axios）、types.ts（与第 6 节契约一一对应）、index.ts
  src/stores/    basket.ts（选择篮）、history.ts（撤销）
  src/views/     WorkspaceView / ResourcesView / SearchView
  src/components/ ImportDialog / ResourceDrawer / FolderPicker
```

依赖的分层规则：

- `api/`、`mcp/` 只能调用 `services/`。SQL 只出现在 `services/` 和 `db.py`。
- 服务函数第一个参数是 `Database`，没有模块级可变状态。`create_app(data_dir)` 每次构造独立的库实例，测试因此可以完全隔离。
- 写操作只能通过服务函数完成；服务函数在一个事务里同时完成数据变更和审计记录。

## 2. 领域模型

| 术语 | 含义 |
| --- | --- |
| 来源 source | 一次可重复读取的收藏集合：某个浏览器配置（Chrome/Edge 的 `Bookmarks` 文件）或一个导入的 HTML 文件 |
| 镜像 | 来源导入后的只读副本：目录树和条目，只随重新导入变化，用户不能在镜像上编辑 |
| 资源 resource | 一条 URL 对应的实体，按规范化 URL 全局唯一。同一网址出现在多个来源时只有一个资源 |
| 条目 item | 资源在某个来源目录中的一次出现，带该来源记录的原始标题和添加时间 |
| 工作区 workspace | 用户自己的目录树，条目引用任意来源的资源。整理操作只改工作区 |
| 审计 audit | 每次写操作的一条记录，带逆操作数据时支持撤销 |

这套模型直接对应说明书的三个要求：保留原始文件夹结构和来源信息（§6.1）、跨来源重复识别（§6.6）、区分原始来源与用户编辑工作区（§6.1 设计重点）。

```
sources 1─n folders（镜像目录树，parent_id 自引用）
sources 1─n items n─1 folders
items n─1 resources 1─n ws_items n─1 ws_folders（工作区目录树）
```

## 3. 数据库设计

单文件 SQLite，WAL 模式，`foreign_keys=ON`。版本号写在 `PRAGMA user_version`。资源底座为 v3。下面的 v2 DDL 仅保留为历史对照，不能用于初始化、修复或恢复。实际结构见 [db.py](../backend/app/db.py) 的 `SCHEMA_STATEMENTS` 和[结构保真规格](superpowers/specs/2026-12-13-bookmark-structure-design.md)。

v3 新增来源顺序标记与修订号、根角色、节点原始地址与身份、工作区条目快照。目录和书签共用父级内的顺序。结构复制保留重复项，允许同名兄弟目录，不使用下列 v2 的 `ws_items_unique`。普通手工编辑与结构复制分别校验。旧来源无法补回已丢失的次序和原字段。
启动时发现库里只有 demo 的旧表（有 `bookmarks` 表、没有 `sources` 表）就报错退出并提示移走旧库，不做自动迁移。

```sql
CREATE TABLE sources (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT    NOT NULL CHECK (kind IN ('chrome','edge','brave','chromium','html_file')),
    name        TEXT    NOT NULL,                 -- 显示名，如 "Chrome · 个人资料 1"
    location    TEXT    NOT NULL,                 -- 浏览器：User Data 绝对路径；HTML：原始文件名
    profile     TEXT    NOT NULL DEFAULT '',      -- 浏览器配置目录名，如 Default
    imported_at TEXT    NOT NULL,
    item_count  INTEGER NOT NULL DEFAULT 0,
    UNIQUE (kind, location, profile)
);

CREATE TABLE folders (                            -- 镜像目录
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id   INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    parent_id   INTEGER NOT NULL DEFAULT 0,       -- 0 = 该来源的根
    name        TEXT    NOT NULL,
    position    INTEGER NOT NULL DEFAULT 0,
    added_at    TEXT,                             -- 浏览器记录的添加时间
    external_id TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE resources (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    url          TEXT    NOT NULL,                -- 原样保存
    url_norm     TEXT    NOT NULL UNIQUE,         -- 规范化 URL，归并依据
    title        TEXT    NOT NULL DEFAULT '',     -- 显示标题；空串表示未命名
    title_locked INTEGER NOT NULL DEFAULT 0,      -- 1 = 用户改过，导入和提取不再覆盖
    created_at   TEXT    NOT NULL,
    updated_at   TEXT    NOT NULL
);

CREATE TABLE items (                              -- 资源在来源中的一次出现
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id      INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    folder_id      INTEGER NOT NULL DEFAULT 0,    -- 0 = 来源根；不用外键，0 是合法值
    resource_id    INTEGER NOT NULL REFERENCES resources(id) ON DELETE CASCADE,
    original_title TEXT    NOT NULL DEFAULT '',
    added_at       TEXT,
    position       INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX items_source   ON items(source_id);
CREATE INDEX items_folder   ON items(folder_id);
CREATE INDEX items_resource ON items(resource_id);

CREATE TABLE ws_folders (                         -- 工作区目录
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    parent_id  INTEGER NOT NULL DEFAULT 0,
    name       TEXT    NOT NULL,
    position   INTEGER NOT NULL DEFAULT 0,
    created_at TEXT    NOT NULL
);

CREATE TABLE ws_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    folder_id   INTEGER NOT NULL DEFAULT 0,       -- 0 = 工作区根（未整理）
    resource_id INTEGER NOT NULL REFERENCES resources(id) ON DELETE CASCADE,
    added_at    TEXT,
    position    INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX ws_items_unique ON ws_items(folder_id, resource_id);
CREATE INDEX ws_items_folder   ON ws_items(folder_id);
CREATE INDEX ws_items_resource ON ws_items(resource_id);

CREATE TABLE audit_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    actor      TEXT NOT NULL DEFAULT 'user',      -- user | agent | system
    action     TEXT NOT NULL,
    label      TEXT NOT NULL DEFAULT '',          -- 给人看的摘要
    undo_json  TEXT,                              -- NULL = 不可撤销
    undone_at  TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX audit_log_created ON audit_log(created_at);
```

约束与约定：

- `folders` 不对 `(source_id, parent_id, name)` 加唯一约束：浏览器允许同级同名目录，真实数据里会出现。目录身份就是 `id`。
- 工作区目录在服务层强制同级不重名（409）。
- `folder_id = 0` 表示根，所以这两列不声明外键。
- 所有表用 `AUTOINCREMENT`：撤销要按原 id 重建行，id 不能被复用。
- 孤儿资源：既没有 `items` 也没有 `ws_items` 引用的资源。只在第 5 节列出的操作里回收，且回收行写进撤销数据。
- 时间一律 UTC ISO 8601（`YYYY-MM-DDTHH:MM:SSZ`），库内用 `strftime('%Y-%m-%dT%H:%M:%SZ','now')`，前端负责本地化显示。

## 4. URL 规范化与资源归并

`services/library/urls.py`：

```python
ACCEPTED_SCHEMES = {"http", "https", "file", "ftp", "ftps", "javascript"}
TRACKING_PARAMS = {  # 大小写不敏感
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "utm_id",
    "utm_referrer", "utm_name", "fbclid", "gclid", "dclid", "yclid", "msclkid",
    "twclid", "igshid", "mc_cid", "mc_eid", "_ga", "_gl",
}
def normalize_url(url: str) -> str
def classify_url(url: str) -> tuple[str | None, str | None]   # (url_norm, reject_reason)，恰一个非空
```

- 接受的协议见 `ACCEPTED_SCHEMES`；`data:`、`place:`、`vbscript:` 等其余协议记入导入报告的 `skipped`。小脚本（`javascript:`）是用户合法收藏，保留，但后续阶段的网页访问引擎对非 http(s) 一律拒绝抓取。
- http/https 的规范化：协议和主机转小写、去掉默认端口 80/443、去掉 `#片段`、去掉追踪参数、其余参数按键排序、空路径补 `/`。路径和有意义的参数原样保留：`?id=1` 与 `?id=2` 是两个资源。
- 非 http/https：`url_norm` 等于去空白后的原串。

资源标题：新建时取条目的原始标题（没有则空串）。已有资源只在标题为空且未锁定时补上；`title_locked = 1` 的标题任何自动流程都不覆盖。

## 5. 服务层接口

解析结果的通用类型（`services/library/types.py`），导入、复制、导出共用：

```python
@dataclass
class ParsedItem:   url: str; title: str; added_at: str | None = None
@dataclass
class ParsedFolder: name: str; children: list[ParsedNode]; external_id: str = ""; added_at: str | None = None
ParsedNode = ParsedFolder | ParsedItem
@dataclass
class ParsedSource: roots: list[ParsedNode]; skipped: dict[str, int]
```

### 5.1 `services/library/sources.py`

```python
def import_html_files(db, files: list[tuple[str, bytes]]) -> list[ImportReport]       # (文件名, 内容)
def import_browser_targets(db, targets: list[BrowserTarget]) -> list[ImportReport]    # BrowserTarget(kind, profile)
def import_parsed(db, parsed, *, kind, name, location, profile="") -> ImportReport
def remove_source(db, source_id: int) -> str | None        # 返回备份文件名
def list_sources(db) -> list[SourceInfo]
def get_source_tree(db, source_id: int) -> list[FolderNode]
def get_folder_paths(db, folder_ids: list[int]) -> dict[int, str]     # "书签栏 / 开发"
def collect_source_nodes(db, source_id: int, folder_id: int | None = None) -> list[ParsedNode]
```

导入语义：

- `(kind, location, profile)` 相同即同一来源。再次导入是替换：先备份，删掉旧镜像（目录和条目），写入新镜像，来源行保留（显示名按最新内容刷新）。工作区条目引用的是资源，不受影响。
- 浏览器配置的发现是 `chrome_reader.discover(db)`，返回 `BrowserProfile` 列表（`kind, label, user_data_dir, profile, profile_name, bookmark_count`）。
- v3 新来源按输入混排编号；旧来源按可恢复顺序投影，并标记为 legacy。
- `collect_source_nodes` 的 `folder_id`：`None` 取整个来源，`0` 只取根层散落的条目，整数取该目录的内容。
- 每个条目先 `classify_url`：拒绝的计入 `skipped[reason]`；接受的按 `url_norm` 找到或新建资源，再建条目。
- 导入结束后回收孤儿资源。
- 新建来源的导入可撤销（撤销 = 移除该来源）；替换和移除来源只留备份，不可撤销，并清空撤销栈（见 5.4）。

### 5.2 `services/library/resources.py`

```python
def get_or_create_resource(conn, url: str, title: str = "") -> tuple[Resource, bool]   # conn 由调用方持有事务
def gc_orphan_resources(conn) -> list[Resource]          # 返回被删的行，调用方写进撤销数据
def create_resource(db, url, title="", folder_id: int | None = None) -> ResourceDetail
def update_resource(db, resource_id, title=None, url=None) -> ResourceDetail
def delete_resource(db, resource_id) -> DeleteResult     # 移出工作区；没有来源条目时连同资源删除
def get_resource(db, resource_id) -> ResourceDetail
def list_resources(db, q="", source_id=None, in_workspace=None, limit=50, offset=0) -> Page
def list_source_items(db, source_id, folder_id=None, q="", limit=50, offset=0) -> Page
def list_workspace_items(db, folder_id=None, q="", limit=50, offset=0) -> Page
```

### 5.3 `services/library/workspace.py`

```python
def get_workspace_tree(db) -> list[WsFolderNode]
def create_folder(db, name, parent_id=0) -> WsFolder
def rename_folder(db, folder_id, name) -> WsFolder
def move_folder(db, folder_id, new_parent_id, position=None) -> WsFolder     # 不能移进自己的后代
def delete_folder(db, folder_id) -> int                    # 返回被删条目数
def add_item(db, resource_id, folder_id=0) -> WsItem       # 已存在则原样返回
def copy_resources(db, resource_ids, target_folder_id) -> CopyResult
def copy_source_folder(db, source_id, folder_id=None, target_folder_id=0) -> CopyResult
def move_items(db, item_ids, target_folder_id) -> MoveResult
def remove_items(db, item_ids) -> RemoveResult
```

- 复制：目标目录已有同一资源则跳过（计入 `skipped_existing`）。从来源目录整体复制时递归建工作区目录（同级同名则复用）。条目的 `added_at` 取来源记录的添加时间。
- 移动：目标目录已有同一资源时，被移动的条目直接移除并计入 `merged`。
- `move_folder` 的 `position` 是移动后它在新父目录的子目录列表里的下标（先把被移动的目录从原位置拿掉再数）；省略则排到末尾。
- `position` 在每次增删后按目录重排为连续序号。

### 5.4 `services/audit.py`

```python
def record(conn, *, action: str, label: str, actor="user", undo: dict | None = None) -> int
def list_history(db, limit=50) -> list[AuditEntry]         # 含 undoable 标记
def undo_top_id(db) -> int | None
def undo(db, audit_id: int) -> UndoResult
```

撤销规则：

- 只有带 `undo` 的最新一条未撤销记录可以撤销（后进先出）。对更早的记录调用撤销返回 409 `undo_not_top`。
- 逆操作遇到冲突（目标目录已不存在、同级重名）返回 409，库保持原状。
- 每条 `undo` 数据都带 `version: 1`（`UNDO_VERSION`）；缺少版本或版本未知时返回 409 `undo_unavailable`，不执行任何写操作。
- `source.import`（替换）、`source.remove` 执行时把所有未撤销记录的 `undo_json` 置空，历史仍可查看。

| action | undo 数据 | 逆操作 |
| --- | --- | --- |
| `source.import` | `{version, source_id}`（仅新建来源时记录；替换不带 undo） | 删除该来源及其镜像 |
| `ws_folder.create` | `{version, folder_id}` | 目录为空则删除，否则 409 |
| `ws_folder.rename` | `{version, folder_id, prev_name}` | 改回原名 |
| `ws_folder.move` | `{version, folder_id, prev_parent_id, prev_position}` | 移回原位 |
| `ws_folder.delete` | `{version, folders, items, resources}` | 按原 id 重建 |
| `ws_item.copy` / `ws_item.add` | `{version, item_ids}` | 删除这些工作区条目 |
| `ws_item.move` | `{version, moves:[{item_id, prev_folder_id, prev_position}], merged:[条目行]}` | 复原 |
| `ws_item.remove` | `{version, items, resources}` | 按原 id 重建 |
| `resource.create` | `{version, resource_id}` | 资源没有来源条目则删除 |
| `resource.update` | `{version, resource_id, prev_title, prev_url, prev_title_locked}` | 写回 |
| `resource.delete` | `{version, ...}`，同 `ws_item.remove`，资源被删时另带资源行 | 按原 id 重建 |

### 5.5 其余

```python
# services/backup.py
def create_backup(db_path, backups_dir, tag, keep=20) -> Path   # data/backups/bookmarkflow-YYYYmmdd-HHMMSS-tag.db
def list_backups(backups_dir) -> list[BackupInfo]
# services/search.py
def search_resources(db, q, limit=20, offset=0) -> Page        # 标题命中排在地址命中前；LIKE 通配符转义
# services/export.py
def export_nodes(db, *, scope, folder_id=None, item_ids=None) -> list[ParsedNode]
# services/stats.py
def workspace_stats(db) -> StatsOut
```

需要先备份的操作：来源替换或移除、删除工作区目录、移除工作区条目、删除资源。

## 6. REST 接口契约

统一前缀 `/api`，JSON。出错时 `detail` 为 `{"code": "...", "message": "..."}`；参数校验失败（422）、框架自己抛出的 404、405 和未预期的 500 也是这个结构，500 不向客户端暴露异常内容。
状态码：400 请求不合法，404 不存在，409 冲突或当前不允许，422 参数校验失败，413 文件过大。

分页统一为 `Page`：`{"total": int, "items": [...], "limit": int, "offset": int}`，`limit` 默认 50、上限 500。
查询参数里的目录：整数 id，或 `root` 表示根。

### 6.1 系统

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 默认返回 `{"status":"ok","version":"0.2.0","schema_version":3}`。启用 Insights 时 `schema_version` 为 4，按当前应用配置返回，不访问数据库。 |
| GET | `/api/stats` | `StatsOut` |
| GET | `/api/backups` | `BackupInfo[]` |
| GET | `/api/history?limit=` | `{"items":[AuditEntry],"undo_top_id": int\|null}` |
| POST | `/api/history/{id}/undo` | `UndoResult` |

`StatsOut`：`resources, workspace_items, workspace_folders, duplicates_cross_source, storage_bytes, sources: SourceInfo[], recent_history: AuditEntry[]`（最近 10 条）。
`AuditEntry`：`id, action, label, actor, undoable, undone_at, created_at`。

### 6.2 来源

| 方法 | 路径 | 出入参 |
| --- | --- | --- |
| GET | `/api/sources` | `SourceInfo[]` |
| GET | `/api/sources/discover` | `{"browsers":[{"kind","label","profiles":[{"profile","profile_name","bookmark_count"}]}]}` |
| POST | `/api/sources/import-html` | multipart 字段 `files`（可多文件）和布尔字段 `allow_empty_replace`（默认 false）→ `{"reports":[ImportReport]}` |
| POST | `/api/sources/scan` | `{"targets":[{"kind","profile"}], "allow_empty_replace": false}` → `{"reports":[ImportReport]}` |
| GET | `/api/sources/{source_id}/tree` | `FolderNode[]` |
| GET | `/api/sources/{source_id}/items` | `?folder=&q=&limit=&offset=` → `Page[ItemRow]`（旧的纯书签平面视图） |
| GET | `/api/sources/{source_id}/children` | `?parent_id=&q=&limit=&offset=&expected_revision=` → `ChildrenPage`（目录与书签混排） |
| DELETE | `/api/sources/{source_id}` | `{"ok":true,"backup":str\|null}` |

- `scan` 只接受 `(kind, profile)`，浏览器目录由服务端按 `settings` 解析，不接受任意路径。
- 浏览器文件被占用读不到时返回 409 `browser_busy`。
- 非书签 HTML、结构损坏以及全部地址被过滤的替换不能靠确认放行。合法空目录替换有书签的镜像、空 Netscape 导出替换已有来源时，先返回 409 `empty_replace_requires_confirmation`。用户确认后，仅当前批次重试一次，带 `allow_empty_replace: true`。替换会先备份并清空撤销栈。
- 每批预检失败时整批不写。通过预检后逐来源独立提交并在写锁下重验。写入失败读取 `reports[].ok=false`、`source_id=0`、`error` 和 `error_code`，不能只看 HTTP 状态码。意外错误透出稳定的 `import_failed`，不返回底层异常。
- `children` 的 `parent_id=0` 是来源根；每一页都带 `order_fidelity`（`original` 或 `legacy`）和 `revision`（旧库投影为 null）。
- `items` 的 `folder` 仍表示直接条目，按书签自身的旧平面序号；需要目录与书签的真实混合次序时用 `children`。

### 6.3 工作区

| 方法 | 路径 | 出入参 |
| --- | --- | --- |
| GET | `/api/workspace/tree` | `WsFolderNode[]` |
| POST | `/api/workspace/folders` | `{name, parent_id}` → `WsFolder`，201 |
| PATCH | `/api/workspace/folders/{id}` | `{name?，parent_id?，position?}` → `WsFolder` |
| DELETE | `/api/workspace/folders/{id}` | `{"ok":true,"removed_items":int,"audit_id":int}` |
| GET | `/api/workspace/children` | `?parent_id=&q=&limit=&offset=` → `ChildrenPage`（目录与书签混排，`parent_id=0` 是根） |
| GET | `/api/workspace/items` | `?folder=&q=&limit=&offset=` → `Page[WsItemRow]`（旧的纯书签平面视图） |
| POST | `/api/workspace/items` | `{resource_id, folder_id}` → `WsItemRow`，201；同一资源已在该目录时返回 409 `already_in_folder`（不会合并或重新排序） |
| POST | `/api/workspace/items/copy` | `{resource_ids, target_folder_id}` → `CopyResult` |
| POST | `/api/workspace/items/copy-source` | `{source_id, source_folder_id: int\|null, target_folder_id}` → `CopyResult`（旧的合并复制，目录结构大致保留，混合顺序不保留） |
| POST | `/api/workspace/items/move` | `{item_ids, target_folder_id}` → `MoveResult` |
| POST | `/api/workspace/items/remove` | `{item_ids}` → `RemoveResult` |
| POST | `/api/workspace/nodes/move` | `{node:{kind,id}, destination:"before"\|"after"\|"inside", anchor?:{kind,id}, expected_parent_id, target_parent_id}` → `{audit_id: int\|null}` |
| POST | `/api/workspace/nodes/copy-source` | `{source_id, source_ref?:{kind,id}\|null, target_parent_id, expected_revision}` → `StructureCopyOut` |

`PATCH /api/workspace/folders/{id}` 的 `position` 仍表示旧的同类型目录序号（见 `move_folder`）；新的混合顺序界面使用 `nodes/move`。`folder_id`、`parent_id`、`target_folder_id` 为 `0` 表示工作区根。

`nodes/move` 用锚点表达一次移动：`before`/`after` 的锚点是同级节点，`inside` 的锚点就是目标目录本身（工作区根省略 `anchor`）。`expected_parent_id` 与节点当前父目录不符、或锚点已不在目标目录时返回 409 `workspace_order_changed`；目录移入自身子树返回 409 `workspace_cycle`；缺少或错配锚点返回 400 `invalid_anchor`；节点或父目录不存在返回 404 `node_not_found`。移动保持节点 id 不变，审计可撤销。

`nodes/copy-source` 按来源快照原样复制名称、重复项、空目录和混合次序；`source_ref` 省略或为 null 表示整个来源，`folder` 表示该目录及其内容，`bookmark` 表示单次出现。`expected_revision` 必须等于来源当前修订号，过期返回 409 `source_snapshot_changed`；旧库来源的 `revision` 为 null，因此永远不能完成结构复制（可改用 `items/copy-source` 的普通复制）。返回值 `added` 为新增工作区条目，`folder_ids` 含新建的空目录，一次请求只记一条审计。

### 6.4 资源、导出

| 方法 | 路径 | 出入参 |
| --- | --- | --- |
| GET | `/api/resources` | `?q=&source_id=&in_workspace=&duplicates_only=&limit=&offset=` → `Page[ResourceRow]` |
| POST | `/api/resources` | `{url, title?, folder_id?}` → `ResourceDetail`，201；地址已存在返回 409 `url_exists`，`detail` 带 `id` |
| GET | `/api/resources/{id}` | `ResourceDetail` |
| PATCH | `/api/resources/{id}` | `{title?, url?}` → `ResourceDetail` |
| DELETE | `/api/resources/{id}` | `DeleteResult` |
| POST | `/api/export/html` | `{scope:"workspace"\|"folder"\|"items"\|"resources"\|"source", source_id?, folder_id?, item_ids?, resource_ids?, expected_revision?, allow_incomplete?}` → `text/html` 正文，`Content-Disposition: attachment; filename="bookmarkflow-<scope>.html"` |

`folder_id` 在 `POST /api/resources` 里省略或为 null 表示只建资源、不进工作区；`0` 表示工作区根。

导出 `scope="source"` 时 `source_id` 必填；`folder_id` 可把范围缩到一个来源目录（`0` 为来源根）。快照里的书签按来源记录的原地址输出；缺失原地址的条目会用资源当前地址替代，响应头 `X-BookmarkFlow-Original-URL-Missing` 始终携带被替代的条数（`"0"` 表示全部是来源自己的地址）。未给 `allow_incomplete: true` 且条数大于 0 时返回 409 `source_fields_unknown`，`detail.missing_url_count` 给出条数；给定 `expected_revision` 与当前修订号不符返回 409 `source_snapshot_changed`（旧库来源没有修订号，任何期望值都视为过期，应省略）。工作区四种旧范围（`workspace`、`folder`、`items`、`resources`）不读取来源数据，因此同一请求里给出 `source_id` 会返回 400 `source_id_requires_source_scope`，而不是被静默忽略；不传 `source_id` 时行为与下载契约不变。`items` 按工作区条目 id 导出，`resources` 按资源 id 导出，均按给定 id 顺序输出平面书签，未知 id 忽略。

前端在每次导出保存成功后统一提示保存位置与文件名（`workspace`/`folder`/`source` 即使没有计数响应头也给出成功提示）。桌面端经由 `save_export_file` 命令把导出内容写入 `desktop-config.json` 的 `export_dir`（「应用设置 → 桌面运行 → 默认导出文件夹」可选择或恢复默认；为空时使用系统下载文件夹）；保存前校验目录可写，文件名清理非法字符，遇到同名文件追加 ` (n)` 序号而不覆盖。

### 6.5 数据结构

```
NodeRef         kind: "folder"|"bookmark", id: int
NodeRow         ref: NodeRef, parent_id, position, title, resource_id: int|null,
                original_title, original_url, url, added_at, root_kind
ChildrenPage    items: [NodeRow], total, limit, offset,
                order_fidelity: "original"|"legacy"|"workspace", revision: int|null
SourceInfo      id, kind, name, location, profile, imported_at, item_count, folder_count
FolderNode      id, name, position, added_at, count, total, children      # count 直属条目，total 含后代
WsFolderNode    id, name, position, count, total, children
WsFolder        id, parent_id, name, position
ImportReport    source_id, kind, name, replaced, folders, items,
                resources_new, resources_existing, skipped: {reason: n}, duration_ms,
                ok, error: str|null, error_code: str|null
ItemRow         item_id, folder_id, resource_id, url, title, original_title, display_title,
                added_at, position, other_source_count, workspace_folder_count
WsItemRow       item_id, folder_id, resource_id, url, title, display_title,
                added_at, position, source_names: [str]
ResourceRow     id, url, title, display_title, source_count, source_names: [str], in_workspace, created_at
ResourceDetail  id, url, title, title_locked, created_at, updated_at, in_workspace,
                occurrences: [{source_id, source_name, folder_path, original_title, added_at}],
                workspace_folder_ids: [int]
CopyResult      added: [WsItemRow], skipped_existing
StructureCopyOut added: [WsItemRow], folder_ids: [int], audit_id: int|null
MoveResult      moved: [WsItemRow], merged
RemoveResult    removed, audit_id
DeleteResult    workspace_items_removed, resource_deleted, audit_id
UndoResult      ok, undone_action, label
BackupInfo      filename, size_bytes, created_at
```

`display_title` 等于 `title`，为空时等于 `url`。

节点身份是 `(kind, id)`，不是一个裸数字：同一父目录里目录和书签可能使用相同数值 id。`NodeRow` 中目录的 `resource_id/original_title/original_url/url` 为 null；书签的 `title` 优先是来源记录的原标题，`original_url` 是来源记录的原地址，`url` 是资源当前地址。`position` 是同一父目录内目录与书签共用的存储序号。`order_fidelity="original"` 表示顺序和原字段来自本次输入；`"legacy"` 表示旧库投影（`revision` 为 null）；工作区固定为 `"workspace"`。来源和书签、来源目录之间的 id 只在各自作用域内有意义，跨作用域比较时一律带上 `kind`。`copy-source` 的 `added` 按新工作区条目返回，`folder_ids` 中的空目录没有对应的 `WsItemRow`。

## 7. MCP 工具（阶段 1）

`build_mcp_server(db)` 创建 `FastMCP("BookmarkFlow")`，`create_app` 把 `streamable_http_app()` 挂在 `/agent/mcp`，会话管理器用公开的 `mcp.session_manager().run()` 在应用生命周期里运行。传输为 Streamable HTTP，与 REST 同进程同端口。

| 工具 | 参数 | 返回 |
| --- | --- | --- |
| `list_sources` | 无 | 来源列表：`id, kind, name, item_count, imported_at` |
| `list_folders` | `source_id?: int, limit?: int（默认 50，最大 500，超过按 500 截断，<=0 返回空列表）, offset: int = 0（负数按 0，超出 SQLite 整数范围返回空页）` | 目录列表：`id, name, path, bookmark_count, source_id, source_name`；`bookmark_count` 含子目录且不含来源根直属书签；省略 `source_id` 时返回全部来源，跨来源按 `source_id` 升序，各来源目录树按 `(position, id)` 深度优先；未知 `source_id` 报 `source_not_found`（即使请求空页） |
| `list_children` | `source_id: int, parent_id: int = 0, limit: int = 50`（1–500）, `offset: int = 0`, `expected_revision?: int` | `ChildrenPage`：`items`（每项 `ref:{kind,id}, parent_id, position, title, resource_id, original_title, original_url, url, added_at, root_kind`）、`total, limit, offset, order_fidelity, revision`；`parent_id` 0 为来源根 |
| `search_bookmarks` | `query: str, limit: int = 10`（1–50） | 资源列表：`id, title, url, sources: [str], folders: [str]`（最多 3 条目录路径）, `in_workspace` |
| `get_bookmark` | `url_or_id: str` | 单个资源：`id, title, url, sources, folders, in_workspace, added_at`；找不到返回 `{"error":"not found"}` |

全部只读，不提供写工具。`list_folders` 每次调用独立读取当前快照，多次翻页不是同一修订：翻页期间来源变化可能使行移动或遗漏。`list_children` 的 `expected_revision` 只在该修订号仍是来源当前快照时返回；旧库来源没有修订号，省略该参数即可浏览。调用日志、权限范围和其余工具在阶段 2 加。

## 8. 前端设计

首页与旧地址 `/workspace` 均跳转到 `/resources?view=all`。无书签且无导入来源时展示首次导入引导。统一侧栏提供全部书签、导入书签（`/import`）、网站监控（`/monitors`）、更新消息（`/monitors?tab=updates`）、操作记录（`/history`）和设置。监控与消息仅在网页洞察开启时显示。保留 `/search?q=...` 和 `/notifications` 兼容跳转。

应用壳负责侧栏、窗口按钮、全局快捷搜索与撤销。资源视图长期挂载目录树，通过 Teleport 放入侧栏。切换工具时仅替换右侧操作区，书签快捷键仅在书签页面生效。保存主题、列表密度、侧栏折叠及目录展开偏好，不改变服务端存储。桌面窄窗口允许折叠侧栏，宽度低于 720px 时切换为抽屉导航。

界面文字用中文。资源标题、地址等一律按纯文本渲染，不使用 `v-html`。

### 8.1 资源管理页

左侧面板自上而下：

1. 「全部书签」：主导航入口，右侧列表按资源归并，可筛选未分类或跨来源重复书签。
2. 「我的文件夹」：可编辑的工作区目录树，根节点加号创建顶层文件夹，右键目录可以新建子文件夹。
3. 「导入来源」：每个来源是一棵只读目录树的根，管理入口打开导入页。

节点标签带条目数。右侧是工具栏、面包屑、提示条、表格和分页/加载更多。

**右侧列表有三种**

| 视图 | 数据 | 行 |
| --- | --- | --- |
| 全部资源 | `GET /api/resources` | 每行一个资源，按 `resource_id` 归并 |
| 工作区目录（含根） | `GET /api/workspace/children?parent_id=` | 目录与书签按存储混合顺序交错排列 |
| 来源/来源目录 | `GET /api/sources/{id}/children?parent_id=` | 目录与书签按来源记录的混合顺序交错排列，只读 |

混合列表每页请求 `limit=200`。`rows.length < total` 时底部显示「已显示 X / 共 Y 项」和「加载更多」；加载完成前不能相对调整前后顺序，但仍可把节点拖入目录；表头全选此时禁用，并提示先加载更多，避免把「全选已加载的 200 项」误当成全部。筛选（`q` 非空）不是完整存储顺序，也不允许相对调整。目录行不能勾选，但可以双击、按 Enter 或点标题进入；书签行按节点身份勾选。

**节点身份**：行键由所在作用域和 `(kind, id)` 组成，例如 `ws:f12`（工作区目录）、`ws:b34`（工作区书签）、`src5:b34`（来源 5 的书签）；「全部资源」仍用 `r{resource_id}`。同一目录里目录和书签的数值 id 可以相同，两个共享同一 `resource_id` 的书签（例如 A/B 两个原地址不同的出现）也有不同行键，勾选、取消和选择篮都按行键进行，不会联动。

**面包屑**：由左侧已加载的树推导当前目录路径（工作区根或来源根到当前目录），点击任一级返回该层；左侧另有常驻「返回上级目录」按钮，窄窗口下仍保留。工作区目录路径来自工作区树，来源目录路径在展开来源时补全。

**选择篮**：表格勾选的条目累积保存在选择篮里，切换目录不清空，直到用户清空；键包含作用域和 `kind/id`，所以来源与工作区、同名目录、同资源多次出现互不混淆。「复制到」「移动到」「移除」「导出所选」都作用于选择篮，这是跨来源混合选择的实现方式；来源条目的「复制资源到…」是普通复制，不保留来源顺序。

**工具栏**：导入、新建文件夹、添加书签、复制资源到…（来源视图）、按结构复制当前目录/普通复制当前目录（来源视图）、移动到…、移除、导出（工作区 / 当前工作区目录 / 当前来源或来源目录 / 所选）、已选 N 项（可清空）、当前列表筛选框。

**顺序保真与降级**：`children` 每页返回 `order_fidelity`。工作区是 `workspace`；来源是 `original` 或 `legacy`。`legacy`（旧库投影，`revision` 为 null）的面包屑标「原始顺序未知」，并显示提示：不能按结构复制，只能普通复制（`items/copy-source`，不保留顺序）或用资源级复制。导出该来源时先按正常请求发送，不预设降级；只有服务端因缺失原地址返回 409 `source_fields_unknown` 时，才弹确认并在用户接受后带 `allow_incomplete: true` 重试，因此地址齐全的旧来源不会被多余询问。非旧库来源可按结构复制，也能导出到当前快照修订号。导出时如果响应头 `X-BookmarkFlow-Original-URL-Missing` 大于 0，完成提示会说明有多少条使用了资源当前地址。

**行内操作随上下文变化**

| 当前视图 | 行操作 | 语义 |
| --- | --- | --- |
| 来源目录，`original` | 按结构复制 | `nodes/copy-source`，保留目录、空目录、重复项和混合顺序 |
| 来源目录，`legacy` | 普通复制 | 书签用资源级 `items/copy`，目录用 `items/copy-source`；都不保留顺序 |
| 工作区 | 移出工作区 | `items/remove`，资源仍在来源和全部资源里 |
| 全部资源 | 加入工作区、删除 | `delete`；确认框说明来源镜像里的副本会保留 |

**拖拽**

| 拖动对象 | 放到工作区目录或工作区根 | 放到来源节点 |
| --- | --- | --- |
| 表格行，工作区视图 | `nodes/move` → `inside`，保持节点 id | 拒绝 |
| 表格行，来源视图（`original`） | `nodes/copy-source` 按结构复制该节点 | 拒绝 |
| 表格行，来源视图（`legacy`）或全部资源 | 普通复制（书签复制资源，目录走旧合并复制） | 拒绝 |
| 来源目录节点（含来源根） | `nodes/copy-source` 递归复制整个子树；旧来源用旧合并复制 | 拒绝 |
| 工作区目录节点 | `nodes/move`（`before`/`after`/`inside`，不能放进自己的后代） | 拒绝 |
| 表格行在工作区混合列表内 | 拖到目标行上/下用 `before`/`after` 锚点，拖到目录行中部用 `inside`；只有完整、未筛选的工作区列表允许前后顺序 | 不适用 |

目录节点之间用 `el-tree` 的 `draggable` / `allow-drag` / `allow-drop` / `node-drop`；表格行用原生 HTML5 拖放，在目录节点内容上监听 `dragover`/`drop`，在表格容器上监听行间拖动。`before`/`after` 依赖锚点，因此部分加载或筛选时只启用 `inside`。丢弃 `workspace_order_changed`/`workspace_cycle` 时提示并刷新，服务端结果为准。

**快捷键**：`Ctrl+Z` 撤销，`Delete` 按当前视图移除，`Esc` 清空选择篮；焦点在表格上时 `Enter` 打开当前目录行。

### 8.2 导入对话框

- 「本机浏览器」：`discover` 返回的配置列表，复选框选中要导入的；已导入过的标「已导入」，再选即重新导入。
- 「书签 HTML 文件」：可拖入的多文件选择区。
- 点「导入」后按来源逐条显示结果：新建或替换、目录数、条目数、新资源数、跳过及原因。

普通新来源成功导入且无跳过项时，自动进入全部书签。重新导入、部分失败或跳过时保留结果供用户核对。本次运行期间可以在导入页查看最近一次导入报告。

### 8.3 来源管理与操作记录

导入页提供书签统计与来源管理，包括条目数、导入时间、重新导入和移除。操作记录页保留最近操作、可撤销栈顶及监控提醒。侧栏底部的设置包含外观与显示、桌面运行、备份与恢复、监控与安全、通知设置和开发者 MCP。根据运行环境和功能开关显示适用选项。

### 8.4 智能检索与资源详情

阶段 1 的检索是标题和地址的关键词匹配，结果点击打开资源详情抽屉。抽屉里可以改标题和地址、查看各来源目录和所在工作区目录、加入工作区、打开网页。阶段 3 把检索页扩展为检索中心。

## 9. 配置、安全与运行

**配置**（`app/settings.py`，环境变量前缀 `BOOKMARKFLOW_`）

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| `DATA_DIR` | 项目根下 `data/` | 库、备份和以后的模型配置都放这里；已在 `.gitignore` |
| `HOST` / `PORT` | `127.0.0.1` / `8000` | 只监听本机 |
| `BROWSER_BASE_DIR` | `%LOCALAPPDATA%` | 浏览器目录的根，测试时覆盖 |
| `MAX_UPLOAD_MB` | 50 | 单次导入总大小上限 |
| `BACKUP_KEEP` | 20 | 备份保留个数 |

密钥只放 `data/` 下的本地配置文件或环境变量，不进仓库，接口返回时打码。

**请求防护**

- `Host` 头不是 `localhost`、`127.0.0.1`、`[::1]` 的请求返回 403，防 DNS 重绑定。
- `POST` / `PATCH` / `DELETE` 请求带 `Origin` 时，必须是同源或 Vite 开发源（`http://localhost:5173`、`http://127.0.0.1:5173`），否则 403。
- MCP 端点由 MCP SDK 自带的主机校验保护。

**运行**

- 开发：`scripts/dev.ps1`，前端 Vite 开发服务器代理 `/api` 和 `/agent` 到后端。
- 使用：`scripts/start.ps1`，没有构建产物时先构建前端，然后由后端托管 `frontend/dist`，浏览器打开 `http://127.0.0.1:8000`。
- 后端对非 `/api`、`/agent` 的路径返回前端页面（单页应用回退）；这两个前缀下的未知路径返回 404 JSON。
- `python -m app` 支持 `--reload`（开发模式，`scripts/dev.ps1` 使用）。
- 本机私有的环境变量（虚拟环境、uv 缓存的位置）放在仓库根的 `uv-local.ps1`，两个脚本启动时读取；该文件未纳入版本控制，换机器时按需新建。

## 10. 约定

- Python 3.12+，全量类型标注；ruff 规则 `E F I B UP`，行宽 100。前端 `vue-tsc --noEmit` 零错误。
- 代码标识符和注释用英文，界面文字和文档用中文。
- 读操作每次开一个连接；写操作用 `Database.transaction()`（`BEGIN IMMEDIATE`），审计记录写在同一事务里。
- 服务层返回 dataclass 或字典，`api/` 用 `schemas.py` 的 pydantic 模型收口出入参。
- 不改动浏览器目录下的任何文件；浏览器书签只读。

## 11. 测试策略

- pytest + `fastapi.testclient.TestClient`（`base_url="http://127.0.0.1:8000"`，MCP 端点会校验 Host）。每个测试用临时数据目录建独立的 `create_app(data_dir)`。
- 测试数据全部是合成 fixture，放在 `backend/tests/fixtures/`，不放真实书签。
- 每个写操作至少一条测试：正常路径、冲突路径、撤销路径。
- MCP 工具用「后台线程起真实 uvicorn 服务 + 官方客户端 SDK（`streamablehttp_client` + `ClientSession`）」测试，与 Claude Desktop、Claude Code 的用法一致；路由层另用 `TestClient` 覆盖。
- 验收口径见 [plan-重构-阶段0-1.md](plan-重构-阶段0-1.md) 各任务的测试清单。

## 12. 后续阶段的设计预留

| 阶段 | 新增表 | 新增入口 |
| --- | --- | --- |
| 2 MCP | `mcp_calls`（调用日志）、`settings`（Agent 权限） | `read_page`、`analyze`、`check_health`、监控查询等工具；写操作需授权 |
| 3 检索与理解 | `page_versions`（正文与版本）、`resource_analysis`（AI 结果，与用户标签分开存）、`tags`、FTS5 与向量索引 | 检索中心、分析任务、模型配置 |
| 4 资源治理 | `link_checks`（含连续失败次数）、`duplicate_suggestions` | 健康页、整理建议 |
| 5 持续感知 | `monitors`、`monitor_runs`、`notifications` | 调度器、监控页、通知 |

## 13. 附录：demo 实测缺陷记录

2026-12-12 在 demo 数据库的临时副本上实测（`a67eef9` 的代码），供后续阶段写回归测试。

| 缺陷 | 实测结果 | 归属阶段 |
| --- | --- | --- |
| 没有服务层，REST 与 MCP 各写各的 SQL | Agent 的检索比人类界面弱 | 阶段 1 |
| 目录用路径字符串做身份、不分来源 | 两个来源的同名目录合并；目录名含 `/` 时撞车 | 阶段 1 |
| URL 全局唯一，导入静默跳过 | 来源丢失，浏览器添加时间丢失 | 阶段 1 |
| 导出文件损坏 | 接口返回 JSON，前端存成 `.html` | 阶段 1 |
| 撤销与软删除缺失 | 硬删除；提取正文覆盖用户标题；无法移回未分类 | 阶段 1 |
| `/api/health` 被同名路由遮蔽 | 返回的是健康总览 | 阶段 1 |
| 中文全文检索不可用 | 正文含「前端」，搜「前端」0 条（unicode61 把整句当一个词） | 阶段 3 |
| 特殊字符查询 500 | `vue-router`、`c++`、`(vue`、`"vue` 未处理异常 | 阶段 3 |
| 存储型 XSS | FTS 片段不转义正文，前端 `v-html` 渲染 | 阶段 3 |
| 任意 URL 抓取 | `/api/extract` 可抓内网地址 | 阶段 3 |
| 中文 word_count 不准 | 按空白切分 | 阶段 3 |
| 重定向识别不到 | 301→200 判为 ok | 阶段 4 |
| 单次失败不判死没做到 | 404 首次即判 dead；连接拒绝永远是 transient | 阶段 4 |
| 全量健康检查同步串行 | 阻塞请求线程 | 阶段 4 |
| 失效统计恒为 0 | `is_dead` 只读不写 | 阶段 4 |
| 改标题、删除后索引不同步 | 旧标题仍能搜到，FTS 残留 | 阶段 3 |
| 监控无调度器 | 只能手动触发；抓两次页面；不更新索引 | 阶段 5 |

技术结论（实测，Python 3.12.16 / SQLite 3.53.1）：

- FTS5 `unicode61` 对中文只能整段精确匹配；`trigram` 支持子串，但不足 3 个字符的查询（如「前端」）无能为力。阶段 3 用 trigram，查询词逐个加引号后拼 `MATCH`，不足 3 字的词回退 `LIKE`。
- MCP SDK 1.30.0：`FastMCP.session_manager()` 是公开接口；Streamable HTTP 端点默认拒绝非本机 Host。
