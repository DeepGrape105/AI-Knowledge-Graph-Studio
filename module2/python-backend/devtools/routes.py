from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from secrets import compare_digest
from studio import debug_calls
from studio.db import Problem, execute, one
from studio.repositories import chat, graph
from studio.runtime_diagnostics import request_diagnostics, run_diagnostics, runtime_metrics


def developer(request: Request):
    value = request.headers.get("X-Developer-Key", "")
    if not value.isascii() or not compare_digest(value, request.app.state.dev_key):
        raise HTTPException(401, "需要独立开发者访问码")
    return request.app.state.owner


Owner = Annotated[UUID, Depends(developer)]
router = APIRouter(prefix="/api/studio/graphs/{graph_id}")


def private_json(data):
    return JSONResponse(jsonable_encoder(data), headers={"Cache-Control": "no-store"})


@router.get("/developer/runs")
async def developer_runs(request: Request, graph_id: UUID, owner: Owner,
                         status: Annotated[str, Query(max_length=24)] = "",
                         offset: Annotated[int, Query(ge=0)] = 0, q: Annotated[str, Query(max_length=120)] = ""):
    async with request.app.state.sessions() as db:
        await graph(db, graph_id, owner)
        items = await debug_calls.history(db, graph_id, owner, offset, q, status)
        return private_json(dict(items=items[:50], more=len(items)>50, capture=debug_calls.enabled()))


@router.get("/chats/{chat_id}/developer/attempts")
async def developer_attempts(request: Request, graph_id: UUID, chat_id: UUID, owner: Owner,
                             request_id: UUID | None = None, run_id: UUID | None = None):
    async with request.app.state.sessions() as db:
        await chat(db, graph_id, chat_id, owner)
        if run_id:
            run = await one(db, """SELECT m.request_id FROM studio_agent_run r
                JOIN studio_agent_task t ON t.id=r.task_id
                JOIN studio_task_revision v ON v.task_id=r.task_id AND v.number=r.revision
                JOIN studio_chat_message m ON m.id=coalesce(r.request_message_id,v.message_id)
                WHERE t.chat_id=:chat AND r.id=:run""", chat=chat_id, run=run_id)
            if not run:
                raise Problem(404, "运行不存在")
            request_id = run["request_id"]
        return private_json(await debug_calls.attempts(db, chat_id, request_id, run_id))


@router.get("/chats/{chat_id}/developer/calls/{call_id}")
async def developer_call(request: Request, graph_id: UUID, chat_id: UUID, owner: Owner, call_id: UUID):
    async with request.app.state.sessions() as db:
        await chat(db, graph_id, chat_id, owner)
        row = await one(db, """SELECT payload FROM studio_debug_call WHERE chat_id=:chat AND id=:id
            AND started_at>now()-interval '24 hours'""", chat=chat_id, id=call_id) if debug_calls.enabled() else None
        if not row:
            raise Problem(404, "调用详情不可用或已过期")
        return private_json(row["payload"])


@router.get("/chats/{chat_id}/requests/{request_id}/diagnostics")
async def diagnose_request(request: Request, graph_id: UUID, chat_id: UUID, request_id: UUID, owner: Owner):
    async with request.app.state.sessions.begin() as db:
        await execute(db, "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        await chat(db, graph_id, chat_id, owner)
        return await request_diagnostics(db, chat_id, request_id)


@router.get("/chats/{chat_id}/runs/{run_id}/diagnostics")
async def diagnose_run(request: Request, graph_id: UUID, chat_id: UUID, run_id: UUID, owner: Owner,
                       after: Annotated[int, Query(ge=0, le=9223372036854775807)] = 0,
                       limit: Annotated[int, Query(ge=1, le=200)] = 100):
    async with request.app.state.sessions.begin() as db:
        await execute(db, "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        await chat(db, graph_id, chat_id, owner)
        return await run_diagnostics(db, chat_id, run_id, after, limit)


@router.get("/chats/{chat_id}/runtime-metrics")
async def read_runtime_metrics(request: Request, graph_id: UUID, chat_id: UUID, owner: Owner,
                               hours: Annotated[int, Query(ge=1, le=720)] = 24):
    async with request.app.state.sessions() as db:
        await chat(db, graph_id, chat_id, owner)
        return await runtime_metrics(db, chat_id, hours)
