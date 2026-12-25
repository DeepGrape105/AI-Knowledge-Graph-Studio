import json
from uuid import uuid4

import pytest

from studio import worker
from studio.db import execute, one
from test_step_execution import advance_retry_clock, attach
from test_studio import scenario
from test_workflow_replay import ModelStub, finish_task


async def report(f, task, suffix=""):
    response = await f.client.get(f"{f.url}/runs/{task['run_id']}/diagnostics{suffix}")
    assert response.status_code == 200, response.text
    return response.json()


async def request_trace(f, request_id):
    response = await f.client.get(f"{f.url}/requests/{request_id}/diagnostics")
    assert response.status_code == 200, response.text
    return response.json()


@scenario
async def test_request_through_retry_attempt_and_candidate(f):
    request_id = str(uuid4())
    private_marker = "PRIVATE_TRACE_FIXTURE"
    draft = {"actions": [{"kind": "QUESTION", "content": "问：当前有哪些数据？"},
                        {"kind": "CREATE_TASK", "content": "脑暴：合成电池"}]}
    planner = ModelStub(candidate=draft)
    message = {"request_id": request_id, "content": f"问：当前有哪些数据？脑暴：合成电池 {private_marker}"}
    async with planner.serve(embedding=False):
        response = await f.client.post(f.url + "/messages", json=message)
        assert response.status_code == 200, response.text
        task = response.json()
        assert (await f.client.post(f.url + "/messages", json=message)).json() == task
    assert planner.calls == {"generate": 1}
    origin = await request_trace(f, request_id)
    assert origin["id"] == task["message_id"]
    assert [action["kind"] for action in origin["actions"]] == ["QUESTION", "CREATE_TASK"]
    assert origin["runs"][0]["run_id"] == task["run_id"] and origin["runs"][0]["event"] == "queued"
    assert "answer" not in origin["actions"][0]
    plan_call, = origin["planning_metrics"]["provider_requests"]
    assert plan_call["http_status"] == 200 and plan_call["total_tokens"] == 17
    assert plan_call["provider_request_id"] == f"{origin['id']}:plan:1"

    async with f.sessions.begin() as db:
        await execute(db, "UPDATE studio_agent_run SET available_at=clock_timestamp()-interval '2 sec' WHERE id=CAST(:id AS uuid)",
                      id=task["run_id"])
    stub = ModelStub()
    stub.fail_once = {"research/1": 429}
    successor = uuid4()
    async with stub.serve(embedding=False):
        assert await worker.run_once(f.sessions, f.worker)
        waiting = await report(f, task)
        assert waiting["run"]["status"] == "QUEUED" and waiting["waiting"]["reason"] == "RETRY_WAIT"
        assert 0 < waiting["waiting"]["scheduled_wait_ms"] <= 60000
        retry, = [step for step in waiting["attention_steps"] if step["status"] == "RETRY_WAIT"]
        assert retry["next_attempt_at"] == waiting["run"]["available_at"]
        assert retry["error_category"] == "provider_transient"
        attempt, = [a for a in waiting["recent_attempts"] if a["provider_http_status"] == 429]
        assert attempt["provider_latency_ms"] >= 0 and attempt["budget_state"] == "UNKNOWN"
        assert attempt["provider_request_id"] == f"{attempt['step_id']}:1"
        # In admission-enabled runs advance the provider clock alongside the Step clock.
        async with f.sessions.begin() as db:
            await execute(db, """UPDATE studio_provider_scope SET cooldown_until=clock_timestamp()
                WHERE scope IN (SELECT scope FROM studio_provider_permit WHERE run_id=CAST(:id AS uuid))""",
                          id=task["run_id"])
        await advance_retry_clock(f, task)
        assert await worker.run_once(f.sessions, successor)

    result = await report(f, task, "?limit=7")
    assert result["terminal"]["event"] == "candidate" and result["terminal"]["publication_ms"] > 0
    assert result["run"]["request_id"] == request_id and result["run"]["claim_count"] == 2
    assert result["budget"]["model_calls"] == 3 and result["attempt_totals"]["reported_tokens"] == 34
    timeline = result["timeline"]
    cursor = result["next_cursor"]
    assert cursor
    while cursor:
        page = await report(f, task, f"?after={cursor}&limit=7")
        timeline += page["timeline"]
        cursor = page["next_cursor"]
    assert [int(event["id"]) for event in timeline] == sorted({int(event["id"]) for event in timeline})
    claims = [event for event in timeline if event["event"] == "run_claimed"]
    assert [(item["generation"], item["worker_id"]) for item in claims] == [(1, str(f.worker)), (2, str(successor))]
    assert claims[0]["delay_ms"] >= 2000 and all(item["request_id"] == request_id for item in claims)
    assert timeline[-1]["event"] == "candidate" and "operations" not in timeline[-1]
    assert private_marker not in json.dumps([origin, result, timeline])
    metrics_response = await f.client.get(f.url + "/runtime-metrics?hours=1")
    assert metrics_response.status_code == 200, metrics_response.text
    metrics = metrics_response.json()
    assert metrics["queue_samples"] == 2 and metrics["queue_p95_ms"] >= metrics["queue_p50_ms"]
    assert metrics["provider_latency_samples"] == 3 and metrics["reported_tokens"] == 34
    assert metrics["unknown_reserved_tokens"] == attempt["reserved_tokens"]
    assert metrics["succeeded_runs"] == 1 and metrics["failed_runs"] == 0 and metrics["run_success_rate"] == 1
    assert metrics["retries"] == 1 and metrics["retry_rate"] == 1 / metrics["attempts"]
    print("RUNTIME_TRACE", json.dumps({"chat": str(f.chat), "request": request_id, "message": origin["id"],
          "task": task["task_id"], "run": task["run_id"], "plan_ms": origin["planning_metrics"]["plan_ms"],
          "dispatch_ms": origin["planning_metrics"]["dispatch_ms"],
          "claim_delays_ms": [event["delay_ms"] for event in claims],
          "retry_step": retry["step_key"], "attempt": attempt["provider_request_id"],
          "http_status": attempt["provider_http_status"], "http_ms": attempt["provider_latency_ms"],
          "budget": result["budget"], "candidate": result["terminal"]["change_set_id"],
          "publication_ms": result["terminal"]["publication_ms"]}))


