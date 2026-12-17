# 参与 BookmarkFlow 开发

## 环境准备

- Python 3.12、[uv](https://docs.astral.sh/uv/)、Node.js 18+。
- 本机依赖目录可写在仓库根目录的 `uv-local.ps1`（已 git 忽略），环境变量清单见 [.env.example](.env.example)。

```powershell
cd backend
uv sync --locked

cd ..rontend
npm ci
```

## 检查

提交前按改动风险执行对应门禁，详见 [工程质量门禁](docs/engineering/quality-gate.md)：

```powershell
./scripts/quality.ps1 -Mode Quick      # 日常冒烟
./scripts/quality.ps1 -Mode Full       # 推送前全量
./scripts/quality.ps1 -Mode Critical   # 关键改动
./scripts/quality.ps1 -Mode Release    # 发布验收

node --test frontend/tests/drawer.test.mjs
```

## 开发约定

- 先读 [AGENTS.md](AGENTS.md) 与 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)，改动前写清目标、影响范围、风险、不变量与验收。
- 所有 SQL 与业务规则放在 `backend/app/services/`；`api/` 与 `mcp/` 保持薄封装。
- 测试使用临时数据库与合成书签，不操作真实库或用户浏览器资料。
- 行为变更同步更新文档；不提交 `.env`、`uv-local.ps1`、`data/`、`test-data/` 等本地或私密内容。

## Pull Request

- 改动聚焦，说明要解决的问题与影响范围。
- 行为变化补测试，并报告实际运行的门禁与未验证项。
- 不包含密钥、私人数据或生成产物。
- 请求评审前确认上述命令确实运行过。
