# Python 后端

[关系生成、方向校验和 V42 升级说明](../../evaluation/Relation-semantics.md)

[会话操作、增量编辑规则与离线验收说明](../../evaluation/Task-11-02.md)

默认 Compose 使用 Nginx、FastAPI、独立 Worker 和 PostgreSQL。FastAPI 签发和校验 JWT，按既有所有者 UUID 访问图谱。历史 Java 实现可通过只读回退配置显式启动。

| 现有入口或数据 | Python 对应实现 |
| --- | --- |
| 登录、图谱、手动编辑、笔记和布局 | FastAPI 签发兼容 Java 的 JWT，校验所有权，执行 V1 图谱、手动编辑回执、笔记和布局 |
| 探索 Agent、文档导入 | 聊天消息可组合脑暴、新任务、文档抽取、改进和图谱问答。Chat 接受 TXT、Markdown 和文本 PDF 附件 |
| Task Runtime、进度流 | PostgreSQL 队列、独立 Worker、带 Lease 和 Generation 的领取、持久化 SSE |
| 候选生成、审核、Apply | LangGraph 生成和校验。React 本地保存选择，最终提交整批审核快照 |
| 正式概念、关系、断言和知识历史 | 写入共用的 Concept、Relation、Evidence、Assertion 聚合表，通过既有触发器追加 Knowledge Revision |
| History Restore | Python 支持任意知识修订的预览、差异、对象历史对比和多对象联合恢复。独立的笔记与布局恢复沿用各自修订 |

## 生成期间的图谱更新

V43 为运行记录增加当前使用的正式图谱修订和重算次数。升级时先运行迁移，再更新 API、Worker 和前端。

- 另一个会话修改正式知识时，当前任务在下个校验点发现版本变化。Worker 取消本轮发布，沿用原请求、附件、任务版本、运行 ID 和累计预算，在最新图谱上重新检索和生成。布局变化不会触发重算。
- 每个任务版本最多自动重算两次。任务进度通过 SSE 展示更新前后的图谱版本。若图谱持续变化或引用失效，停止并提示用户。已取消或被新指令替代的任务不会恢复执行。
- 只有原候选经批准且能够核对实体身份时，才把跨会话候选引用转为正式节点。已生成并进入审核的候选仍遵守审核版本检查，系统不会自动批准或应用。
- 在隔离的 PostgreSQL 环境中运行 `python -m pytest tests/test_graph_refresh.py tests/test_activity.py -q`，覆盖跨会话审批、预算、重试上限、文档和停止等路径。

## 本地运行

准备一个独立 PostgreSQL 数据库。`studio.migrate` 以版本顺序初始化 V1–V43，并统一记录至 `studio_python_migration`。有旧 Flyway 账本时，校验原版本及校验和，导入匹配记录后继续运行缺少的迁移。排查迁移时可用 `python -m studio.health` 检查结构。

在 `module2/python-backend` 下使用 PowerShell。

```powershell
python -m venv .venv
& ./.venv/Scripts/python.exe -m pip install -e '.[test]'
$env:STUDIO_DATABASE_URL = 'postgresql+asyncpg://studio:YOUR_PASSWORD@127.0.0.1:15432/studio_graph'
$env:JWT_SECRET = '<至少 32 字节；已有库沿用当前签名密钥>'
$env:STUDIO_DEMO_PASSWORD = '<本地 demo 账户密码>'
& ./.venv/Scripts/python.exe -m studio.migrate
& ./.venv/Scripts/python.exe -m uvicorn studio.api:app --host 127.0.0.1 --port 18082
```

可运行 `python -m studio.auth` 生成 `STUDIO_DEMO_PASSWORD_HASH`，再用该变量配置账号。每个账号任选密码或哈希。既有安装保留账号名称、UUID 和签名密钥即可继续使用已签发的有效 Token。

在第二个 PowerShell 窗口进入同一目录，设置同一个 `STUDIO_DATABASE_URL`，启动 Worker。

