# 浏览器原生书签结构保真与层级管理 · 设计规格

- 日期：2026-12-13
- 审查基线：BookmarkFlow `5e5c27059a42`，源码数据库版本 `2`
- 状态：总体方案已确认；本文件待审阅，尚未实施或迁移
- 范围：现有资源管理工作台、来源镜像、工作区、导入导出和共享服务层。不是浏览器同步功能。

## 1. 目标和边界

把「目录中的一次收藏」和「按规范化 URL 归并的资源」分开。来源镜像按输入文件记录原始结构；工作区可按目录和书签混排进行整理；全部资源继续按资源去重。保留多来源隔离、来源只读、独立工作区、SQLite 分表和 REST/MCP 共享服务层。不重建数据层，不添加浏览器回写，不引入 Chromium 运行依赖。

本期保真指**可从已支持的输入读取并明确表示的内容**：所属来源、父子层级、保留节点的混排顺序、普通空目录、同名目录、重复收藏、输入中的标题和地址、可识别的根角色，以及可靠的原生身份。HTML 属性按实体解码后的值保存，不承诺逐字节复制 HTML、还原导出前的浏览器状态、识别所有厂商扩展或恢复图标和完整浏览器元数据。现有 URL 接受策略不扩张；被过滤节点继续报告原因和数量。来源地址不因资源编辑而变化，也不使原本不允许执行的地址可在工作台执行。

## 2. 现状和证据

