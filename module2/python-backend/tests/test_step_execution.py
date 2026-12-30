import asyncio
import json
import sys
from datetime import datetime, timezone
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.exc import SQLAlchemyError

from studio.agent import Agent
from studio.db import execute, one, rows
from studio.provider import StepModelCall
from studio.retry_policy import DOCUMENT_RETRY, RetryPolicy, StepFailure
from studio.step_executor import LeaseLost, StepExecutor, StepInput
from studio.worker import claim, lock, produce, run_once
from test_studio import scenario


async def attach(f, text):
    response = await f.client.post(f.url + "/attachments", data={"request_id": str(uuid4())},
                                   files={"attachment": ("source.md", text.encode(), "text/markdown")})
    assert response.status_code == 200, response.text
    return response.json()


async def advance_retry_clock(f, task):
    async with f.sessions.begin() as db:
        await execute(db, """UPDATE studio_agent_run SET available_at=clock_timestamp()
            WHERE id=CAST(:run AS uuid) AND status='QUEUED'""", run=task["run_id"])
        await execute(db, """UPDATE studio_agent_step SET next_attempt_at=clock_timestamp()
            WHERE task_id=CAST(:task AS uuid) AND status='RETRY_WAIT'""", task=task["task_id"])


def test_document_retry_policy_classification_and_http_date(monkeypatch):
    monkeypatch.setattr("studio.retry_policy.uniform", lambda _lower, upper: upper)
    policy = RetryPolicy()
    now = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
    assert policy.delay(StepFailure("TIMEOUT", True), 1, now) == 1
    assert policy.delay(StepFailure("TIMEOUT", True), 2, now) == 2
    assert policy.delay(StepFailure("TIMEOUT", True), 3, now) is None
    assert policy.delay(StepFailure("HTTP_429", True, "Fri, 11 Dec 2026 12:00:12 GMT"), 1, now) == 12
    assert policy.delay(StepFailure("HTTP_429", True, "15"), 1, now) == 15
    response = httpx.Response(429, json={"message": "TPM limit reached."}, request=httpx.Request("POST", "https://example.invalid"))
    error = httpx.HTTPStatusError("rate limited", request=response.request, response=response)
    assert policy.delay(policy.classify(error), 1, now) == 61
    transient = StepFailure("HTTP_429", True)
    assert policy.delay(transient, 1, now) == 7
    assert policy.delay(transient, 2, now) == 21
    assert policy.delay(transient, 3, now) is None
    response.headers["Retry-After"] = "17"
    assert policy.delay(policy.classify(error), 1, now) == 17
    assert policy.delay(policy.classify(ValueError("invalid evidence")), 1, now) is None


