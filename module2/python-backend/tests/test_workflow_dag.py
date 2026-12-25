import asyncio
import json
from collections import Counter
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.exc import DBAPIError

from studio.agent import Agent
from studio.db import one, rows
from studio.provider import Provider
from studio.schemas import CandidateGraph
from studio.step_executor import StepExecutor
from studio.worker import run_once
from studio.workflow import merge_branch_results, workflow
from test_commit_ack_loss import CommitAckProxy
from test_step_execution import advance_retry_clock, attach
from test_studio import scenario
from test_workflow_replay import ModelStub, call_tool, expire, finish_task, seed_concept


def test_dag_reducer_is_order_independent_and_rejects_conflicts():
    left, right = {"b": {"result": 1}}, {"a": {"result": 2}}
    assert list(merge_branch_results(left, right)) == list(merge_branch_results(right, left)) == ["a", "b"]
    assert merge_branch_results(left, left) == left
    with pytest.raises(ValueError, match="Conflicting outcomes"):
        merge_branch_results(left, {"b": {"result": 3}})
    edges = {(edge.source, edge.target) for edge in workflow.get_graph().edges}
    assert {("document_chunk", "chunk_join"), ("research_tool_1", "research_join_1"),
            ("chunk_join", "validate"), ("prepare_embedding", "retrieve_graph")} <= edges


async def published_shape(f, task):
    state = await finish_task(f, task)
    assert state["status"] == "REVIEW"
    labels = {op["id"]: op["label"] for op in state["operations"]}
    return [(op["kind"], op["label"], labels.get(op.get("source")), labels.get(op.get("target")))
            for op in state["operations"]]


@scenario
async def test_document_send_fan_in_waits_and_uses_source_order(f):
    source = "# A\n电池用于储能。\n# B\n导线连接电网。\n# C\n发电机支持调峰。"
    generate = Agent.generate

    async def extract_in_order(order):
        task = await attach(f, source)
        entered = {section: asyncio.Event() for section in "ABC"}
        release = {section: asyncio.Event() for section in "ABC"}
        active = peak = 0

        async def gated(self, context, research, chunk=None):
            nonlocal active, peak
            key = chunk["section_path"]
            active += 1
            peak = max(peak, active)
            entered[key].set()
            try:
                await release[key].wait()
                return await generate(self, context, research, chunk)
            finally:
                active -= 1

        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("STUDIO_DOCUMENT_CONCURRENCY", "2")
            patch.setattr(Agent, "generate", gated)
            execution = asyncio.create_task(run_once(f.sessions, f.worker))
            try:
                async with asyncio.timeout(12):
                    await entered["A"].wait()
                    await entered["B"].wait()
                    assert not entered["C"].is_set() and peak == 2
                    for key in order:
                        await entered[key].wait()
                        release[key].set()
                        # A separate connection sees the durable outcome before the next branch is released.
                        while True:
                            async with f.sessions() as db:
                                saved = await one(db, """SELECT s.status FROM studio_agent_step s
                                    JOIN v1_document_chunk c ON c.id=s.chunk_id WHERE s.task_id=CAST(:task AS uuid)
                                    AND c.section_path=:section""", task=task["task_id"], section=key)
                            if saved and saved["status"] == "SUCCEEDED":
                                break
                            await asyncio.sleep(.025)
                        if key != order[-1]:
                            assert (await finish_task(f, task))["status"] == "WORKING"
                            async with f.sessions() as db:
                                assert not await one(db, """SELECT id FROM studio_agent_step
                                    WHERE task_id=CAST(:task AS uuid) AND step_key='validate/candidate'""",
                                                     task=task["task_id"])
                assert await asyncio.wait_for(execution, 8)
            finally:
                if not execution.done():
                    execution.cancel()
                    await asyncio.gather(execution, return_exceptions=True)
        return await published_shape(f, task)

    assert await extract_in_order("BCA") == await extract_in_order("ABC")


