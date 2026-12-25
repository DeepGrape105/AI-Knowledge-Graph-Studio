from uuid import uuid5

from .db import Problem, one, rows
from .runtime_telemetry import error_category


ATTEMPT_FIELDS = """a.step_id,a.attempt_no,a.generation,a.lease_owner AS worker_id,a.status,a.error_code,
    a.started_at,a.finished_at,a.model_requests,a.tool_requests,a.total_tokens,a.tokens_estimated,
    a.reserved_tokens,a.budget_state,a.provider_kind,a.provider_model,a.provider_started_at,
    a.provider_latency_ms,a.provider_http_status,
    round(extract(epoch FROM (a.finished_at-a.started_at))*1000,3) AS duration_ms"""

EVENT_FIELDS = ("task_id", "revision", "generation", "worker_id", "request_id", "message_id", "action_id",
                "mode", "status", "stage", "step_key", "step_id", "attempt_no", "error_code", "reason",
                "next_attempt_at", "blocked_by", "reset_count", "reclaimed", "claim_count", "takeover_count",
                "eligible_at", "claimed_at", "delay_ms", "available_at", "scheduled_wait_ms", "publication_ms", "change_set_id",
                "operation_count", "next_run_id", "chunk", "total", "research_round", "embedding_fallback",
                "research_delta", "research_stop")


def with_category(record):
    return {**record, "error_category": error_category(record.get("error_code"))}


def attempt_view(record):
    if record is None:
        return None
    return {**with_category(record), "provider_request_id":
            f"{record['step_id']}:{record['attempt_no']}" if record["model_requests"] else None}


async def request_diagnostics(db, chat_id, request_id):
    message = await one(db, """SELECT id,request_id,created_at,planning_metrics,response->'actions' AS actions,
        response->>'run_id' AS run_id,response->>'task_id' AS task_id,response->'revision' AS revision,
        response->>'mode' AS mode FROM studio_chat_message WHERE chat_id=:chat AND request_id=:request""",
                        chat=chat_id, request=request_id)
    if message is None:
        raise Problem(404, "执行请求不存在")
    events = await rows(db, """SELECT payload->>'run_id' AS run_id,payload->>'task_id' AS task_id,
        payload->'revision' AS revision,payload->>'mode' AS mode,event_type AS event,
        payload->>'action_id' AS action_id
        FROM studio_event_log WHERE chat_id=:chat AND payload ? 'message_id' AND payload->>'message_id'=:message
        AND payload ? 'run_id' AND event_type IN ('queued','deferred','run_finished') ORDER BY id""",
                        chat=chat_id, message=str(message["id"]))
    actions = message.pop("actions") or []
    receipt = {key: message.pop(key) for key in ("run_id", "task_id", "revision", "mode")}
    planning = message["planning_metrics"]
    if planning:
        planning["provider_requests"] = [
            {**with_category(call), "provider_request_id": f"{message['id']}:plan:{call['request_no']}"}
            for call in planning["provider_requests"]]
    fields = ("action_id", "kind", "intent", "task_id", "run_id", "revision", "mode", "parent_task_id", "depends_on")
    admission = await one(db, """WITH decisions AS (SELECT *,lead(decided_at) OVER(ORDER BY id) resumed
        FROM studio_provider_decision WHERE request_id=:request AND run_id IS NULL)
        SELECT count(*) FILTER(WHERE reason IS NOT NULL) waits,
        coalesce(sum(extract(epoch FROM (resumed-decided_at))*1000) FILTER(WHERE reason IS NOT NULL),0) wait_ms,
        coalesce(sum(admission_ms),0) admission_ms,coalesce(sum(lock_ms),0) lock_ms
        FROM decisions""",request=uuid5(chat_id,str(request_id)))
    return {**message, "admission": admission, "actions": [{key: action[key] for key in fields if key in action} for action in actions],
            "runs": events or ([receipt] if receipt["run_id"] else [])}