- [来源写入](../../../backend/app/services/library/sources.py#L413) 按节点类型分别计数；[来源读回](../../../backend/app/services/library/sources.py#L345) 把书签拼在目录之前。当输入为 `A,F1,B,F2` 或 `F1,A,F2,B`，两者均写为 `A:0,B:1` 和 `F1:0,F2:1`，读回均为 `A,B,F1,F2`。这是现行[详细设计](../../BookmarkFlow详细设计.md#L215)明确的行为。本规格有意替代它，不是调整界面排序选项。
- [数据结构](../../../backend/app/db.py#L35) 将地址保存在资源表，缺少条目级原始地址；[来源列表](../../../backend/app/services/library/resources.py#L51) 和镜像读回使用资源当前地址。[来源行映射](../../../frontend/src/views/ResourcesView.vue#L396) 使用资源标题和资源行键，不能独立选中同一资源的两次出现。[HTML 解析](../../../backend/app/services/library/html_parser.py#L154) 已折叠标题空白。
- [本机读取](../../../backend/app/services/library/chrome_reader.py#L96) 只读本地 `Bookmarks`；[根处理](../../../backend/app/services/library/chrome_reader.py#L148) 丢弃空永久根，允许缺 `roots` 的 JSON 产生空结果。[重导入](../../../backend/app/services/library/sources.py#L157) 原地替换镜像，会更换内部节点 ID。普通空目录可以进入镜像。
- [工作区复制](../../../backend/app/services/library/workspace.py#L737) 合并同名目录、跳过重复资源。[导出模块](../../../backend/app/services/export.py#L12) 使用当前资源标题/地址并按类型分组，但 [HTML 写入器](../../../backend/app/services/library/html_exporter.py#L40) 已能接收有序节点并写出空目录。
- [同级拖放](../../../frontend/src/views/ResourcesView.vue#L877) 误把首项旧位置计入新下标；[目录删除撤销](../../../backend/app/services/library/workspace.py#L642) 按 ID 而不是父先子后重建；[组合 PATCH](../../../backend/app/api/workspace.py#L62) 可能先提交改名、再在移动时失败。三者分别有合成案例。
- [旧添加契约](../../BookmarkFlow详细设计.md#L247) 的服务层示例与 [REST 条款](../../BookmarkFlow详细设计.md#L348) 不一致。本设计保留已实现并有测试的 `409 already_in_folder`，同步修订服务层说明。

## 3. 有序节点接口

| 概念 | 契约 |
|---|---|
| 作用域 | `source_id` 对应一个来源；工作区是独立作用域。`parent_id=0` 仅表示该作用域的虚拟根。其他父 ID 必须属于同一作用域、且对应目录。 |
| 节点引用 | `{kind: folder 或 bookmark, id}`；目录 ID 与书签 ID 可数值相同。书签引用 `resource_id`，相同资源的不同节点不能共用行键。名称、路径和 URL 不做节点身份。 |
| 同级顺序 | 沿用 `folders/items` 和 `ws_folders/ws_items` 的 `position`；同一父目录下的两种节点共用从 0 开始的连续序号，使用保留节点在输入中的出现顺序。跨表约束由共享写逻辑在事务内维护。 |
| 读取 | 共享模块统一组合两种节点，再排序、分页；目录树只投影目录，读取子树和导出使用同一顺序。先限定作用域和父目录，再做混合分页，不能把两个已分页列表拼接。 |
| 数据分层 | 资源保留当前标题、当前 URL 与唯一 `url_norm`；来源节点保留原始标题和条目级原地址。未知原地址是 `null`，不是空串或共享资源地址；已知空标题与未知值分开。按结构复制的工作区节点保存所需字段快照，不依赖来源节点继续存在。 |

不引入新的单一 `nodes` 数据表，不迁移资源 ID。位置索引按来源／父目录／位置扩展；先用现有的连续整数和事务重排，以既有 5,000 条导入基准和同级大量节点测试衡量性能，再决定是否需要优化。

## 4. 导入和重导入

- **Chromium JSON**：以已知根键和合法目录结构为依据，保留 `bookmark_bar`（书签栏）、`other`（其他）、`synced`（移动设备）的角色，包括输入中存在的空永久根。`synced` 不是账户存储。角色与显示名分开；未知根不得凭标题映射成特殊根。明确标注现有读取范围为本地 `Bookmarks`，不承诺账户或策略书签覆盖。
- **Netscape HTML**：保留有序嵌套、同名、多次收藏、普通空目录、可识别的 `PERSONAL_TOOLBAR_FOLDER` 标记和实体解码后的原始文本；规范化结果不覆盖原值。不要从显式根标记推断输入不存在的浏览器根，不把普通 HTML 视作具有稳定节点身份。仍兼容按基名重导入；界面发现重名时先提示将替换哪个来源，不显示成新增。
- **身份**：来源身份与节点身份分开。Chromium 原生数字 ID 保留用于诊断；普通节点只在同来源、同存储域且类型相同的有效唯一 GUID 匹配时复用本地 ID。已识别永久根保留明确的根角色。无 GUID、冲突 GUID、普通 HTML 或 v2 不具备稳定键的节点，不按 URL、目录名、路径、数字 ID 或时间猜测匹配。用快照版本拒绝过期引用；失效导航回到该来源根。相同 `resource_id` 不是相同节点。
- **替换前保护**：校验已知输入结构，分开「无效／未知快照」和「结构合法但确实为空」。无效快照在写事务前拒绝；合法空快照若会清除已有内容，必须明示后才能替换。匹配、更新、插入、删除和孤儿资源回收在一笔事务内完成。保留已有的替换前备份与替换通知：替换不是普通可撤销编辑，并会影响现有撤销栈。不触碰浏览器目录中的文件。

## 5. 工作区操作和导出

| 操作 | 行为 |
|---|---|
| 普通添加和旧归并复制 | 保留按资源去重、重复添加返回 `409`、归并复制返回跳过计数的契约。旧归并只有在同名目标唯一时才复用；已经出现多个同名候选时，要求明确目标，不静默选第一个。 |
| 按原结构复制 | 保留同名文件夹、重复收藏、空目录和混排。目录与条目获得新的工作区 ID，资源引用仍复用。工作区允许保真副本共享目标目录和资源；旧 `ws_items_unique` 约束调整为非唯一查找索引，普通添加／归并路径在写事务内判重。已有工作区节点不变成来源代理。 |
| 移动与拖放 | 用目标节点表达「前面／后面／放入」，服务层校验作用域、锚点和父目录，再计算移除后的最终顺序。移动保留 ID，不以同名或同资源为由隐式合并；只可放入目录，不可移入自身或后代。工作区根可作为目标，不是可移动节点。源→工作区是复制而不是移动。 |
| 撤销 | 沿用后进先出。一次操作记录一个版本化逆操作，保存受影响父目录原来的混排和必要行数据；删除恢复时父先子后。检查冲突，失败不留部分修改。组合的改名与移动在一笔事务内完成。 |
| HTML 导出 | 工作区整树／目录使用有序子树；保真复制项优先使用自身字段，普通资源项可使用当前资源字段。旧 `items` 范围继续按给定 ID 顺序输出扁平条目。新增的只读来源导出使用源字段，有未知原值时提示，不把当前资源值冒充原值。只写新的导出流或文件，不覆盖浏览器 `Bookmarks`。 |

## 6. REST、MCP 和界面

- **REST**：新增 `GET /api/sources/{source_id}/children` 与 `GET /api/workspace/children`，以 `parent_id=0` 查询直属根，返回有序节点、分页、顺序来源标识及必要的快照版本信息。旧 `/tree`、`/items` 和 `PATCH position` 保留原有查询范围与同类型位置含义，通过同类型投影或锚点适配，不把旧下标解释成混合下标。过期快照或锚点是明确的冲突，不静默移动到目录尾部；不改既有错误外壳。
- **MCP**：保持现有四个工具的参数和返回契约。需要向 Agent 提供有序层级时，新增只读 `list_children`，使用和 REST 同一读取模块；不增加工作区写工具。资源搜索仍是按资源归并的搜索，不用它拼目录树。
- **资源工作台**：左侧「工作区／来源」目录树；右侧面包屑加当前目录混合列表。来源默认原始顺序，旧快照明确显示「原始顺序未知」；工作区默认当前整理顺序。双击或 Enter 进入目录，同步左树和面包屑；面包屑用节点 ID 跳转，不由显示路径拆分。不同收藏用不同的选择键。「全部资源」保留平面资源视图。
- **交互限制**：来源允许复制不允许编辑；工作区可拖动，也提供「移动到」等非拖动操作。搜索、非默认排序或没有有效落点时不允许相对重排。空目录有独立空状态；窄窗口保留面包屑，不强挤两栏。沿用现有[视觉变量](../../../frontend/src/styles/tokens.css#L8)的暖白、墨色文本、陶土色强调、字体及间距，只使用目录／链接图标、行高亮和放置线，不增加装饰层级。

## 7. 数据迁移与回滚

1. 用 v2 副本验证，而不是首次在使用中的库上试。升级前停写，制作包含 WAL 内容、能够用旧程序打开的备份。迁移保留该备份，不纳入常规轮转清理。当前生产库实况未读取，不假定它就是源码所声明的版本。
2. 显式迁移 `v2 → v3`：保留各表 ID、父子关系、资源引用和可证明的同类相对顺序。混合目录沿用旧读取／导出的「书签先、目录后」作为兼容基线，标记为顺序未知；单一类型内没有混排损失。补充字段和索引，旧 `original_url` 缺失保持 `null`。不借助另一张表的自增 ID、时间、名称或资源地址猜测。结构完整性校验失败则不升级。
3. 旧撤销记录的分类型位置不能直接应用到 v3：升级前明确告知，保留历史可读，封存旧撤销栈。迁移失败应同时回滚数据和 `user_version`。旧库缺失的混排、每条原始地址、被折叠的标题空白、空永久根、GUID 和跳过节点，只有找到对应原始输入且其中仍存在该信息时才可能重新取得；旧 SQLite 备份不补这些字段。
4. 回退时用旧程序打开经过验证的升级前备份，不把 v3 原库原地降级。不覆盖升级后的数据库；若升级后已有新整理结果，必须先评估保留或导出方式，不能静默丢弃。

## 8. 分段验收

| 阶段 | 必须证明 |
|---|---|
| 来源、存储、迁移 | HTML 与 Chromium JSON 合成样例在同父交错、深层目录、同名、重复 URL、标题空格、多种合法根和空目录上分别验证。相同资源仍只存一份；资源编辑不改变镜像原字段。无效重导入不修改镜像，合法空快照受保护。验证 GUID 重排保 ID、不同来源隔离、重复 GUID／无 GUID 不误匹配。v2 副本字段和 ID 核对，错误注入后完整回滚，检查 5,000 条导入基准。 |
| 工作区、共享接口、导出 | 覆盖同级首尾、跨层、放入空目录、拒绝环和无效锚点；验证结构复制不吞同名或重复。撤销恢复顺序和 ID，覆盖子 ID 小于父 ID；失败的组合 PATCH 不部分提交。新混合接口跨页顺序稳定，旧 REST/MCP 契约仍通过。工作区和来源 HTML 经 BookmarkFlow 回读对比语义字段；不把文件被 Chromium 接受等同于确证浏览器全保真。 |
| 界面 | 在隔离测试数据上验证目录树、面包屑、双击／键盘、独立勾选、只读和空态、拖放到首尾及撤销后刷新。验证搜索模式不产生错误落点，桌面与窄窗口无操作阻断。通过前端类型检查、构建及相关后端回归。 |

本轮设计阶段不执行迁移、应用代码修改或真实配置测试。完整实施顺序、逐步测试命令和回滚检查点在本规格确认后另列，不把实施细节分散到接口或前端。

## 9. Chromium 参考证据

固定源码为 [Chromium `8e53e44a1c369bc4a6d510e70995a979308ed278`](https://github.com/chromium/chromium/commit/8e53e44a1c369bc4a6d510e70995a979308ed278)（2026-12-13 UTC）。[BookmarkNode](https://github.com/chromium/chromium/blob/8e53e44a1c369bc4a6d510e70995a979308ed278/components/bookmarks/browser/bookmark_node.h)、[BookmarkModel](https://github.com/chromium/chromium/blob/8e53e44a1c369bc4a6d510e70995a979308ed278/components/bookmarks/browser/bookmark_model.cc) 和 [BookmarkCodec](https://github.com/chromium/chromium/blob/8e53e44a1c369bc4a6d510e70995a979308ed278/components/bookmarks/browser/bookmark_codec.cc) 支持有序父子关系、按存储域解释身份以及持久化 `children`。公共 [Bookmarks API schema](https://github.com/chromium/chromium/blob/8e53e44a1c369bc4a6d510e70995a979308ed278/chrome/common/extensions/api/bookmarks.json) 和 [API 实现](https://github.com/chromium/chromium/blob/8e53e44a1c369bc4a6d510e70995a979308ed278/chrome/browser/extensions/api/bookmarks/bookmarks_api.cc) 说明可见直接子节点和插入位语义；[Bookmark Manager WebUI](https://github.com/chromium/chromium/tree/8e53e44a1c369bc4a6d510e70995a979308ed278/chrome/browser/resources/bookmarks) 提供目录树、混合列表与拖放参照。

[HTML 解析](https://github.com/chromium/chromium/blob/8e53e44a1c369bc4a6d510e70995a979308ed278/components/user_data_importer/content/content_bookmark_parser_utils.cc#L390-L558) 能识别部分 UUID 与普通空目录；固定提交的[桌面导入过滤](https://github.com/chromium/chromium/blob/8e53e44a1c369bc4a6d510e70995a979308ed278/chrome/utility/importer/bookmarks_file_importer.cc#L86-L129) 会过滤无有效 URL 的空目录项，[写入 Profile](https://github.com/chromium/chromium/blob/8e53e44a1c369bc4a6d510e70995a979308ed278/chrome/browser/importer/profile_writer.cc#L127-L229) 不沿用 HTML UUID，[HTML Writer](https://github.com/chromium/chromium/blob/8e53e44a1c369bc4a6d510e70995a979308ed278/chrome/browser/bookmarks/bookmark_html_writer.cc) 也不是完整根与身份备份。这些是源码证据，非实机运行结果。Chromium 根 [LICENSE](https://github.com/chromium/chromium/blob/8e53e44a1c369bc4a6d510e70995a979308ed278/LICENSE) 为 BSD 三条款式；本设计不移植 Chromium 代码。