```powershell
& ./.venv/Scripts/python.exe -m studio.worker
```

在 `module2/frontend` 启动 React 并开启 Python 聊天入口。

```powershell
$env:VITE_STUDIO_PYTHON = '1'
$env:VITE_STUDIO_PRIMARY = '1'
$env:VITE_PYTHON_PROXY_TARGET = 'http://127.0.0.1:18082'
npm run dev
```

登录后选择图谱，打开「AI 聊天」并新建会话。可以发送「脑暴：区域储能」，在审核前发送「补充当前选中任务的电池回收」，然后在右侧批准或拒绝并终结。终结后可以发送「续接当前选中的任务」并说明新的生成需求。可以用「图谱有多少个概念？」查看正式图谱的计数，用「文档抽取：……」传入短文本，或直接随消息上传附件。审核栏的「来源引文」展示原文、文件名及页码、章节和字符位置。

## 真实模型与上下文

在 Worker 环境设置 `STUDIO_MODEL_URL`（完整的 OpenAI 兼容 chat-completions 地址）、`STUDIO_MODEL_KEY` 和 `STUDIO_MODEL_NAME`。未配置模型地址时使用离线生成器。配置了模型地址时，调用失败会记录为执行失败。默认使用 JSON object 响应和 Pydantic 校验，可对支持 JSON Schema 的模型设置 `STUDIO_MODEL_JSON_SCHEMA=1`。支持显式禁用思考的兼容模型可设置 `STUDIO_MODEL_NO_THINKING=1`。

LangGraph 的静态 DAG 先准备附件和查询，再依序执行图谱初筛、Embedding 和子图读取。PostgreSQL 关键词检索支持中文片段，并按命中的概念查一跳关系。配置 `STUDIO_EMBEDDING_URL`、`STUDIO_EMBEDDING_MODEL`、`STUDIO_EMBEDDING_KEY` 后，对最多 32 个相关或近期概念做向量重排，最多 8 个概念和 24 条关系进入初始子图。初始 Embedding 的临时错误耗尽重试后可回退到关键词检索。认证、预算和其他永久错误会阻塞后继。模型可通过 `search_graph` 和 `graph_neighbors` 补查当前图谱。

文档路径用 `Send` 并行执行当前分片中已就绪的 Chunk。研究路径最多三轮，每轮在模型计划提交后用 `Send` 并行执行该轮的图谱工具。文档 Fan-in 按来源顺序取结果，研究 Fan-in 按模型的工具计划顺序组装消息。文档 Chunk 和计划中的工具都是必需依赖。失败分支按持久化时间重试，独立分支仍可完成。必需依赖终态失败时，后继步骤写 `BLOCKED` 和 `blocked_by`，无需创建 Attempt。失败原因和阻塞记录保留用于审计。

`STUDIO_DOCUMENT_CONCURRENCY` 和 `STUDIO_AGENT_TOOL_CONCURRENCY` 分别控制每个 Worker 执行中的 Chunk 与研究工具并发，默认 3，范围 1–6。`STUDIO_DOCUMENT_SLICE_CHUNKS` 限制每次领取的文档分片大小，默认 8，范围 1–24。SSE 的 `progress` 记录文档分片和研究轮次进度，`step` 记录各分支的尝试、重试和阻塞。租约丢失、修订替换和运行超时沿用 Worker 的取消与 Generation Fencing。

Worker 每次领取从 LangGraph 的 START 重放。图谱检索、向量调用、研究模型回合、工具、候选生成、文档分块和校验会复用输入指纹匹配的已提交步骤。DAG 的依赖由代码定义，动态清单从已物化的 Chunk 与已提交的研究计划重建。V34 只扩展 Step Ledger 的阻塞状态，继续使用 V32 的 Attempt 和 V33 的 Run Budget。外部请求重试由 Step Executor 记录，LangGraph 负责分发和汇合。源文档解析沿用数据库中的附件和分块，校验账本保存引文定位与哈希。最终审核快照及其观测在一笔事务中发布。

