# 参与 Knote 开发

[启动演示](README.md#quickstart) · [代码导航](docs/README.md) · [测试和数据库隔离](docs/reproduce.md)

## 提交问题

先搜索已有 Issue。报告问题时，请提供版本、运行模式、最短复现步骤和可观察的结果。对于图谱问题，请注明操作前后的候选版本和正式知识是否发生变化。优先使用[合成样例](examples/library.md)。

请勿公开密钥、登录凭据、私有文档、完整模型请求、诊断日志或数据库转储。截图需遮盖敏感内容。涉及安全漏洞时，请先通过私密渠道联系维护者。

## 修改与验证

从最新 `main` 创建分支。沿用 `module2` 下的路径，Compose 构建和测试夹具依赖这些位置。按修改范围选择验证步骤，默认关闭外部模型和 Embedding 服务。

**后端和评测**使用 Python 3.11。在仓库根目录的虚拟环境里运行以下命令。

```sh
python -m pip install -e './module2/python-backend[test,semantic]'
python -m pytest evaluation/agent/test_eval.py -q
```

以上仅验证评测逻辑。改动 API、Worker 或数据库时，另按[运行与复核](docs/reproduce.md)在一次性数据库中运行后端测试。新增迁移后请同步检查初始化说明。

**前端**使用 Node.js 24。在仓库根目录执行以下命令。

```sh
cd module2/frontend
npm ci
node --test tests/*.test.mjs
npx tsc -b
```

构建工作台时，在当前目录执行 `VITE_STUDIO_PYTHON=1 VITE_STUDIO_PRIMARY=1 npm run build`。使用 PowerShell 时改用以下命令。

```powershell
$env:VITE_STUDIO_PYTHON = '1'
$env:VITE_STUDIO_PRIMARY = '1'
npm run build
```

涉及审核流程时，同时检查部分选择、依赖缺失和版本过期。刷新页面确认最终写入结果。仅改文档时，检查相对链接、图片和操作步骤。

## 发起 Pull Request

每次提交聚焦一个问题。说明用户可见变化、复现或验证方法、实际结果及未测范围。界面调整附脱敏截图，涉及迁移或配置时说明升级步骤和回退限制。提交前运行 `git diff --cached --check`，复核暂存文件。
