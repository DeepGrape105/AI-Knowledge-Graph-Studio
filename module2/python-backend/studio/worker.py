import asyncio
import json
import logging
import os
import time
from uuid import UUID, uuid4

import httpx
from sqlalchemy.exc import SQLAlchemyError

from .agent import Agent
from .candidate_draft import AgentOutcome
from .admission import Policy, optimized
from .task_context import parent_summary
from .candidate_publisher import insert_observation, stage_publication
from .db import Problem, database, execute, one
from .documents import MAX_CHUNKS, document_chunks, materialize, parse
from .graph_refresh import refresh_bindings, refresh_context, requeue
from .migrate import require_schema
from .provider import Budget, Provider
from .repositories import event, queue
from .retrieval import require_current_graph
from .retention import sweep
from .retry_policy import DOCUMENT_RETRY
from .run_budget import initialize_budget
from .runtime_telemetry import configure_runtime_logging, elapsed_ms, error_category, runtime_log
from .snapshots import review_snapshot_v2
from .step_executor import LeaseLost, StepExecutor, StepFailed, StepWaiting, abandon_attempts
from .workflow import workflow

logger = logging.getLogger(__name__)
LEASE_SECONDS = 30
MAX_TAKEOVERS = 2


class CheckpointUnavailable(OSError):
    """A checkpoint operation needs recovery with a new worker lease."""


async def claim(sessions, owner):
    async with sessions.begin() as db:
        # Give short work a bounded head start, preserving eligibility and takeover order.
        priority = ("r.available_at + CASE WHEN t.intent='DOCUMENT' AND r.status='QUEUED' "
                    "THEN interval '2 seconds' ELSE interval '0 seconds' END" if optimized() else "r.available_at")
        run = await one(db, f"""WITH next_chat AS MATERIALIZED (
            SELECT r.id FROM studio_agent_run r JOIN studio_agent_task t ON t.id=r.task_id
            JOIN studio_chat c ON c.id=t.chat_id
            WHERE (r.status='QUEUED' AND r.available_at<=clock_timestamp())
               OR (r.status='RUNNING' AND r.lease_until<=clock_timestamp())
            ORDER BY {priority},r.id LIMIT 1 FOR UPDATE OF c SKIP LOCKED
        ), next_run AS (
            SELECT r.id,r.status='RUNNING' AS reclaimed,
                CASE WHEN r.status='RUNNING' THEN r.lease_until ELSE r.available_at END AS eligible_at
            FROM next_chat JOIN studio_agent_run r ON r.id=next_chat.id
            WHERE (r.status='QUEUED' AND r.available_at<=clock_timestamp())
               OR (r.status='RUNNING' AND r.lease_until<=clock_timestamp())
            FOR UPDATE OF r SKIP LOCKED
        ), claimed AS (
            UPDATE studio_agent_run r SET status='RUNNING', generation=generation+1, attempts=attempts+1,
                claim_count=claim_count+1,takeover_count=takeover_count+CAST(next_run.reclaimed AS integer),
                lease_owner=:owner, lease_until=clock_timestamp() + :seconds * interval '1 second'
            FROM next_run WHERE r.id=next_run.id RETURNING r.*,next_run.reclaimed,next_run.eligible_at,
                clock_timestamp() AS claimed_at
        )
        SELECT r.*,t.chat_id,t.intent,t.parent_task_id,
               original.response->'context' AS edit,
               (r.request_message_id IS NOT NULL AND v.message_id=first_rev.message_id) AS retry_initial,
               CASE WHEN original.intent <> 'COMPOSITE' THEN original.content END AS original_request,
               CASE WHEN initial.intent <> 'COMPOSITE' THEN initial.content END AS original_goal,
               v.instructions,v.dependency_results,
               coalesce(r.refreshed_graph_revision,v.base_knowledge_revision) AS base_knowledge_revision,
               c.graph_id,c.owner_user_id,m.id AS message_id,m.request_id
        FROM claimed r JOIN studio_agent_task t ON t.id=r.task_id
        JOIN studio_chat c ON c.id=t.chat_id
        JOIN studio_task_revision v ON (v.task_id,v.number)=(r.task_id,r.revision)
        JOIN studio_task_revision first_rev ON first_rev.task_id=t.id AND first_rev.number=1
        JOIN studio_chat_message initial ON initial.id=first_rev.message_id AND initial.chat_id=c.id
        JOIN studio_chat_message original ON original.id=v.message_id AND original.chat_id=c.id
        JOIN studio_chat_message m ON m.id=coalesce(r.request_message_id,v.message_id)
        """, owner=owner, seconds=LEASE_SECONDS)
        if run:
            # The chat lock precedes the run lock, as in guard. SSE cannot skip this event.
            delay = round(max(0, (run["claimed_at"] - run["eligible_at"]).total_seconds()) * 1000, 3)
            await event(db, run["chat_id"], "run_claimed", **reference(run), reclaimed=run["reclaimed"],
                        claim_count=run["claim_count"], takeover_count=run["takeover_count"],
                        eligible_at=run["eligible_at"].isoformat(), claimed_at=run["claimed_at"].isoformat(),
                        delay_ms=delay)
    return run