普通 AgentRun 默认累计最多 30 次模型调用、8 个逻辑工具调用及 150,000 token。`STUDIO_AGENT_MAX_MODEL_CALLS`、`STUDIO_AGENT_MAX_TOOL_CALLS`、`STUDIO_AGENT_MAX_TOKENS` 调整这些基准。文档运行使用按最大分块数、默认分片和自动重试上限推算的较高累计额度，保留大文档的分片处理。服务进程可用 `STUDIO_AGENT_RUN_MAX_MODEL_CALLS` 和 `STUDIO_AGENT_RUN_MAX_TOKENS` 明确设置每个 Run 的累计上限。单次模型输出默认最多 2,500 token，每次领取默认最多运行 240 秒，由 `STUDIO_AGENT_MAX_OUTPUT_TOKENS` 和 `STUDIO_AGENT_TIMEOUT_SECONDS` 调整。

预算在首次执行时持久化，自动重试和租约接管共用。请求前预扣，收到有效用量后结算，未知结果保留预扣。文档手动重试创建新的 Run 预算，并继续复用同修订已成功的步骤。模型超时或租约丢失时，上游仍可能已处理请求。V33 对存量 Run 按 V32 可见的 Attempt 用量初始化预算，迁移和镜像升级应协调执行。

单附件上限为 5 MiB，最多处理 500 块、500 页 PDF 和 140 万解析字符。PDF 需要可提取文本。分块保留章节、页码、UTF-16 位置和内容哈希。Python 复用 V4 的来源、文档和分块表，同一图谱中的已完成同内容导入可复用来源。精确同名且唯一的正式实体可以绑定证据；多个同名结果需要在当前图谱中按正式 ID 或已确认别名消歧。

模型或向量请求默认在 60 秒内返回，可通过 `STUDIO_MODEL_REQUEST_TIMEOUT` 调整。临时网络失败、限流和服务端错误最多重试一次，重试也计入预算并复查 Lease。

## 消息编排

- API 容器和 Worker 使用同一组 `STUDIO_MODEL_*` 配置。本地运行时也需要给 API 进程配置模型地址、名称和密钥。模型输出最多 8 个 Action 的 `PlannerDraft`，用一基序号引用依赖。服务端核对依赖并生成带内部 ID 的 `MessagePlan`。未配置模型的环境沿用单 Action 离线匹配。
- Policy Engine 在会话事务内解析唯一任务名称或明确的 UI 选中目标，并复查任务、修订和运行。选中任务和运行模式仅提供上下文，消息和对应 Action 都需要明确指向当前任务。问答只写聊天记录，`CREATE_TASK` 创建独立候选任务。显式运行模式只作用于匹配的 `IMPROVE`，改进只修改未终结任务。`FOLLOW_UP` 续接已终结任务并创建带 `parent_task_id` 的新任务。存量任务类型和已提交回执继续使用已有格式。
- Dispatcher 按依赖顺序执行整条消息。响应的 `actions` 包含各操作的处置结果。问答结果以独立字段进入候选生成上下文。单条消息最多为一个任务生成图谱候选，同一任务可接受多次调整。需要等待前置候选生成的请求返回 422，并指出应先单独提交的操作。任务入队后由 Worker 异步执行。
- 同会话、同请求 ID 在规划前绑定内容指纹并取得短租约。并发重复请求等待已有规划、接管过期租约或重放已提交的回执。规划遇到可重试错误时可使用同一请求 ID 和原内容重新提交。
- 目标待澄清返回 422 和 `INTENT_CLARIFICATION_REQUIRED`。策略拒绝包含 `INTENT_POLICY_REJECTED`，保留原 HTTP 状态。规划协议错误、服务不可用和超时分别返回 502、503 和 504。规划器可确定性整理完整 JSON 围栏和明确的数字序号。JSON 语法错误最多尝试一次逗号修复，任何目标、动作或依赖字段的变化都会使修复失败。