@scenario
async def test_required_chunk_failure_blocks_dependents_after_independent_slice_and_reopens(f):
    task = await attach(f, "# A\n电池用于储能。\n# B\n导线连接电网。\n# C\n发电机支持调峰。")
    generated = Counter()
    generate = Agent.generate
    deny_b = True

    async def fail_middle(self, context, research, chunk=None):
        section = chunk["section_path"]
        generated[section] += 1
        if section == "B" and deny_b:
            raise ValueError("permanent fixture failure")
        return await generate(self, context, research, chunk)

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("STUDIO_DOCUMENT_SLICE_CHUNKS", "2")
        patch.setattr(Agent, "generate", fail_middle)
        assert await run_once(f.sessions, f.worker)
        assert (await finish_task(f, task))["status"] == "WORKING"
        assert generated == {"A": 1, "B": 1}
        assert await run_once(f.sessions, f.worker)
        assert (await finish_task(f, task))["status"] == "FAILED"
        assert generated == {"A": 1, "B": 1, "C": 1}
        async with f.sessions() as db:
            blocked = await rows(db, """SELECT step_key,blocked_by,last_attempt_no FROM studio_agent_step
                WHERE task_id=CAST(:task AS uuid) AND status='BLOCKED' ORDER BY step_key""", task=task["task_id"])
            events = await rows(db, """SELECT payload->>'step_key' AS step_key FROM studio_event_log
                WHERE chat_id=:chat AND event_type='step' AND payload->>'status'='BLOCKED' ORDER BY id""", chat=f.chat)
        assert [item["step_key"] for item in blocked] == ["document/fan-in", "publish/candidate", "validate/candidate"]
        assert all(item["last_attempt_no"] == 0 for item in blocked)
        assert len(blocked[0]["blocked_by"]) == 1
        assert next(iter(blocked[0]["blocked_by"].values()))["code"] == "INVALID_RESULT"
        assert [event["step_key"] for event in events] == ["document/fan-in", "validate/candidate", "publish/candidate"]
        deny_b = False
        retry = await f.client.post(f"{f.url}/tasks/{task['task_id']}/retry?request_id={uuid4()}")
        assert retry.status_code == 200
        assert await run_once(f.sessions, f.worker)
    assert generated == {"A": 1, "B": 2, "C": 1}
    assert (await finish_task(f, task))["status"] == "REVIEW"
    async with f.sessions() as db:
        count = await one(db, "SELECT count(*) FROM studio_event_log WHERE chat_id=:chat AND event_type='candidate'", chat=f.chat)
    assert count["count"] == 1


@scenario
async def test_optional_prepare_embedding_falls_back_only_after_retry_exhaustion(f):
    await seed_concept(f)
    task = await f.submit("脑暴：海洋数据")
    calls = 0

    async def unavailable(_self, _inputs):
        nonlocal calls
        calls += 1
        request = httpx.Request("POST", "http://127.0.0.1:1/unused")
        response = httpx.Response(503, request=request, headers={"Retry-After": "60"})
        response.raise_for_status()

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("STUDIO_EMBEDDING_URL", "http://127.0.0.1:1/unused")
        patch.setenv("STUDIO_EMBEDDING_MODEL", "optional-embedding")
        patch.setattr(Provider, "embeddings", unavailable)
        for _ in range(2):
            assert await run_once(f.sessions, f.worker)
            assert (await finish_task(f, task))["status"] == "WORKING"
            assert not await run_once(f.sessions, f.worker)
            await advance_retry_clock(f, task)
        assert await run_once(f.sessions, f.worker)
    assert calls == 3 and (await finish_task(f, task))["status"] == "REVIEW"
    async with f.sessions() as db:
        saved = await rows(db, """SELECT step_key,status FROM studio_agent_step WHERE task_id=CAST(:task AS uuid)
            AND step_key LIKE 'prepare/subgraph%' ORDER BY step_key""", task=task["task_id"])
        fallback = await one(db, """SELECT count(*) FROM studio_event_log WHERE chat_id=:chat
            AND event_type='progress' AND payload->>'embedding_fallback'='HTTP_503'""", chat=f.chat)
    assert saved == [{"step_key": "prepare/subgraph", "status": "SUCCEEDED"},
                     {"step_key": "prepare/subgraph/embedding", "status": "FAILED"}]
    assert fallback["count"] == 1


