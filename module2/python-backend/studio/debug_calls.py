"""Opt-in, owner-scoped HTTP diagnostics. Never persist authorization headers."""
import asyncio
import json
import logging
import os
import re
from contextvars import ContextVar
from uuid import uuid4

from .db import execute, rows, one

scope = ContextVar("debug_call_scope", default=None)


def enabled():
    return os.getenv("STUDIO_DEBUG_CALLS") == "1"


def clean(value):
    if isinstance(value, dict):
        return {k: "[已隐藏]" if re.search(r"(?i)^(?:authorization|cookie|password|api[_-]?key|secret|(?:access_|refresh_)?token|reasoning_content|reasoning)$", k)
                else clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(v) for v in value]
    if not isinstance(value, str):
        return value
    for key in ("STUDIO_MODEL_KEY", "STUDIO_EMBEDDING_KEY", "STUDIO_DB_PASSWORD", "JWT_SECRET", "STUDIO_DEMO_PASSWORD"):
        secret = os.getenv(key)
        if secret:
            value = value.replace(secret, "[已隐藏]")
    value = re.sub(r"(?i)(bearer\s+|sk-|ghp_)[\w.+/=-]+", "[已隐藏]", value)
    return re.sub(r"""(?i)((?:password|api[_-]?key|authorization|access_token|secret)["']?\s*[:=]\s*["']?)[^\s"',}]+""",
                  r"\1[已隐藏]", value).replace("\x00", "")


def bounded(data):
    value = clean(data)
    text = json.dumps(value, ensure_ascii=False, indent=2)
    return text[:65536] + "\n… [已截断]" if len(text) > 65536 else value


async def record(start, duration, model, body, response, failure, number):
    if not enabled() or not scope.get():
        return
    sessions, chat, request, run, step, attempt = scope.get()
    try:
        output = None
        if response is not None:
            try:
                output = response.json()
            except ValueError:
                output = response.text
        payload = dict(input=bounded(body), output=bounded(output),
                       error=bounded(str(failure)) if failure and response is None else None,
                       retry_after=clean(response.headers.get("retry-after")) if response is not None else None)
        async with asyncio.timeout(2), sessions.begin() as db:
            await execute(db, """DELETE FROM studio_debug_call WHERE started_at < now()-interval '24 hours'""")
            await execute(db, """INSERT INTO studio_debug_call
                (id,chat_id,request_id,run_id,step_id,attempt_no,started_at,duration_ms,model,http_status,error_code,payload)
                VALUES (:id,:chat,:request,:run,:step,:number,:start,:duration,:model,:status,:error,:payload)""",
                json_fields=("payload",), id=uuid4(), chat=chat, request=request, run=run, step=step,
                number=attempt or number, start=start, duration=duration, model=model,
                status=response.status_code if response is not None else None,
                error=(f"HTTP_{response.status_code}" if response is not None else type(failure).__name__) if failure else None, payload=payload)
    except Exception as exc:
        logging.getLogger(__name__).warning("Diagnostic capture skipped (%s)", type(exc).__name__)


async def rejection(sessions, chat, request, error):
    if not enabled():
        return
    try:
        async with asyncio.timeout(2), sessions.begin() as db:
            await execute(db, """UPDATE studio_debug_call SET error_code=coalesce(error_code,:code),
                payload=payload || CAST(:extra AS jsonb)
                WHERE id=(SELECT id FROM studio_debug_call WHERE chat_id=:chat AND request_id=:request
                AND run_id IS NULL ORDER BY started_at DESC LIMIT 1)""",
                json_fields=("extra",), chat=chat, request=request, code=error.code or "PLAN_REJECTED",
                extra={"application_error": clean({"status":error.status,"code":error.code,"detail":error.detail})})
    except Exception as exc:
        logging.getLogger(__name__).warning("Diagnostic rejection skipped (%s)", type(exc).__name__)


