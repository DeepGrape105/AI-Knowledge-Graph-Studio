# Agent 如何获取、筛选与核实知识

[返回首页](../README.md)

<a id="retrieval"></a>
## Hybrid Retrieval & RAG

以「电能变换装置」寻找「逆变器」为例。如果只给关键词命中项重新打分，候选池里缺失的对象就无法回到结果中。语义配置为此增加一条独立向量路径。

1. [任务上下文](../module2/python-backend/studio/task_context.py) 从目标、当前请求和历史限制构建查询。Prepare 先读一轮，在线 Research 可以在已有观察的基础上继续选择工具。
2. [统一检索](../module2/python-backend/studio/retrieval.py) 查正式概念、确认别名、关系、断言、证据。唯一身份、同名歧义和一般相关性分别传递。近邻相似度不能直接决定写入对象。
3. 可选 [BGE](../module2/python-backend/studio/local_bge.py) 在 Worker 本地计算向量。[索引维护](../module2/python-backend/studio/semantic_index.py) 在正式写事务外处理存量、变更和过期索引。使用对象身份、版本、模型及内容摘要识别过期结果。
4. [混合层](../module2/python-backend/studio/hybrid.py) 在授权范围内计算精确余弦距离，按各通道排名进行 RRF 融合，保护精确身份并做有界邻域扩展。保留来源、通道、排名与版本。索引落后时可继续词法检索。演示规模下未默认引入 ANN 索引或独立检索集群。
5. 授权文档先返回短预览与位置，按需读原文窗口。本人同图也需显式选择历史附件。正式 Evidence、当前附件和共享资料的引文资格不同。审核展开时[重新核对授权和文档版本](../module2/python-backend/studio/materials.py)。

**复核点**　查看 [索引过期与隔离测试](../module2/python-backend/tests/test_semantic_retrieval.py) 和 [共享资料测试](../module2/python-backend/tests/test_materials.py)。服务健康只说明服务可用，需另查索引状态和检索结果中的 ranks。

<a id="context"></a>
## Context Engineering & Grounding

当用户连续改进十几轮后只说「再补一条」，简单取最近几条消息可能丢失主题。系统按 CREATE_TASK、IMPROVE 和 FOLLOW_UP 恢复任务背景及受限的父任务信息。上下文分为主动交付的目标与要求、历史摘要和资源目录、按需读取的历史原文及候选。历史反馈保留修订出处，拒绝项不成为正式事实。

[预算模块](../module2/python-backend/studio/context_budget.py) 把工具、输出 Schema 与输出预留计入请求估算，优先裁剪历史和低优先级检索项，保留完整的工具交换。估算采用保守的序列化字节量，不能当作供应商实际 Token 消耗。

[任务范围](../module2/python-backend/studio/task_scope.py) 将参考知识与允许操作分开。例如复用一个正式实体时，无需把邻边全部输出。开放式脑暴仍允许扩展。在线模型表达候选语义，[编译器](../module2/python-backend/studio/candidate_draft.py) 负责引用解析及结构组装。未知引用不得靠猜测绑定。修复后的输出仍需完整验证。

[字段校验](../module2/python-backend/studio/grounding.py) 在有明确约束时检查号码、数量、条件、参与者和关系。确定性矛盾阻止发布，语义不明确时保留 UNKNOWN。引用能定位到原文，并不能证明引文支持关系方向或类别。

### 什么时候停止 Research

在线 Research 最多三轮。[信息增量诊断](../module2/python-backend/studio/research_progress.py) 比较实体版本、身份确认、端点、角色、证据绑定和窗口覆盖范围。历史开发轨迹中 12 个工具结果有 6 个重复、3 个空、3 个有增量。若首轮无增量即停，可能跳过 17 次请求中的 10 次，同时遗漏两次后续身份确认。因此提前停止保持 Shadow Mode，仅记录建议。检索工具没有写入或替用户扩大任务范围的权限。
