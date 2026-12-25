"""Fit the exact provider envelope with the same conservative estimate as admission."""
import json
import os

from .step_executor import StepFailed


def limit():
    return int(os.getenv("STUDIO_CONTEXT_TOKENS", "64000"))


def estimate(body):
    return len(json.dumps(body, ensure_ascii=False).encode()) + body["max_tokens"]


def fit(provider, messages, *, tools=(), schema=None):
    def cost():
        return estimate(provider.request_body(result, tools=tools, schema=schema))

    result = list(messages)
    ceiling = limit()
    if cost() <= ceiling:
        return result
    data = json.loads(messages[1]["content"])
    context = data.get("context", data)
    context["omitted"] = {}
    transcript = data.get("tool_research", result)
    # Keep ranked prefixes, recent feedback and whole assistant/tool exchanges.
    graph = context.get("subgraph") or {}
    for key, items in (("index", context.get("history_index", [])),
                       ("feedback", context.get("feedback", [])),
                       ("draft", context.get("prior_candidate", [])),
                       ("chunks", graph.get("chunks", [])),
                       ("evidence", graph.get("evidence", [])),
                       ("relations", graph.get("relations", [])),
                       ("concepts", graph.get("concepts", [])),
                       ("assertions", graph.get("assertions", [])),
                       ("rounds", transcript)):
        while items:
            count = max(1, len(items) // 2)
            if key == "rounds":
                start = 2 if transcript is result else 0
                if len(items) <= start or items[start]["role"] != "assistant":
                    break
                end = start + 1
                while end < len(items) and items[end]["role"] == "tool":
                    end += 1
                del items[start:end]
                count = 1
            elif key in ("feedback", "index"):
                del items[:count]
            else:
                del items[-count:]
            context["omitted"][key] = context["omitted"].get(key, 0) + count
            result[1] = {"role": "user", "content": json.dumps(data, ensure_ascii=False)}
            if cost() <= ceiling:
                return result
    raise StepFailed("CONTEXT_BUDGET_EXCEEDED")