async def history(db, graph_id, owner, offset, search, status):
    return await rows(db, """WITH history AS (
        SELECT r.id, c.id chat_id,c.title,r.status,r.created_at,m.request_id,r.revision,
          (SELECT count(*) FROM studio_agent_step_attempt a WHERE a.run_id=r.id AND a.status='FAILED') failures
        FROM studio_chat c JOIN studio_agent_task t ON t.chat_id=c.id
        JOIN studio_agent_run r ON r.task_id=t.id
        JOIN studio_task_revision v ON v.task_id=r.task_id AND v.number=r.revision
        JOIN studio_chat_message m ON m.id=coalesce(r.request_message_id,v.message_id)
        WHERE c.graph_id=:graph AND c.owner_user_id=:owner
        UNION ALL
        SELECT NULL,c.id,c.title,'PLAN',min(d.started_at),d.request_id,NULL,count(*) FILTER(WHERE d.error_code IS NOT NULL)
        FROM studio_chat c JOIN studio_debug_call d ON d.chat_id=c.id
        WHERE c.graph_id=:graph AND c.owner_user_id=:owner AND d.run_id IS NULL AND :enabled
          AND d.started_at>now()-interval '24 hours'
          AND NOT EXISTS(SELECT 1 FROM studio_chat_message m JOIN studio_task_revision v ON v.message_id=m.id WHERE m.chat_id=c.id AND m.request_id=d.request_id)
        GROUP BY c.id,d.request_id)
        SELECT * FROM history WHERE (:status='' OR status=:status OR (:status='ERRORS' AND failures>0))
        AND concat_ws(' ',id,request_id,title,status) ILIKE :search
        ORDER BY created_at DESC,request_id DESC,id LIMIT 51 OFFSET :offset""",
        graph=graph_id,owner=owner,status=status,offset=offset,search="%"+search+"%",enabled=enabled())


async def attempts(db, chat_id, request_id, run_id):
    items = await rows(db, """WITH calls AS (
        SELECT * FROM studio_debug_call WHERE chat_id=:chat AND request_id=:request AND :enabled
        AND (run_id IS NULL OR run_id=CAST(:run AS uuid)) AND started_at>now()-interval '24 hours')
        SELECT a.started_at,a.finished_at,s.step_key,a.attempt_no,a.status,a.error_code,a.provider_model model,
          a.provider_http_status http_status,a.provider_latency_ms http_ms,a.total_tokens,a.tokens_estimated,
          round(extract(epoch FROM (coalesce(a.finished_at,now())-a.started_at))*1000,2) duration_ms,d.id trace_id
        FROM studio_agent_step_attempt a JOIN studio_agent_step s ON s.id=a.step_id
        LEFT JOIN calls d ON d.step_id=a.step_id AND d.attempt_no=a.attempt_no
        WHERE a.run_id=CAST(:run AS uuid)
        UNION ALL SELECT started_at, started_at+duration_ms*interval '1 millisecond','planner/model',attempt_no,
          CASE WHEN error_code IS NULL THEN 'SUCCEEDED' ELSE 'FAILED' END,error_code,model,http_status,duration_ms,
          CASE WHEN payload #>> '{output,usage,total_tokens}' ~ '^[0-9]{1,9}$'
               THEN CAST(payload #>> '{output,usage,total_tokens}' AS integer) END,false,duration_ms,id FROM calls WHERE run_id IS NULL ORDER BY started_at""",
        chat=chat_id,request=request_id,run=run_id,enabled=enabled())
    message = await one(db, """SELECT planning_metrics FROM studio_chat_message
        WHERE chat_id=:chat AND request_id=:request""", chat=chat_id, request=request_id)
    metrics = (message or {}).get("planning_metrics") or {}
    if not any(row["step_key"] == "planner/model" for row in items):
        historic = []
        for call in metrics.get("provider_requests", []):
            if not call.get("started_at"):
                continue
            historic.append(dict(started_at=call["started_at"], finished_at=None, step_key="planner/model",
                attempt_no=call["request_no"], status="FAILED" if call.get("error_code") else "SUCCEEDED",
                error_code=call.get("error_code"), model=call.get("model"), http_status=call.get("http_status"),
                http_ms=call.get("latency_ms"), duration_ms=call.get("latency_ms") or 0,
                total_tokens=call.get("total_tokens"), tokens_estimated=call.get("tokens_estimated")))
        return historic + items
    return items
