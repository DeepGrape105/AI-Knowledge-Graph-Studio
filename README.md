# AI Knowledge Graph Studio

**把自然语言和文档变成可审核、可追溯、可恢复的知识图谱变更。**

用户在画布里维护概念与关系，Agent 从已有知识和授权资料中找依据，提出候选。审核人可以核对原文、拒绝部分操作，或从历史修订生成恢复候选。只有通过审核的 Agent 变更才进入正式图谱。

[本地启动](#quickstart) · [技术导读](#engineering) · [实验与限制](docs/evaluation.md) · [运行复核](docs/reproduce.md)

![光伏电站工作台，能源与监控两条路径连接 10 个概念和 9 条关系](docs/images/graph.png)

*Chrome 实机截图。示例图由正式图谱 API 写入合成数据，再用工作台完成布局。下面的任务演示使用默认离线生成器。*

## 从一份操作卡到一条知识修订

1. **创建与改进**　在 AI 聊天中新建会话，发出「脑暴：光伏发电」，再发送「补充当前任务的配电网」「补充当前任务的储能」。每轮生成新修订，SSE 推送执行状态。[查看第三版审核](docs/images/iteration.png)
2. **从资料取证**　上传 TXT、Markdown 或可提取文字的 PDF。文档候选附可定位的引文。在同一图谱另一会话中，可从新任务入口显式勾选已有资料，最多 8 份。
3. **核对再写入**　展开「原文对照与待核实字段」，核实来源、动作、条件和编号。共享窗口仅供参考。逐项批准或拒绝后，点击「终结并应用」。
4. **回到历史**　选中知识修订，查看只读差异，选择对象生成联合恢复候选。再次审核后产生新修订，原历史仍可追踪。[查看历史预览](docs/images/preview.png)

![跨会话共享一份操作卡，右侧审核栏展示来源和原文窗口](docs/images/sources.png)

<a id="engineering"></a>
## Agent 工程

**Python 3.11 · FastAPI · LangGraph · Pydantic · SQLAlchemy / asyncpg · PostgreSQL 16 · pgvector · ONNX Runtime · React 19 · TypeScript · React Flow · Nginx**

```mermaid
flowchart LR
  UI[React Flow + Chat] --> N[Nginx] --> API[FastAPI]
  API --> P[Intent Planner + Policy]
  P --> DB[(PostgreSQL)]
  DB --> W[Worker + Lease]
  W --> C[Task Context + Prepare]
  C --> R[Research Tools]
  C --> D[Document Chunks]
  R --> G[Generate + Compile]
  D --> G
  G --> V[Validate + Grounding]
  V --> H[Candidate Review]
  H --> F[Finalize] --> DB
  DB --> E[SSE Events] --> UI
  DB --> I[Optional BGE Index] --> C
```

| 设计问题 | 实现与深入阅读 |
|---|---|
| 谁决定任务目标，谁能写入图谱？ | [System Architecture](docs/architecture.md#system) · 规划草稿、确定性策略、候选与正式知识的事务边界 |
| Worker 在提交后崩溃怎么办？ | [Agent Runtime & Recovery](docs/architecture.md#runtime) · 步骤指纹、租约接管、代次隔离和预算 |
| 如何查到用词不同的知识？ | [Hybrid Retrieval & RAG](docs/knowledge.md#retrieval) · 词法与独立向量召回、RRF、身份保护、授权校验 |
| 如何防止模型复制无关邻边或错引证据？ | [Context Engineering & Grounding](docs/knowledge.md#context) · 任务范围、按需读取、引用编译和字段核验 |
| 如何区分检索失败与生成失败？ | [Agent Evaluation](docs/evaluation.md#quality) · Oracle 对照、分层评分和失败样例 |
| 并发、限流和延迟如何取舍？ | [Performance & Trade-offs](docs/evaluation.md#performance) · Provider Admission 对照及边界 |

## 可核对的实验结果

| 实验 | 观察 | 适用范围 |
|---|---|---|
| 真实 Qwen3-8B 生成配对 | 严格完成从 1/8 到 6/8，累计 Token 从 27,100 到 9,880 | 固定检索与工具观察，6 个开发场景加 2 次重复，候选发布在隔离库重放 |
| 本地 BGE 混合检索 | 4 个正例首位全部命中，1 个负例无返回，Precision@5 为 0.20 | [5 个合成样本](evaluation/final/retrieval.json)，只衡量检索和上下文交付 |
| 共享配额调度 | 混合负载下短任务 P95 从 6.16 秒降到 4.27 秒 | 同机 Mock Provider，优化前后各三轮的 P95 中位数 |

一次关键失败是模型收到了「自动启动」的原文，生成时仍漏掉「自动」。两次重复采样都保留了号码。结构通过、引文真实、内容完整需要分别检查。[实验方法与对照表](docs/evaluation.md)

<a id="quickstart"></a>
## Docker Compose 快速启动

需要 Docker Compose 和可用的本机端口 13331、15432。首次构建需要下载基础镜像及 npm、PyPI 依赖。默认路径无需 Java、GPU 或模型密钥。

1. 在仓库根目录复制 `.env.example` 为 `.env`。填写随机的 `STUDIO_DB_PASSWORD`、至少 32 字节的 `JWT_SECRET` 和 `STUDIO_DEMO_PASSWORD`，保留模型地址为空。不要提交本地配置。
2. 启动服务，等待迁移容器以 0 退出，其余四项健康。

```sh
docker compose up --build -d --wait
docker compose ps -a
```

3. 打开 [本机工作台](http://127.0.0.1:13331/)，在仍标有「Knote 本地恢复环境」的登录页使用 `demo` 和自设密码。点击「创建空图谱」后即可试用。离线模式提供确定性候选，适合验证交互和恢复流程。
4. 使用 `docker compose down` 停止服务并保留数据库卷。

### 可选模型配置

| 场景 | 设置 |
|---|---|
| 真实推理 | 在服务端配置 `STUDIO_MODEL_URL`、`STUDIO_MODEL_NAME`、`STUDIO_MODEL_KEY`，使用兼容 Chat Completions 的完整端点。启用后可能计费并将任务内容传给供应商 |
| 本地中文向量 | 将 Xenova/bge-small-zh-v1.5 的 `onnx/model_quantized.onnx` 与 `tokenizer.json` 放入同一目录，设置 `STUDIO_BGE_DIR` 为绝对路径。先停默认栈，再用下方独立项目和新卷启动 |
| 外部 Embedding | 可选配置 `STUDIO_EMBEDDING_URL`、`STUDIO_EMBEDDING_MODEL`、`STUDIO_EMBEDDING_KEY`。默认关闭 |
| 资源控制 | `STUDIO_CONTEXT_TOKENS` 默认 64000，`STUDIO_ADMISSION_ENABLED` 默认 0。详见 [Compose](compose.yml) |

```sh
docker compose -p studio-vector -f compose.yml -f compose.semantic.yml up --build -d --wait
docker compose -p studio-vector -f compose.yml -f compose.semantic.yml down
```

[复现说明](docs/reproduce.md) 包含权重校验、索引检查、测试和评测命令。源码保留 `module2` 路径，便于复用现有 Docker 构建上下文和测试夹具。

## 适用范围

面向受控本地或内网演示，按全新数据库初始化交付。复杂语义仍需人工审核，索引有更新延迟，Research 提前停止只记录建议。尚未提供生产级身份治理、跨图长期偏好或大规模向量服务。后续优先扩充独立盲测样本，量化条件遗漏和纠错效果，再评估是否需要更复杂的检索组件。
