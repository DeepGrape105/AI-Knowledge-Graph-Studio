import asyncio
import json
import os
import re
import sys
import time
from contextlib import AsyncExitStack, asynccontextmanager
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from langchain_core.callbacks import BaseCallbackHandler
from langgraph.checkpoint.base import empty_checkpoint
from sqlalchemy import event

from studio import worker
from studio.db import execute, one, rows
from studio.step_executor import LeaseLost
from test_step_execution import advance_retry_clock, attach
from test_studio import Fixture, scenario
from test_workflow_replay import ModelStub, call_tool, expire, finish_task

pytest.importorskip("langgraph.checkpoint.postgres.aio")

from studio import checkpointer_poc as cp
from test_commit_ack_loss import CommitAckProxy


SOURCE = "# A\n电池用于储能。\n# B\n电池用于储能。\n# C\n电池用于储能。"
CANDIDATE = {"concepts": [{"label": "电池", "definition": "储能设备", "quotes": ["电池用于储能"]}],
             "relations": []}


@asynccontextmanager
async def experimental(f):
    async with cp.new_pool(cp.conninfo(f.engine)) as pool:
        await cp.setup(pool)
        yield cp.CheckpointerPOC(pool)


async def finish_and_read(f, task):
    candidate = await finish_task(f, task)
    assert candidate["status"] == "REVIEW", candidate
    url, body = f.finalize(candidate)
    response = await f.client.post(url, json=body)
    assert response.status_code == 200, response.text
    assert response.json()["knowledge_revision"] == 1
    signature = [{**{k: op[k] for k in ("kind", "label", "definition")},
                  "evidence": [{k: c[k] for k in ("quote", "section", "start", "end", "chunk_sha256")}
                               for c in op["evidence"]]} for op in candidate["operations"]]
    async with f.sessions() as db:
        concepts = await rows(db, "SELECT label,definition FROM v1_concept WHERE graph_id=:id ORDER BY label", id=f.graph)
        evidence = await rows(db, """SELECT excerpt,section_path,start_offset,end_offset FROM v1_evidence
            WHERE graph_id=:id ORDER BY start_offset""", id=f.graph)
        counts = await one(db, """SELECT
            (SELECT count(*) FROM studio_change_set WHERE run_id=CAST(:run AS uuid)) AS candidates,
            (SELECT count(*) FROM studio_event_log WHERE chat_id=:chat AND event_type='candidate') AS events,
            (SELECT count(*) FROM v1_revision_journal WHERE graph_id=:graph AND domain='KNOWLEDGE' AND revision>0) AS revisions""",
                       run=task["run_id"], chat=f.chat, graph=f.graph)
    assert counts == {"candidates": 1, "events": 1, "revisions": 1}
    assert concepts == [{"label": "电池", "definition": "储能设备"}]
    assert [(record["section_path"], record["start_offset"], record["end_offset"]) for record in evidence] == [
        ("A", 4, 10), ("B", 16, 22), ("C", 28, 34)]
    assert [(record["excerpt"], record["start_offset"], record["end_offset"]) for record in evidence] == [
        (cite["quote"], cite["start"], cite["end"]) for op in signature for cite in op["evidence"]]
    return signature, concepts, evidence