## 大文档与断言

- 分块使用既有 AgentRun 的 Lease，完成时独立持久化校验过的候选结构。默认每次领取最多处理 8 块、同时处理 3 块、单块最多尝试 3 次。轮次结束后任务让出 Worker。新 Worker 回收 Lease 时复用同一 TaskRevision、同一上下文和模型配置的成功分块。单块失败时可用「重试未完成分块」恢复。可通过 `STUDIO_DOCUMENT_SLICE_CHUNKS`、`STUDIO_DOCUMENT_CONCURRENCY` 和 `STUDIO_DOCUMENT_CHUNK_TIMEOUT` 调整。同一 Run 的模型预算跨领取轮次累积。一次人工审核最多 600 项操作，超出时需缩小抽取范围。
- Worker 按 `STUDIO_DOCUMENT_RETENTION_DAYS`（也可沿用 `DOCUMENT_AGENT_RETENTION_DAYS`）清理 Python 导入的到期未引用正文。默认值 0 关闭自动清理。运行中、待审核、已有正式证据的来源受到保护。清理保留来源身份和审计。上传配额沿用 `DOCUMENT_AGENT_MAX_OWNER_STORED_BYTES`。
- Assertion 沿用已有的 PROCESS、ACTOR / TARGET / METHOD 及 COMPLEMENTS / PRECEDES 词汇。一次审核覆盖完整聚合、参与实体、内部关系和引文。Finalize 写入原生 V2 审核证明、Assertion Version 和 Evidence Binding。修改追加新版本，删除追加墓碑，旧版本与证据保留。Python 提供当前聚合和版本索引接口。
- 检索在子图中同时返回相关断言。合并按归一化实体名称、参与角色和内部关系去重。相同正式断言复用既有根身份。对立的 SUPPORTS / CONTRADICTS 关系和同名异构断言会在审核面板标示，交由用户确认。

## 断言恢复与大批审核

- 在 AI 聊天打开「断言历史」，按名称或 UUID 找到断言，再选择版本。V28 从最近的知识检查点和日志回放该断言的根状态，并从原有版本表读取参与实体、内部关系和历史绑定。
- 恢复候选包含目标版本的完整成员，以及预览中明确勾选的证据绑定。预览哈希和 V2 审核快照分别保护生成和提交。Apply 复查当前断言、历史来源和正式概念依赖，并追加断言新版本与知识修订。已删除的断言也能恢复；不可用依赖会标记为阻塞。
- 审核栏每页显示 25 项，可按概念、关系和断言筛选。勾选和决定存于当前审核界面，跨页及跨分类保留。勾选即批准，未选项默认跳过。缺少必要依赖的项会跳过，其他有效批准项仍可应用。若无有效批准项，可显式全部拒绝以结束审核。正式知识修订过期时需重新生成候选。Finalization 一次提交整份快照及全部决定。

## Graph 与通用历史切换

- 容器入口和 Vite 主模式沿用 Graph、Concept、Relation、Annotation、View、编辑回执和 History 的 URL 及 Outbox 格式。工作台使用 Python Chat 的候选和审核入口。
- 手动编辑锁定图谱并核对对应域的修订。对象写入、修订日志与编辑回执同事务提交，三类修订独立递增。重命名和移入回收站有单独的生命周期审计。生效断言仍引用的概念需要先通过断言审核解除依赖。
- 在知识历史勾选多个对象生成候选。恢复关系和断言时自动纳入所需的概念；恢复概念删除时同时审核受影响的关系和断言。通用恢复默认使用目标断言版本的完整证据绑定，API 支持按对象传递 `bindingIds`，单断言历史界面也可逐条选择。知识恢复一次审核提交并追加一个知识修订。

## 事务与恢复

