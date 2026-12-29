import asyncio
from . import debug_calls
import json
import math
import os
from . import live_draft
from contextvars import ContextVar
from datetime import datetime, timezone
from time import monotonic, perf_counter
from dataclasses import dataclass
from typing import Awaitable, Callable

import httpx

from .admission import Permit, Policy, finish, planner_permit
from .retry_policy import DOCUMENT_RETRY
from .runtime_telemetry import elapsed_ms, model_label, planning_requests


class OutputLimit(ValueError):
    pass


class BudgetExceeded(ValueError):
    pass


class RunBudgetExceeded(BudgetExceeded):
    pass


@dataclass
class StepModelCall:
    register: Callable[[int], Awaitable[None]]
    dispatched: bool = False
    total_tokens: int | None = None
    tokens_estimated: bool | None = None
    durable_budget: bool = False
    provider_kind: str | None = None
    provider_model: str | None = None
    provider_latency_ms: float | None = None
    provider_http_status: int | None = None
    policy: Policy | None = None
    permit: Permit | None = None


step_model_call: ContextVar[StepModelCall | None] = ContextVar("step_model_call", default=None)


@dataclass
class Budget:
    calls: int = 0
    tools: int = 0
    tokens: int = 0
    max_calls: int = 30
    max_tools: int = 8
    max_tokens: int = 150000
    max_output: int = 2500
    reserved: int = 0

    def take_call(self, payload, output):
        # Conservative byte estimate for providers that omit usage.
        estimate = len(json.dumps(payload, ensure_ascii=False).encode())
        if self.calls >= self.max_calls or self.tokens + self.reserved + estimate + output > self.max_tokens:
            raise BudgetExceeded("模型调用或 token 余额不足")
        self.calls += 1
        self.reserved += estimate + output
        return estimate

    def charge(self, usage, estimate, output):
        actual = usage.get("total_tokens") if isinstance(usage, dict) else None
        if type(actual) is not int or actual <= 0:
            actual = estimate + len(json.dumps(output, ensure_ascii=False).encode())
        self.tokens += actual
        if self.tokens > self.max_tokens:
            raise BudgetExceeded("模型 token 超过执行预算")

    def take_tool(self):
        if self.tools >= self.max_tools:
            raise BudgetExceeded("工具调用超过执行预算")
        self.tools += 1