async def kill_worker(mode, boundary):
    child = await asyncio.create_subprocess_exec(sys.executable, "-B", "-c", """
import asyncio
import os
import sys
from contextlib import AsyncExitStack
from uuid import uuid4

from studio import checkpointer_poc as cp, worker
from studio.agent import Agent
from studio.db import database
from studio.step_executor import StepExecutor

mode, boundary = sys.argv[1:]
generate = Agent.generate
complete = StepExecutor.complete
pending = cp.FencedSaver.aput_writes
finish = worker.finish
first = None
signal = asyncio.Event()

async def stop():
    print('F2_BOUNDARY_REACHED', flush=True)
    await asyncio.Event().wait()

async def hold_siblings(self, context, research, chunk=None, **kwargs):
    global first
    if boundary != 'end':
        if chunk['section_path'] != 'A':
            signal.set()
            await asyncio.Event().wait()
        first = chunk['id']
        await asyncio.wait_for(signal.wait(), 8)
    return await generate(self, context, research, chunk, **kwargs)

async def after_ledger(self, step, *args, **kwargs):
    state = await complete(self, step, *args, **kwargs)
    if boundary == 'ledger' and first is not None and step['chunk_id'] == first and state['status'] == 'SUCCEEDED':
        await stop()
    return state

async def after_pending(self, config, writes, task_id, task_path=''):
    await pending(self, config, writes, task_id, task_path)
    if boundary == 'pending' and any(channel == 'chunk_results' and
        any(item['chunk_id'] == first and item['status'] == 'SUCCEEDED' for item in value.values())
        for channel, value in writes):
        await stop()

async def before_publish(sessions, run, operations=None, **kwargs):
    if boundary == 'end' and operations:
        await stop()
    return await finish(sessions, run, operations, **kwargs)

async def main():
    Agent.generate = hold_siblings
    StepExecutor.complete = after_ledger
    cp.FencedSaver.aput_writes = after_pending
    worker.finish = before_publish
    engine,sessions = database()
    try:
        async with AsyncExitStack() as stack:
            experiment = None
            if mode == 'checkpoint':
                pool = await stack.enter_async_context(cp.new_pool(cp.conninfo(engine)))
                experiment = cp.CheckpointerPOC(pool)
            await worker.run_once(sessions, uuid4(), checkpoint_poc=experiment)
    finally:
        await engine.dispose()

asyncio.run(main())
""", mode, boundary, stdout=asyncio.subprocess.PIPE)
    try:
        marker = await asyncio.wait_for(child.stdout.readline(), 25)
        assert marker.strip() == b"F2_BOUNDARY_REACHED", marker
    finally:
        if child.returncode is None:
            child.kill()
        await asyncio.wait_for(child.wait(), 6)
    assert child.returncode != 0
    if os.name == "posix":
        assert child.returncode == -9


class NodeCounter(BaseCallbackHandler):
    def __init__(self):
        self.nodes = []

    def on_chain_start(self, serialized, inputs, *, tags=None, metadata=None, name=None, **kwargs):
        node = (metadata or {}).get("langgraph_node")
        if node and node == name and any(tag.startswith("graph:step:") for tag in tags or []):
            self.nodes.append(node)


async def checkpoint_size(db, run):
    return await one(db, """SELECT
        (SELECT count(*) FROM studio_checkpoint_poc.checkpoints WHERE thread_id LIKE :prefix) AS snapshots,
        (SELECT count(*) FROM studio_checkpoint_poc.checkpoint_writes WHERE thread_id LIKE :prefix) AS writes,
        (SELECT coalesce(sum(pg_column_size(c)),0) FROM studio_checkpoint_poc.checkpoints c WHERE thread_id LIKE :prefix)
        + (SELECT coalesce(sum(pg_column_size(b)),0) FROM studio_checkpoint_poc.checkpoint_blobs b WHERE thread_id LIKE :prefix)
        + (SELECT coalesce(sum(pg_column_size(w)),0) FROM studio_checkpoint_poc.checkpoint_writes w WHERE thread_id LIKE :prefix) AS bytes""",
                     prefix=f"{run}:%")


