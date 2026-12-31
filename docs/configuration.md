# 模型与检索配置

[文档导航](README.md) · [项目首页](../README.md)

在仓库根目录编辑本机 `.env`。默认留空 `STUDIO_MODEL_URL` 即使用离线模板。接入供应商前请确认数据范围和费用，密钥只放在服务端。更新默认栈使用 `docker compose up -d --wait`。

| 场景 | 设置 |
|---|---|
| 真实推理 | 在服务端配置 `STUDIO_MODEL_URL`、`STUDIO_MODEL_NAME`、`STUDIO_MODEL_KEY`，使用兼容 Chat Completions 的完整端点。启用后可能计费，并将任务内容、相关图谱知识及同一图谱其他话题的候选上下文传给供应商 |
| 短主题脑暴 | 配置真实模型后，在本地 `.env` 设置 `STUDIO_FAST_BRAINSTORM=1` 并用 `docker compose up -d --wait` 更新服务。发送「脑暴：光伏发电」这类单一主题时，可省去一次模型规划。新图谱尚无知识或资料时，还会跳过工具规划，直接生成概念与关系。默认关闭，开启统一限流调度（`STUDIO_ADMISSION_ENABLED=1`）时仍走完整流程。 |
| 本地中文向量 | 将 Xenova/bge-small-zh-v1.5 的 `onnx/model_quantized.onnx` 与 `tokenizer.json` 放入同一目录，设置 `STUDIO_BGE_DIR` 为绝对路径。先停默认栈，再用下方独立项目和新卷启动 |
| 外部 Embedding | 可选配置 `STUDIO_EMBEDDING_URL`、`STUDIO_EMBEDDING_MODEL`、`STUDIO_EMBEDDING_KEY`。默认关闭 |
| 资源控制 | `STUDIO_CONTEXT_TOKENS` 默认 64000，`STUDIO_ADMISSION_ENABLED` 默认 0。详见 [Compose](../compose.yml) |

```sh
docker compose -p studio-vector -f compose.yml -f compose.semantic.yml up --build -d --wait
```

先按[运行与复核](reproduce.md)校验权重和索引。语义栈使用独立数据库卷，首次登录时看不到默认栈中的图谱。使用完毕后在仓库根目录停止语义栈。

```sh
docker compose -p studio-vector -f compose.yml -f compose.semantic.yml down
```