- Chat 按图谱和所有者归属。消息的客户端请求 ID 在会话内去重。TaskRevision 记录累积指令和基准知识修订。问答读取正式图谱并写入聊天消息。
- Steer 保留运行 ID，用新修订重新排队，并使旧 Generation 失效。Restart 创建新运行。Defer 保存待执行修订，当前运行结束后自动排队并跳过旧候选审核。Worker 失联时从已提交的修订重新生成候选。
- 每次修订重新读取图谱和文档；上一版候选只作为改进上下文。可以复用已校验的文档分块。调用模型、读取来源、保存 Observation 和发布候选各有 Lease/Generation 检查，新运行重新产生 Observation 和证据快照。
- Worker 使用 `FOR UPDATE SKIP LOCKED` 领取任务。心跳、进度和发布均检查 Lease 与 Generation。事件和业务状态同事务提交。SSE 使用 `Last-Event-ID` 从事件账本续传。
- 审核提交锁住会话和图谱，核对批次、快照摘要、基准知识修订、完整审核集和关系端点。成功提交后批次和任务一起终结。同请求重试返回原收据；全部拒绝也能终结任务，知识修订号保持原值。
- 模型提交引文，服务端定位原文。Apply 重新核对图谱归属、运行 Observation、来源哈希和引文范围，并在同一事务写入证据与绑定审计。引文定位证明文本来自原件，事实支持度保留为 `INFERRED / UNVERIFIED`。证据随 V1 知识历史读取。
- Python 的「生成撤回候选」适用于当前修订中由 Python 批次新增的实体。移除前验证外部关系、断言、证据和笔记引用，获批的移除与新修订同事务提交。原始批次和审核收据继续保留。

## 测试

后端测试需要独立 PostgreSQL 数据库。测试会运行统一迁移并创建合成图谱、消息和正式修订。

```powershell
$env:STUDIO_TEST_DATABASE_URL = 'postgresql+asyncpg://studio:YOUR_PASSWORD@127.0.0.1:15432/studio_test'
& ./.venv/Scripts/python.exe -m pytest -q
```

启动隔离的 Python Compose 项目后，在 `module2/frontend` 使用 Chrome 检查同源入口。

```powershell
$env:AKGS_TEST_STUDIO_ORIGIN = 'http://127.0.0.1:13331'
$env:AKGS_TEST_PASSWORD = '<隔离环境 demo 账户密码>'
node tests/studio-python-browser.mjs
```

只运行 Task 10-04 的 PostgreSQL 回归和浏览器场景。

```powershell
# module2/python-backend
& ./.venv/Scripts/python.exe -m pytest -q -k 'history_restore or large_review'
# module2/frontend
$env:STUDIO_BROWSER_SCENARIO = 'history-review'
node tests/studio-python-browser.mjs
```

图谱和联合恢复的浏览器回归使用 `STUDIO_BROWSER_SCENARIO=graph-cutover`，沿用同一 Nginx 地址。Worker 恢复用例从仓库根目录运行 `node module2/frontend/tests/studio-compose-recovery.mjs`，同时设置 `AKGS_TEST_COMPOSE_PROJECT` 为隔离项目名 `akgs-task1007`；该用例会强制停止并重启该项目的 Worker 和 API。

已配置模型和向量接口时，可在独立数据库使用 `STUDIO_TEST_LIVE_PROVIDER=1` 执行 `python -m pytest -q -k live_provider`。用例仅发送合成图谱和文档。

## Agent Runtime 执行诊断

在 Chat 选中任务后打开「执行诊断」，可查看最近一次 Run 的请求 ID、领取和接管、步骤尝试、重试时间、依赖阻塞、模型用量及候选发布。点击「刷新诊断」重新读取当前快照。历史 Run 可通过 API 指定 ID 查看。

以下 GET 路径以 `/api/studio/graphs/{graph_id}/chats/{chat_id}` 为前缀，使用 Studio 登录凭证。