async def replay_metrics(f, task, experiment, stub, patch):
    counter = NodeCounter()
    if experiment:
        experiment.callbacks = [counter]
    else:
        graph = worker.workflow

        async def invoke(input_, config, **kwargs):
            return await graph.ainvoke(input_, {**config, "callbacks": [counter]}, **kwargs)

        patch.setattr(worker, "workflow", SimpleNamespace(ainvoke=invoke))
    ledger_reads = 0
    sql_checkout_ms = 0.0

    def inspect(_conn, _cursor, sql, *_args):
        nonlocal ledger_reads
        if sql.lstrip().upper().startswith("SELECT") and re.search(r"\bstudio_agent_step(?:_attempt)?\b", sql):
            ledger_reads += 1

    pool = f.engine.sync_engine.pool
    get = pool._do_get

    def timed_checkout():
        nonlocal sql_checkout_ms
        started = time.perf_counter()
        try:
            return get()
        finally:
            sql_checkout_ms += (time.perf_counter() - started) * 1000

    async with f.sessions() as db:
        pos = (await one(db, "SELECT pg_current_wal_insert_lsn()::text AS lsn"))["lsn"]
        before = await checkpoint_size(db, task["run_id"])
    pool_wait = experiment.pool.get_stats().get("requests_wait_ms", 0) if experiment else 0
    outbound_before = sum(stub.calls.values())
    event.listen(f.engine.sync_engine, "before_cursor_execute", inspect)
    patch.setattr(pool, "_do_get", timed_checkout)
    start = time.perf_counter()
    try:
        assert await asyncio.wait_for(worker.run_once(f.sessions, uuid4(), checkpoint_poc=experiment), 20)
    finally:
        event.remove(f.engine.sync_engine, "before_cursor_execute", inspect)
        patch.setattr(pool, "_do_get", get)
    elapsed = (time.perf_counter() - start) * 1000
    async with f.sessions() as db:
        wal = await one(db, """SELECT pg_wal_lsn_diff(pg_current_wal_insert_lsn(),
            CAST(CAST(:lsn AS text) AS pg_lsn))::bigint AS bytes""", lsn=pos)
        after = await checkpoint_size(db, task["run_id"])
        budget = await one(db, """SELECT model_calls,charged_tokens FROM studio_run_budget
            WHERE run_id=CAST(:run AS uuid)""", run=task["run_id"])
    return {"resume_ms": round(elapsed, 2), "nodes": counter.nodes,
            "ledger_reads": ledger_reads + (experiment.ledger_reads if experiment else 0),
            "sql_checkout_ms": round(sql_checkout_ms, 2),
            "psycopg_wait_ms": (experiment.pool.get_stats().get("requests_wait_ms", 0) - pool_wait) if experiment else 0,
            "wal_bytes": wal["bytes"], "checkpoint_delta_bytes": after["bytes"] - before["bytes"],
            "checkpoint_total": after, "http_recovery": sum(stub.calls.values()) - outbound_before,
            "http_total": sum(stub.calls.values()), **budget}


def test_process_kill_paired_with_start_replay(monkeypatch):
    async def verify():
        for iteration in range(int(os.getenv("STUDIO_POC_REPETITIONS", "1"))):
            pair = {}
            modes = ("start", "checkpoint") if iteration % 2 == 0 else ("checkpoint", "start")
            for mode in modes:
                async with AsyncExitStack() as stack:
                    fixture_patch = stack.enter_context(pytest.MonkeyPatch.context())
                    f = Fixture()
                    await f.prepare(fixture_patch, stack)
                    poc = await stack.enter_async_context(experimental(f))
                    task = await attach(f, SOURCE)
                    stub = ModelStub(candidate=CANDIDATE)
                    async with stub.serve(embedding=False) as patch:
                        patch.setenv("STUDIO_DOCUMENT_CONCURRENCY", "2")
                        patch.setattr("studio.retry_policy.uniform", lambda _low, _high: 0)
                        await kill_worker(mode, "pending" if mode == "checkpoint" else "ledger")
                        assert stub.calls == {"generate": 1}
                        await expire(f, task["run_id"])
                        measured = await replay_metrics(f, task, poc if mode == "checkpoint" else None, stub, patch)
                    if mode == "checkpoint":
                        assert poc.last_mode == "resume"
                        assert measured["nodes"].count("document_chunk") == 2
                    assert measured["http_total"] == measured["model_calls"] == 3
                    assert measured["charged_tokens"] == 51 and measured["http_recovery"] == 2
                    pair[mode] = await finish_and_read(f, task)
                    print("F2_METRIC " + json.dumps({"mode": mode, "iteration": iteration + 1, **measured}), flush=True)
            assert pair["start"] == pair["checkpoint"]

    asyncio.run(verify())


@pytest.mark.parametrize("boundary,damage", [("ledger", None), ("end", None), ("end", "missing"),
                                              ("end", "invalid"), ("end", "version")])