@scenario
async def test_failed_run_explains_dependencies_and_is_chat_scoped(f):
    task = await f.submit("脑暴：合成电池")
    stub = ModelStub()
    stub.fail_once = {"research/1": 400}
    async with stub.serve(embedding=False):
        assert await worker.run_once(f.sessions, f.worker)
    failure = await report(f, task)
    assert failure["terminal"]["error_code"] == "HTTP_400"
    assert failure["terminal"]["error_category"] == "provider_rejected"
    blocked = {item["step_key"]: item for item in failure["attention_steps"] if item["status"] == "BLOCKED"}
    assert blocked["research/2/model"]["blocked_by"] == {"research/1/model": "HTTP_400"}
    assert blocked["publish/candidate"]["attempt_count"] == 0
    assert (await f.client.get(f.url + "/runtime-metrics")).json()["run_success_rate"] == 0

    other_chat = uuid4()
    assert (await f.client.post(f.base, json={"id": str(other_chat), "title": "Other chat"})).status_code == 200
    other_url = f"{f.base}/{other_chat}"
    assert (await f.client.get(f"{other_url}/runs/{task['run_id']}/diagnostics")).status_code == 404
    assert (await f.client.get(f"{other_url}/requests/{failure['run']['request_id']}/diagnostics")).status_code == 404
    empty = (await f.client.get(other_url + "/runtime-metrics")).json()
    assert empty["queue_samples"] == empty["model_requests"] == 0 and empty["run_success_rate"] is None
    assert (await f.client.get(f.url + "/runtime-metrics", headers={"Authorization": ""})).status_code == 401


