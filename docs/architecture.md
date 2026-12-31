# 从聊天请求到可恢复的知识修订

[返回首页](../README.md)

<a id="system"></a>
## System Architecture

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

已有节点的名称匹配和明确的界面操作由后端直接处理。普通对话由模型提供意图与对象，后端解析节点身份、版本和依赖。生成时保留完整候选快照，并提供其他话题的相关概念作为上下文。跨分支连线必须来自模型提出的关系，待审核内容不能充当正式证据。

浏览器通过 Nginx 访问 FastAPI。登录后，图、会话和任务查询会重新核验归属。知识、笔记与位置分开修订，移动一个节点不应使知识编辑冲突。普通图谱问答可直接走确定性统计和结构化事实查询，示例见[问答截图](images/question.png)。

| 边界 | 数据与职责 |
|---|---|
| [会话事务](../module2/python-backend/studio/conversation.py) | 按请求身份去重，读取上下文后离开事务进行规划。提交时重新检查任务、目标和版本。PlannerDraft 经编译与 Policy 约束后才进入 Dispatcher |
| [工作流](../module2/python-backend/studio/workflow.py) | TaskRevision 保留用户指令。Run 记录执行状态。Prepare 后走 Research 或文档 Chunk 分支，独立分支并发，汇合顺序可重建 |
| [生成](../module2/python-backend/studio/generation.py) | 模型表达领域内容，编译器解析引用，验证器检查权限与证据。可返回候选、无需变化、需要澄清或证据不足 |
| [审核](../module2/frontend/src/v1/StudioChat.tsx) | 浏览器暂存决定，展示依赖和阻塞原因。提交时附候选快照哈希与请求 ID |
| [Finalize](../module2/python-backend/studio/changesets.py) | 在事务内复核当前快照、依赖和知识版本，写入获批知识、证据、历史与回执。正式知识修订过期时需重新生成候选，重复请求可查原结果 |

<a id="runtime"></a>
## Agent Runtime & Recovery

假设 Worker 在完成第一次图谱读取后失联，模型请求尚未发出。接管者需要知道上次读取是否已提交，也需要防止旧 Worker 恢复网络后覆盖新结果。

1. [Worker](../module2/python-backend/studio/worker.py) 通过数据库领取可执行 Run，维护租约。接管更新 generation，旧代即使迟到也不能发布。
2. 从 LangGraph 起点恢复。每个步骤按 task、revision、step_key、input_hash 检查 [Step Ledger](../module2/python-backend/studio/step_executor.py)。已提交且输入匹配的结果可以复用。提示、模型配置、上游观察或知识版本变化会影响相应指纹。
3. 并行工具按计划顺序汇合。已完成的兄弟分支可复用，失败依赖阻断下游。文件观察保留版本和定位信息，使用时重新授权、水合原文。
4. 外部调用按 Attempt 记录预算。远端已处理但本地未确认时可能产生额外费用，UNKNOWN 保守预扣。业务回执幂等无法保证第三方请求恰好执行一次。
5. 前端通过 SSE 事件游标续读，重取服务端候选状态。进度通知不承担提交确认职责。

默认每个 Worker 同时处理一个 Run，工具和文档分支并发各 3。Worker 默认上限为 30 次模型请求、150000 Token、8 次工具，单次输出 2500。共享 Provider Admission 是可选的跨进程配额层。部署时需按上游账户设置其并发和速率限制。

### 故障验证入口

- [步骤提交后中断、代次接管、旧响应与预算](../module2/python-backend/tests/test_workflow_replay.py)
- [并行 DAG、逆序完成和分支失败](../module2/python-backend/tests/test_workflow_dag.py)
- [数据库提交确认丢失](../module2/python-backend/tests/test_commit_ack_loss.py)
- [诊断投影及会话隔离](../module2/python-backend/tests/test_runtime_diagnostics.py)
