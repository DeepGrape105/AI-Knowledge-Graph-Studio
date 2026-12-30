import asyncio
from . import answers, debug_calls, topics
import logging
import os
from time import perf_counter
from uuid import UUID, uuid4, uuid5

from .admission import planning_scope
from .db import Problem, execute, fingerprint, rows
from .documents import Upload, attach, reserve_upload
from .intent import plan_message
from .intent_policy import validate_plan
from .message_dispatcher import dispatch
from .planning_claims import complete_claim, release_claim, replay, require_claim, wait_for_claim
from .repositories import chat, graph
from .runtime_telemetry import elapsed_ms, error_category, planning_requests, runtime_log
from .schemas import Message

logger = logging.getLogger(__name__)


async def planner_context(db, chat_id, selected, conversation, knowledge):
    tasks = await rows(db, """SELECT t.id,t.intent,t.status,t.revision,t.deferred_revision,
        left(v.instructions->>0,400) AS topic, r.status AS active_run_status
        FROM studio_agent_task t
        JOIN studio_task_revision v ON v.task_id=t.id AND v.number=1
        LEFT JOIN studio_agent_run r ON r.task_id=t.id AND r.revision=t.revision
          AND r.status IN ('QUEUED','RUNNING')
        WHERE t.chat_id=:id ORDER BY (t.id=CAST(:selected AS uuid)) DESC, t.created_at DESC, t.id DESC""", id=chat_id, selected=selected)
    return {"chat_title": conversation["title"], "graph_title": knowledge["title"],
            "selected_task_id": selected, "tasks": tasks}


