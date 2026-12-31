# 运行与复核

[启动步骤和配置](../README.md#quickstart) · [评测方法](evaluation.md)

## 服务边界

Compose 将 Nginx 绑定到 127.0.0.1:13331，数据库绑定到 127.0.0.1:15432。保持默认回环地址，使用合成资料。数据库迁移由 python-migrate 执行，Worker 与 API 共用镜像。默认 PostgreSQL 16 Alpine，语义配置使用 pgvector/pgvector:pg16。两者应使用不同项目名及空卷，不能直接互换已有数据库目录。

```sh
docker compose run --rm --no-deps python-migrate
docker compose exec postgres psql -U studio -d studio_graph -c "select count(*) from studio_python_migration"
docker compose logs --tail 60 python-api python-worker
```

默认栈重复迁移后预期 42 条记录。如果机器只提供独立 Compose 命令，以 docker-compose 替换 docker compose。若已有服务占用端口，先核对所属项目。不要对有业务数据的部署执行清卷命令。

## 本地语义索引

本地准备 [Xenova/bge-small-zh-v1.5](https://huggingface.co/Xenova/bge-small-zh-v1.5) 的两个文件。仅保留以下文件名并放到同一目录，按 [加载逻辑](../module2/python-backend/studio/local_bge.py) 检查 SHA-256。

| 文件 | SHA-256 |
|---|---|
| model_quantized.onnx | 15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc |
| tokenizer.json | 48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26 |

先按[模型配置](configuration.md)启动语义栈，再写入正式知识，等待至少一次索引轮询，约 30 秒。模型不匹配时可能仍有词法结果。检查 ready 状态和工作流检索观察中的 vector 排名。

```sh
docker compose -p studio-vector -f compose.yml -f compose.semantic.yml exec postgres psql -U studio -d studio_graph -c "select kind,state,count(*) from studio_semantic_index group by kind,state"
```

## 开发测试

从根目录开始，使用 Python 3.11 虚拟环境。示例为 POSIX shell，Windows 可改用 .venv/Scripts/Activate.ps1。模型与外部 Embedding 地址保持为空。

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -e './module2/python-backend[test,semantic]'
python -m pytest evaluation/agent/test_eval.py -q
cd module2/frontend
npm ci
node --test tests/*.test.mjs
npx tsc -b
VITE_STUDIO_PYTHON=1 VITE_STUDIO_PRIMARY=1 npm run build
cd ../..
```

数据库集成测试仅指向独立空库。以下命令使用 Docker 创建一次性 pgvector 容器，不读取演示库。可选 Checkpointer 实验及真实服务测试有独立依赖和启用条件。

```sh
python - <<'PY'
import os, sys, pytest
sys.path.insert(0, 'evaluation/retrieval')
from vector_db import isolated
with isolated() as url:
    os.environ['STUDIO_TEST_DATABASE_URL'] = url
    raise SystemExit(pytest.main(['module2/python-backend/tests', '-q']))
PY
```

完成前端构建后，可以在装有桌面 Chrome 的 Windows 上从仓库根目录运行[会话浏览器回归](../evaluation/conversation_browser.py)。需要 Docker 和上面的 Python 环境。脚本启动临时数据库和本机服务，使用合成数据。默认运行不需要模型密钥。专项参数 `--answer` 和 `--continuity` 还需要本机私有回放材料。

```sh
python -m pip install websockets
python evaluation/conversation_browser.py
```

## 离线检索复核

将 STUDIO_LOCAL_BGE 环境变量指向本机权重目录。此前使用过的五题样本现在只用于复核。新结果写入未存在的目录，避免覆盖原始结果。后一个命令执行开发集消融，需要更长时间。

```sh
export STUDIO_LOCAL_BGE=/absolute/path/to/bge
python evaluation/final/holdout.py evaluation/runs/check-01
python evaluation/retrieval/ablation.py evaluation/runs/ablation-01.json
```

Agent 历史兼容运行器的 offline 模式还需要 PATH 中的 initdb 与 pg_ctl。该模式使用受控输出，含刻意错误样本。不要把通过率当成真实模型准确率。

```sh
python evaluation/agent/runner.py offline --split dev --out evaluation/runs/offline-01
```

## 发布范围

保留 Python 服务、前端入口的依赖和测试、42 个增量迁移、Compose、合成数据、选取的统计和最小回归夹具。V37 夹具含合成任务的末次回复。旧服务、完整模型请求、原始实验日志、个人环境、账户配置、模型及第三方二进制不随仓库分发。首次构建需自行获取依赖。公开或再分发前请复核项目权属、依赖与模型条款、截图、测试材料及模型输出的使用范围。
