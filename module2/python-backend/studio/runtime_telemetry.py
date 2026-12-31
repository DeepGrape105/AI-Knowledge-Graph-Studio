import json
import logging
import re
from contextvars import ContextVar
from time import perf_counter


planning_requests: ContextVar[list[dict] | None] = ContextVar("planning_requests", default=None)


def elapsed_ms(started):
    return round((perf_counter() - started) * 1000, 3)


def model_label(model):
    # Model identifiers are configured strings. URLs, query strings and control characters are excluded.
    if isinstance(model, str) and re.fullmatch(r"[\w./:-]{1,160}", model) and "://" not in model:
        return model
    return None


def error_category(code):
    if not code:
        return None
    if code in {"PROVIDER_WAIT", "PROVIDER_BUSY", "PROVIDER_CAPACITY", "PROVIDER_POLICY_MISMATCH"}:
        return "provider_admission"
    if code in {"WORKER_LOST", "WORKER_TAKEOVER_LIMIT", "SUPERSEDED", "RUN_ENDED", "LEASE_LOST"}:
        return "lifecycle"
    if code in {"DEPENDENCY_FAILED", "STEP_DEPENDENCY_WAIT", "DOCUMENT_CHUNKS_FAILED"} or code.endswith("_TOOL_FAILED"):
        return "dependency"
    if "BUDGET" in code or code == "RUN_TOKEN_OVERRUN":
        return "budget"
    if code in {"HTTP_408", "HTTP_429", "TIMEOUT", "NETWORK_ERROR", "PLANNER_TIMEOUT",
                "ANSWER_RATE_LIMITED", "ANSWER_TIMEOUT", "ANSWER_NETWORK",
                "PLANNER_PROVIDER_UNAVAILABLE", "PLANNER_RATE_LIMITED", "PROVIDER_REQUEST_ERROR"} or code.startswith("HTTP_5"):
        return "provider_transient"
    if code.startswith("HTTP_"):
        return "provider_rejected"
    if code.startswith("INVALID_") or code in {"PLANNER_PROTOCOL_ERROR", "INTENT_POLICY_REJECTED", "NO_CANDIDATE"}:
        return "validation"
    if code in {"SOURCE_CHANGED", "STALE_GRAPH", "GRAPH_REFERENCE_CHANGED", "CANDIDATE_INVALIDATED", "OBSERVATION_MISSING"}:
        return "stale_input"
    return "runtime"


def runtime_log(logger, level, event, **fields):
    logger.log(level, "%s", json.dumps({"event": event, **fields}, default=str))


def configure_runtime_logging():
    logging.basicConfig()
    logging.getLogger("studio").setLevel(logging.INFO)
    # httpx INFO includes the full endpoint, which may have provider credentials in its URL.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