async def run_diagnostics(db, chat_id, run_id, after, limit):
    run = await one(db, """SELECT r.id,r.task_id,r.revision,r.status,r.outcome,r.generation,r.claim_count,r.takeover_count,
        r.lease_owner AS worker_id,r.lease_until,r.available_at,r.created_at,t.intent,
        t.revision AS task_revision,t.deferred_revision,m.id AS message_id,m.request_id,
        r.status='RUNNING' AND r.lease_until<=clock_timestamp() AS lease_expired
        FROM studio_agent_run r JOIN studio_agent_task t ON t.id=r.task_id
        JOIN studio_task_revision v ON v.task_id=r.task_id AND v.number=r.revision
        JOIN studio_chat_message m ON m.id=coalesce(r.request_message_id,v.message_id)
        WHERE t.chat_id=:chat AND r.id=:run""", chat=chat_id, run=run_id)
    if run is None:
        raise Problem(404, "运行不存在")
    scope = {"chat": chat_id, "run": str(run_id)}
    terminal = await one(db, """SELECT event_type AS event,created_at,payload->>'status' AS status,
        payload->>'error_code' AS error_code,payload->>'change_set_id' AS change_set_id,
        payload->'publication_ms' AS publication_ms
        FROM studio_event_log WHERE chat_id=:chat AND payload ? 'run_id' AND payload->>'run_id'=:run
        AND event_type IN ('failed','candidate','run_finished') ORDER BY id DESC LIMIT 1""", **scope)
    counts = await one(db, """SELECT count(*) AS attempts,count(*) FILTER(WHERE status='ABANDONED') AS abandoned,
        count(*) FILTER(WHERE budget_state='UNKNOWN') AS unknown_usage,
        count(*) FILTER(WHERE status='FAILED') AS failed,
        coalesce(sum(total_tokens) FILTER(WHERE tokens_estimated IS FALSE),0) AS reported_tokens
        FROM studio_agent_step_attempt WHERE run_id=:run""", run=run_id)
    budget = await one(db, """SELECT max_model_calls,model_calls,max_tool_calls,tool_calls,max_tokens,charged_tokens
        FROM studio_run_budget WHERE run_id=:run""", run=run_id)
    steps_scope = {"task": run["task_id"], "revision": run["revision"]}
    states = await rows(db, """SELECT status,count(*) AS count FROM studio_agent_step
        WHERE task_id=:task AND revision=:revision GROUP BY status ORDER BY status""", **steps_scope)
    attention = await rows(db, """SELECT id,step_key,status,attempt_count,last_attempt_no,error_code,next_attempt_at,
        blocked_by,updated_at FROM studio_agent_step WHERE task_id=:task AND revision=:revision
        AND status IN ('FAILED','BLOCKED','RETRY_WAIT','RUNNING','PENDING')
        ORDER BY (status IN ('FAILED','BLOCKED','RETRY_WAIT')) DESC,updated_at DESC,id LIMIT 30""", **steps_scope)
    recent = await rows(db, f"""SELECT {ATTEMPT_FIELDS},s.step_key
        FROM studio_agent_step_attempt a JOIN studio_agent_step s ON s.id=a.step_id
        WHERE a.run_id=:run ORDER BY a.started_at DESC,a.step_id,a.attempt_no DESC LIMIT 20""", run=run_id)
    events = await rows(db, f"""SELECT e.id::text AS id,e.event_type AS event,e.created_at,
        e.payload - 'operations' AS payload,attempt.data AS attempt
        FROM studio_event_log e LEFT JOIN LATERAL (
            SELECT to_jsonb(info) AS data FROM (SELECT {ATTEMPT_FIELDS} FROM studio_agent_step_attempt a
                WHERE a.step_id=CAST(e.payload->>'step_id' AS uuid)
                AND a.attempt_no=CAST(e.payload->>'attempt_no' AS integer) AND a.run_id=CAST(CAST(:run AS text) AS uuid)) info
        ) attempt ON true
        WHERE e.chat_id=:chat AND e.payload ? 'run_id' AND e.payload->>'run_id'=:run AND e.id>:after
        ORDER BY e.id LIMIT :limit""", after=after, limit=limit + 1, **scope)
    timeline = []
    for item in events[:limit]:
        payload = item.pop("payload")
        details = {key: payload[key] for key in EVENT_FIELDS if key in payload}
        timeline.append({**item, **with_category(details), "attempt": attempt_view(item["attempt"])})
    waiting = None
    if run["status"] == "QUEUED":
        waiting = await one(db, """SELECT payload->>'reason' AS reason,payload->'scheduled_wait_ms' AS scheduled_wait_ms,
            created_at FROM studio_event_log
            WHERE chat_id=:chat AND payload ? 'run_id' AND payload->>'run_id'=:run
            AND event_type='run_yielded' AND payload->>'generation'=:generation ORDER BY id DESC LIMIT 1""",
                            generation=str(run["generation"]), **scope)
    admission = await one(db, """WITH decisions AS (
        SELECT *,lead(decided_at) OVER(PARTITION BY step_id ORDER BY id) AS resumed
        FROM studio_provider_decision WHERE run_id=:run)
        SELECT count(*) FILTER(WHERE reason IS NOT NULL) waits,
        coalesce(sum(extract(epoch FROM (resumed-decided_at))*1000) FILTER(WHERE reason IS NOT NULL),0) wait_ms,
        coalesce(sum(admission_ms),0) admission_ms,coalesce(sum(lock_ms),0) lock_ms,
        (SELECT count(*) FROM studio_provider_permit WHERE run_id=:run AND expired) expired,
        (SELECT count(*) FROM studio_provider_permit WHERE run_id=:run AND http_status=429) rate_limited,
        (SELECT coalesce(sum(reserved_tokens),0) FROM studio_agent_step_attempt
         WHERE run_id=:run AND budget_state='UNKNOWN') unknown_reserved_tokens FROM decisions""",run=run_id)
    admission["quotas"] = await rows(db, """SELECT concurrency_limit,
        (SELECT count(*) FROM studio_provider_permit p WHERE p.scope=s.scope
            AND released_at IS NULL AND expires_at>now()) active,
        least(request_capacity,requests_left+greatest(0,extract(epoch FROM now()-refreshed_at))*rpm/60) rpm_left,
        least(token_capacity,tokens_left+greatest(0,extract(epoch FROM now()-refreshed_at))*tpm/60) tpm_left,
        greatest(0,extract(epoch FROM cooldown_until-now())) cooldown_seconds
        FROM studio_provider_scope s WHERE scope IN (SELECT scope FROM studio_provider_decision
            WHERE run_id=:run) ORDER BY scope""",run=run_id)
    return {"run": run, "terminal": with_category(terminal) if terminal else None, "admission": admission,
            "waiting": waiting, "attempt_totals": counts, "budget": budget,
            "revision_steps": {state["status"]: state["count"] for state in states},
            "attention_steps": [with_category(step) for step in attention],
            "recent_attempts": [attempt_view(attempt) for attempt in recent], "timeline": timeline,
            "next_cursor": timeline[-1]["id"] if len(events) > limit else None}