async def guard(db, run):
    await one(db, "SELECT id FROM studio_chat WHERE id=:id FOR UPDATE", id=run["chat_id"])
    return await one(db, """SELECT r.id,t.deferred_revision FROM studio_agent_run r
                           JOIN studio_agent_task t ON t.id=r.task_id
                           WHERE r.id=:id AND r.generation=:generation AND r.lease_owner=:owner
                           AND r.status='RUNNING' AND r.lease_until > clock_timestamp()
                           AND t.revision=r.revision AND t.status='WORKING' FOR UPDATE OF r""",
                     id=run["id"], generation=run["generation"], owner=run["lease_owner"])


def reference(run):
    return {"task_id": str(run["task_id"]), "run_id": str(run["id"]),
            "revision": run["revision"], "generation": run["generation"],
            **{field: str(run[key]) for field, key in (("worker_id", "lease_owner"), ("message_id", "message_id"),
                                                       ("request_id", "request_id")) if run.get(key) is not None}}


async def heartbeat(sessions, run):
    while True:
        await asyncio.sleep(LEASE_SECONDS / 3)
        async with sessions.begin() as db:
            renewed = await one(db, """UPDATE studio_agent_run
                SET lease_until=clock_timestamp() + :seconds * interval '1 second'
                WHERE id=:id AND generation=:generation AND lease_owner=:owner
                AND status='RUNNING' AND lease_until > clock_timestamp() RETURNING id
            """, seconds=LEASE_SECONDS, id=run["id"], generation=run["generation"], owner=run["lease_owner"])
            if not renewed:
                return


async def check(sessions, run, stage=None, **details):
    async with sessions.begin() as db:
        if not await guard(db, run):
            raise LeaseLost
        await require_current_graph(db, run)
        if stage:
            await event(db, run["chat_id"], "progress", stage=stage, **reference(run), **details)


async def lock(db, run):
    if not await guard(db, run):
        raise LeaseLost


async def yield_run(sessions, run, available_at=None):
    async with sessions.begin() as db:
        await lock(db, run)
        queued = await one(db, """UPDATE studio_agent_run SET status='QUEUED', attempts=0, lease_owner=NULL,
            lease_until=NULL,available_at=coalesce(:available,clock_timestamp()) WHERE id=:id
            RETURNING available_at,clock_timestamp() AS yielded_at""", id=run["id"], available=available_at)
        wait = round(max(0, (queued["available_at"] - queued["yielded_at"]).total_seconds()) * 1000, 3)
        await event(db, run["chat_id"], "run_yielded", **reference(run),
                    reason="RETRY_WAIT" if available_at else "SLICE_PENDING",
                    available_at=queued["available_at"].isoformat(), scheduled_wait_ms=wait)


async def record(sessions, run, name, arguments, output):
    async with sessions.begin() as db:
        if not await guard(db, run):
            raise LeaseLost
        return await insert_observation(db, run, name, arguments, json.loads(json.dumps(output, default=str)))


