# AI Knowledge Graph Studio

**从一个概念出发，把不同对话里的知识连成一张图。**

Knote 是一个对话式知识图谱工作台。输入一个主题，或上传 TXT、Markdown、可提取文字的 PDF，边聊边查看概念、关系和断言。你可以沿着已有节点继续探索，也可以回到原文核对每条建议，再决定哪些内容值得保留。

[快速启动](#quickstart) · [使用示例](#walkthrough) · [技术架构](#engineering) · [实验与限制](docs/evaluation.md) · [运行复核](docs/reproduce.md)

> **默认离线演示。** 无需模型密钥即可体验画布、审核和历史恢复。离线模式使用固定模板。要按语义生成知识、发现跨话题联系，请先[配置模型服务](#models)。

<a id="walkthrough"></a>
## 在同一张图上持续探索

假设你先研究「人工智能」，后来又在另一个会话里整理了「计算机网络」。只要两个会话属于同一张图谱，就能同时看到正式知识和仍然有效的待审核候选。话题用来整理对话和追踪版本，探索时无需先切换话题。

| 想做什么 | 可以这样输入 | 画布和候选会怎样变化 |
| --- | --- | --- |
| 开始探索 | `脑暴：人工智能` | 新概念和关系以虚线预览，等待审核。 |
| 沿已有节点深入 | `机器学习` | 当图中已有这个概念时，系统自动定位并扩展，保留既有分支。 |
| 先弄懂概念 | `只解释机器学习，不修改图谱` | 在聊天中回答，保留当前候选版本。 |
| 连接不同话题 | `机器学习如何用于网络异常检测？请把联系补充到图谱中` | 模型可以引用已有概念，提出连接两个分支的关系。 |

例如，模型可能提出下面这条路径。连线取决于实际生成结果，系统不会为了连通画布而强行添加关系。

```mermaid
flowchart LR
  A[人工智能] -->|包含| B[机器学习]
  B -.->|用于| C[异常检测]
  C -.->|应用于| D[计算机网络]
```

同名节点在预览中可以共用一个端点。系统优先匹配正式节点，再考虑当前话题和其他候选。各批次保留独立的审核记录。不同图谱的数据相互隔离。

## 从候选到正式知识

1. **核对关系与来源。** 按「起点 → 谓词 → 终点」检查方向，展开引文对照原文。模型可以自由生成关系名称，系统会检查类别、方向和循环。需要单独核对的关系会跳过批量批准。
2. **决定保留什么。** 逐项或批量批准、拒绝候选。若拒绝某个概念，依赖它的关系会提示缺少端点。处理完依赖后，点击「应用审核结果」，只有获批内容会写入正式图谱。
3. **继续迭代。** 正式知识发生变化时，过期的候选会提示重新生成。可在「知识历史」中对比修订，或生成恢复候选。需要整理工作区时，也可以重命名或删除图谱。

开放式生成中，部分关系纠错后仍未通过校验时，系统可隔离这些关系，保留合格内容供审核。若生成失败，点击「重试上次请求」可沿用原指令和依赖。模型服务限流时，已排队的任务会显示自动重试倒计时。

[会话与增量编辑](evaluation/Task-11-02.md) · [关系类别与 V42 升级](evaluation/Relation-semantics.md) · [本机开发者诊断](docs/developer-diagnostics.md)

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
  API --> P[Semantic Router + Policy]
  P --> DB[(PostgreSQL)]
  DB --> W[Worker + Lease]
  W --> C[Task Context + Prepare]
  C --> R[Research Tools]
  C --> G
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

已有节点的名称匹配和明确的界面操作由后端直接处理。普通对话由模型提供意图与对象，后端解析节点身份、版本和依赖。生成时保留完整候选快照，并提供其他话题的相关概念作为上下文。跨分支连线必须来自模型提出的关系，待审核内容不能充当正式证据。

## 可核对的实验结果

以下是历史实验，样本与条件见右栏。当前跨话题扩展的离线验证方法见[会话回放说明](evaluation/Task-11-02.md)。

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
| 真实推理 | 在服务端配置 `STUDIO_MODEL_URL`、`STUDIO_MODEL_NAME`、`STUDIO_MODEL_KEY`，使用兼容 Chat Completions 的完整端点。启用后可能计费，并将任务内容、相关图谱知识及同一图谱其他话题的候选上下文传给供应商 |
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