def test_checkpoint_recovery_boundaries(monkeypatch, boundary, damage):
    async def verify(f):
        async with experimental(f) as poc:
            task = await attach(f, SOURCE)
            stub = ModelStub(candidate=CANDIDATE)
            async with stub.serve(embedding=False) as patch:
                patch.setenv("STUDIO_DOCUMENT_CONCURRENCY", "2")
                patch.setattr("studio.retry_policy.uniform", lambda _low, _high: 0)
                await kill_worker("checkpoint", boundary)
                outbound = sum(stub.calls.values())
                assert outbound == (3 if boundary == "end" else 1)
                if damage:
                    async with f.sessions.begin() as db:
                        if damage == "missing":
                            await execute(db, """UPDATE studio_checkpoint_poc.run_epochs SET checkpoint_epoch=checkpoint_epoch+1
                                WHERE run_id=CAST(:run AS uuid)""", run=task["run_id"])
                        elif damage == "invalid":
                            await execute(db, """UPDATE studio_checkpoint_poc.checkpoints SET metadata=metadata-'poc_checksum'
                                WHERE thread_id LIKE :prefix""", prefix=f"{task['run_id']}:%")
                        else:
                            await execute(db, """UPDATE studio_checkpoint_poc.run_epochs SET workflow_version='incompatible'
                                WHERE run_id=CAST(:run AS uuid)""", run=task["run_id"])
                await expire(f, task["run_id"])
                counter = NodeCounter()
                poc.callbacks = [counter]
                assert await worker.run_once(f.sessions, f.worker, checkpoint_poc=poc)
            assert stub.calls == {"generate": 3}
            assert poc.last_mode == ("fallback" if damage else "resume")
            if boundary == "end" and not damage:
                assert counter.nodes == []
            if boundary == "ledger":
                assert counter.nodes.count("document_chunk") == 3
            await finish_and_read(f, task)

    scenario(verify)(monkeypatch)


def synthetic_agent(run):
    return SimpleNamespace(run=run, model_profile=lambda: [], embedding_profile=lambda: [])


@scenario
async def test_generation_one_late_snapshot_and_pending_writes_are_rejected(f):
    await f.submit("脑暴：海洋数据")
    async with experimental(f) as poc:
        generation_one = await worker.claim(f.sessions, f.worker)
        thread, _, _ = await poc.target(synthetic_agent(generation_one))
        saver = cp.FencedSaver(poc.pool, thread)
        config = {"configurable": {"thread_id": thread.id, "checkpoint_ns": ""}}
        head = await saver.aput(config, empty_checkpoint(), {}, {})
        await expire(f, generation_one["id"])
        generation_two = await worker.claim(f.sessions, uuid4())
        current, mode, _ = await poc.target(synthetic_agent(generation_two))
        assert generation_two["generation"] == 2 and thread.id == current.id and mode == "resume"
        async with f.sessions() as db:
            before = await checkpoint_size(db, generation_one["id"])
        with pytest.raises(LeaseLost):
            await saver.aput(head, empty_checkpoint(), {}, {})
        with pytest.raises(LeaseLost):
            await saver.aput_writes(head, [("example", "late")], "late-task")
        async with f.sessions() as db:
            assert await checkpoint_size(db, generation_one["id"]) == before
        assert await worker.finish(f.sessions, generation_two) is None


@scenario
async def test_stepwaiting_retry_after_creates_new_epoch_and_uses_only_due_steps(f):
    task = await attach(f, SOURCE)
    stub = ModelStub(candidate=CANDIDATE)
    stub.fail_once = {"generate": 429}
    async with experimental(f) as poc, stub.serve(embedding=False):
        assert await worker.run_once(f.sessions, f.worker, checkpoint_poc=poc)
        assert (await finish_task(f, task))["status"] == "WORKING"
        assert not await worker.run_once(f.sessions, f.worker, checkpoint_poc=poc)
        async with f.sessions() as db:
            retry = await one(db, """SELECT r.available_at=s.next_attempt_at AS scheduled,
                s.next_attempt_at-a.finished_at=interval '60 seconds' AS waited
                FROM studio_agent_step_attempt a JOIN studio_agent_step s ON s.id=a.step_id
                JOIN studio_agent_run r ON r.id=a.run_id WHERE r.id=CAST(:run AS uuid) AND a.error_code='HTTP_429'""",
                              run=task["run_id"])
        assert retry == {"scheduled": True, "waited": True} and stub.calls == {"generate": 3}
        await advance_retry_clock(f, task)
        assert await worker.run_once(f.sessions, f.worker, checkpoint_poc=poc)
        assert poc.last_mode == "new" and stub.calls == {"generate": 4}
        async with f.sessions() as db:
            saved = await one(db, """SELECT checkpoint_epoch FROM studio_checkpoint_poc.run_epochs
                WHERE run_id=CAST(:run AS uuid)""", run=task["run_id"])
        assert saved["checkpoint_epoch"] == 2
    await finish_and_read(f, task)


