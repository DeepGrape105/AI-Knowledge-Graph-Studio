# Knote 文档

[项目首页](../README.md) · [参与开发](../CONTRIBUTING.md) · [评测目录](../evaluation/README.md)

## 第一次使用

| 你想做什么 | 从这里开始 |
|---|---|
| 不配置模型，先跑通一次审核 | [启动工作台](../README.md#quickstart) → [照着示例操作](guide.md#first-review) |
| 上传资料、扩展已有节点、跨话题连线 | [使用指南](guide.md) |
| 弄清哪些内容已经写入 | [审核与历史](guide.md#review) |
| 接入语言模型或向量检索 | [模型配置](configuration.md) |
| 排查限流、保存失败或过期候选 | [常见问题](guide.md#troubleshooting) |

## 理解实现

| 关注点 | 设计与代码 |
|---|---|
| 从输入到提交 | [架构与事务边界](architecture.md#system) · [会话处理](../module2/python-backend/studio/conversation.py) |
| Worker 中断与恢复 | [租约、步骤与预算](architecture.md#runtime) · [Worker](../module2/python-backend/studio/worker.py) |
| 证据与语义 | [混合检索](knowledge.md#retrieval) · [上下文与引用](knowledge.md#context) · [关系方向](../evaluation/Relation-semantics.md) |
| UI 与审核 | [前端源码](../module2/frontend/src/v1/) · [审核决策](../module2/frontend/src/v1/studioReviewState.ts) · [提交校验](../module2/python-backend/studio/changesets.py) |
| 本地调试 | [后端说明](../module2/python-backend/README.md) · [开发者诊断](developer-diagnostics.md) |
| 验证结果 | [运行与复核](reproduce.md) · [实验结果和限制](evaluation.md) · [离线与真实评测的区别](../evaluation/README.md) |
