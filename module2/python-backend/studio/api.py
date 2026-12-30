import asyncio
import json
import time
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, File, Form, Header, Path, Query, Request, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.exc import SQLAlchemyError

from . import live_draft
from . import materials
from .activity import VISIBLE, activity, hydrate
from .changesets import finalize
from .regenerate import regenerate
from .auth import Owner, configure as configure_auth, principal, router as auth_router
from .assertions import load as load_assertion
from .assertion_history import preview as preview_assertion, propose as propose_assertion_restore
from .conversation import submit
from .db import Problem, database, execute, one, rows
from .document_retry import retry_document
from .documents import MAX_FILE_BYTES, inspect
from .history import knowledge_history, restore_candidate
from .graph_api import router as graph_router
from .migrate import require_schema
from .repositories import chat, graph
from .runtime_telemetry import configure_runtime_logging
from .schemas import AssertionRestore, CreateChat, Finalize, Message

router = APIRouter(prefix="/api/studio/graphs/{graph_id}")


@router.get("/shared-materials")
async def shared_materials(request: Request, graph_id: UUID, owner: Owner,
                           offset: Annotated[int, Query(ge=0, le=2147483647)] = 0):
    async with request.app.state.sessions() as db:
        await graph(db,graph_id,owner)
        return JSONResponse(jsonable_encoder(await materials.catalog(db,owner,graph_id,offset)),
                            headers={"Cache-Control":"no-store"})


@router.get("/chats/{chat_id}/changesets/{candidate_id}/references")
async def references(request: Request, graph_id: UUID, chat_id: UUID, candidate_id: UUID, owner: Owner):
    async with request.app.state.sessions.begin() as db:
        await chat(db,graph_id,chat_id,owner)
        return JSONResponse(jsonable_encoder(await materials.references(db,owner,graph_id,chat_id,candidate_id)),
                            headers={"Cache-Control":"no-store"})


@router.get("/review-scene")
async def review_scene(request: Request, graph_id: UUID, owner: Owner):
    """Read-only projection metadata. Never included in planner or finalize inputs."""
    from .network import preview, proposals
    async with request.app.state.sessions.begin() as db:
        current = await graph(db, graph_id, owner)
        rev = current["knowledge_revision"]
        branches = preview(await proposals(db, graph_id, owner, rev, display=True))
        receipt = await rows(db, """SELECT t.id AS task_id,c.revision,c.base_knowledge_revision,
                c.operations,r.decisions
            FROM studio_finalize_receipt r JOIN studio_change_set c ON c.id=r.change_set_id
            JOIN studio_agent_task t ON t.id=c.task_id JOIN studio_chat s ON s.id=t.chat_id
            WHERE s.graph_id=:g AND s.owner_user_id=:owner AND t.intent!='RESTORE'
              AND r.result_knowledge_revision=:rev AND c.base_knowledge_revision=:rev-1
            ORDER BY r.created_at DESC LIMIT 1""", g=graph_id, owner=owner, rev=rev)
        last = preview(receipt)[0] if receipt else None
        if last:
            last["skipped"] = [k for k,v in receipt[0]["decisions"].items() if v == "REJECTED"]
        return JSONResponse(jsonable_encoder(dict(revision=rev, branches=branches, last=last)),
                            headers={"Cache-Control":"no-store"})


@router.get("/chats")
async def list_chats(request: Request, graph_id: UUID, owner: Owner):
    async with request.app.state.sessions() as db:
        await graph(db, graph_id, owner)
        return await rows(db, """SELECT id,title FROM studio_chat WHERE graph_id=:id AND owner_user_id=:owner
                                 ORDER BY created_at,id""", id=graph_id, owner=owner)