@scenario
async def test_research_send_tools_finish_in_reverse_but_transcript_stays_in_plan_order(f):
    concept = await seed_concept(f)
    task = await f.submit("脑暴：海洋数据")
    entered = asyncio.Event()
    release = asyncio.Event()
    stub = ModelStub([call_tool("graph_neighbors", {"concept_ids": [str(concept)]}, "one"),
                      call_tool("search_graph", {"query": "工具检索"}, "two")])
    graph_tool = Agent.research_tool
    model = Agent.plan_research

    async def hold_first(self, key, call):
        if key == "research/1/tool/1":
            entered.set()
            await release.wait()
        return await graph_tool(self, key, call)

    async def check_order(self, round_no, messages):
        if round_no == 2:
            assert [msg["tool_call_id"] for msg in messages if msg["role"] == "tool"] == ["one", "two"]
        return await model(self, round_no, messages)

    async with stub.serve(embedding=False) as patch:
        patch.setenv("STUDIO_AGENT_TOOL_CONCURRENCY", "2")
        patch.setattr(Agent, "research_tool", hold_first)
        patch.setattr(Agent, "plan_research", check_order)
        execution = asyncio.create_task(run_once(f.sessions, f.worker))
        try:
            async with asyncio.timeout(10):
                await entered.wait()
                while True:
                    async with f.sessions() as db:
                        second = await one(db, """SELECT status FROM studio_agent_step
                            WHERE task_id=CAST(:task AS uuid) AND step_key='research/1/tool/2'""", task=task["task_id"])
                    if second and second["status"] == "SUCCEEDED":
                        break
                    await asyncio.sleep(.025)
                assert stub.calls == {"research/1": 1}
        finally:
            release.set()
            assert await asyncio.wait_for(execution, 8)
    assert (await finish_task(f, task))["status"] == "REVIEW"
    assert stub.calls == {"research/1": 1, "research/2": 1, "generate": 1}


@scenario
async def test_rejected_tool_blocks_research_dependents_without_cancelling_sibling(f):
    concept = await seed_concept(f)
    task = await f.submit("脑暴：海洋数据")
    stub = ModelStub([call_tool("not_registered", {}, "one"),
                      call_tool("graph_neighbors", {"concept_ids": [str(concept)]}, "two")])
    async with stub.serve(embedding=False):
        assert await run_once(f.sessions, f.worker)
    assert (await finish_task(f, task))["status"] == "FAILED" and stub.calls == {"research/1": 1}
    async with f.sessions() as db:
        statuses = await rows(db, """SELECT step_key,status,blocked_by FROM studio_agent_step
            WHERE task_id=CAST(:task AS uuid) AND (step_key LIKE 'research/%/tool/%' OR status='BLOCKED')""",
                              task=task["task_id"])
    by_key = {step["step_key"]: step for step in statuses}
    assert by_key["research/1/tool/1"]["status"] == "FAILED"
    assert by_key["research/1/tool/2"]["status"] == "SUCCEEDED"
    assert by_key["research/2/model"]["blocked_by"] == {"research/1/tool/1": "INVALID_TOOL_CALL"}
    assert by_key["generate/model"]["status"] == by_key["publish/candidate"]["status"] == "BLOCKED"


@scenario
async def test_concurrent_dag_chunk_reservations_stop_second_outbound_request(f):
    task = await attach(f, "# A\n电池用于储能。\n# B\n电池用于储能。")
    candidate = {"concepts": [{"label": "电池", "definition": "储能设备", "quotes": ["电池用于储能"]}], "relations": []}
    stub = ModelStub(candidate=candidate)
    stub.held = "generate"
    messages = [{"role": "user", "content": "fixed synthetic request"}]
    body = {"model": "replay-fixture", "messages": messages, "max_tokens": 100, "temperature": 0,
            "response_format": {"type": "json_object"}}
    ceiling = len(json.dumps(body, ensure_ascii=False).encode()) + 100

    async def fixed(self, _context, _research, _chunk=None):
        return await self.provider.call(messages, schema=CandidateGraph)

    async with stub.serve(embedding=False) as patch:
        patch.setenv("STUDIO_DOCUMENT_CONCURRENCY", "2")
        patch.setenv("STUDIO_AGENT_RUN_MAX_TOKENS", str(ceiling))
        patch.setenv("STUDIO_AGENT_MAX_OUTPUT_TOKENS", "100")
        patch.setenv("STUDIO_MODEL_NO_THINKING", "0")
        patch.setenv("STUDIO_MODEL_JSON_SCHEMA", "0")
        patch.setattr(Agent, "generate", fixed)
        execution = asyncio.create_task(run_once(f.sessions, f.worker))
        try:
            async with asyncio.timeout(10):
                await stub.received.wait()
                while True:
                    async with f.sessions() as db:
                        failed = await one(db, """SELECT id FROM studio_agent_step WHERE task_id=CAST(:task AS uuid)
                            AND error_code='RUN_MODEL_BUDGET'""", task=task["task_id"])
                    if failed:
                        break
                    await asyncio.sleep(.025)
                assert stub.calls == {"generate": 1}
                assert (await finish_task(f, task))["status"] == "WORKING"
        finally:
            stub.release.set()
            assert await asyncio.wait_for(execution, 8)
    assert (await finish_task(f, task))["status"] == "FAILED" and stub.calls == {"generate": 1}
    async with f.sessions() as db:
        budget = await one(db, "SELECT model_calls,charged_tokens FROM studio_run_budget WHERE run_id=CAST(:run AS uuid)",
                           run=task["run_id"])
    assert budget == {"model_calls": 1, "charged_tokens": 17}