async def submit(sessions, graph_id: UUID, chat_id: UUID, owner: UUID, body: Message, upload: Upload | None = None, *, answer_retry=False):
    if answer_retry and (not body.routing or upload):
        raise Problem(409, "自动重试仅适用于只读问答")
    payload = body.model_dump(mode="json")
    for key in ("routing", "base_revision", "operation", "expected_revision", "expected_status"):
        if payload[key] is None:
            payload.pop(key)
    for key in ("references", "message_ids"):
        if not payload[key]:
            payload.pop(key)
    if not body.routing and (body.operation or body.references or body.message_ids):
        raise Problem(422, "引用需要会话模式")
    if body.base_revision and (body.routing != "reference" or not body.task_id):
        topics.clarify()
    if not body.shared_attachment_ids:
        payload.pop("shared_attachment_ids")  # Preserve existing request receipts.
    digest = fingerprint({"message": payload, "filename": upload.filename,
                          "sha256": upload.sha256} if upload else payload)
    token = uuid4()
    waiting_since = perf_counter()
    previous = await wait_for_claim(sessions, graph_id, chat_id, owner, body.request_id, digest, token)
    if previous is not None:
        return previous
    metrics = {"claim_wait_ms": elapsed_ms(waiting_since), "provider_requests": []}
    try:
        async with sessions() as db:
            conversation = await chat(db, graph_id, chat_id, owner)
            knowledge = await graph(db, graph_id, owner)
            simple = (body.operation == "answer" and body.routing == "new" and not body.task_id
                      and not body.references and not body.message_ids and not body.shared_attachment_ids
                      and answers.independent(body.content))
            context = ({"tasks": [], "selected_task_id": None, "chat_title": conversation["title"],
                        "graph_title": knowledge["title"]} if simple else
                       await planner_context(db, chat_id, body.task_id, conversation, knowledge))
            if body.routing:
                if simple:
                    context.update(history=[], draft=None, refs=[], graph_revision=knowledge["knowledge_revision"],
                                   dialogue={"history": []})
                else:
                    await topics.enrich(db, graph_id, chat_id, body, context, knowledge)
                if not upload and body.operation not in ("answer","explain"):
                    from .network import proposals
                    context["network"] = await proposals(db,graph_id,owner,knowledge["knowledge_revision"])
                    body = await topics.node_choice(db, graph_id, chat_id, body, context)

        # External planning runs with no open database transaction.
        started = perf_counter()
        capture = debug_calls.scope.set((sessions, chat_id, body.request_id, None, None, None))
        trace = planning_requests.set(metrics["provider_requests"])
        deadline = asyncio.get_running_loop().time() + min(18, float(os.getenv("STUDIO_ADMISSION_PLANNER_SECONDS", "10")))
        admission = planning_scope.set((sessions, token, uuid5(chat_id, str(body.request_id)), deadline))
        try:
            if body.routing and not upload:
                plan = topics.shortcut(body, context)
                source = "network" if context.get("focus") else "ui" if body.operation else "explicit"
                if plan is None:
                    if os.getenv("STUDIO_MODEL_URL"):
                        source = "planner"
                        plan = await plan_message(body, context, None)
                    else:
                        source = "offline"
                        plan = topics.offline(body, context)
                if source in ("planner","offline") and len(plan.actions)==1 and not body.references:
                    action = plan.actions[0]
                    semantics = action.semantics or {}
                    labels = semantics.get("nodes",[])
                    if (action.kind=="IMPROVE" and semantics.get("strategy")=="expand"
                            and len(labels)==1 and labels[0] in body.content
                            and not semantics.get("previous_version") and not semantics.get("messages")
                            and action.target.kind=="selected_task" and body.routing=="auto"):
                        async with sessions() as db:
                            body = await topics.node_choice(db,graph_id,chat_id,body,context,labels[0])
                        if context.get("focus") and not body.task_id:
                            from dataclasses import replace
                            plan = replace(plan,actions=(replace(action,kind="CREATE_TASK",target=None),))
                if answer_retry and (len(plan.actions) != 1 or plan.actions[0].kind != "QUESTION"):
                    raise Problem(409, "会话上下文已变化，已停止自动重试。请确认问题后重新发送。",
                                  code="ANSWER_RETRY_CHANGED")
                body, plan = topics.bind(body, context, plan, source)
                async with sessions() as db:
                    body = await topics.resolve_objects(db, chat_id, body, plan, context)
                validate_plan(plan, body.content, upload)
                async with asyncio.timeout(max(0.1, 25 - (perf_counter()-started))):
                    metrics["prepared"] = await answers.prepare(sessions, graph_id, owner, context, plan)
                metrics["routing"] = plan.decision
            else:
                plan = await plan_message(body, context, upload)
        except TimeoutError as error:
            raise Problem(504,"问答超时，请重试",code="ANSWER_TIMEOUT") from error
        finally:
            planning_scope.reset(admission)
            debug_calls.scope.reset(capture)
            planning_requests.reset(trace)
            metrics["plan_ms"] = elapsed_ms(started)
        result = await commit_plan(sessions, graph_id, chat_id, owner, body, upload, digest, token, plan, metrics)
        runtime_log(logger, logging.INFO, "message_dispatched", request_id=body.request_id, chat_id=chat_id,
                    message_id=result["message_id"], run_id=result.get("run_id"), task_id=result.get("task_id"),
                    action_count=len(result["actions"]), plan_ms=metrics["plan_ms"])
        return result
    except Problem as error:
        # An expired planner may fail after its replacement has committed.
        async with sessions.begin() as db:
            await chat(db, graph_id, chat_id, owner, lock=True)
            previous = await replay(db, chat_id, body.request_id, digest)
            if previous is not None:
                return previous
            await release_claim(db, chat_id, body.request_id, token)
        await debug_calls.rejection(sessions, chat_id, body.request_id, error)
        runtime_log(logger, logging.WARNING, "message_dispatch_failed", request_id=body.request_id, chat_id=chat_id,
                    error_code=error.code, error_category=error_category(error.code), status=error.status,
                    planning=metrics)
        raise


