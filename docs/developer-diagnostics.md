# 开发者诊断中心

诊断中心是独立的本机工具。产品端口 13331 不提供诊断入口或查询接口。测试工具仅绑定 127.0.0.1:13332，默认查看本地 demo 账号的测试图谱，不能使用产品账号或令牌解锁。

## 本机使用

在项目根目录的 PowerShell 中执行以下命令。若服务已经启动，只需执行最后一条获取本机访问码。请勿将访问码贴进聊天或提交到仓库。

```powershell
node module2/frontend/node_modules/vite/bin/vite.js build module2/frontend/devtools
docker-compose -p studio-demo -f compose.yml -f compose.devtools.yml up -d --no-deps python-api python-worker diagnostics
docker exec studio-demo-diagnostics-1 cat /tmp/diagnostics.key
```

打开 [独立工具](http://127.0.0.1:13332/)，输入访问码并选择图谱。访问码保存在容器临时目录，每次服务重启自动更换。浏览器只在当前页面内存里使用它，刷新或锁定后需重新输入。

测试结束后，可停用本机工具并恢复默认服务配置。以下命令保留数据库卷。

```powershell
docker-compose -p studio-demo -f compose.yml -f compose.devtools.yml stop diagnostics
docker-compose -p studio-demo -f compose.yml up -d --no-deps python-api python-worker
```

左侧按运行 ID、请求 ID 或会话名称搜索当前图谱下自己的记录。每页 50 条。选择「含异常尝试」会保留重试后成功的记录，「最终失败」只看终态失败的运行。

## 怎么读一次运行

1. 看顶部的流程跨度、模型请求次数、累计请求耗时和失败尝试数。累计耗时是各次 HTTP 耗时之和，多个请求可能并行。流程跨度覆盖最早的规划或入队时间到末次步骤、事件或当前时间。
2. 在「全部」查看每次尝试的开始时间、耗时和在整个流程中的位置。间隔可能包含退避、排队或调度时间，具体原因看「事件」中的 run_yielded、run_claimed 和 scheduled_wait_ms。
3. 在「异常」选择出错的尝试。先看 HTTP 状态和供应商消息，再看应用错误码与依赖。HTTP 200 只意味着请求收到了成功响应，模型输出仍可能无法通过结构校验。仅有 429 时不能判断是 RPM 还是 TPM。未知用量的 Token 估计值不能当作实际账单。
4. 在「模型」逐次选择调用，切换右侧的「输入」「输出」。展开底部的请求体或响应体可以查看模型参数、工具调用、用量等字段。输入是模型实际收到的请求结构，可能还含有检索到的资料和上下文。
5. 点击「导出当前诊断」获取运行元数据、步骤和事件及当前选中调用的已加载正文。请确认正文已经显示再导出。切勿直接将文件公开。

## 数据来源与边界

- Python API 规划阶段在 conversation.py 设置异步上下文；Worker 在 step_executor.py 绑定运行、步骤和尝试号。provider.py 在 chat HTTP 请求处计时并记录成功或异常响应。没有额外发送一次模型请求，向量接口不保存正文。
- debug_calls.py 将过滤后的请求体和响应体写入 PostgreSQL 的 studio_debug_call。V41 迁移只增加诊断表和索引。写入失败只记录异常类型，业务继续运行。进程被中止或诊断写入失败时可能缺少正文。
- 通过 chat_id、request_id、run_id、step_id、attempt_no 与已有运行、尝试和事件关联。规划请求可能先于运行存在，详情以请求 ID 查找。未创建任务的规划记录也可单独检查。无历史正文时使用已有的尝试和规划指标，不推测模型回复。
- 接口前缀为 /api/studio/graphs/{graph_id}。运行列表使用 /developer/runs，步骤使用 /chats/{chat_id}/developer/attempts，正文使用 /chats/{chat_id}/developer/calls/{call_id}，事件沿用 /chats/{chat_id}/runs/{run_id}/diagnostics。这些接口只注册在独立服务中，需要 X-Developer-Key 并按服务指定的测试账号隔离。前端可每 5 秒刷新。

## 采集设置

默认 compose.yml 不启用采集。仅在本机测试时叠加 compose.devtools.yml，为 API 和 Worker 启用 STUDIO_DEBUG_CALLS=1。首次升级先运行 python-migrate。采集开关作用于整个测试实例，停用时需同时恢复 API 和 Worker。

不保存请求认证头。过滤常见凭据字段、已配置密钥及推理字段。输入和输出分别截断到 65,536 字符，超长数据会标明截断。正文仍可能含有私人资料，数据库内未做额外应用层加密。调用正文可查 24 小时，过期后在后续采集写入时清理；关闭采集会隐藏正文，但不会立即清空数据库。已下载的文件不会自动过期。