@scenario
async def test_workflow_timeout_cancels_live_chunk_sends(f):
    task = await attach(f, "# A\n电池用于储能。\n# B\n导线连接电网。")
    cancelled = set()

    async def blocked(_self, _context, _research, chunk=None):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.add(chunk["section_path"])
            raise

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("STUDIO_AGENT_TIMEOUT_SECONDS", "4")
        patch.setenv("STUDIO_DOCUMENT_CONCURRENCY", "2")
        patch.setattr(Agent, "generate", blocked)
        assert await asyncio.wait_for(run_once(f.sessions, f.worker), 10)
    assert cancelled == {"A", "B"} and (await finish_task(f, task))["status"] == "FAILED"
    async with f.sessions() as db:
        attempts = await rows(db, """SELECT a.status,a.error_code FROM studio_agent_step_attempt a
            JOIN studio_agent_step s ON s.id=a.step_id WHERE a.run_id=CAST(:run AS uuid) AND s.chunk_id IS NOT NULL""",
                              run=task["run_id"])
        assert not await one(db, """SELECT id FROM studio_change_set WHERE run_id=CAST(:run AS uuid)""", run=task["run_id"])
    assert attempts == [{"status": "ABANDONED", "error_code": "WORKFLOW_TIMEOUT"}] * 2


@scenario
async def test_lost_chunk_commit_ack_replays_dynamic_branch_without_second_charge(f):
    task = await attach(f, "# A\n电池用于储能。\n# B\n电池用于储能。")
    candidate = {"concepts": [{"label": "电池", "definition": "储能设备", "quotes": ["电池用于储能"]}], "relations": []}
    stub = ModelStub(candidate=candidate)
    proxy = CommitAckProxy(f.engine.url)
    generate = Agent.generate
    complete = StepExecutor.complete
    entered_b = asyncio.Event()
    ids = {}

    async def block_b_before_request(self, context, research, chunk):
        section = chunk["section_path"]
        ids[section] = chunk["id"]
        if section == "B":
            entered_b.set()
            await asyncio.Event().wait()
        else:
            # Both Send tasks have registered attempts before the network fault.
            await asyncio.wait_for(entered_b.wait(), 8)
        return await generate(self, context, research, chunk)

    async def drop_confirmation(self, step, *args, **kwargs):
        if step["chunk_id"] is None:
            return await complete(self, step, *args, **kwargs)
        assert step["chunk_id"] == ids["A"]
        async with proxy.sessions() as sessions:
            proxied = StepExecutor(sessions, self.run, self.lock, self.policy, durable_budget=True)
            return await complete(proxied, step, *args, **kwargs)

    async with stub.serve(embedding=False) as patch:
        patch.setenv("STUDIO_DOCUMENT_CONCURRENCY", "2")
        patch.setattr("studio.retry_policy.uniform", lambda _low, _high: 0)
        with pytest.MonkeyPatch.context() as fault:
            fault.setattr(Agent, "generate", block_b_before_request)
            fault.setattr(StepExecutor, "complete", drop_confirmation)
            with pytest.raises(DBAPIError):
                await asyncio.wait_for(run_once(f.sessions, f.worker), 15)
        assert proxy.commits == [(True, b"I")] and stub.calls == {"generate": 1}
        await expire(f, task["run_id"])
        assert await run_once(f.sessions, uuid4())
    assert stub.calls == {"generate": 2} and (await finish_task(f, task))["status"] == "REVIEW"
    async with f.sessions() as db:
        saved = await rows(db, """SELECT c.section_path,a.generation,a.status,a.model_requests FROM studio_agent_step_attempt a
            JOIN studio_agent_step s ON s.id=a.step_id JOIN v1_document_chunk c ON c.id=s.chunk_id
            WHERE a.run_id=CAST(:run AS uuid) ORDER BY c.section_path,a.generation""", run=task["run_id"])
        counts = await one(db, """SELECT b.model_calls,b.charged_tokens,
            (SELECT count(*) FROM studio_event_log WHERE chat_id=:chat AND event_type='candidate') AS candidate_events
            FROM studio_run_budget b WHERE b.run_id=CAST(:run AS uuid)""", run=task["run_id"], chat=f.chat)
    assert [tuple(item.values()) for item in saved] == [("A", 1, "SUCCEEDED", 1), ("B", 1, "ABANDONED", 0),
                                                       ("B", 2, "SUCCEEDED", 1)]
    assert counts == {"model_calls": 2, "charged_tokens": 34, "candidate_events": 1}