| 路径 | 用途 |
| --- | --- |
| `/requests/{request_id}/diagnostics` | 从消息收据追踪 MessagePlan action 和关联的 Task、Run。包含已提交规划的领取等待、规划、分发及 Planner HTTP 样本。STEER 复用 Run ID，RESTART 同时关联被替换的 Run 和新 Run。DEFER 在后续 Run 入队后增加关联，手动文档重试使用自己的请求 ID。 |
| `/runs/{run_id}/diagnostics?after=0&limit=100` | 按事件 ID 分页。将 `next_cursor` 原样传给下一次请求的 `after`。界面使用 Run 的事件和 Attempt 历史，以及该 TaskRevision 当前的 Step Ledger 状态。多个 Run 共享同一修订时，Step 摘要可能反映后续手动重试的结果。 |
| `/runtime-metrics?hours=24` | 查询此 Chat 最近 1–720 小时的队列和 Provider P50/P95、已报告 Token、UNKNOWN 预留、重试率及 Run 成功率。无样本时分位数和比率为 `null`。 |

- 队列等待从 Run 到达 `available_at` 起算，接管事件显示从前一租约过期起的延迟。`run_yielded` 保存计划等待和下次可领取时间。候选生成可查看 `generate/model` 或 `document.extract/*` 的 Attempt，发布耗时覆盖进入 Worker 发布事务到记录候选事件的区间。
- `provider_request_id` 是本地关联 ID。Run 内使用 `step_id:attempt_no`，规划使用 `message_id:plan:request_no`。HTTP 延迟包括发送到完整响应读取，Attempt 耗时还包含校验和持久化前的工作。调用预留成功后进程中断时，HTTP 状态和延迟可能为空。`UNKNOWN` 保留保守预算，用量统计单列这些预留。
- 重试率的分子是在同一 Run 和 Step 内，上一有效 Attempt 为 `FAILED` 或 `ABANDONED` 后开始的尝试。分母是窗口内非 `DEFERRED` Attempt。Run 成功率用窗口内发布候选数除以发布与失败数之和，待执行、被替换和 DEFER 交接从该分母排除。Planner 用量在请求诊断单独列出。
- 诊断投影和结构化日志只暴露关联 ID、阶段、状态、错误码、时间和用量等元数据。普通日志关闭 HTTP 客户端的 URL 信息，并隐藏 SQL 绑定参数。规划在提交前失败时，通过 `message_dispatch_failed` 日志的 `request_id` 定位。
- V35 在现有消息、Run、Attempt 和 EventLog 上加列及索引。新增的领取、主动等待和交接事件由诊断 API 读取，Chat SSE 继续传输原有业务事件。老记录仍可查看原有事件和账本，新增的领取和 HTTP 计时从启用后开始积累。已有手动文档重试通过消息收据回填来源。

在隔离 PostgreSQL 上执行 `python -m pytest -q -s tests/test_runtime_diagnostics.py`。浏览器诊断场景使用 `STUDIO_BROWSER_SCENARIO=runtime-diagnostics` 和现有 `tests/studio-python-browser.mjs`。

## Checkpointer POC

默认 Worker 使用 START Replay。POC 在独立 PostgreSQL 16.14 测试库和合成数据上运行，使用 `studio_checkpoint_poc` Schema 保存快照和 epoch。安装可选依赖后，从本目录运行故障注入和交替顺序的配对对照。提交确认丢失测试需要测试 DSN 指向本机回环地址。

```powershell
python -m pip install -e '.[checkpointer-poc]' pytest
$env:STUDIO_POC_REPETITIONS = '5'
python -m pytest -q -s tests/test_checkpointer_poc.py
```

显式运行一次 POC Worker 时，将 `STUDIO_DATABASE_URL` 指向已初始化业务表的隔离测试库，然后依次运行 `python -m studio.checkpointer_poc setup` 和 `python -m studio.checkpointer_poc run-once`。测试套件自动初始化实验 Schema。快照包含现有 DAG 状态中的 Chunk、模型消息和工具结果，请只使用合成数据。
