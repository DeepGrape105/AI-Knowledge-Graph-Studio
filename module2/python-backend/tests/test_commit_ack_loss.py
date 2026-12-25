import asyncio
from contextlib import asynccontextmanager, suppress
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from studio import worker
from studio.changesets import finalize
from studio.db import execute, one
from studio.schemas import Finalize
from studio.step_executor import StepExecutor
from test_studio import scenario
from test_workflow_replay import ModelStub, expire, finish_task


async def packet(reader, *, startup=False):
    kind = b"" if startup else await reader.readexactly(1)
    length = await reader.readexactly(4)
    payload = await reader.readexactly(int.from_bytes(length, "big") - 4)
    return kind, payload, kind + length + payload


class CommitAckProxy:
    """A plaintext loopback relay for an isolated PostgreSQL test database."""

    def __init__(self, target):
        assert target.host in {"127.0.0.1", "localhost"}
        self.target = target
        self.armed = False
        self.commits = []

    async def handle(self, client_read, client_write):
        server_read, server_write = await asyncio.open_connection(self.target.host, self.target.port or 5432)
        suppress_commit = False
        committed = False

        async def to_postgres():
            nonlocal suppress_commit
            _, startup, wire = await packet(client_read, startup=True)
            assert startup[:4] == b"\x00\x03\x00\x00", "use a plaintext PG v3 connection"
            server_write.write(wire)
            await server_write.drain()
            while True:
                tag, payload, wire = await packet(client_read)
                if self.armed and tag == b"Q" and payload.rstrip(b"\0").strip().rstrip(b";").upper() == b"COMMIT":
                    suppress_commit = True
                    self.armed = False
                server_write.write(wire)
                await server_write.drain()

        async def to_client():
            nonlocal committed
            while True:
                tag, payload, wire = await packet(server_read)
                if not suppress_commit:
                    client_write.write(wire)
                    await client_write.drain()
                elif tag == b"C" and payload == b"COMMIT\0":
                    committed = True
                elif tag == b"Z":
                    self.commits.append((committed, payload))
                    client_write.transport.abort()
                    return

        # Use separate tasks for the two directions. Closing a poisoned connection cannot
        # leave either side waiting indefinitely for its peer.
        pipes = [asyncio.create_task(to_postgres()), asyncio.create_task(to_client())]
        try:
            await asyncio.wait(pipes, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for pipe in pipes:
                pipe.cancel()
            await asyncio.gather(*pipes, return_exceptions=True)
            for writer in (client_write, server_write):
                writer.close()
                with suppress(ConnectionError):
                    await writer.wait_closed()

    @asynccontextmanager
    async def sessions(self):
        async with await asyncio.start_server(self.handle, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            engine = create_async_engine(self.target.set(host="127.0.0.1", port=port), connect_args={"ssl": False})
            try:
                async with engine.connect() as db:
                    await execute(db, "SELECT 1")
                self.armed = True
                yield async_sessionmaker(engine, expire_on_commit=False)
            finally:
                await engine.dispose()
        assert self.commits == [(True, b"I")], "PostgreSQL must confirm COMMIT and return to idle"


@scenario
async def test_wire_commit_loss_replays_budget_candidate_event_and_knowledge_revision(f):
    task = await f.submit("脑暴：海洋数据")
    meter_proxy = CommitAckProxy(f.engine.url)
    publish_proxy = CommitAckProxy(f.engine.url)
    finalize_proxy = CommitAckProxy(f.engine.url)
    stub = ModelStub()
    run_id = UUID(task["run_id"])
    original_complete = StepExecutor.complete
    original_finish = worker.finish
    settlement = None
    publication = None

    async def lose_settlement_ack(self, step, *args, **kwargs):
        nonlocal settlement
        if step["step_key"] != "generate/model":
            return await original_complete(self, step, *args, **kwargs)
        settlement = (self, step, args, kwargs)
        async with meter_proxy.sessions() as sessions:
            proxied = StepExecutor(sessions, self.run, self.lock, self.policy, durable_budget=True)
            return await original_complete(proxied, step, *args, **kwargs)

    async def lose_publish_ack(_sessions, run, operations, **kwargs):
        nonlocal publication
        publication = (run, operations, kwargs)
        async with publish_proxy.sessions() as sessions:
            return await original_finish(sessions, run, operations, **kwargs)

    async with stub.serve(embedding=False) as patch:
        with pytest.MonkeyPatch.context() as faults:
            faults.setattr(StepExecutor, "complete", lose_settlement_ack)
            with pytest.raises(DBAPIError):
                await asyncio.wait_for(worker.run_once(f.sessions, f.worker), 15)
        assert meter_proxy.commits == [(True, b"I")]
        async with f.sessions() as db:
            result = await one(db, """SELECT s.status,a.budget_state,a.total_tokens,b.model_calls,b.charged_tokens
                FROM studio_agent_step s JOIN studio_agent_step_attempt a ON a.step_id=s.id
                JOIN studio_run_budget b ON b.run_id=a.run_id WHERE a.run_id=:run AND s.step_key='generate/model'""",
                               run=run_id)
        assert result == {"status": "SUCCEEDED", "budget_state": "SETTLED", "total_tokens": 17,
                          "model_calls": 2, "charged_tokens": 34}
        executor, step, args, options = settlement
        repeated = await original_complete(executor, step, *args, **options)
        assert repeated["status"] == "SUCCEEDED"
        await expire(f, run_id)
        patch.setattr(worker, "finish", lose_publish_ack)
        with pytest.raises(DBAPIError):
            await asyncio.wait_for(worker.run_once(f.sessions, uuid4()), 15)
        assert publish_proxy.commits == [(True, b"I")]
    assert stub.calls == {"research/1": 1, "generate": 1}
    state = await finish_task(f, task)
    assert state["status"] == "REVIEW"
    run, operations, options = publication
    receipt = await original_finish(f.sessions, run, operations, **options)
    assert str(receipt["id"]) == state["change_set_id"] and run["generation"] == 2

    url, body = f.finalize(state)
    with pytest.raises(DBAPIError):
        async with finalize_proxy.sessions() as sessions, sessions.begin() as db:
            await finalize(db, f.graph, f.chat, f.owner, receipt["id"], Finalize.model_validate(body))
    assert finalize_proxy.commits == [(True, b"I")]
    replay = await f.client.post(url, json=body)
    assert replay.status_code == 200 and replay.json()["knowledge_revision"] == 1
    async with f.sessions() as db:
        counts = await one(db, """SELECT
            (SELECT count(*) FROM studio_change_set WHERE run_id=:run) AS candidates,
            (SELECT count(*) FROM studio_event_log WHERE chat_id=:chat AND event_type='candidate') AS candidate_events,
            (SELECT count(*) FROM studio_event_log WHERE chat_id=:chat AND event_type='finalized') AS finalized_events,
            (SELECT count(*) FROM studio_finalize_receipt WHERE change_set_id=:candidate) AS receipts,
            (SELECT count(*) FROM v1_revision_journal WHERE graph_id=:graph AND domain='KNOWLEDGE' AND revision>0) AS revisions,
            (SELECT count(*) FROM studio_task_revision WHERE task_id=:task) AS task_revisions,
            (SELECT count(*) FROM studio_event_log WHERE chat_id=:chat AND event_type='step'
                AND payload->>'step_key'='generate/model' AND payload->>'status'='SUCCEEDED') AS generation_success_events,
            (SELECT count(*) FROM studio_agent_step_attempt WHERE run_id=:run AND budget_state='SETTLED') AS settlements,
            (SELECT charged_tokens FROM studio_run_budget WHERE run_id=:run) AS tokens""",
                           run=run_id, chat=f.chat, candidate=receipt["id"], graph=f.graph, task=run["task_id"])
    assert counts == {"candidates": 1, "candidate_events": 1, "finalized_events": 1, "receipts": 1,
                      "revisions": 1, "task_revisions": 1, "generation_success_events": 1,
                      "settlements": 2, "tokens": 34}


@scenario
async def test_wire_reservation_ack_loss_stays_unknown_without_dispatch(f):
    task = await f.submit("脑暴：海洋数据")
    run_id = UUID(task["run_id"])
    proxy = CommitAckProxy(f.engine.url)
    stub = ModelStub()
    original_register = StepExecutor.register_request

    async def lose_reservation_ack(self, step, number, estimated_tokens):
        assert step["step_key"] == "research/1/model"
        async with proxy.sessions() as sessions:
            proxied = StepExecutor(sessions, self.run, self.lock, self.policy, durable_budget=True)
            await original_register(proxied, step, number, estimated_tokens)

    async with stub.serve(embedding=False) as patch:
        patch.setattr("studio.retry_policy.uniform", lambda _low, _high: 0)
        with pytest.MonkeyPatch.context() as faults:
            faults.setattr(StepExecutor, "register_request", lose_reservation_ack)
            with pytest.raises(DBAPIError):
                await asyncio.wait_for(worker.run_once(f.sessions, f.worker), 15)
        assert proxy.commits == [(True, b"I")] and not stub.calls
        await expire(f, run_id)
        assert await worker.run_once(f.sessions, uuid4())
    assert stub.calls == {"research/1": 1, "generate": 1}
    assert (await finish_task(f, task))["status"] == "REVIEW"
    async with f.sessions() as db:
        saved = await one(db, """SELECT a.status,a.budget_state,a.reserved_tokens,b.charged_tokens,b.model_calls
            FROM studio_agent_step_attempt a JOIN studio_run_budget b ON b.run_id=a.run_id
            WHERE a.run_id=:run AND a.generation=1 AND a.model_requests=1""", run=run_id)
    assert saved["status"] == "ABANDONED" and saved["budget_state"] == "UNKNOWN"
    assert saved["model_calls"] == 3 and saved["charged_tokens"] == saved["reserved_tokens"] + 34