@scenario
async def test_document_manual_retry_uses_new_thread_and_successful_chunk_ledger(f):
    task = await attach(f, SOURCE)
    stub = ModelStub(candidate=CANDIDATE)
    stub.fail_once = {"generate": 400}
    async with experimental(f) as poc, stub.serve(embedding=False):
        assert await worker.run_once(f.sessions, f.worker, checkpoint_poc=poc)
        assert (await finish_task(f, task))["status"] == "FAILED"
        request = await f.client.post(f"{f.url}/tasks/{task['task_id']}/retry?request_id={uuid4()}")
        assert request.status_code == 200
        latest = {**task, **request.json()}
        assert latest["run_id"] != task["run_id"] and latest["revision"] == task["revision"]
        assert await worker.run_once(f.sessions, f.worker, checkpoint_poc=poc)
        assert stub.calls == {"generate": 4} and poc.last_mode == "new"
    await finish_and_read(f, latest)


@scenario
async def test_takeover_after_stepwaiting_before_requeue_preserves_deadline(f):
    task = await attach(f, SOURCE)
    stub = ModelStub(candidate=CANDIDATE)
    stub.fail_once = {"generate": 429}
    async with experimental(f) as poc, stub.serve(embedding=False):
        async def lose_worker_before_queue(_sessions, _run, available_at):
            assert available_at is not None
            raise worker.CheckpointUnavailable("interrupted before persisting READY time on Run")

        with pytest.MonkeyPatch.context() as fault:
            fault.setattr(worker, "yield_run", lose_worker_before_queue)
            with pytest.raises(worker.CheckpointUnavailable):
                await worker.run_once(f.sessions, f.worker, checkpoint_poc=poc)
        await expire(f, task["run_id"])
        assert await worker.run_once(f.sessions, uuid4(), checkpoint_poc=poc)
        assert poc.last_mode == "fallback" and stub.calls == {"generate": 3}
        assert not await worker.run_once(f.sessions, f.worker, checkpoint_poc=poc)
        await advance_retry_clock(f, task)
        assert await worker.run_once(f.sessions, f.worker, checkpoint_poc=poc)
        assert poc.last_mode == "new" and stub.calls == {"generate": 4}
    await finish_and_read(f, task)


@scenario
async def test_research_observations_survive_checkpoint_end(f):
    source = await f.submit("脑暴：制程校验断言")
    assert await worker.run_once(f.sessions, f.worker)
    url, body = f.finalize(await finish_task(f, source))
    assert (await f.client.post(url, json=body)).status_code == 200
    async with f.sessions() as db:
        assertion = await one(db, "SELECT id FROM v1_canonical_assertion WHERE graph_id=:graph", graph=f.graph)
    task = await f.submit("脑暴：海洋数据")
    candidate = {"concepts": [], "relations": [], "assertions": [{
        "action": "UPDATE", "target_id": str(assertion["id"]), "description": "改进制程核对流程",
        "participants": [{"role": "ACTOR", "mention": "审查员"}, {"role": "TARGET", "mention": "批次"}],
        "relations": [{"source": 0, "target": 1, "predicate": "PRECEDES"}],
    }]}
    stub = ModelStub([call_tool("search_graph", {"query": "制程校验"}, "root")], candidate=candidate)
    async with experimental(f) as poc, stub.serve(embedding=False):
        await kill_worker("checkpoint", "end")
        await expire(f, task["run_id"])
        assert await worker.run_once(f.sessions, f.worker, checkpoint_poc=poc)
        assert poc.last_mode == "resume"
    assert stub.calls == {"research/1": 1, "research/2": 1, "generate": 1}
    result = await finish_task(f, task)
    operation, = result["operations"]
    assert operation["target_id"] == str(assertion["id"])
    assert operation["kind"] == "UPDATE_ASSERTION" and operation["base_assertion"]["entityVersion"] == 1
    url, body = f.finalize(result)
    assert (await f.client.post(url, json=body)).json()["knowledge_revision"] == 2


