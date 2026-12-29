# AI Knowledge Graph Studio

**一边对话，一边看知识图谱如何变化。** 输入一个主题，或上传 TXT、Markdown、可提取文字的 PDF。Knote 会把建议新增的概念、关系和断言放进审核列表。你可以对照原文逐项取舍，确认后再写入图谱。

[快速启动](#quickstart) · [使用示例](#walkthrough) · [技术架构](#engineering) · [实验与限制](docs/evaluation.md) · [运行复核](docs/reproduce.md)

> **默认使用离线演示模式。** 无需模型密钥即可体验画布、审核和历史恢复。离线脑暴使用固定模板，不具备真实模型的推理能力。需要按主题深入生成内容时，请配置[模型服务](#models)。

## 会话编辑和关系审核

同一个会话可以保留多个话题。点选节点、引用回答或选择历史版本后，继续描述想补充的内容。普通扩展会保留原有候选。遇到重名话题时，可以在聊天中指定目标。

图中连线显示自然语言谓词，审核列表按「起点 → 谓词 → 终点」展示。系统会检查分类方向、组成关系和循环。批量批准会跳过需要单独核对的关系。模型输出仍需结合来源判断。

[会话与增量编辑](evaluation/Task-11-02.md) · [关系类别与 V42 升级](evaluation/Relation-semantics.md) · [本机开发者诊断](docs/developer-diagnostics.md)

<a id="walkthrough"></a>
## 从一次对话到一张图谱

以整理光伏电站资料为例。先在画布上添加「逆变器」，再打开 **AI 聊天**，新建会话并发送「脑暴：光伏发电」。你可以接着输入「补充当前任务的储能场景」，也可以上传操作手册提取知识。

| 实时图谱 | AI 聊天 | 候选审核 |
| --- | --- | --- |
| 实线表示正式节点，虚线标记候选。平移、缩放或放大视窗，查看新关系接到了哪里。 | 通过追问改进当前任务。新任务可以选用同一图谱下其他会话的共享资料，最多 8 份。 | 逐项批准或拒绝，也可按类型筛选后批量处理。拒绝某个概念时，关联关系会提示缺少的依赖。 |

- **核对来源**　展开候选的来源引文，或从审核面板的「更多审核工具」打开「原文对照与待核实字段」。共享原文用于辅助判断，只有正式绑定的引文才会作为证据入图。
- **确认写入**　审核选择会同步更新预览。处理完所有候选并解决依赖冲突后，点击「应用审核结果」。只有获批内容会写入正式图谱。
- **处理并发修改**　如果审核期间正式知识有了新修订，旧预览会撤下，按钮自动变为「重新生成候选」。新一版沿用原任务输入，需重新审核。移动节点或修改笔记不会触发过期。
- **追溯历史**　打开「知识历史」对比修订，选择对象生成恢复候选。审核通过后产生一条新修订，原历史仍可查看。

<details>
<summary>查看早期版本的演示截图（合成示例数据，界面已更新）</summary>

![光伏电站示例图谱](docs/images/graph.png)

[多轮改进](docs/images/iteration.png) · [原文对照](docs/images/sources.png) · [历史预览](docs/images/preview.png)

</details>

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

3. 打开 [本机工作台](http://127.0.0.1:13331/)，在「登录 Knote」页面输入 `demo` 和自设密码。填写图谱名称，点击「创建空图谱」，然后选择「添加第一个概念」或「AI 聊天」。
4. 使用 `docker compose down` 停止服务并保留数据库卷。

<a id="models"></a>
### 可选模型配置

| 场景 | 设置 |
|---|---|
| 真实推理 | 在服务端配置 `STUDIO_MODEL_URL`、`STUDIO_MODEL_NAME`、`STUDIO_MODEL_KEY`，使用兼容 Chat Completions 的完整端点。启用后可能计费并将任务内容传给供应商 |
| 短主题脑暴 | 配置真实模型后，在本地 `.env` 设置 `STUDIO_FAST_BRAINSTORM=1` 并用 `docker compose up -d --wait` 更新服务。发送「脑暴：光伏发电」这类单一主题时，可省去一次模型规划。新图谱尚无知识或资料时，还会跳过工具规划，直接生成概念与关系。默认关闭，开启统一限流调度（`STUDIO_ADMISSION_ENABLED=1`）时仍走完整流程。 |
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
