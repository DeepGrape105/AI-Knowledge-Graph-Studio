import asyncio
import json
import sys
from collections import Counter
from contextlib import asynccontextmanager
from uuid import uuid4

import httpx
import pytest

from studio import worker
from studio.db import execute, one, rows
from studio.provider import Budget, Provider
from studio.retry_policy import DOCUMENT_RETRY
from studio.run_budget import initialize_budget
from studio.step_executor import LeaseLost, StepExecutor, StepInput
from test_step_execution import advance_retry_clock, attach
from test_studio import scenario


def call_tool(name, arguments, call_id):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


class ModelStub:
    def __init__(self, tools=(), candidate=None):
        self.tools = list(tools)
        self.candidate = candidate or {"concepts": [{"label": "海湾容量", "definition": "估计值"}], "relations": []}
        self.calls = Counter()
        self.fail_once = {}
        self.held = None
        self.received = asyncio.Event()
        self.release = asyncio.Event()

    async def handle(self, reader, writer):
        try:
            headers = (await reader.readuntil(b"\r\n\r\n")).decode().split("\r\n")
            length = next(int(line.split(":", 1)[1]) for line in headers if line.lower().startswith("content-length:"))
            body = json.loads(await reader.readexactly(length))
            if "input" in body:
                key = "embed/tool" if body["input"][0] == "工具检索" else "embed/prepare"
                response = {"data": [{"index": i, "embedding": [1.0, 0.0]} for i in range(len(body["input"]))]}
            elif body.get("tools"):
                key = "research/2" if any(item["role"] == "tool" for item in body["messages"]) else "research/1"
                message = {"tool_calls": self.tools} if key == "research/1" and self.tools else {"content": "ready"}
                response = {"choices": [{"message": message}]}
            else:
                key = "generate"
                data = self.candidate
                if "CandidateDraft" in body["messages"][0]["content"]:
                    data = {"outcome": "CANDIDATES", **data}
                response = {"choices": [{"message": {"content": json.dumps(data)}}]}
            self.calls[key] += 1
            if key == self.held and self.calls[key] == 1:
                self.received.set()
                await self.release.wait()
            failure = self.fail_once.get(key) if self.calls[key] == 1 else None
            status = f"{failure} Error" if failure else "200 OK"
            response["usage"] = {"total_tokens": 17}
            encoded = json.dumps(response).encode()
            writer.write(f"HTTP/1.1 {status}\r\nContent-Length: {len(encoded)}\r\nContent-Type: application/json\r\n"
                         "Retry-After: 60\r\nConnection: close\r\n\r\n".encode() + encoded)
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    @asynccontextmanager
    async def serve(self, *, embedding=True, model=True):
        async with await asyncio.start_server(self.handle, "127.0.0.1", 0) as server:
            url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            with pytest.MonkeyPatch.context() as patch:
                if model:
                    patch.setenv("STUDIO_MODEL_URL", url + "/chat")
                    patch.setenv("STUDIO_MODEL_NAME", "replay-fixture")
                if embedding:
                    patch.setenv("STUDIO_EMBEDDING_URL", url + "/embed")
                    patch.setenv("STUDIO_EMBEDDING_MODEL", "embed-fixture")
                yield patch


async def seed_concept(f):
    concept = uuid4()
    async with f.sessions.begin() as db:
        await execute(db, "INSERT INTO v1_concept(id,graph_id,label,definition) VALUES (:id,:graph,'海洋数据','建模')",
                      id=concept, graph=f.graph)
    return concept


async def expire(f, run_id):
    async with f.sessions.begin() as db:
        await execute(db, """UPDATE studio_agent_run SET lease_until=clock_timestamp()-interval '1 second'
            WHERE id=CAST(:run AS uuid)""", run=str(run_id))


async def finish_task(f, task):
    return next(row for row in (await f.state())["tasks"] if row["id"] == task["task_id"])