@scenario
async def test_steer_reuses_run_id_but_changes_revision_thread(f):
    task = await f.submit("脑暴：海洋数据")
    async with experimental(f) as poc:
        active = await worker.claim(f.sessions, f.worker)
        original, _, _ = await poc.target(synthetic_agent(active))
        old_saver = cp.FencedSaver(poc.pool, original)
        old_cfg = {"configurable": {"thread_id": original.id, "checkpoint_ns": ""}}
        await old_saver.aput(old_cfg, empty_checkpoint(), {}, {})
        revised = await f.submit("改进当前任务：增加海岸监测", task_id=task["task_id"], mode="STEER")
        assert revised["run_id"] == task["run_id"] and revised["revision"] == 2
        with pytest.raises(LeaseLost):
            await old_saver.aput_writes(old_cfg, [("example", "late")], "late-task")
        assert await worker.run_once(f.sessions, f.worker, checkpoint_poc=poc)
        assert poc.last_mode == "new"
    result = await finish_task(f, task)
    assert result["status"] == "REVIEW" and result["revision"] == 2
    assert any("监测" in op["label"] for op in result["operations"])
    url, body = f.finalize(result)
    assert (await f.client.post(url, json=body)).json()["knowledge_revision"] == 1


async def verify_postgres_commit_ack_loss(f, pending):
    task = await attach(f, SOURCE)
    stub = ModelStub(candidate=CANDIDATE)
    proxy = CommitAckProxy(f.engine.url)
    native_pending = cp.FencedSaver.aput_writes
    native_snapshot = cp.FencedSaver.aput

    async with experimental(f) as poc, stub.serve(embedding=False) as patch:
        patch.setenv("STUDIO_DOCUMENT_CONCURRENCY", "1")
        patch.setattr("studio.retry_policy.uniform", lambda _low, _high: 0)
        async with await asyncio.start_server(proxy.handle, "127.0.0.1", 0) as relay:
            port = relay.sockets[0].getsockname()[1]
            url = f.engine.url.set(drivername="postgresql", host="127.0.0.1", port=port,
                                   query={"sslmode": "disable", "gssencmode": "disable"})
            async with cp.new_pool(url.render_as_string(hide_password=False)) as intercepted:
                async def drop_pending(self, config, writes, task_id, task_path=""):
                    if any(channel == "chunk_results" for channel, _ in writes) and not proxy.commits:
                        proxy.armed = True
                        self = cp.FencedSaver(intercepted, self.thread)
                    await native_pending(self, config, writes, task_id, task_path)

                async def drop_snapshot(self, config, checkpoint, metadata, new_versions):
                    if checkpoint["channel_values"].get("operations") and not proxy.commits:
                        proxy.armed = True
                        self = cp.FencedSaver(intercepted, self.thread)
                    return await native_snapshot(self, config, checkpoint, metadata, new_versions)

                with pytest.MonkeyPatch.context() as fault:
                    if pending:
                        fault.setattr(cp.FencedSaver, "aput_writes", drop_pending)
                    else:
                        fault.setattr(cp.FencedSaver, "aput", drop_snapshot)
                    with pytest.raises(worker.CheckpointUnavailable):
                        await asyncio.wait_for(worker.run_once(f.sessions, f.worker, checkpoint_poc=poc), 15)
                assert proxy.commits == [(True, b"I")]
                async with f.sessions() as db:
                    if pending:
                        query = """SELECT count(*) AS count FROM studio_checkpoint_poc.checkpoint_writes
                            WHERE channel='chunk_results' AND thread_id LIKE :prefix"""
                    else:
                        query = """SELECT count(*) AS count FROM studio_checkpoint_poc.checkpoints
                            WHERE checkpoint->'channel_versions' ? 'operations' AND thread_id LIKE :prefix"""
                    durable = await one(db, query, prefix=f"{task['run_id']}:%")
                    assert durable["count"] >= 1
        await expire(f, task["run_id"])
        assert await worker.run_once(f.sessions, uuid4(), checkpoint_poc=poc)
        assert poc.last_mode == "resume"
    assert stub.calls == {"generate": 3}
    await finish_and_read(f, task)
    async with f.sessions() as db:
        budget = await one(db, """SELECT model_calls,charged_tokens FROM studio_run_budget
            WHERE run_id=CAST(:run AS uuid)""", run=task["run_id"])
    assert budget == {"model_calls": 3, "charged_tokens": 51}


@scenario
async def test_pending_write_postgres_commit_ack_loss_recovers(f):
    await verify_postgres_commit_ack_loss(f, pending=True)


@scenario
async def test_snapshot_postgres_commit_ack_loss_recovers(f):
    await verify_postgres_commit_ack_loss(f, pending=False)
