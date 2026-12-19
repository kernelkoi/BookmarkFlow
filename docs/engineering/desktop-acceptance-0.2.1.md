# BookmarkFlow 0.2.1 Windows 桌面第二轮验收

2026-12-19，`feat/monitor-center`，基于 `cdd4ec1` 的未提交变更。[首轮记录](desktop-acceptance-20261219.md)中的三个问题均已通过实机复测。后续补验通过了托盘右键菜单、通知横幅和 Rust 格式检查。自启已验证配置、注册表与启动命令，尚未验证真实登录触发。

## 交付物与契约

安装包位于 `desktop/src-tauri/target/release/bundle/nsis/BookmarkFlow_0.2.1_x64-setup.exe`，最终复打产物共 24,449,404 字节，SHA-256 为 `809B9B50D038239E568F6DD6773D021E99CCADE07516F94E6686FEAA962EA092`（首版 0.2.1 为 24,449,642 字节，SHA-256 `8F30396E0C1A705B26C6FB7DDD2812A0AFBE9D3655BA092520B78E99E5B13248`）。桌面版本升至 0.2.1，以便用原包验证升级。后端服务版本仍为 0.2.0，数据库版本独立报告。

- R3 范围包含构建脚本、Tauri IPC 策略、Sidecar 就绪和退出、前端地址解析及健康接口。数据库结构、迁移行为及浏览器模式的同源请求保持原契约。
- 通过 `./scripts/build-desktop.ps1` 离线重建 Sidecar、前端和桌面壳。复审修改 Rust 后，使用 `-SkipSidecar` 复用本轮新建的 Sidecar，再次构建前端和桌面包。Tauri 的 `beforeBuildCommand` 执行前端构建，安装包流程拒绝 `-SkipFrontend`，缺少 Sidecar 时中止。该开关仅可搭配 `-CheckOnly` 跳过前端。
- 桌面请求共享正在进行的状态检查。IPC 单次等待上限 2 秒，启动轮询窗口 15 秒。仅在后端处于运行状态且 API 与 MCP 均匹配同一 IPv4 回环端口时发送请求。重启不重放写操作。CSP 的 `connect-src` 仅新增 `http://ipc.localhost`。
- 测试进程使用临时的应用目录、WebView2 目录、空浏览器目录和独立数据库。仅向测试实例回环端口提交合成数据。未接触真实书签库或用户浏览器资料，未执行迁移。桌面已有同名项目快捷方式，使用 `/S /NS` 和临时安装路径，升级另加 `/UPDATE`。原快捷方式哈希保持不变。

## 验证结果

| 场景 | 实测结果 |
| --- | --- |
| 初始故障 | 原 0.2.0 工作台主体为空，健康接口报 3，Insights 和临时库为 4。通过回环接口导入 qa.html，含 QA-f83c-A 和 QA-f83c-B，另放入一条合成未读记录。 |
| 实际升级 | 0.2.0 升至 0.2.1，NSIS 退出 0。启动新版前核对数据库、配置和原快捷方式哈希均未变。安装后的 Sidecar 与构建产物一致。主程序内 Brotli 资源解压后与本轮 `index-BTtR7Z5n.js` 逐字节相同，Release 也构建出同名资源。 |
| 冷启动与端口占用 | 短暂占用 127.0.0.1:8000，实测应用改用 50356。首次打开即显示 2 条资源、1 个来源，资源管理中两条标题和 URL 正确。MCP 地址为 `http://127.0.0.1:50356/agent/mcp`，初始化及工具列表返回 9 个工具。 |
| IPC 与健康 | WebView2 网络日志中 IPC 发往 ipc.localhost，业务请求发往本次 Sidecar。默认端口、动态端口、全新目录三轮均无原 CSP 拦截、IPC 回退或 TypeError。健康接口、Insights 状态和 SQLite user_version 均为 4，完整性与外键检查通过。 |
| 后台与重启 | 点击重启后 MCP 地址暂时清空，再恢复。Sidecar PID 从 2456、4868 变为 10724、31852。托盘图标注册正确，关窗隐藏后 MCP 仍可用，重复启动唤回原 PID 32756。手动重启时界面短暂显示「异常自动重启中」，提示语未区分触发方式。 |
| 通知 | 直接写入第二条临时未读记录后，消息中心显示 2 条。系统通知关闭时，Windows 记录自动与手动通知各一次，跟踪号 5766、5767，事件 3150 均报 `GlobalSettingDisabled`。开启后的结果见下方补验。未验证通知点击或真实网站事件生成。 |
| 自启 | 开关开启时写入正确的 HKCU Run 路径，正常退出后按该路径在隔离环境冷启动，端口恢复 8000，MCP 仍返回 9 个工具。关闭开关后配置和注册值同步清除。重新开启后卸载也移除了注册值。 |
| 回退 | 卸载新版后重新安装保留的 0.2.0，使用旧版 Sidecar 打开升级后临时 v4 库的独立副本。实测可读 2 条资源和 2 条未读记录。旧版工作台缺陷仍存在，回退仅验证数据可读。 |
| 全新安装与默认隔离 | 独立空配置和全新 WebView2 目录下安装 0.2.1，首屏显示 0 个来源及 v4 的 9 个工具。另以未设置 Insights 的新版独立 Sidecar 打开空临时目录，健康接口、Insights 和 SQLite 均为 3，MCP 实测为 5 个基础工具。 |
| 卸载与清理 | 两轮新版卸载均返回 0，默认保留临时配置与数据库。已清理本轮临时目录、对应安装路径缓存和托盘记录。进程退出，测试端口无监听，旧安装包哈希未变。未验证图形向导、用户数据删除选项或真实注销登录。 |