async def prepare_run(sessions, run):
    async with sessions() as db:
        parent = await parent_summary(db, run)
        run["previous_outcome"] = await one(db, """SELECT outcome,outcome_message AS message,revision
            FROM studio_agent_run WHERE task_id=:task AND revision=:prev AND status='DONE'
            AND outcome_message IS NOT NULL ORDER BY created_at DESC,id DESC LIMIT 1""",
            task=run["task_id"], prev=run["revision"]-1)
        previous = await one(db, """SELECT revision,operations,base_knowledge_revision FROM studio_change_set
            WHERE task_id=:task AND revision<:revision AND revision<=coalesce((
              SELECT CAST(m.response->'context'->>'base_revision' AS integer)
              FROM studio_task_revision v JOIN studio_chat_message m ON m.id=v.message_id
              WHERE v.task_id=:task AND v.number=:revision),:revision)
            ORDER BY revision DESC LIMIT 1""",
                             task=run["task_id"], revision=run["revision"])
        if previous and previous["base_knowledge_revision"] != run["base_knowledge_revision"]:
            await require_current_graph(db, run)
            await refresh_bindings(db, run, previous["operations"])
        upload = await one(db, """SELECT a.* FROM studio_attachment a JOIN studio_task_revision v
            ON v.attachment_message_id=a.message_id WHERE v.task_id=:id AND v.number<=:revision
            ORDER BY v.number DESC LIMIT 1""", id=run["task_id"], revision=run["revision"])
    prior = previous["operations"] if previous else []
    if previous:
        run["prior_revision"] = previous["revision"]
    if prior and run.get("edit") and run["edit"].get("strategy") in ("define","delete"):
        return prior, [], parent
    if not upload:
        return prior, [], parent
    if upload["purged_at"] is not None:
        raise ValueError("附件已按保留期清理")
    source = upload["document_id"]
    if source is None:
        await check(sessions, run, "parsing")
        parsed, chunks = await asyncio.to_thread(parse, upload["payload"], upload["format"])
        async with sessions.begin() as db:
            if not await guard(db, run):
                raise LeaseLost
            source = await materialize(db, run, upload, parsed, chunks)
    async with sessions() as db:
        chunks = await document_chunks(db, run, source)
    if not chunks or len(chunks) > MAX_CHUNKS:
        raise ValueError("文档不可读取或超出分块上限")
    return prior, chunks, parent


async def finish(sessions, run, operations=None, error_code=None, *, observations=(), document_reads=None, outcome=None, isolated=0):
    started = time.perf_counter()
    async with sessions.begin() as db:
        current = await guard(db, run)
        if not current:
            # Commit may have succeeded before the worker received its confirmation.
            return await one(db, """SELECT c.id,c.snapshot_hash FROM studio_change_set c
                JOIN studio_agent_run r ON r.id=c.run_id WHERE r.id=:run AND r.status='DONE'
                AND r.generation=:generation AND c.revision=:revision""",
                             run=run["id"], generation=run["generation"], revision=run["revision"])
        await abandon_attempts(db, run, DOCUMENT_RETRY, terminal_error=error_code or "RUN_ENDED")
        publishing = bool(operations and current["deferred_revision"] is None)
        if publishing:
            try:
                async with db.begin_nested():
                    operations = await stage_publication(db, run, operations, list(observations), document_reads or {})
            except (StepFailed, Problem, KeyError, TypeError, ValueError) as error:
                operations = None
                error_code = error.code if isinstance(error, StepFailed) else "CANDIDATE_INVALIDATED"
        task_id, chat_id = run["task_id"], run["chat_id"]
        disposition = None
        if current["deferred_revision"] is None and not error_code:
            if operations:
                disposition = AgentOutcome(outcome="CANDIDATES")
            elif outcome:
                disposition = AgentOutcome.model_validate(outcome)
                if disposition.outcome == "CANDIDATES" or not disposition.message.strip():
                    raise ValueError("Missing outcome reason or candidate")
                try:
                    await require_current_graph(db, run)
                except StepFailed as error:
                    disposition, error_code = None, error.code
        if current["deferred_revision"] is None:
            if error_code == "STALE_GRAPH" and await requeue(db, run, reference(run)):
                return
            if error_code == "GRAPH_REFERENCE_CHANGED":
                await event(db, chat_id, "progress", **reference(run), stage="reference_changed")
        await execute(db, """UPDATE studio_agent_run SET status=:status,lease_owner=NULL,lease_until=NULL,
                            outcome=:outcome,outcome_message=:message WHERE id=:id""",
                      status="DONE" if operations or disposition else "FAILED", id=run["id"],
                      outcome=disposition.outcome if disposition else None,
                      message=disposition.message if disposition and not operations else None)
        if current["deferred_revision"] is not None:
            number, run_id = current["deferred_revision"], uuid4()
            await execute(db, """UPDATE studio_agent_task SET revision=:n,deferred_revision=NULL WHERE id=:id""",
                          n=number, id=task_id)
            await queue(db, task_id, run_id, number)
            source = await one(db, """SELECT message_id FROM studio_task_revision
                WHERE task_id=:id AND number=:n""",
                               id=task_id, n=number)
            await event(db, chat_id, "run_finished", **reference(run), status="DEFERRED",
                        error_code=error_code, next_run_id=str(run_id))
            await event(db, chat_id, "queued", task_id=str(task_id), run_id=str(run_id), revision=number,
                        mode="DEFER", message_id=str(source["message_id"]))
            return
        if disposition and not operations:
            await execute(db, "UPDATE studio_agent_task SET status='RESPONDED' WHERE id=:id", id=task_id)
            await execute(db, """INSERT INTO studio_chat_message(id,chat_id,role,content,intent,created_at)
                VALUES (:id,:chat,'assistant',:content,:intent,clock_timestamp())""",
                id=uuid4(), chat=chat_id, content=disposition.message, intent=disposition.outcome)
            await event(db, chat_id, "run_finished", **reference(run), status="DONE", outcome=disposition.outcome)
            return
        if not operations:
            await execute(db, "UPDATE studio_agent_task SET status='FAILED' WHERE id=:id", id=task_id)
            await event(db, chat_id, "failed", **reference(run), error_code=error_code or "NO_CANDIDATE",
                        publication_ms=elapsed_ms(started) if publishing else None)
            return
        candidate_id = uuid4()
        base = run["base_knowledge_revision"]
        snapshot_hash = review_snapshot_v2(run["graph_id"], task_id, run["revision"], base, operations)
        await execute(db, """INSERT INTO studio_change_set(id,task_id,revision,run_id,base_knowledge_revision,
                            operations,snapshot_hash,status,snapshot_version)
                            VALUES (:id,:task,:n,:run,:base,:ops,:hash,'PENDING',2)""",
                      id=candidate_id, task=task_id, n=run["revision"], run=run["id"], base=base,
                      ops=operations, hash=snapshot_hash, json_fields=("ops",))
        await execute(db, "UPDATE studio_agent_task SET status='REVIEW' WHERE id=:id", id=task_id)
        if isolated or os.getenv("STUDIO_STREAM_DRAFTS") == "1":
            counts = {name:sum(op["kind"].endswith(name) for op in operations)
                      for name in ("CONCEPT","RELATION","ASSERTION")}
            await event(db, chat_id, "progress", stage="summary", **reference(run), counts=counts, isolated=isolated)
        preview = {"operations": operations} if len(json.dumps(operations).encode()) < 300_000 else {}
        await event(db, chat_id, "candidate", **reference(run), change_set_id=str(candidate_id),
                    snapshot_hash=snapshot_hash, snapshot_version=2, base_knowledge_revision=base,
                    operation_count=len(operations), publication_ms=elapsed_ms(started), **preview)
        return {"id": candidate_id, "snapshot_hash": snapshot_hash}


