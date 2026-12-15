# BookmarkFlow 质量门禁实施契约

> **For agentic workers:** 按任务实施与验收；独立回归测试可委派本会话子代理，不提交、不推送。

**目标：** 用现有工具建立可复现的本地与 CI 检查，按风险补充人工设计审查。  
**架构：** PowerShell 统一入口调用 uv、pytest、Ruff 与 npm 已有依赖；GitHub Actions 分后端和前端调用同一入口；路径规则仅报风险信号，不代替设计结论。  
**技术栈：** Windows PowerShell 5.1 / PowerShell 7、Python 3.12、Node.js 24、uv.lock、package-lock.json。  
**规格：** 本次工程门禁任务；产品行为仍以 `docs/BookmarkFlow详细设计.md` 等项目设计文档为准。

## 约束与边界

- 允许新增 `scripts/quality.ps1`、`scripts/quality-risk.py`、`.github/workflows/quality.yml`、测试及工程文档，允许 README 添加入口。非目标：业务重构、修改现有启动方式或锁文件、Git Hooks 自动安装、修改远程分支规则、操作真实数据。
- R2：跨脚本、测试与 CI 的工程契约；不得因质量检查替换数据库、清理用户目录、修改业务结果或关闭检查。基线是在已存在的 Python 3.12.16 环境运行的 462 项测试；不切换或覆盖本地 Python 3.14 环境。
- 异常：必需工具、Python 版本、测试或构建失败均返回非零；不适用的任务报告跳过；本轮不宣称 CI 已在 GitHub 执行。专用临时目录应清理，退出后恢复环境。
- 回退：以本次工作区 diff 为准，移除新增工程文件和 README 本次段落，不动业务、数据库、启动脚本或用户其他改动。发布回退使用既有版本产物，不以旧 SQLite 文件覆盖正在运行的库。

## 实施与验收

- [x] **统一入口：** `scripts/quality.ps1 -Mode Quick|Full|Critical|Release|Risk|Help -Scope All|Backend|Frontend`；Quick 用关键冒烟替代全量，Full 包含全量 pytest 和前端类型/构建，Critical 追加现有迁移/恢复/事务/边界专项，Release 追加真实应用生命周期和新构建产物的合成验收。显式环境未配置或 Python 版本错误应报错，不自动安装。接受 CI 或已激活环境提供的 `UV_PROJECT_ENVIRONMENT`。构建路径为每次独有的临时目录。
- [x] **风险提示：** `Risk`（可选 `-BaseRef`）读取已提交差异、已暂存、未暂存与未跟踪的路径，风险候选命中时输出升级要求；规则不能推断业务语义、复审是否完成，也不自动改分支。验证添加、删除或移动关键文件和 docs-only 差异。
- [x] **CI：** `.github/workflows/quality.yml` 使用 Python 3.12、Node 24，后端 `uv sync --locked`、前端 `npm ci`，两路独立并缓存，只读权限，不在 PR 上运行有权限的 `pull_request_target`。
- [x] **回归：** 复用导入保真、去重、工作区、导出、撤销、迁移、MCP 隔离用例；补真实现有库拒绝损坏恢复且保持数据、WAL 读写隔离，以及同一应用中 REST 导入后 MCP 读取共享资源的比较（已有等价覆盖则不重复）。
- [x] **故障验收：** 在临时副本注入 Ruff、TS、pytest、Vite、风险路径、无效恢复输入；逐项证明错误机制和退出码，不以工具未安装的失败冒充检测成功。版本不匹配、其他检查仍继续、产物不覆盖和命令与文档一致性是验收重点。
- [x] **交付：** 简短 Agent 入口指向唯一规范，形成实测报告，列出没有自动化验证的用户界面、性能、安全授权和发布交付环节；说明手动设置分支规则和 Magpie 的风险分流。