## 门禁与独立复审

1. 首次 Release 选中默认虚拟环境的 Python 3.14.7，环境检查未通过。加载既有 `uv-local.ps1`，切换到 Python 3.12.16，重新执行 `./scripts/quality.ps1 -Mode Release`。结果为 **8 passed, 0 failed, 0 skipped**，86.15 秒。包括 641 项 pytest、129 项关键回归、Ruff、TypeScript、Vite 生产构建及发布冒烟。未更改门禁或系统 Python。
2. 健康接口新增测试先复现 `3 != 4`，修复后相关后端专项 48 项通过。`node --test frontend/tests/desktop.test.mjs frontend/tests/drawer.test.mjs` 共 12 项通过。单独验证了跳过前端构建会被拒绝。Rust 发布编译成功。Vite 仍提示主包体积较大。
3. 独立审查者 `independent_r3` 复核最终增量，1 项 Medium、2 项 Low 均已关闭。子进程创建与退出使用同一把锁，自动重试期间报告正在重启，健康探测禁止重定向并核对成功状态和 v4。未发现剩余阻塞项。未提交、推送或合并。

## 2026-12-19 补验

使用上述同一 SHA-256 的 0.2.1 安装包，启动独立的临时 v4 库、空浏览器目录和临时 WebView2 配置。仅使用两条 example.com 合成书签和一条合成未读消息。

| 操作 | 实测结果 |
| --- | --- |
| 托盘右键「重启后端服务」 | 桌面主进程 PID 24868 保持不变。两个后端进程从 30356、15684 更换为 31052、18444。健康接口与 Insights 均返回 v4，导入 2 条合成书签成功。 |
| 托盘右键「打开 BookmarkFlow」 | 打开关闭到托盘选项并关窗，窗口列表为空，三个进程仍在。菜单唤回原窗口 `w-135318`，窗口可见并获得焦点，三个 PID 均不变。 |
| 托盘右键「退出应用」 | 退出后 BookmarkFlow 进程数为 0，127.0.0.1:8000 监听数为 0。随后静默卸载返回 0，清理本轮专属临时目录和缓存，原快捷方式与安装包哈希未变。 |
| Windows 通知开启后 | 用户临时开启系统通知，WinRT 返回 `Enabled`。合成未读消息 `BF-QA-63b4-1` 和「测试原生通知」按钮分别触发 15:18:01、15:18:46 的事件 3153。跟踪号 5769、5770，应用 ID 均为 `com.bookmarkflow.desktop`。应用通知历史包含两条对应内容。用户目视确认看到横幅，自动截图未捕获横幅。 |
| Rust 格式与编译 | 使用本机 Rust 1.99.1 工具链清单校验过的独立 rustfmt。修正 backend.rs、main.rs 共 4 处换行，去除空白后与改动前一致。`rustfmt --edition 2021 --check desktop/src-tauri/src/main.rs desktop/src-tauri/build.rs` 与 `cargo check --offline --locked --manifest-path desktop/src-tauri/Cargo.toml` 均通过。排版调整后未重新打包或重跑 Release。 |

本轮未更改全局工具链、系统通知设置或登录状态。实际注销登录会中断当前工作会话，且本次未找到可用的隔离 Windows 虚拟机，因此没有执行。

## 2026-12-19 最终复打与冒烟复验

针对 `rustfmt` 排版调整及 [DesktopRuntimeCard.vue](../../frontend/src/components/DesktopRuntimeCard.vue) 的重启状态文案修正（`restarting` 由「异常自动重启中」改为「后端重启中」，纯 R1 展示文案调整，不涉及状态机或 R3 契约），完成了全量门禁复跑、安装包重打与隔离冒烟：

- **全量门禁**：加载 `uv-local.ps1` 后执行 `./scripts/quality.ps1 -Mode Release`，结果为 **8 passed, 0 failed, 0 skipped**（76.25 秒，含 641 项 pytest、129 项关键回归、Ruff、TypeScript、Vite 生产构建 `index-BFJqdsBD.js` 及 Release 冒烟）。`node --test frontend/tests/desktop.test.mjs frontend/tests/drawer.test.mjs` 12 项通过；`cargo check --offline --locked --manifest-path desktop/src-tauri/Cargo.toml` 通过。
- **重打产物**：`./scripts/build-desktop.ps1 -SkipSidecar` 构建成功，内嵌前端产物与 Release 门禁一致（`index-BFJqdsBD.js`），安装包 `BookmarkFlow_0.2.1_x64-setup.exe` 共 24,449,404 字节，SHA-256 为 `809B9B50D038239E568F6DD6773D021E99CCADE07516F94E6686FEAA962EA092`。
- **隔离冒烟**：使用 `/S /NS /D=<临时目录>` 安装新包并隔离 `LOCALAPPDATA`、`APPDATA`、`WEBVIEW2_USER_DATA_FOLDER`、`BOOKMARKFLOW_BROWSER_BASE_DIR` 启动；实测 Sidecar 哈希与仓库产物一致，`/api/health` 返回 `{"status":"ok","version":"0.2.0","schema_version":4}`，`/api/insights/status` 为 v4，导入 2 条 `example.com` 合成书签后 `/api/stats` 显示 2 条资源与 1 个来源，`/agent/mcp` 返回 9 个工具；终止测试进程树后残留进程与 `127.0.0.1:8000` 监听均归零，静默卸载返回 0 且临时目录已清理。尚未提交、推送或合并。