async def kill_after_commit(f, task, checkpoint):
    child = await asyncio.create_subprocess_exec(sys.executable, "-B", "-c", """
import asyncio
import sys
from uuid import uuid4
from studio import worker
from studio.agent import Agent
from studio.db import database
from studio.step_executor import StepExecutor

boundary = sys.argv[1]
complete = StepExecutor.complete
research = Agent.research
check = worker.check
finish = worker.finish

async def stop_here():
    print('FAULT_BOUNDARY_REACHED', flush=True)
    await asyncio.Event().wait()

async def pause_after_commit(self, *args, **kwargs):
    state = await complete(self, *args, **kwargs)
    if boundary.startswith('research/') and state['step_key'] == boundary and state['status'] == 'SUCCEEDED':
        await stop_here()
    return state

async def before_first_research(self, context):
    if boundary == 'prepare/subgraph':
        await stop_here()
    return await research(self, context)

async def before_validate(sessions, run, stage=None, **details):
    if boundary == 'generate/model' and stage == 'validating':
        await stop_here()
    return await check(sessions, run, stage, **details)

async def before_publish(sessions, run, operations=None, **kwargs):
    if boundary == 'validate/candidate' and operations:
        await stop_here()
    return await finish(sessions, run, operations, **kwargs)

async def main():
    StepExecutor.complete = pause_after_commit
    Agent.research = before_first_research
    worker.check = before_validate
    worker.finish = before_publish
    engine, sessions = database()
    try:
        await worker.run_once(sessions, uuid4())
    finally:
        await engine.dispose()

asyncio.run(main())
""", checkpoint, stdout=asyncio.subprocess.PIPE)
    try:
        marker = await asyncio.wait_for(child.stdout.readline(), 20)
        assert marker.strip() == b"FAULT_BOUNDARY_REACHED"
        async with f.sessions() as db:
            saved = await one(db, """SELECT result FROM studio_agent_step
                WHERE task_id=CAST(:task AS uuid) AND step_key=:key AND status='SUCCEEDED'""",
                              task=task["task_id"], key=checkpoint)
        assert saved is not None
    finally:
        if child.returncode is None:
            child.kill()
        await asyncio.wait_for(child.wait(), 5)
    await expire(f, task["run_id"])
    return saved["result"]


@pytest.mark.parametrize("boundary", ["prepare/subgraph", "research/1/tool/1", "generate/model", "validate/candidate"])
def test_ordinary_worker_killed_after_commit(monkeypatch, boundary):
    async def verify(f):
        await seed_concept(f)
        task = await f.submit("脑暴：海洋数据")
        stub = ModelStub([call_tool("search_graph", {"query": "工具检索"}, "first")])
        async with stub.serve():
            saved = await kill_after_commit(f, task, boundary)
            assert await worker.run_once(f.sessions, f.worker)
        assert stub.calls == {"embed/prepare": 1, "embed/tool": 1, "research/1": 1, "research/2": 1, "generate": 1}
        task_state = await finish_task(f, task)
        assert task_state["status"] == "REVIEW"
        if boundary == "validate/candidate":
            assert task_state["operations"] == saved["operations"]
        async with f.sessions() as db:
            trace = await rows(db, """SELECT tool,generation FROM studio_tool_observation
                WHERE run_id=CAST(:run AS uuid) ORDER BY created_at""", run=task["run_id"])
            meter = await one(db, """SELECT model_calls,tool_calls,charged_tokens FROM studio_run_budget
                WHERE run_id=CAST(:run AS uuid)""", run=task["run_id"])
        assert trace == [{"tool": "search_graph", "generation": 2}] * 2
        assert meter == {"model_calls": 5, "tool_calls": 1, "charged_tokens": 85}

    scenario(verify)(monkeypatch)


