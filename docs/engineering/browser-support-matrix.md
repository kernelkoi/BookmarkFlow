# BookmarkFlow 浏览器支持与验证矩阵

本矩阵只记录**已被代码或受控测试证实**的支持范围；未显式标注「已验证」的条目一律视为
「未验证」，不因相似浏览器或相似视口推断支持。判断依据以 `backend/app` 源码与
`scripts/quality.ps1` 的实际门禁输出为准，不采信宣传口径。

## 一、直接读取浏览器书签文件（profile 扫描导入）

| 浏览器 | 读取方式 | 来源 kind | 状态 |
| --- | --- | --- | --- |
| Chrome | 读取其 Chromium 书签字段与文件路径 | `chrome` | 已实现（解析代码路径覆盖） |
| Edge | 同上 | `edge` | 已实现（解析代码路径覆盖） |
| Brave | 同上 | `brave` | 已实现（解析代码路径覆盖） |
| Chromium | 同上 | `chromium` | 已实现（解析代码路径覆盖） |
| Firefox | 不直接读取书签库 | — | **不支持直接读取**，仅支持通过 HTML 导出文件导入 |
| Safari | 不直接读取书签库 | — | **不支持直接读取**，仅支持通过 HTML 导出文件导入 |
| 其他浏览器 | 未做路径适配 | — | 未验证 |

Firefox/Safari 用户请先在浏览器内导出书签为 HTML（`.html`/`.htm`），再以「导入 HTML」来源
导入。HTML 文件导入的来源 kind 为 `html_file`。

## 二、Web UI 受测试覆盖的浏览器与视口

UI 冒烟（`backend/tests/ui_smoke.py` 显式运行，经临时构建的 ASGI 应用 + 回环端口 +
`frontend/tests/ui-smoke.mjs`）的真实浏览器证据：

| 项 | 值 | 状态 |
| --- | --- | --- |
| 实际被测浏览器 | Playwright 托管 Chromium（Chrome for Testing），viewport **1440×920** | 已验证（`Full -Scope Frontend` 门禁真实执行） |
| 其他视口（如 1920×1080、笔记本小窗） | — | 未验证 |
| 其他浏览器（本机 Chrome、Edge、Brave、Firefox 等真实安装） | — | 未验证 |
| 移动端宽度 | — | 未验证 |
| 缩放/高 DPI | — | 未验证 |

本次起，UI 冒烟统一使用 Playwright 托管 Chromium（`chromium.launch()` 不带 channel），
作为受控、可复现的来源；不再依赖本机已安装的 Chrome 个例。门禁在 `Full` 且 Scope 为
`Frontend`/`All` 时自动安装并使用该浏览器，缺失或启动失败记 FAIL。

## 三、MCP / Agent 侧真实客户端

| 项 | 状态 |
| --- | --- |
| 官方 Python MCP SDK 客户端的 Streamable HTTP 协议（`initialize`/`tools/list`/工具调用） | 已实现且由 `backend/tests/test_mcp.py` 验证（仅服务端协议） |
| 真实 Cursor / Claude Desktop / Claude Code 等 MCP 客户端连接与使用 | **未验证** |

## 四、证据与维护

- 直接浏览器读取的支持范围以 `backend/app/services/library/sources.py` 的 `SOURCE_KINDS`
  与 chrome reader 解析路径为准；新增浏览器族支持须先补解析与冒烟，再更新本矩阵。
- UI 冒烟证据来自 `scripts/quality.ps1 -Mode Full -Scope Frontend` 的实际运行输出；
  冒烟用临时目录与合成书签，不触碰真实浏览器资料或用户数据。
- 本矩阵中「未验证」只代表当前没有证据，不代表产品承诺；补齐证据后按上表更新状态。