async def runtime_metrics(db, chat_id, hours):
    return await one(db, """WITH time_range AS (SELECT transaction_timestamp()-CAST(:hours AS integer)*interval '1 hour' AS since),
        chat_runs AS (SELECT r.id FROM studio_agent_run r JOIN studio_agent_task t ON r.task_id=t.id
            WHERE t.chat_id=:chat),
        eligible_attempts AS (SELECT a.*,prev.status AS preceding_status FROM chat_runs r
            JOIN studio_agent_step_attempt a ON a.run_id=r.id
            LEFT JOIN LATERAL (SELECT p.status FROM studio_agent_step_attempt p WHERE p.step_id=a.step_id
                AND p.run_id=a.run_id AND p.attempt_no<a.attempt_no AND p.status<>'DEFERRED'
                ORDER BY p.attempt_no DESC LIMIT 1) prev ON true
            WHERE a.started_at>=(SELECT since FROM time_range)),
        attempts AS (SELECT count(*) FILTER(WHERE status<>'DEFERRED') AS attempts,
            count(*) FILTER(WHERE preceding_status IN ('FAILED','ABANDONED') AND status<>'DEFERRED') AS retries,
            coalesce(sum(model_requests),0) AS model_requests,
            coalesce(sum(total_tokens) FILTER(WHERE tokens_estimated IS FALSE),0) AS reported_tokens,
            coalesce(sum(reserved_tokens) FILTER(WHERE budget_state='UNKNOWN'),0) AS unknown_reserved_tokens,
            count(provider_latency_ms) AS provider_latency_samples,
            percentile_cont(0.5) WITHIN GROUP (ORDER BY provider_latency_ms) AS provider_latency_p50_ms,
            percentile_cont(0.95) WITHIN GROUP (ORDER BY provider_latency_ms) AS provider_latency_p95_ms
            FROM eligible_attempts),
        queue AS (SELECT count(*) AS queue_samples,
            percentile_cont(0.5) WITHIN GROUP (ORDER BY (payload->>'delay_ms')::double precision) AS queue_p50_ms,
            percentile_cont(0.95) WITHIN GROUP (ORDER BY (payload->>'delay_ms')::double precision) AS queue_p95_ms
            FROM studio_event_log WHERE chat_id=:chat AND event_type='run_claimed'
            AND created_at>=(SELECT since FROM time_range) AND payload->'reclaimed'='false'::jsonb),
        runs AS (SELECT count(*) FILTER (WHERE event_type='candidate') AS succeeded_runs,
            count(*) FILTER (WHERE event_type='failed') AS failed_runs FROM studio_event_log
            WHERE chat_id=:chat AND event_type IN ('candidate','failed') AND payload ? 'run_id'
            AND created_at>=(SELECT since FROM time_range))
        SELECT time_range.since,transaction_timestamp() AS as_of,attempts.*,queue.*,runs.*,
            retries::double precision/nullif(attempts.attempts,0) AS retry_rate,
            succeeded_runs::double precision/nullif(succeeded_runs+failed_runs,0) AS run_success_rate
        FROM attempts,queue,runs,time_range""", chat=chat_id, hours=hours)