@scenario
async def test_partial_tool_failure_and_second_research_round_resume(f):
    concept = await seed_concept(f)
    task = await f.submit("脑暴：海洋数据")
    stub = ModelStub([call_tool("graph_neighbors", {"concept_ids": [str(concept)]}, "first"),
                      call_tool("search_graph", {"query": "工具检索"}, "second")])
    stub.fail_once = {"embed/tool": 503, "research/2": 429}
    async with stub.serve():
        assert await worker.run_once(f.sessions, f.worker)
        assert not await worker.run_once(f.sessions, f.worker)
        await advance_retry_clock(f, task)
        assert await worker.run_once(f.sessions, f.worker)
        assert not await worker.run_once(f.sessions, f.worker)
        await advance_retry_clock(f, task)
        assert await worker.run_once(f.sessions, f.worker)
    assert stub.calls == {"embed/prepare": 1, "embed/tool": 2, "research/1": 1, "research/2": 2, "generate": 1}
    assert (await finish_task(f, task))["status"] == "REVIEW"
    async with f.sessions() as db:
        first = await one(db, """SELECT attempt_count FROM studio_agent_step WHERE task_id=CAST(:task AS uuid)
            AND step_key='research/1/tool/1'""", task=task["task_id"])
        attempts = await rows(db, """SELECT s.step_key,a.generation,a.error_code,a.budget_state
            FROM studio_agent_step_attempt a JOIN studio_agent_step s ON s.id=a.step_id
            WHERE a.run_id=CAST(:run AS uuid) AND a.error_code IN ('HTTP_429','HTTP_503') ORDER BY a.started_at""",
                              run=task["run_id"])
        budget = await one(db, "SELECT tool_calls FROM studio_run_budget WHERE run_id=CAST(:run AS uuid)", run=task["run_id"])
    assert first["attempt_count"] == 1 and budget["tool_calls"] == 2
    assert [(x["step_key"], x["generation"], x["error_code"], x["budget_state"]) for x in attempts] == [
        ("research/1/tool/2/embedding", 1, "HTTP_503", "UNKNOWN"), ("research/2/model", 2, "HTTP_429", "UNKNOWN"),
    ]


@scenario
async def test_late_generation_model_response_is_rejected_and_charge_retained(f):
    task = await f.submit("脑暴：海洋数据")
    stub = ModelStub()
    stub.held = "research/1"
    async with stub.serve(embedding=False) as patch:
        patch.setattr("studio.retry_policy.uniform", lambda _low, _high: 0)
        old = await worker.claim(f.sessions, uuid4())
        old_execution = asyncio.create_task(worker.produce(f.sessions, old))
        try:
            await asyncio.wait_for(stub.received.wait(), 10)
            await expire(f, old["id"])
            assert await worker.run_once(f.sessions, f.worker)
        finally:
            stub.release.set()
            await asyncio.wait_for(old_execution, 10)
    assert stub.calls == {"research/1": 2, "generate": 1}
    assert (await finish_task(f, task))["status"] == "REVIEW"
    async with f.sessions() as db:
        attempts = await rows(db, """SELECT a.generation,a.status,a.budget_state,a.reserved_tokens
            FROM studio_agent_step_attempt a JOIN studio_agent_step s ON s.id=a.step_id
            WHERE a.run_id=:run AND s.step_key='research/1/model' ORDER BY a.generation""", run=old["id"])
        budget = await one(db, "SELECT model_calls,charged_tokens FROM studio_run_budget WHERE run_id=:run", run=old["id"])
        publications = await rows(db, "SELECT payload FROM studio_event_log WHERE chat_id=:chat AND event_type='candidate'", chat=f.chat)
    assert [(row["generation"], row["status"], row["budget_state"]) for row in attempts] == [
        (1, "ABANDONED", "UNKNOWN"), (2, "SUCCEEDED", "SETTLED"),
    ]
    assert budget == {"model_calls": 3, "charged_tokens": attempts[0]["reserved_tokens"] + 34}
    assert len(publications) == 1 and publications[0]["payload"]["generation"] == 2


@scenario
async def test_concurrent_reservation_and_takeover_never_overspend(f):
    await f.submit("脑暴：海洋数据")
    initial = await worker.claim(f.sessions, uuid4())
    settings = Budget(max_calls=10, max_tokens=200, max_output=50)
    async with f.sessions.begin() as db:
        await worker.lock(db, initial)
        await initialize_budget(db, initial, settings)
    stub = ModelStub()
    stub.held = "generate"
    async with stub.serve(embedding=False):
        async with httpx.AsyncClient(trust_env=False) as client:
            provider = Provider(client, settings)

            async def invoke():
                return await provider.call([{"role": "user", "content": "x"}])

            operation = StepExecutor(f.sessions, initial, lambda db: worker.lock(db, initial), DOCUMENT_RETRY,
                                     durable_budget=True)
            running = asyncio.create_task(operation.execute(StepInput("budget/1", "a" * 64), invoke))
            try:
                await asyncio.wait_for(stub.received.wait(), 10)
                sibling = await operation.execute(StepInput("budget/2", "b" * 64), invoke)
                assert sibling["status"] == "FAILED" and sibling["error_code"] == "RUN_MODEL_BUDGET"
                await expire(f, initial["id"])
                winner = await worker.claim(f.sessions, uuid4())
                await worker.produce(f.sessions, winner)
            finally:
                stub.release.set()
                with pytest.raises(LeaseLost):
                    await asyncio.wait_for(running, 10)
    assert sum(stub.calls.values()) == 1
    async with f.sessions() as db:
        budget = await one(db, "SELECT model_calls,charged_tokens,max_tokens FROM studio_run_budget WHERE run_id=:run",
                           run=initial["id"])
        attempt = await one(db, """SELECT budget_state,reserved_tokens FROM studio_agent_step_attempt
            WHERE run_id=:run AND model_requests=1""", run=initial["id"])
    assert attempt["budget_state"] == "UNKNOWN"
    assert budget == {"model_calls": 1, "charged_tokens": attempt["reserved_tokens"], "max_tokens": 200}


