# BookmarkFlow 0.2.0 Windows 桌面验收记录

2026-12-19，`feat/monitor-center`，提交 `cdd4ec1`。**不放行当前安装包。** 桌面首页冷启动后主体空白。资源管理显示 `He.map is not a function`，不能通过界面读取已导入的合成书签。

## 验收范围

- Windows 当前用户会话，WebView2 159.0.4402.55，已有运行时。原件为 `desktop/src-tauri/target/release/bundle/nsis/BookmarkFlow_0.2.0_x64-setup.exe`，24,253,384 字节，SHA-256 为 `3783631A495C93F39680754B1F93D0CDA204DE807A4B0815031E0FC30A32BE4E`。
- 仅验收，不修改产品、构建脚本与原产物。文档记录按 R0 处理。桌面壳通过 IPC 获取后端地址，REST 只连本次 Sidecar 的回环端口。验收以实际窗口、系统事件、进程、文件和注册表为准。
- 指定空临时安装目录。仅在测试进程树重定向 `LOCALAPPDATA`、`APPDATA`、`WEBVIEW2_USER_DATA_FOLDER`、`BOOKMARKFLOW_BROWSER_BASE_DIR`。桌面程序在临时 `BookmarkFlow/data-v4` 创建独立数据库。未迁移 v3，未操作真实库或浏览器资料。未修改系统通知策略，未注销或重启电脑。
- 开始前核实无已有安装、同名进程和自启项。桌面已有同名项目快捷方式，原包用 `/S /NS /D=<临时安装目录>` 安装。未测试交互式安装向导、默认路径、缺少 WebView2 的机器或覆盖已有桌面链接。

## 分项结论

| 项目 | 结论 | 观察结果与范围 |
| --- | --- | --- |
| 安装与启动 | 安装通过，首次使用失败 | NSIS 返回 0，卸载项版本 0.2.0。主程序和独立 Sidecar 启动。Sidecar 与仓库产物 SHA-256 一致，临时库为 v4。工作台多次冷启动空白，刷新偶尔能显示设置卡片。 |
| 后台与托盘 | 部分通过 | Windows 注册了指向临时程序的图标，提示为「BookmarkFlow · 智能书签与网站监控」。点击关闭后窗口消失，后端仍响应。重复启动进程退出，原窗口 PID 20400 恢复。未实点托盘菜单的打开、重启或退出。 |
| 后端重启与退出 | 通过 | 工作台按钮重启后，后端 PID 从 16784、4480 变为 13028、36600，主进程不变，2 条书签保留。关闭最小化到托盘后，关窗退出，进程树清空，端口释放。 |
| 原生通知 | 已提交，系统阻止展示 | 在临时库直接插入两条合成未读记录，分别用于升级前后轮询，另实点一次测试按钮。未读 API 最终返回 2。系统收到了 3 次提交，未见重复提交。未验证真实监控事件生成、可见横幅或点击行为。 |
| 自启 | 部分通过 | UI 开启后配置持久化，HKCU Run 下 BookmarkFlow 的值是带引号的临时程序绝对路径。退出后校验并按该值在隔离环境启动，窗口和 Sidecar 均出现。未验证真实登录触发和界面关闭自启。卸载自动删除 Run 项。 |
| 升级 | 安装器演练通过 | 原包升级至临时 `0.2.1-qa`，使用 `/S /UPDATE /NS`。安装目录不变，版本更新，数据库、配置、程序文件与原快捷方式哈希不变，自启项保留。随后同版本覆盖安装返回 0，创建了正确的开始菜单链接。 |
| 卸载 | 默认卸载通过 | 升级包卸载后，再独立安装、卸载原包。两次 `/S` 卸载均返回 0，程序目录和卸载项消失。已创建的开始菜单链接与自启项清除，临时库和配置哈希保持不变。未使用删除应用数据选项。 |

升级夹具由本机 NSIS 和原生成脚本制作，仅调整安装版本、程序来源路径和桌面链接创建行为。使用原安装后的相同主程序和 Sidecar，未验证跨真实程序版本的兼容性或数据库迁移。编译时 NSIS 提示语言字符串 `choowHowToInstall` 未设置，静默路径未涉及该界面。

## 阻塞问题与复测依据

1. **安装包包含旧前端。** 桌面冷启动后 WebView2 将 `/api/stats`、`/api/history`、`/api/insights/status` 发往 `http://tauri.localhost`。控制台记录了读取未定义值的 `find` 和 `length` 异常。已从实际安装程序的主二进制中匹配到 Brotli 资源，解压后与 `index-DK6gbqw3.js` 逐字节一致。该文件缺少 `api_base` 和请求拦截器。用当前源码临时运行 Vite 构建得到 `index-CT9nfcqI.js`，两者均存在。尚未将新前端重新打包实测。
2. **IPC 连接受限。** WebView2 记录 CSP 拒绝 `http://ipc.localhost/get_backend_status`，Tauri 回退到 `postMessage`。设置卡片曾能操作。此记录不能单独解释所有页面故障。复测需确认冷启动、后端就绪前后和端口变更时的地址解析及重试。
3. **版本字段口径不同。** [健康接口](../../backend/app/api/system.py)使用固定的 `SCHEMA_VERSION`，实测 `/api/health` 报 3。`/api/insights/status` 报 4，SQLite `PRAGMA user_version` 为 4。未改接口契约。
4. **系统通知被全局设置拦截。** Windows 日志 `Microsoft-Windows-PushNotification-Platform/Operational` 中，应用 ID `com.bookmarkflow.desktop` 于 14:31:38、14:32:38、14:36:11 各出现事件 2416、2418、3150。跟踪号分别为 5761、5762、5763。3150 原因为 `GlobalSettingDisabled`，WinRT 返回 `DisabledForUser`。第二条合成消息已在开始菜单注册应用 ID 后复测。需在允许通知的测试会话验证实际展示。

## 数据与清理

通过本次回环服务的 `POST /api/sources/import-html` 导入 `qa.html`，两条合成书签为 `QA-7a21-A`、`QA-7a21-B`，均使用 example.com。响应为新增 2、跳过 0。升级后及最终卸载后复查原始标题和 URL，`integrity_check` 为 `ok`，`foreign_key_check` 无错误。合成通知键为 `BF-QA-7a21-1`、`BF-QA-7a21-2`。

默认卸载保留了安装路径缓存、Windows 托盘历史、一个空的应用目录及隔离数据。验证后仅清理本次创建且路径匹配的条目和临时文件。原安装包、用户桌面项目快捷方式哈希均未变。未提交、推送或合并。此次未重跑 Release 全量门禁。