@scenario
async def test_worker_process_killed_after_chunk_commit(f):
    task = await attach(f, "# A\n电池用于储能。\n# B\n导线连接电网。")
    child = await asyncio.create_subprocess_exec(sys.executable, "-B", "-c", """
import asyncio
import os
from uuid import uuid4
from studio.agent import Agent
from studio.db import database
from studio.worker import run_once

generate = Agent.generate

async def wait_in_second_chunk(self, context, research, chunk=None):
    if chunk and chunk['section_path'] == 'B':
        await asyncio.Event().wait()
    return await generate(self, context, research, chunk)

async def main():
    Agent.generate = wait_in_second_chunk
    os.environ['STUDIO_DOCUMENT_CONCURRENCY'] = '1'
    engine, sessions = database()
    try:
        await run_once(sessions, uuid4())
    finally:
        await engine.dispose()

asyncio.run(main())
""")
    try:
        async with asyncio.timeout(15):
            while True:
                async with f.sessions() as db:
                    before = await rows(db, """SELECT s.*, a.attempt_no,a.generation,a.lease_owner,c.section_path
                        FROM studio_agent_step s JOIN studio_agent_step_attempt a ON a.step_id=s.id
                        JOIN v1_document_chunk c ON c.id=s.chunk_id
                        WHERE s.task_id=CAST(:task AS uuid) ORDER BY c.section_path""", task=task["task_id"])
                if [(x["section_path"], x["status"]) for x in before] == [("A", "SUCCEEDED"), ("B", "RUNNING")]:
                    break
                assert child.returncode is None
                await asyncio.sleep(0.05)
    finally:
        if child.returncode is None:
            child.kill()
        await asyncio.wait_for(child.wait(), 5)

    b = before[1]
    async with f.sessions.begin() as db:
        stale = await one(db, """UPDATE studio_agent_run SET lease_until=clock_timestamp()-interval '1 second'
            WHERE id=CAST(:run AS uuid) RETURNING *""", run=task["run_id"])
    stale["chat_id"] = f.chat
    winner = await claim(f.sessions, uuid4())
    assert winner["generation"] == stale["generation"] + 1
    executor = StepExecutor(f.sessions, stale, lambda db: lock(db, stale), DOCUMENT_RETRY)

    async def no_write(*_args):
        pytest.fail("stale attempt reached the compatibility write")

    with pytest.raises(LeaseLost):
        await executor.complete(b, b["attempt_no"], StepModelCall(no_write), {"concepts": []}, None, False, no_write)
    with pytest.raises(LeaseLost):
        await executor.register_request(b, b["attempt_no"], 10)
    with pytest.raises(LeaseLost):
        await executor.reserve(StepInput(b["step_key"], b["input_hash"]), None)

    # Run the actual production path with the claim above and deterministic crash recovery delay.
    generate = Agent.generate

    async def only_unfinished(self, context, research, chunk=None):
        assert chunk["section_path"] == "B"
        return await generate(self, context, research, chunk)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Agent, "generate", only_unfinished)
        patch.setattr("studio.retry_policy.uniform", lambda _lower, _upper: 0)
        await produce(f.sessions, winner)
    assert not await run_once(f.sessions, f.worker)
    state = (await f.state())["tasks"][0]
    assert state["status"] == "REVIEW"
    async with f.sessions() as db:
        attempts = await rows(db, """SELECT c.section_path,a.attempt_no,a.generation,a.status,a.error_code
            FROM studio_agent_step_attempt a JOIN studio_agent_step s ON s.id=a.step_id
            JOIN v1_document_chunk c ON c.id=s.chunk_id WHERE s.task_id=CAST(:task AS uuid)
            ORDER BY c.section_path,a.attempt_no""", task=task["task_id"])
        assert [tuple(a.values()) for a in attempts] == [
            ("A", 1, 1, "SUCCEEDED", None), ("B", 1, 1, "ABANDONED", "WORKER_LOST"),
            ("B", 2, 2, "SUCCEEDED", None),
        ]
        counts = await one(db, """SELECT claim_count,takeover_count,generation FROM studio_agent_run
            WHERE id=CAST(:run AS uuid)""", run=task["run_id"])
        assert counts == {"claim_count": 2, "takeover_count": 1, "generation": 2}
        events = await rows(db, """SELECT event_type,payload FROM studio_event_log
            WHERE chat_id=:chat AND event_type IN ('step','candidate') ORDER BY id""", chat=f.chat)
        assert sum(e["event_type"] == "candidate" for e in events) == 1
        assert sum(e["payload"].get("status") == "SUCCEEDED" and
                   e["payload"]["step_key"].startswith("document.extract/") for e in events) == 2
        assert events[-1]["payload"]["generation"] == 2
    url, body = f.finalize(state)
    assert (await f.client.post(url, json=body)).status_code == 200