@scenario
async def test_replayed_research_observation_authorizes_assertion_update(f):
    source = await f.submit("脑暴：制程校验断言")
    assert await worker.run_once(f.sessions, f.worker)
    before = await finish_task(f, source)
    url, body = f.finalize(before)
    assert (await f.client.post(url, json=body)).status_code == 200
    async with f.sessions() as db:
        assertion = await one(db, "SELECT id FROM v1_canonical_assertion WHERE graph_id=:graph", graph=f.graph)

    # Explicit edit authority, with the target still discovered only through the replayed tool.
    task = await f.submit("更新断言，海洋数据")
    candidate = {"concepts": [], "relations": [], "assertions": [{
        "action": "UPDATE", "target_id": str(assertion["id"]), "description": "改进制程核对流程",
        "participants": [{"role": "ACTOR", "mention": "审查员"}, {"role": "TARGET", "mention": "批次"}],
        "relations": [{"source": "审查员", "target": "批次", "predicate": "PRECEDES"}],
    }]}
    stub = ModelStub([call_tool("search_graph", {"query": "制程校验"}, "root")], candidate=candidate)
    async with stub.serve(embedding=False):
        saved = await kill_after_commit(f, task, "research/1/tool/1")
        assert str(assertion["id"]) in saved["output_json"]
        assert await worker.run_once(f.sessions, f.worker)
    assert stub.calls == {"research/1": 1, "research/2": 1, "generate": 1}
    after = await finish_task(f, task)
    operation, = after["operations"]
    assert operation["target_id"] == str(assertion["id"])
    assert operation["kind"] == "UPDATE_ASSERTION" and operation["base_assertion"]["entityVersion"] == 1
    url, body = f.finalize(after)
    assert (await f.client.post(url, json=body)).status_code == 200


@scenario
async def test_document_validation_replay_binds_evidence_in_publishing_generation(f):
    task = await attach(f, "# A\n电池 🔋 用于储能。")
    saved = await kill_after_commit(f, task, "validate/candidate")
    raw_evidence = [item for op in saved["operations"] for item in op["evidence"]]
    assert raw_evidence and all(item["observation_id"] is None and "quote" not in item for item in raw_evidence)
    async with f.sessions() as db:
        unpublished = await rows(db, "SELECT id FROM studio_tool_observation WHERE run_id=CAST(:run AS uuid)",
                                 run=task["run_id"])
    assert unpublished == []
    assert await worker.run_once(f.sessions, f.worker)
    state = await finish_task(f, task)
    published = [item for op in state["operations"] for item in op["evidence"]]
    assert [op["id"] for op in state["operations"]] == [op["id"] for op in saved["operations"]]
    assert published and all(item["observation_id"] and "quote_sha256" not in item for item in published)
    async with f.sessions() as db:
        observations = await rows(db, """SELECT id,generation FROM studio_tool_observation
            WHERE run_id=CAST(:run AS uuid) AND tool='read_document'""", run=task["run_id"])
    observation, = observations
    assert observation["generation"] == 2 and {item["observation_id"] for item in published} == {str(observation["id"])}
    url, body = f.finalize(state)
    assert (await f.client.post(url, json=body)).status_code == 200


