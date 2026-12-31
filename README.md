# Knote · AI Knowledge Graph Studio

**把散落在对话和文档里的知识连成一张图。** 沿着已有概念继续探索，核对每条关系的方向和出处，再决定哪些内容写入图谱。

[快速启动](#quickstart) · [第一次审核](#walkthrough) · [接入模型](#models) · [文档导航](docs/README.md) · [参与开发](CONTRIBUTING.md)

![Knote 工作台左侧预览关系，中间记录生成过程，右侧逐项审核候选](docs/images/overview.png)

*工作台实拍，使用合成数据和受控模型响应。默认离线模板的效果见[操作示例](docs/guide.md#first-review)。*

<a id="quickstart"></a>
## 在本机启动

准备好 Docker Compose，确保本机端口 `13331` 和 `15432` 空闲。首次构建需要联网下载镜像和依赖。默认使用离线模板，无需模型密钥或 GPU。

```sh
git clone https://github.com/DeepGrape105/AI-Knowledge-Graph-Studio.git
cd AI-Knowledge-Graph-Studio
```

复制 [`.env.example`](.env.example) 为 `.env`，在 PowerShell 中用 `Copy-Item .env.example .env`，在 macOS 或 Linux 中用 `cp .env.example .env`。填写以下三项，保留模型地址为空。

| 变量 | 填写内容 |
| --- | --- |
| `STUDIO_DB_PASSWORD` | 随机数据库密码 |
| `JWT_SECRET` | 至少 32 字节的独立随机密钥 |
| `STUDIO_DEMO_PASSWORD` | 给演示账号设置的登录密码 |

```sh
docker compose up --build -d --wait
docker compose ps -a
```

迁移容器退出码为 0、其余四个服务健康后，打开 [本机工作台](http://127.0.0.1:13331/)，用 `demo` 和刚设置的登录密码进入。用 `docker compose down` 停止服务并保留数据库卷。

<a id="walkthrough"></a>
## 试一次从提问到写入

1. 填写图谱名称，点击「创建空图谱」，打开「AI 聊天」。
2. 发送 `脑暴：光伏发电`。图中的虚线表示待审核建议，此时正式图谱还没有变化。
3. 点击「查看候选审核」，选中想保留的概念和关系，核对「将应用」数量后点击「应用审核结果」。获批并通过校验的内容变为实线。

[尝试文档提取与多轮扩展](docs/guide.md) · [排查审核或限流问题](docs/guide.md#troubleshooting)

<a id="models"></a>
## 接入模型后可以做什么

- **沿节点扩展**。输入已有概念名，复用同一张图里其他话题的相关知识，继续补充定义之外的联系。
- **先问，再编辑**。可以只问两个概念为什么有关联，也可以引用之前的回答，要求把新知识加进图谱。
- **回到原文核对**。上传 TXT、Markdown 或可提取文字的 PDF，检查断言、引用和遗漏的条件。

[配置语言模型和可选向量检索](docs/configuration.md)。外部服务可能计费，并接收任务内容和相关上下文。请先用合成资料验证。

<a id="engineering"></a>
## 深入项目

| 想了解 | 入口 |
| --- | --- |
| React Flow 画布与审核交互 | [前端源码](module2/frontend/src/v1/) · [使用指南](docs/guide.md) |
| FastAPI、LangGraph 与 PostgreSQL | [后端源码](module2/python-backend/studio/) · [架构与故障恢复](docs/architecture.md) |
| 模型看到了哪些资料 | [检索与引用](docs/knowledge.md) · [开发者诊断](docs/developer-diagnostics.md) |
| 如何验证效果 | [评测目录](evaluation/README.md) · [复现步骤](docs/reproduce.md) |

当前版本面向本机或受控内网演示，按全新数据库初始化。复杂语义仍需人工审核，向量索引有更新延迟。正式部署前需另行评估身份治理、数据保护和备份恢复。