@scenario
async def test_chunk_http_attempts_and_retry_after_across_takeover(f):
    task = await attach(f, "# A\n电池用于储能。")
    calls = []
    original = httpx.AsyncClient.post
    endpoint = "https://model.test/v1/chat/completions"

    async def model_post(client, url, **kwargs):
        if str(url) != endpoint:
            return await original(client, url, **kwargs)
        request = httpx.Request("POST", endpoint)
        calls.append(kwargs["json"])
        if len(calls) <= 3:
            return httpx.Response(429, headers={"Retry-After": "60"}, request=request)
        result = {"outcome":"CANDIDATES","concepts": [{"label": "电池", "definition": "储能设备", "quotes": ["电池用于储能"]}], "relations": []}
        return httpx.Response(200, request=request, json={"usage": {"total_tokens": 77},
                              "choices": [{"message": {"content": json.dumps(result)}}]})

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("STUDIO_MODEL_URL", endpoint)
        patch.setenv("STUDIO_MODEL_NAME", "step-test")
        patch.setattr(httpx.AsyncClient, "post", model_post)
        assert await run_once(f.sessions, f.worker)
        assert len(calls) == 1 and not await run_once(f.sessions, f.worker)
        async with f.sessions() as db:
            queued = await one(db, """SELECT r.available_at=s.next_attempt_at AS scheduled,
                s.next_attempt_at-a.finished_at=interval '60 seconds' AS waited
                FROM studio_agent_step s JOIN studio_agent_step_attempt a ON s.id=a.step_id
                JOIN studio_agent_run r ON r.id=a.run_id WHERE r.id=CAST(:run AS uuid)
                AND s.chunk_id IS NOT NULL""", run=task["run_id"])
        assert queued == {"scheduled": True, "waited": True}
        await advance_retry_clock(f, task)
        abandoned = await claim(f.sessions, uuid4())
        async with f.sessions.begin() as db:
            await execute(db, "UPDATE studio_agent_run SET lease_until=clock_timestamp()-interval '1 second' WHERE id=:id",
                          id=abandoned["id"])
        assert await run_once(f.sessions, uuid4())
        assert len(calls) == 2 and not await run_once(f.sessions, f.worker)
        await advance_retry_clock(f, task)
        assert await run_once(f.sessions, uuid4())
        assert len(calls) == 3 and (await f.state())["tasks"][0]["status"] == "FAILED"

        retry_url = f"{f.url}/tasks/{task['task_id']}/retry?request_id={uuid4()}"
        receipt = await f.client.post(retry_url)
        assert receipt.status_code == 200 and (await f.client.post(retry_url)).json() == receipt.json()
        assert await run_once(f.sessions, f.worker)
    assert len(calls) == 4 and (await f.state())["tasks"][0]["status"] == "REVIEW"
    async with f.sessions() as db:
        history = await rows(db, """SELECT a.attempt_no,a.status,a.generation,a.error_code,a.model_requests,
            a.total_tokens,a.tokens_estimated FROM studio_agent_step_attempt a JOIN studio_agent_step s ON s.id=a.step_id
            WHERE s.task_id=CAST(:task AS uuid) AND s.chunk_id IS NOT NULL ORDER BY a.attempt_no""", task=task["task_id"])
        counts = await one(db, """SELECT claim_count,takeover_count FROM studio_agent_run WHERE id=CAST(:run AS uuid)""",
                           run=task["run_id"])
    assert counts == {"claim_count": 4, "takeover_count": 1}
    assert [a["attempt_no"] for a in history] == [1, 2, 3, 4]
    assert [a["generation"] for a in history] == [1, 3, 4, 1]
    assert all(a["model_requests"] == 1 for a in history)
    assert all(a["status"] == "FAILED" and a["error_code"] == "HTTP_429" and a["total_tokens"] > 0
               and a["tokens_estimated"] for a in history[:3])
    assert history[-1] == {"attempt_no": 4, "status": "SUCCEEDED", "generation": 1, "error_code": None,
                           "model_requests": 1, "total_tokens": 77, "tokens_estimated": False}