@router.post("/chats")
async def create_chat(request: Request, graph_id: UUID, owner: Owner, body: CreateChat):
    async with request.app.state.sessions.begin() as db:
        await graph(db, graph_id, owner)
        await execute(db, """INSERT INTO studio_chat(id,graph_id,owner_user_id,title) VALUES (:id,:graph,:owner,:title)
                            ON CONFLICT(id) DO NOTHING""",
                      id=body.id, graph=graph_id, owner=owner, title=body.title)
        result = await chat(db, graph_id, body.id, owner)
        if result["title"] != body.title:
            raise Problem(409, "会话 ID 已用于其他会话")
        return {"id": body.id, "title": body.title}


@router.get("/chats/{chat_id}")
async def state(request: Request, graph_id: UUID, chat_id: UUID, owner: Owner):
    async with request.app.state.sessions.begin() as db:
        await chat(db, graph_id, chat_id, owner, lock=True)
        messages = await rows(db, """SELECT m.id,role,content,intent,a.filename,
                                     m.response->>'task_id' AS task_id,m.response->'revision' AS revision,
                                     m.response->'context' AS context,
                                     CASE WHEN role='assistant' THEN 'markdown' ELSE 'text' END AS format FROM studio_chat_message m
                                     LEFT JOIN studio_attachment a ON a.message_id=m.id WHERE m.chat_id=:id
                                     ORDER BY m.created_at DESC,m.role,m.id LIMIT 100""", id=chat_id)
        tasks = await rows(db, """SELECT t.id,t.intent,t.status,t.revision,t.deferred_revision,t.parent_task_id,
                                  left(origin.instructions->>0,80) AS topic,
                                  ARRAY(SELECT s.revision FROM studio_change_set s WHERE s.task_id=t.id
                                      AND s.status='SUPERSEDED' ORDER BY s.revision DESC LIMIT 20) AS versions,
                                  latest.id AS run_id,latest.status='SUPERSEDED' AS stopped,latest.outcome,latest.outcome_message,
                                  c.id AS change_set_id,c.snapshot_hash,c.snapshot_version,
                                  CASE WHEN c.status='PENDING' THEN c.operations END AS operations,
                                  c.base_knowledge_revision
                                  FROM studio_agent_task t
                                  JOIN studio_task_revision origin ON origin.task_id=t.id AND origin.number=1
                                  LEFT JOIN LATERAL (SELECT r.id,r.status,r.outcome,r.outcome_message
                                    FROM studio_agent_run r WHERE r.task_id=t.id AND r.revision=t.revision
                                    ORDER BY r.created_at DESC,r.id DESC LIMIT 1) latest ON true
                                  LEFT JOIN studio_change_set c
                                  ON c.task_id=t.id AND c.status IN ('PENDING','FINALIZED') WHERE t.chat_id=:id
                                  ORDER BY t.created_at DESC,t.id DESC LIMIT 100""", id=chat_id)
        await hydrate(db, chat_id, tasks)
        cursor = await one(db, "SELECT coalesce(max(id),0) AS id FROM studio_event_log WHERE chat_id=:id", id=chat_id)
        current = await graph(db, graph_id, owner)
        from .network import proposals, preview
        network = preview(await proposals(db,graph_id,owner,current["knowledge_revision"],display=True))
        return {"messages": list(reversed(messages)), "network":network, "tasks": tasks, "cursor": str(cursor["id"]),
                "knowledge_revision": current["knowledge_revision"]}


@router.get("/chats/{chat_id}/tasks/{task_id}/versions/{version}")
async def historical_candidate(request: Request, graph_id: UUID, chat_id: UUID, task_id: UUID,
                               version: int, owner: Owner):
    from .topics import snapshot
    async with request.app.state.sessions.begin() as db:
        await chat(db, graph_id, chat_id, owner)
        item = await snapshot(db, chat_id, task_id, version)
        if not item:
            raise Problem(404, "没有找到该版本的候选")
        return item


@router.post("/chats/{chat_id}/messages")
async def send(request: Request, graph_id: UUID, chat_id: UUID, owner: Owner, body: Message):
    return await submit(request.app.state.sessions, graph_id, chat_id, owner, body,
                        answer_retry=request.headers.get("X-Studio-Answer-Retry") == "1")