async def document_width(sessions, run, configured):
    """Advisory fair share per slice. Only the locked permit check grants capacity."""
    policy = Policy.configured(os.getenv("STUDIO_MODEL_URL", ""), "chat", os.getenv("STUDIO_MODEL_NAME"))
    if not policy or configured == 1:
        return configured
    async with sessions() as db:
        peers = await one(db, """SELECT count(*) AS n FROM (
            SELECT id FROM studio_agent_run WHERE id<>:id AND status='RUNNING'
            AND lease_until>statement_timestamp() LIMIT :width) live""",
                          id=run["id"], width=policy.concurrency)
    return min(configured, max(1, policy.concurrency // (1 + peers["n"])))


async def produce(sessions, run, *, checkpoint_poc=None):
    operations = None
    error_code = None
    steps = StepExecutor(sessions, run, lambda db: lock(db, run), DOCUMENT_RETRY, durable_budget=True,
                         before_dispatch=require_current_graph)
    budget = Budget(max_calls=int(os.getenv("STUDIO_AGENT_MAX_MODEL_CALLS", "30")),
                    max_tokens=int(os.getenv("STUDIO_AGENT_MAX_TOKENS", "150000")),
                    max_output=int(os.getenv("STUDIO_AGENT_MAX_OUTPUT_TOKENS", "2500")),
                    max_tools=int(os.getenv("STUDIO_AGENT_MAX_TOOL_CALLS", "8")))
    try:
        async with sessions.begin() as db:
            await lock(db, run)
            await initialize_budget(db, run, budget)
            if run["reclaimed"]:
                await abandon_attempts(db, run, DOCUMENT_RETRY)
            await require_current_graph(db, run)
            # Regeneration and manual retries reuse the original message but start
            # a fresh run whose automatic refresh counter is zero.
            edit_revision = (run.get("edit") or {}).get("graph_revision")
            if run["graph_refresh_count"] or edit_revision not in (None, run["base_knowledge_revision"]):
                await refresh_context(db, run)
        if run["takeover_count"] > MAX_TAKEOVERS:
            await finish(sessions, run, error_code="WORKER_TAKEOVER_LIMIT")
            return
        async with asyncio.timeout(int(os.getenv("STUDIO_AGENT_TIMEOUT_SECONDS", "240"))):
            request_timeout = float(os.getenv("STUDIO_MODEL_REQUEST_TIMEOUT", "60"))
            async with httpx.AsyncClient(timeout=request_timeout, trust_env=False) as client:
                provider = Provider(client, budget, lambda: check(sessions, run))
                agent = Agent(sessions, run, provider,
                              lambda stage=None, **data: check(sessions, run, stage, **data),
                              lambda: prepare_run(sessions, run), lambda db: lock(db, run), steps)
                concurrency_key = ("STUDIO_DOCUMENT_CONCURRENCY" if run["intent"] == "DOCUMENT"
                                   else "STUDIO_AGENT_TOOL_CONCURRENCY")
                concurrency = max(1, min(6, int(os.getenv(concurrency_key, "3"))))
                if optimized() and run["intent"] == "DOCUMENT" and provider.url:
                    concurrency = await document_width(sessions, run, concurrency)
                if checkpoint_poc is None:
                    result = await workflow.ainvoke({}, config={"max_concurrency": concurrency}, context=agent)
                else:
                    result = await checkpoint_poc.invoke(agent, concurrency)
            operations = result["operations"]
    except StepWaiting as pending:
        try:
            await yield_run(sessions, run, pending.available_at)
        except LeaseLost:
            pass
        return
    except TimeoutError:
        try:
            await steps.block({"publish/candidate": {"workflow": "WORKFLOW_TIMEOUT"}})
            await finish(sessions, run, error_code="WORKFLOW_TIMEOUT")
        except LeaseLost:
            pass
        return
    except StepFailed as error:
        await finish(sessions, run, error_code=error.code)
        return
    except LeaseLost:
        runtime_log(logger, logging.INFO, "run_lease_lost", **reference(run), error_code="LEASE_LOST",
                    error_category="lifecycle")
        return
    except (SQLAlchemyError, CheckpointUnavailable):
        raise
    except Exception as error:
        operations = None
        status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else ""
        error_code = DOCUMENT_RETRY.classify(error).code
        runtime_log(logger, logging.WARNING, "run_exception", **reference(run), error_code=error_code,
                    error_category=error_category(error_code), exception_type=type(error).__name__, http_status=status)
    if operations or (not error_code and result.get("outcome")):
        await finish(sessions, run, operations, outcome=result.get("outcome"),
                     isolated=sum(len(value.get("_quarantined", [])) for value, _ in result.get("parts", [])),
                     observations=[UUID(id_) for id_ in result["observation_ids"]],
                     document_reads=result["document_reads"])
    else:
        await finish(sessions, run, error_code=error_code)


async def run_once(sessions, owner, *, checkpoint_poc=None):
    run = await claim(sessions, owner)
    if not run:
        return False
    runtime_log(logger, logging.INFO, "run_claimed", **reference(run), claim_count=run["claim_count"],
                reclaimed=run["reclaimed"], takeover_count=run["takeover_count"])
    work = asyncio.create_task(produce(sessions, run, checkpoint_poc=checkpoint_poc))
    lease = asyncio.create_task(heartbeat(sessions, run))
    try:
        done, _ = await asyncio.wait({work, lease}, return_when=asyncio.FIRST_COMPLETED)
        for job in done:
            job.result()
    except (SQLAlchemyError, OSError) as error:
        runtime_log(logger, logging.WARNING, "run_storage_error", **reference(run), error_code="STORAGE_ERROR",
                    error_category="runtime", exception_type=type(error).__name__)
        raise
    finally:
        for job in (work, lease):
            job.cancel()
        await asyncio.gather(work, lease, return_exceptions=True)
    return True


async def main():
    configure_runtime_logging()
    engine, sessions = database()
    owner = uuid4()
    retention_days = int(os.getenv("STUDIO_DOCUMENT_RETENTION_DAYS", os.getenv("DOCUMENT_AGENT_RETENTION_DAYS", "0")))
    from .semantic_index import maintain
    indexing = None
    next_sweep = 0.0
    try:
        await require_schema(engine)
        if os.getenv("STUDIO_LOCAL_BGE"):
            indexing = asyncio.create_task(maintain(sessions))
        while True:
            try:
                if retention_days > 0 and time.monotonic() >= next_sweep:
                    await sweep(sessions, retention_days)
                    next_sweep = time.monotonic() + 3600
                if not await run_once(sessions, owner):
                    await asyncio.sleep(0.5)
            except (SQLAlchemyError, OSError):
                logger.warning("Worker database connection failed, retrying")
                await asyncio.sleep(2)
    finally:
        if indexing:
            indexing.cancel()
            await asyncio.gather(indexing, return_exceptions=True)
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