class Provider:
    def __init__(self, client: httpx.AsyncClient, budget: Budget, checkpoint=None):
        self.client = client
        self.budget = budget
        self.checkpoint = checkpoint
        self.url = os.getenv("STUDIO_MODEL_URL")

    async def request(self, endpoint, body, key, output_limit):
        tracked = step_model_call.get()
        kind = "embedding" if key == "STUDIO_EMBEDDING_KEY" else "chat"
        model = model_label(body.get("model"))
        if tracked:
            tracked.provider_kind = kind
            tracked.provider_model = model
            tracked.policy = Policy.configured(endpoint, kind, body.get("model"))
        if tracked and tracked.durable_budget:
            if tracked.dispatched:
                raise RuntimeError("A step attempt can dispatch only one model request")
            estimate = len(json.dumps(body, ensure_ascii=False).encode())
            await tracked.register(estimate + output_limit)
            tracked.dispatched = True
            tracked.total_tokens = estimate + output_limit
            tracked.tokens_estimated = True
            response = await self.post(endpoint, body, key, kind, model, tracked)
            return response.json(), estimate
        for attempt in range(1 if tracked else 2):
            if self.checkpoint and not tracked:
                await self.checkpoint()
            estimate = self.budget.take_call(body, output_limit)
            try:
                if tracked:
                    if tracked.dispatched:
                        raise RuntimeError("A step attempt can dispatch only one model request")
                    await tracked.register(estimate + output_limit)
                    tracked.dispatched = True
                    tracked.total_tokens = estimate + output_limit
                    tracked.tokens_estimated = True
                response = await self.post(endpoint, body, key, kind, model, tracked)
                return response.json(), estimate
            except (httpx.HTTPStatusError, httpx.TimeoutException, httpx.NetworkError) as error:
                self.budget.tokens += estimate + output_limit
                status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
                if tracked or attempt or (status is not None and status not in {408, 429} and status < 500):
                    raise
            except ValueError:
                self.budget.tokens += estimate + output_limit
                raise
            finally:
                self.budget.reserved -= estimate + output_limit
            await asyncio.sleep(0.5)

    async def post(self, endpoint, body, key, kind, model, tracked):
        permit = tracked.permit if tracked else None
        if not tracked:
            policy = Policy.configured(endpoint, kind, body.get("model"))
            if policy:
                cost = len(json.dumps(body, ensure_ascii=False).encode()) + body.get("max_tokens", 0)
                permit = await planner_permit(policy, cost)
        requests = planning_requests.get()
        entry = None
        if requests is not None:
            entry = {"request_no": len(requests) + 1, "kind": kind, "model": model,
                     "started_at": datetime.now(timezone.utc).isoformat()}
            requests.append(entry)
        async def send():
            if body.get("stream") and live_draft.preview.get():
                return await live_draft.stream_response(self.client, endpoint, self.headers(key), body)
            return await self.client.post(endpoint, json=body, headers=self.headers(key))

        wall_start = datetime.now(timezone.utc)
        failure = None
        started = perf_counter()
        status = None
        response = None
        try:
            if permit:
                remaining = permit.deadline - monotonic()
                if remaining <= 0:
                    raise httpx.ReadTimeout("Permit dispatch deadline elapsed")
                try:
                    async with asyncio.timeout(remaining):
                        response = await send()
                except TimeoutError as error:
                    raise httpx.ReadTimeout("Provider total timeout") from error
            else:
                response = await send()
            status = response.status_code
            response.raise_for_status()
            return response
        except Exception as error:
            failure = error
            if entry is not None:
                entry["error_code"] = DOCUMENT_RETRY.classify(error).code
            raise
        finally:
            duration = elapsed_ms(started)
            if tracked:
                tracked.provider_latency_ms = duration
                tracked.provider_http_status = status
            if entry is not None:
                entry.update(latency_ms=duration, http_status=status)
            if permit and response is not None:
                await finish(permit, response)
            if kind == "chat":
                await debug_calls.record(wall_start, duration, model, body, response, failure,
                                         entry["request_no"] if entry else 1)

    def charge(self, usage, estimate, output):
        tracked = step_model_call.get()
        if tracked:
            actual = usage.get("total_tokens") if isinstance(usage, dict) else None
            if tracked.durable_budget:
                if type(actual) is int and 0 < actual < 2**31:
                    tracked.total_tokens = actual
                    tracked.tokens_estimated = False
                return
            tracked.tokens_estimated = type(actual) is not int or actual <= 0
            tracked.total_tokens = (estimate + len(json.dumps(output, ensure_ascii=False).encode())
                                    if tracked.tokens_estimated else actual)
        before = self.budget.tokens
        self.budget.charge(usage, estimate, output)
        requests = planning_requests.get()
        if requests:
            actual = usage.get("total_tokens") if isinstance(usage, dict) else None
            requests[-1].update(total_tokens=self.budget.tokens - before,
                                tokens_estimated=type(actual) is not int or actual <= 0)

    def request_body(self, messages, *, tools=(), schema=None):
        model = os.getenv("STUDIO_MODEL_NAME")
        if not model:
            raise ValueError("未配置模型名称")
        body = {"model": model, "messages": messages,
                "max_tokens": self.budget.max_output, "temperature": 0}
        if tools:
            body.update(tools=tools, tool_choice="auto")
        if schema is not None:
            body["response_format"] = {"type": "json_object"}
            if os.getenv("STUDIO_MODEL_JSON_SCHEMA") == "1":
                body["response_format"] = {"type": "json_schema", "json_schema": {
                    "name": schema.__name__, "schema": schema.model_json_schema(),
                }}
        # SiliconFlow thinking models can be configured with thinking disabled for structured calls.
        if os.getenv("STUDIO_MODEL_NO_THINKING") == "1":
            body["enable_thinking"] = False
        return body

    async def call(self, messages, *, tools=(), schema=None, validate=True):
        body = self.request_body(messages, tools=tools, schema=schema)
        if live_draft.preview.get() is not None:
            body.update(stream=True, stream_options={"include_usage": True})
        result, estimate = await self.request(self.url, body, "STUDIO_MODEL_KEY", self.budget.max_output)
        if step_model_call.get() and step_model_call.get().durable_budget and isinstance(result, dict):
            self.charge(result.get("usage"), estimate, {})
        choices = result.get("choices") if isinstance(result, dict) else None
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ValueError("模型响应缺少有效的 choices")
        choice = choices[0]
        message, finish_reason = choice.get("message"), choice.get("finish_reason")
        if not isinstance(message, dict) or (finish_reason is not None and not isinstance(finish_reason, str)):
            raise ValueError("模型响应的 message 或 finish_reason 无效")
        self.charge(result.get("usage"), estimate, message)
        if finish_reason == "length":
            raise OutputLimit("模型输出超过上限")
        if finish_reason == "content_filter":
            raise ValueError("模型输出不完整")
        content = message.get("content")
        if schema is None:
            calls = message.get("tool_calls")
            if content is None and not calls:
                raise ValueError("模型响应缺少内容或工具调用")
            if content is not None and not isinstance(content, str):
                raise ValueError("模型响应的 content 无效")
            if calls is not None and (not isinstance(calls, list) or any(
                not isinstance(call, dict) or not isinstance(call.get("id"), str)
                or not isinstance(call.get("function"), dict)
                or not isinstance(call["function"].get("name"), str)
                or not isinstance(call["function"].get("arguments"), str)
                for call in calls
            )):
                raise ValueError("模型响应的 tool_calls 无效")
            return message
        if not isinstance(content, str):
            raise ValueError("模型响应缺少结构化内容")
        return schema.model_validate_json(content) if validate else content

    @staticmethod
    def headers(variable):
        key = os.getenv(variable)
        return {"Authorization": f"Bearer {key}"} if key else {}

    async def embeddings(self, inputs):
        endpoint = os.getenv("STUDIO_EMBEDDING_URL")
        if not endpoint:
            return None
        body = {"model": os.environ["STUDIO_EMBEDDING_MODEL"], "input": inputs}
        result, estimate = await self.request(endpoint, body, "STUDIO_EMBEDDING_KEY", 0)
        if step_model_call.get() and step_model_call.get().durable_budget and isinstance(result, dict):
            self.charge(result.get("usage"), estimate, {})
        data = result.get("data") if isinstance(result, dict) else None
        if not isinstance(data, list) or any(
            not isinstance(item, dict) or type(item.get("index")) is not int
            or not isinstance(item.get("embedding"), list) for item in data
        ):
            raise ValueError("向量响应无效")
        data = sorted(data, key=lambda item: item["index"])
        self.charge(result.get("usage"), estimate, [])
        vectors = [item["embedding"] for item in data]
        if ([item["index"] for item in data] != list(range(len(inputs))) or not vectors
                or not 1 <= len(vectors[0]) <= 4096
                or any(len(vector) != len(vectors[0]) or not all(
                    type(v) in {int, float} and math.isfinite(v) for v in vector
                )
                       for vector in vectors)):
            raise ValueError("向量响应无效")
        return vectors