@router.post("/chats/{chat_id}/attachments")
async def upload_message(request: Request, graph_id: UUID, chat_id: UUID, owner: Owner,
                         attachment: Annotated[UploadFile, File()], request_id: Annotated[UUID, Form()],
                         content: Annotated[str, Form(max_length=16000)] = ""):
    upload = inspect(attachment.filename or "", attachment.content_type or "",
                     await attachment.read(MAX_FILE_BYTES + 1))
    body = Message(request_id=request_id, content=content.strip() or "从附件抽取知识")
    return await submit(request.app.state.sessions, graph_id, chat_id, owner, body, upload)


@router.post("/chats/{chat_id}/tasks/{task_id}/stop")
async def stop_run(request: Request, graph_id: UUID, chat_id: UUID, task_id: UUID,
                   owner: Owner, run_id: UUID, revision: int):
    from .retry_policy import DOCUMENT_RETRY
    from .step_executor import abandon_attempts
    from .repositories import event
    async with request.app.state.sessions.begin() as db:
        await chat(db,graph_id,chat_id,owner,lock=True)
        run = await one(db, """SELECT r.*,t.chat_id,t.deferred_revision FROM studio_agent_run r
            JOIN studio_agent_task t ON t.id=r.task_id
            WHERE t.chat_id=:chat AND t.id=:task AND r.id=:run AND r.revision=:version
            AND t.revision=r.revision FOR UPDATE OF r,t""",chat=chat_id,task=task_id,run=run_id,version=revision)
        if not run or run["status"] not in ("QUEUED","RUNNING","SUPERSEDED"):
            raise Problem(409,"运行状态已变化，请刷新")
        if run["status"]!="SUPERSEDED":
            await abandon_attempts(db,run,DOCUMENT_RETRY,terminal_error="SUPERSEDED")
            await execute(db, """UPDATE studio_agent_run SET status='SUPERSEDED',generation=generation+1,
                lease_owner=NULL,lease_until=NULL WHERE id=:id""",id=run_id)
            await execute(db, """UPDATE studio_agent_task SET status='FAILED',deferred_revision=NULL
                WHERE id=:id""",id=task_id)
            await event(db,chat_id,"run_finished",task_id=str(task_id),run_id=str(run_id),
                        revision=revision,status="SUPERSEDED",error_code="USER_STOPPED")
        return {"stopped":True}


@router.post("/chats/{chat_id}/tasks/{task_id}/retry")
async def recover_document(request: Request, graph_id: UUID, chat_id: UUID, task_id: UUID,
                           owner: Owner, request_id: UUID):
    async with request.app.state.sessions.begin() as db:
        return await retry_document(db, graph_id, chat_id, owner, task_id, request_id)


@router.post("/chats/{chat_id}/changesets/{candidate_id}/regenerate")
async def regenerate_candidate(request: Request, graph_id: UUID, chat_id: UUID, candidate_id: UUID, owner: Owner):
    async with request.app.state.sessions.begin() as db:
        return await regenerate(db, graph_id, chat_id, owner, candidate_id)


@router.post("/chats/{chat_id}/changesets/{candidate_id}/finalize")
async def apply(request: Request, graph_id: UUID, chat_id: UUID, candidate_id: UUID, owner: Owner, body: Finalize):
    async with request.app.state.sessions.begin() as db:
        return await finalize(db, graph_id, chat_id, owner, candidate_id, body)


@router.get("/chats/{chat_id}/changesets/{candidate_id}/observations")
async def observations(request: Request, graph_id: UUID, chat_id: UUID, candidate_id: UUID, owner: Owner):
    async with request.app.state.sessions() as db:
        await chat(db, graph_id, chat_id, owner)
        return await rows(db, """SELECT o.id,o.tool,o.input,o.output,o.generation,o.created_at
            FROM studio_change_set c JOIN studio_agent_task t ON t.id=c.task_id
            JOIN studio_agent_run r ON r.id=c.run_id
            JOIN studio_tool_observation o ON o.run_id=r.id AND o.revision=c.revision AND o.generation=r.generation
            WHERE c.id=:candidate AND t.chat_id=:chat ORDER BY o.created_at,o.id LIMIT 100""",
                          candidate=candidate_id, chat=chat_id)