@scenario
async def test_publication_commit_confirmation_loss_returns_existing_candidate(f):
    task = await f.submit("脑暴：海洋数据")
    actual_finish = worker.finish
    committed = None
    supplied = None

    async def disconnect_after_commit(*args, **kwargs):
        nonlocal committed, supplied
        supplied = (args, kwargs)
        committed = await actual_finish(*args, **kwargs)
        raise ConnectionError("simulated lost commit confirmation")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(worker, "finish", disconnect_after_commit)
        with pytest.raises(ConnectionError, match="lost commit"):
            await worker.run_once(f.sessions, f.worker)
    assert await actual_finish(*supplied[0], **supplied[1]) == committed
    state = await finish_task(f, task)
    assert state["change_set_id"] == str(committed["id"]) and state["status"] == "REVIEW"
    async with f.sessions() as db:
        counts = await one(db, """SELECT
            (SELECT count(*) FROM studio_change_set WHERE id=:id) AS candidates,
            (SELECT count(*) FROM studio_event_log WHERE chat_id=:chat AND event_type='candidate') AS events,
            (SELECT count(*) FROM studio_tool_observation WHERE run_id=CAST(:run AS uuid)) AS observations""",
                           id=committed["id"], chat=f.chat, run=task["run_id"])
    assert counts == {"candidates": 1, "events": 1, "observations": 1}


@scenario
async def test_source_change_between_validation_and_publish_rolls_back_observations(f):
    task = await attach(f, "# A\n电池用于储能。")
    actual_finish = worker.finish

    async def mutate_source(sessions, run, operations, **kwargs):
        async with sessions.begin() as db:
            await execute(db, """UPDATE v1_document_chunk SET content='changed' WHERE id IN (
                SELECT chunk_id FROM studio_agent_step WHERE task_id=:task AND chunk_id IS NOT NULL)""",
                          task=run["task_id"])
        return await actual_finish(sessions, run, operations, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(worker, "finish", mutate_source)
        assert await worker.run_once(f.sessions, f.worker)
    assert (await finish_task(f, task))["status"] == "FAILED"
    async with f.sessions() as db:
        published = await rows(db, "SELECT id FROM studio_tool_observation WHERE run_id=CAST(:run AS uuid)", run=task["run_id"])
        terminal = await rows(db, """SELECT event_type,payload FROM studio_event_log WHERE chat_id=:chat
            AND event_type IN ('candidate','failed') ORDER BY id""", chat=f.chat)
    assert not published
    assert [(x["event_type"], x["payload"]["error_code"]) for x in terminal] == [("failed", "SOURCE_CHANGED")]


@scenario
async def test_document_manual_retry_reopens_prepare_and_starts_new_run_budget(f):
    await seed_concept(f)
    task = await attach(f, "# A\n电池用于储能。")
    stub = ModelStub()
    stub.fail_once = {"embed/prepare": 401}
    async with stub.serve(model=False):
        assert await worker.run_once(f.sessions, f.worker)
        assert stub.calls == {"embed/prepare": 1}
        assert (await finish_task(f, task))["status"] == "FAILED"
        retry = await f.client.post(f"{f.url}/tasks/{task['task_id']}/retry?request_id={uuid4()}")
        assert retry.status_code == 200
        assert await worker.run_once(f.sessions, f.worker)
    state = await finish_task(f, task)
    assert state["status"] == "REVIEW" and stub.calls == {"embed/prepare": 2}
    async with f.sessions() as db:
        ledger = await rows(db, """SELECT a.attempt_no,a.run_id,a.error_code,a.budget_state
            FROM studio_agent_step s JOIN studio_agent_step_attempt a ON s.id=a.step_id
            WHERE s.task_id=CAST(:task AS uuid) AND s.step_key='prepare/subgraph/embedding' ORDER BY a.attempt_no""",
                            task=task["task_id"])
        budgets = await rows(db, """SELECT b.model_calls,b.charged_tokens FROM studio_run_budget b
            JOIN studio_agent_run r ON r.id=b.run_id WHERE r.task_id=CAST(:task AS uuid) ORDER BY r.created_at""",
                             task=task["task_id"])
    assert [(a["attempt_no"], str(a["run_id"]), a["error_code"], a["budget_state"]) for a in ledger] == [
        (1, task["run_id"], "HTTP_401", "UNKNOWN"), (2, retry.json()["run_id"], None, "SETTLED"),
    ]
    assert [b["model_calls"] for b in budgets] == [1, 1] and budgets[1]["charged_tokens"] == 17