@scenario
async def test_steer_restart_and_defer_trace_links(f):
    first = await f.submit("脑暴：可观测性")
    active = await worker.claim(f.sessions, f.worker)
    assert active["id"].hex == first["run_id"].replace("-", "")
    steer = await f.submit("补充当前选中任务的追踪范围", task_id=first["task_id"], mode="STEER")
    assert steer["run_id"] == first["run_id"]
    steered = await worker.claim(f.sessions, f.worker)
    deferred = await f.submit("补充当前选中任务的指标说明", task_id=first["task_id"], mode="DEFER")
    async with f.sessions() as db:
        deferred_id = (await one(db, "SELECT request_id FROM studio_chat_message WHERE id=CAST(:id AS uuid)",
                                 id=deferred["message_id"]))["request_id"]
    assert await worker.finish(f.sessions, steered) is None
    links = (await request_trace(f, deferred_id))["runs"]
    assert [item["event"] for item in links] == ["deferred", "queued"]
    assert links[0]["run_id"] == first["run_id"] and links[0]["run_id"] != links[1]["run_id"]
    queued = await worker.claim(f.sessions, f.worker)
    assert str(queued["request_id"]) == str(deferred_id)
    restart = await f.submit("补充当前选中任务的预算说明", task_id=first["task_id"], mode="RESTART")
    latest = await report(f, restart)
    links = (await request_trace(f, latest["run"]["request_id"]))["runs"]
    assert [(item["event"], item["run_id"]) for item in links] == [("run_finished", str(queued["id"])),
                                                                 ("queued", restart["run_id"])]
    generations = [item for item in (await report(f, first))["timeline"] if item["event"] == "run_claimed"]
    assert [item["revision"] for item in generations] == [1, 2]
    assert generations[0]["request_id"] != generations[1]["request_id"]
    assert await worker.run_once(f.sessions, f.worker)


@scenario
async def test_manual_document_retry_has_its_own_request_on_same_revision(f):
    task = await attach(f, "# A\n电池用于储能。")
    model = ModelStub(candidate={"concepts": [{"label": "电池", "definition": "储能设备", "quotes": ["电池用于储能"]}],
                                 "relations": []})
    model.fail_once = {"generate": 400}
    async with model.serve(embedding=False):
        assert await worker.run_once(f.sessions, f.worker)
        assert (await finish_task(f, task))["status"] == "FAILED"
        retry_id = str(uuid4())
        retry = await f.client.post(f"{f.url}/tasks/{task['task_id']}/retry?request_id={retry_id}")
        assert retry.status_code == 200, retry.text
        rerun = retry.json()
        assert (await request_trace(f, retry_id))["runs"][0]["run_id"] == rerun["run_id"]
        assert await worker.run_once(f.sessions, f.worker)
    diagnosis = await report(f, rerun)
    assert diagnosis["run"]["request_id"] == retry_id and diagnosis["run"]["revision"] == task["revision"]
    assert diagnosis["terminal"]["event"] == "candidate"
    assert model.calls == {"generate": 2}
    assert (await f.client.get(f.url + "/runtime-metrics")).json()["retries"] == 0


@scenario
async def test_claim_event_is_atomic_and_locked_chat_does_not_block_other_work(f):
    first = await f.submit("脑暴：第一条排队任务")
    other_chat = uuid4()
    assert (await f.client.post(f.base, json={"id": str(other_chat), "title": "Other chat"})).status_code == 200
    response = await f.client.post(f"{f.base}/{other_chat}/messages",
                                  json={"request_id": str(uuid4()), "content": "脑暴：第二条排队任务"})
    assert response.status_code == 200
    second = response.json()

    async def fail_event(*_args, **_kwargs):
        raise OSError("claim event insert interrupted")

    with pytest.MonkeyPatch.context() as fault:
        fault.setattr(worker, "event", fail_event)
        with pytest.raises(OSError):
            await worker.claim(f.sessions, f.worker)
    rolled_back = await report(f, first)
    assert rolled_back["run"]["status"] == "QUEUED" and rolled_back["run"]["generation"] == 0
    assert [entry["event"] for entry in rolled_back["timeline"]] == ["queued"]

    async with f.sessions.begin() as db:
        await execute(db, "SELECT id FROM studio_chat WHERE id=:chat FOR UPDATE", chat=f.chat)
        active = await worker.claim(f.sessions, f.worker)
        assert str(active["id"]) == second["run_id"]
    await worker.produce(f.sessions, active)
    assert await worker.run_once(f.sessions, f.worker)
    report_after = await report(f, first)
    assert [entry["generation"] for entry in report_after["timeline"] if entry["event"] == "run_claimed"] == [1]