@router.get("/history/knowledge")
async def history(request: Request, graph_id: UUID, owner: Owner,
                  before: Annotated[int, Query(ge=1, le=9223372036854775807)] = 9223372036854775807):
    async with request.app.state.sessions() as db:
        return await knowledge_history(db, graph_id, owner, before)


@router.get("/assertions/{assertion_id}")
async def read_assertion(request: Request, graph_id: UUID, assertion_id: UUID, owner: Owner):
    async with request.app.state.sessions() as db:
        await graph(db, graph_id, owner)
        result = await load_assertion(db, graph_id, assertion_id)
        if result is None:
            raise Problem(404, "断言不存在")
        return result


@router.get("/assertions")
async def list_assertions(request: Request, graph_id: UUID, owner: Owner,
                          q: Annotated[str, Query(max_length=200)] = "",
                          after: UUID | None = None):
    async with request.app.state.sessions() as db:
        await graph(db, graph_id, owner)
        return await rows(db, """SELECT id,description,entity_version,deleted_at IS NOT NULL AS deleted
            FROM v1_canonical_assertion WHERE graph_id=:graph AND (CAST(:after AS uuid) IS NULL OR id>:after)
            AND (:q='' OR position(lower(:q) in lower(coalesce(description,'')))>0 OR id::text=:q)
            ORDER BY id LIMIT 51""", graph=graph_id, q=q, after=after)


@router.get("/assertions/{assertion_id}/versions")
async def assertion_versions(request: Request, graph_id: UUID, assertion_id: UUID, owner: Owner,
                             before: Annotated[int, Query(ge=1, le=9223372036854775807)] = 9223372036854775807):
    async with request.app.state.sessions() as db:
        await graph(db, graph_id, owner)
        return await rows(db, """SELECT entity_version,knowledge_revision,created_at FROM v1_assertion_version
            WHERE graph_id=:graph AND assertion_id=:id AND entity_version<:before
            ORDER BY entity_version DESC LIMIT 50""", graph=graph_id, id=assertion_id, before=before)


AssertionVersion = Annotated[int, Path(ge=1, le=9223372036854775807)]


@router.get("/assertions/{assertion_id}/versions/{version}")
async def historical_assertion(request: Request, graph_id: UUID, assertion_id: UUID,
                               version: AssertionVersion, owner: Owner):
    async with request.app.state.sessions.begin() as db:
        return await preview_assertion(db, graph_id, owner, assertion_id, version)


@router.post("/chats/{chat_id}/assertions/{assertion_id}/versions/{version}/restore")
async def restore_assertion(request: Request, graph_id: UUID, chat_id: UUID, assertion_id: UUID,
                            version: AssertionVersion, owner: Owner, body: AssertionRestore):
    async with request.app.state.sessions.begin() as db:
        return await propose_assertion_restore(db, graph_id, chat_id, owner, assertion_id, version, body)


@router.post("/chats/{chat_id}/restore/{source_id}")
async def restore(request: Request, graph_id: UUID, chat_id: UUID, source_id: UUID, owner: Owner, request_id: UUID):
    async with request.app.state.sessions.begin() as db:
        return await restore_candidate(db, graph_id, chat_id, owner, source_id, request_id)