@scenario
async def test_step_result_attempt_and_event_commit_together(f):
    submitted = await f.submit("探索储能")
    run = await claim(f.sessions, f.worker)
    executor = StepExecutor(f.sessions, run, lambda db: lock(db, run), DOCUMENT_RETRY)
    identity = StepInput("test.transaction", "a" * 64)
    step, number = await executor.reserve(identity, None)

    async def inject_failure(db, _state):
        # This runs after the attempt, step, and event have been written in the transaction.
        await execute(db, "SELECT 1/0")

    async def must_not_dispatch(_estimate):
        pytest.fail("a completion attempted to dispatch a request")

    meter = StepModelCall(must_not_dispatch)
    with pytest.raises(SQLAlchemyError):
        await executor.complete(step, number, meter, {"value": 1}, None, False, inject_failure)

    async with f.sessions() as db:
        stored = await one(db, "SELECT status,result FROM studio_agent_step WHERE id=:id", id=step["id"])
        attempt = await one(db, "SELECT status FROM studio_agent_step_attempt WHERE step_id=:id", id=step["id"])
        events = await rows(db, "SELECT payload FROM studio_event_log WHERE chat_id=:chat AND event_type='step'", chat=f.chat)
    assert stored == {"status": "RUNNING", "result": None}
    assert attempt == {"status": "RUNNING"}
    assert [e["payload"]["status"] for e in events] == ["RUNNING"]

    assert (await executor.complete(step, number, meter, {"value": 1}, None, False, None))["result"] == {"value": 1}
    assert (await executor.complete(step, number, meter, {"value": 2}, None, False, None))["result"] == {"value": 1}

    async def must_reuse():
        pytest.fail("a committed step executed again")

    assert (await executor.execute(identity, must_reuse))["result"] == {"value": 1}
    await produce(f.sessions, run)
    state = (await f.state())["tasks"][0]
    assert state["id"] == submitted["task_id"] and state["status"] == "REVIEW"
    async with f.sessions() as db:
        events = await rows(db, """SELECT event_type,payload FROM studio_event_log
            WHERE chat_id=:chat AND (event_type='candidate' OR payload->>'step_key'='test.transaction')
            ORDER BY id""", chat=f.chat)
    assert [e["payload"].get("status") for e in events] == ["RUNNING", "SUCCEEDED", None]


@scenario
async def test_document_adopts_matching_v31_chunk_checkpoint(f):
    from studio import workflow
    from studio.candidates import offline_document
    from studio.chunk_runtime import extraction_inputs

    task = await attach(f, "# A\n电池用于储能。")
    extract = workflow.plan_chunks

    async def with_old_checkpoint(agent, context, chunks):
        _, legacy_hash = extraction_inputs(agent, context, chunks)
        chunk, = chunks
        async with f.sessions.begin() as db:
            await agent.lock(db)
            await execute(db, """INSERT INTO studio_chunk_extraction(task_id,revision,document_id,chunk_id,
                pipeline_hash,attempts,result) VALUES (:task,1,:doc,:chunk,:hash,2,:result)""",
                          task=agent.run["task_id"], doc=chunk["document_id"], chunk=chunk["id"], hash=legacy_hash,
                          result=offline_document(chunk["content"]), json_fields=("result",))
        return await extract(agent, context, chunks)

    async def must_reuse(*_args):
        pytest.fail("the matching legacy result was regenerated")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(workflow, "plan_chunks", with_old_checkpoint)
        patch.setattr(Agent, "generate", must_reuse)
        assert await run_once(f.sessions, f.worker)
    assert (await f.state())["tasks"][0]["status"] == "REVIEW"
    async with f.sessions() as db:
        imported = await one(db, """SELECT status,attempt_count,last_attempt_no FROM studio_agent_step
            WHERE task_id=CAST(:task AS uuid) AND chunk_id IS NOT NULL""", task=task["task_id"])
    assert imported == {"status": "SUCCEEDED", "attempt_count": 2, "last_attempt_no": 0}