async def commit_plan(sessions, graph_id, chat_id, owner, body, upload, digest, token, plan, metrics):
    started = perf_counter()
    async with sessions.begin() as db:
        await chat(db, graph_id, chat_id, owner, lock=True)
        previous = await replay(db, chat_id, body.request_id, digest)
        if previous is not None:
            return previous
        await require_claim(db, chat_id, body.request_id, token)
        source = validate_plan(plan, body.content, upload)
        if source:
            await reserve_upload(db, owner, len(source.payload))
        knowledge = await graph(db, graph_id, owner, lock=True)
        await topics.recheck(db,chat_id,body,plan,knowledge)
        message_id = uuid4()
        actions = plan.ordered()
        intent = "COMPOSITE" if len(actions) > 1 else actions[0].kind
        await execute(db, """INSERT INTO studio_chat_message(id,chat_id,request_id,role,content,intent,fingerprint,created_at)
            VALUES (:id,:chat,:request,'user',:content,:intent,:digest,clock_timestamp())""",
                      id=message_id, chat=chat_id, request=body.request_id, content=body.content,
                      intent=intent, digest=digest)
        if source:
            await attach(db, message_id, source)
        outcomes = await dispatch(db, graph_id, chat_id, message_id, knowledge, body, actions, plan.decision, metrics.pop("prepared", {}))
        result = {"intent": intent, "message_id": str(message_id), "actions": outcomes}
        if body.routing:
            result["context"] = {"routing": body.routing, **(plan.decision or {})}
        if len(outcomes) == 1:
            result["intent"] = outcomes[0]["intent"]
        questions = [outcome for outcome in outcomes if "answer" in outcome]
        if questions:
            result["answer"] = questions[-1]["answer"]
        tasks = [outcome for outcome in outcomes if "task_id" in outcome]
        if body.shared_attachment_ids:
            if intent!="CREATE_TASK" or len(tasks)!=1:
                raise Problem(422,"共享资料仅适用于单个新建任务")
            shared = await rows(db, """SELECT a.message_id,d.id,d.content_sha256
                FROM studio_attachment a JOIN studio_chat_message m ON m.id=a.message_id
                JOIN studio_chat c ON c.id=m.chat_id
                JOIN v1_document_import d ON d.id=a.document_id AND d.content_sha256=a.sha256
                WHERE a.message_id=ANY(CAST(:ids AS uuid[])) AND c.owner_user_id=:owner
                AND c.graph_id=:graph AND d.owner_user_id=:owner AND d.graph_id=:graph
                AND d.status='CANDIDATES_READY' AND d.payload_purged_at IS NULL
                AND a.purged_at IS NULL FOR SHARE OF a,d""",
                owner=owner,graph=graph_id,ids=body.shared_attachment_ids)
            if len(shared)!=len(set(body.shared_attachment_ids)):
                raise Problem(422,"共享资料不可用")
            # Preserve the first explicitly selected origin for duplicate uploads.
            for item in sorted(shared,key=lambda row:body.shared_attachment_ids.index(row["message_id"])):
                await execute(db, """INSERT INTO studio_document_grant
                    (task_id,document_id,owner_user_id,document_sha256,source_message_id)
                    VALUES (:task,:doc,:owner,:sha,:source) ON CONFLICT DO NOTHING""",
                    task=tasks[0]["task_id"],doc=item["id"],owner=owner,sha=item["content_sha256"],
                    source=item["message_id"])
        if tasks:
            # Existing clients use the last affected task to update the selection.
            last = tasks[-1]
            result.update({key: last[key] for key in ("task_id", "run_id", "revision", "mode", "parent_task_id")
                           if key in last})
        await execute(db, """UPDATE studio_chat_message SET response=:result,intent=:intent,
            planning_metrics=:metrics WHERE id=:id""", id=message_id, result=result, intent=result["intent"],
                      metrics={**metrics, "dispatch_ms": elapsed_ms(started)}, json_fields=("result", "metrics"))
        await complete_claim(db, chat_id, body.request_id, token)
        return result