async def event_stream(sessions, chat_id, cursor, expires, *, scope=None):
    last_revision = None
    last_network = 0
    next_network_check = 0.0
    cutoff = min(expires, time.time() + 30)
    next_keepalive = 0.0
    while time.time() < cutoff:
        async with sessions() as db:
            events = await rows(db, f"""SELECT id,created_at,event_type,payload FROM studio_event_log
                                       WHERE chat_id=:chat AND id>:cursor
                                       AND (event_type NOT IN ('run_claimed','run_yielded','run_finished','progress','step')
                                            OR {VISIBLE} OR (event_type='run_finished' AND payload->>'status'='DONE'))
                                       ORDER BY id LIMIT 100""",
                                chat=chat_id, cursor=cursor)
            if scope:
                current = await graph(db, *scope)
                if time.monotonic() >= next_network_check:
                    next_network_check = time.monotonic() + 2
                    signal = await one(db, """SELECT coalesce(max(e.id),0) AS latest
                        FROM studio_chat s JOIN studio_event_log e ON e.chat_id=s.id
                        WHERE s.graph_id=:g AND s.owner_user_id=:owner AND s.id<>:chat
                        AND e.event_type IN ('candidate','finalized','failed','queued','run_finished')""",
                        g=scope[0],owner=scope[1],chat=chat_id)
                    current["network_signal"] = signal["latest"]
        # A revision is a live graph signal, not a durable chat event. Never advance Last-Event-ID.
        if scope and current["knowledge_revision"] != last_revision:
            last_revision = current["knowledge_revision"]
            yield f"event: knowledge_revision\ndata: {last_revision}\n\n"
        if scope and "network_signal" in current and current["network_signal"] != last_network:
            last_network = current["network_signal"]
            yield f"event: network_revision\ndata: {last_network}\n\n"
        for entry in events:
            cursor = entry["id"]
            if entry["event_type"] in ("progress", "step"):
                payload = activity(entry)
                entry["event_type"] = "progress"
            else:
                # Other events invalidate the client snapshot. Keep internal fields on the server.
                payload = {k:entry["payload"][k] for k in ("task_id","run_id","revision","operation_count","change_set_id")
                           if k in entry["payload"]}
            data = json.dumps(payload, ensure_ascii=False)
            yield f"id: {cursor}\nevent: {entry['event_type']}\ndata: {data}\n\n"
        if events:
            continue
        now = time.monotonic()
        if now >= next_keepalive:
            yield ": keepalive\n\n"
            next_keepalive = now + 10
        await asyncio.sleep(0.5)


@router.get("/chats/{chat_id}/events")
async def stream(request: Request, graph_id: UUID, chat_id: UUID, identity=Depends(principal),
                 last_event_id: Annotated[int, Header(ge=0, le=9223372036854775807)] = 0):
    owner, expires = identity
    sessions = request.app.state.sessions
    async with sessions() as db:
        await chat(db, graph_id, chat_id, owner)
    source = event_stream(sessions, chat_id, last_event_id, expires, scope=(graph_id, owner))
    if live_draft.enabled():
        source = request.app.state.drafts.merge(chat_id, source)
    return StreamingResponse(source, media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_runtime_logging()
    configure_auth(app)
    engine, app.state.sessions = database()
    app.state.engine = engine
    try:
        await require_schema(engine)
        app.state.drafts = live_draft.Hub()
        listener = asyncio.create_task(app.state.drafts.listen(engine)) if live_draft.enabled() else None
        try:
            yield
        finally:
            if listener:
                listener.cancel()
                await asyncio.gather(listener, return_exceptions=True)
    finally:
        await engine.dispose()


app = FastAPI(title="AI Knowledge Graph Studio", lifespan=lifespan)
app.include_router(auth_router)
app.include_router(router)
app.include_router(graph_router)


@app.get("/health/ready", include_in_schema=False)
async def readiness(request: Request):
    try:
        await require_schema(request.app.state.engine)
    except (RuntimeError, SQLAlchemyError, OSError):
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ready"}


@app.exception_handler(Problem)
async def handle_problem(_request: Request, error: Problem):
    from .answers import AnswerRateLimit
    if isinstance(error, AnswerRateLimit):
        return JSONResponse({"detail": error.detail, "code": error.code, "retry_after": error.retry_after,
                             "retryable": error.retryable, "minute_limit": error.minute_limit},
                            status_code=429, headers={"Retry-After":str(error.retry_after)})
    payload = {"detail": error.detail}
    if error.code:
        payload["code"] = error.code
    return JSONResponse(payload, status_code=error.status,
                        headers={"WWW-Authenticate": "Bearer"} if error.status == 401 else None)
