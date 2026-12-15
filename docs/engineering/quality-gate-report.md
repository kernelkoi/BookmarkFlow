# BookmarkFlow 质量门禁建设报告

## 结论与范围

以 `771aa11923063864dff8bac68a36ec353c27c8a0` 为建设基线，门禁已在 Windows PowerShell 5.1、Python 3.12.16、uv 0.13.8、Node 24.21.0、npm 11.19.0 上完成正向和故障验收。建设期间只改工程脚本、测试及开发文档，不改 `backend/app`、`frontend/src`、启动脚本、依赖锁文件、Git Hooks 或真实数据。合并 `681f5b2defc3eb2bdc56bd831f051a63dadd90e4`（备份恢复并发安全与 MCP 分页/读快照修复）后，于 2026-12-15 在 Windows PowerShell 5.1、Python 3.12.16、Node 24 上复验了 Quick、Full、Critical、Release 与 Risk，结果见下文“合并后复验”。建设时未创建提交、未推送、未改 GitHub 设置。

| 方面 | 建设前 | 建设后 |
| --- | --- | --- |
| 工程入口 | README 分别列出命令；启动脚本用于开发/运行 | 单一 PowerShell 入口，按风险给出结果、耗时、跳过原因和退出码；正常检查不安装依赖。 |
| CI | 无工作流，只有 Git 示例 Hooks | 后端/前端两项独立作业，锁定安装并缓存；本地验证了同一入口和 YAML，GitHub 未实跑。 |
| 业务保护 | 全量 462 项；迁移、只读来源、重复关联、排序/删除/撤销、往返导出、备份、MCP 和规模已有覆盖 | 全量 507 项（合并 `681f5b2` 后；建设时为 464 项）；补损坏恢复不变性、WAL 快照可见性，扩展既有 REST/MCP 资源一致性；另有 1 项发布专用冒烟。 |
| 设计与协作 | 无仓库级统一入口/判级 | R0–R3、实现契约、测试隔离、独立复审与 Magpie 路由；路径提示不会冒充语义审查。 |
| 发布证据 | 有历史检查结果，未把干净安装与新构建产物验收串起来 | 在同一干净副本完成锁定安装与 Release，验证真实 ASGI 生命周期、Vite 产物和合成流程。GUI/交付文档仍须人工签收。 |

## 实测记录

### 建设时实测（基线 `771aa11`）

**构建前基线**：锁检查 0.06s、Python 版本检查 0.13s、Ruff 0.23s、pytest 462 通过（命令 73.54s；pytest 核心计时 70.86s）、TypeScript 4.01s、Vite 14.02s。全部退出 0，前端构建置于临时目录。根目录无项目 Agent 入口和 GitHub Actions，未配置自定义 `core.hooksPath`，`.git/hooks` 只有示例。

| 最终验证 | 退出码及结果 | 实际耗时 |
| --- | --- | ---: |
| `Quick` | 0；5 个检查通过，44 个冒烟用例；按模式跳过构建/专项/发布冒烟 | 7.19s |
| `Full -Scope Backend` | 0；锁、Python、Ruff 和全量 464 项通过 | 32.11s |
| `Full -Scope Frontend` | 0；类型与 Vite 均通过 | 8.73s |
| `Critical` | 0；7 个检查通过，其中 117 项关键专项；发布冒烟不适用 | 46.84s |
| `Help` | 0；实际输出模式和参数说明 | 合并在首轮验证，未单独计时 |
| 全新 Python 环境 `uv sync --locked` | 0；联网首次补齐缓存；最终验证复用下载缓存但未复用虚拟环境 | 55.65s / 0.39s |
| 空 npm 缓存、空 `node_modules` 执行 `npm ci` | 0；99 个包，esbuild 安装脚本策略提示但随后的 Vite 构建正常 | 13.91s |
| 干净副本 `Release` | 0；8 组检查通过、0 失败、0 跳过 | **54.05s** |

`Release` 逐项：锁检查 0.34s，Python 0.07s，Ruff 0.21s，全量 pytest 31.40s（**464 通过**），关键专项 8.33s（**117 通过**，为全量子集），TypeScript 2.85s，Vite 6.45s，发布冒烟 3.41s（1 通过）。干净环境的 pytest 各轮有 1 条警告，未屏蔽；Vite 仍有既有的包体积警告，入口 JS 约 1,350 kB（gzip 437 kB）。首次离线新装确实因缓存缺少 `pywin32` 失败，联网后使用原锁文件成功，未改依赖。GitHub 工作流的 YAML、事件、权限与两路调用在本地通过结构校验；并非远端执行证据。

### 合并后复验（`681f5b2`，2026-12-15）

复验通过调用 shell 设置 `UV_PROJECT_ENVIRONMENT` 指向既有 Python 3.12 环境后执行；本机 `backend/.venv` 为 Python 3.14，未在未配置环境下直接运行。

| 模式 | 退出码及结果 | 实际耗时 |
| --- | --- | ---: |
| `Quick` | 0；5 个检查通过（锁、Python、Ruff、44 项冒烟、TypeScript），3 个按模式跳过 | 7.78s |
| `Full -Scope Backend` | 0；锁、Python、Ruff 和全量 507 项通过（pytest 37.84s） | 42.70s |
| `Full -Scope Frontend` | 0；TypeScript（3.22s）与 Vite（6.51s）均通过 | 9.81s |
| `Critical` | 0；7 个检查通过，全量 507 项与 128 项关键专项（17.79s）通过；发布冒烟不适用 | 84.27s |
| `Release` | 0；8 组检查通过、0 失败、0 跳过；全量 507 项（83.06s）、关键专项 128 项（22.80s）、TypeScript 2.96s、Vite 14.65s、发布冒烟 1 通过（1.30s） | 132.76s |
| `Risk -BaseRef origin/main` | 3；提示 `.github/workflows/quality.yml` 为 R3 候选、两个质量脚本为 R2 候选（仅路径提示） | 1.20s |

Vite 仍有既有的包体积警告（入口 JS 约 1,349.65 kB，gzip 437.24 kB），不阻断门禁。本次复验未重新执行建设时的干净副本安装与故障演练，那些结果仍以上文 `771aa11` 基线记录为准。

### 故障演练（临时副本，非正式业务文件）

| 故障和验收点 | 观察到的结果 | 耗时 |
| --- | --- | ---: |
| Python 未定义变量 | Ruff `F821`，门禁 1；pytest 仍执行且通过 | 4.37s |
| 测试抛出断言，父环境设为仅收集 | Ruff 通过，pytest 确实执行并失败，门禁 1 | 4.41s |
| TypeScript 用字符串赋值给数字 | `TS2322`，前端门禁 1；Vite 仍单独构建并通过 | 9.63s |
| HTML 入口引用不存在的文件 | 类型通过；Vite 报无法解析，门禁 1 | 3.89s |
| 临时副本缺少本地 Vite bin | `MODULE_NOT_FOUND`，门禁 1，不回退全局工具 | 3.33s |
| 指定现有 Python 3.14 / 不存在的虚拟环境 | 都拒绝（1），跳过依赖检查；原 venv 配置内容/时间戳不变，缺失 venv 未创建 | 0.55s / 0.51s |
| 路径提示：临时文档 / 已暂存来源模块但工作区反向改回 / 无效基线 | 分别 0、3（要求升级）、2（无法确定差异）；另验证删除/移动 `db.py` 和 merge base 内已提交改动返回 3 | 0.82s / 0.72s / 0.77s；删除/移动 0.68s，提交差异 1.04s |
| 恢复 CLI 传入非 SQLite 文件 | 报完整性校验失败，CLI 1；已有合成主库字节不变。另有测试验证截断备份不会改业务行、审计或现有备份 | 1.19s |
| 模拟空 HTML 导出 | 即使仍能创建新的来源，Release 冒烟也因新来源缺失原书签失败 | 3.07s |

演练将运行路径指向合成数据；保留哨兵文件验证调用端运行路径未被改动，临时目录已清理，没有留下故障代码。独立复核发现的虚拟环境重建风险、pytest 继承仅收集、已知删除路径缺失、本地 Vite 回退及空导出假通过均已收紧并复验。受组织执行策略限制时，不修改执行策略。未将复核代理身份视为 R3 高能力模型证明。外部豆包 CLI 未调用：权限模式不能限定其读取范围，未授权外发私有仓库。实现与复核用本会话子代理。

## 交付文件

| 文件 | 内容 |
| --- | --- |
| [scripts/quality.ps1](../../scripts/quality.ps1) / [scripts/quality-risk.py](../../scripts/quality-risk.py) | 本地入口、路径风险提示 |
| [.github/workflows/quality.yml](../../.github/workflows/quality.yml) | 后端与前端 CI |
| [AGENTS.md](../../AGENTS.md) / [CLAUDE.md](../../CLAUDE.md) / [README.md](../../README.md) | 统一入口及快速用法 |
| [工程质量门禁](quality-gate.md) / [本次实现契约](../superpowers/plans/2026-12-14-quality-gate.md) / 本报告 | 风险分级、实现模板、测试验收、GitHub 设置、维护与 Magpie 协作 |
| [test_critical_regressions.py](../../backend/tests/test_critical_regressions.py) / [test_mcp.py](../../backend/tests/test_mcp.py) / [release_smoke.py](../../backend/tests/release_smoke.py) | 两个新增日常回归、一个扩展的 REST/MCP 比较、一个发布专用用例 |

## 仍需人工判断或验证

- **GitHub 未放行**：两路作业尚未在远端运行，未配置 Required Checks。首次远端成功后，按[手动分支保护说明](quality-gate.md#github-与维护)配置实际的两个 check。CI 状态不会自行阻止合并。
- **交付未签收**：原手册曾把规划能力写成比赛功能；用户已定为“只写已实现”，[用户手册](../用户手册.md)已按此更新。旧演示脚本仍含越界步骤；实际 Windows 一键启动、真实客户端/浏览器下的合成演示、竞赛包的解包与内容尚未签收。
- **自动检查的边界**：可可靠发现已配置技术检查和明确回归中的问题，不自动判断所有业务语义、安全边界、授权、回滚可行性、架构兼容性或用户隐私；路径提示有误报和漏报。未建设前端交互自动化、长时间/跨进程负载压测、全链路权限与真实数据兼容证明。业务未改，现有包体积和历史遗留问题未借机重构。
- **维护原则**：每次新增关键接口或数据写入路径，先对照既有不变量、更新专项和路径提示；以新增行为和缺口而非覆盖率数字决定补测。R2/R3 交接使用[同一模板与 Magpie 分流](quality-gate.md#magpie-多模型路由)。用户确认模型与数据授权；不把真实数据送入自动化或经济模型。
