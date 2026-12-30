import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from studio.intent import decode_plan
from studio.worker import run_once
from studio.db import rows
from test_draft_outcomes import Script, reply, READY
from test_studio import scenario

TRACE = Path(__file__).resolve().parents[3] / "evaluation/private/replay-planner/planner.json"


def test_recorded_planner_echo():
    if not TRACE.exists():
        pytest.skip("Private planner recording unavailable")
    call = json.loads(TRACE.read_text(encoding="utf-8-sig"))
    supplied = json.loads(call["input"]["messages"][-1]["content"])
    raw = call["output"]["choices"][0]["message"]["content"]
    with pytest.raises(ValueError, match="extra_forbidden"):
        decode_plan(raw)
    action, = decode_plan(raw, supplied).actions
    assert action.kind == "CREATE_TASK" and action.content == supplied["user_message"]
    assert action.semantics["messages"] == [1]
    for key, value in (("dialogue", {}), ("target", "T2"), ("ignore", True)):
        changed = dict(json.loads(raw), **{key:value})
        with pytest.raises(ValueError):
            decode_plan(json.dumps(changed), supplied)
    changed = json.loads(raw)
    changed["dialogue"]["history"][0]["index"] = True
    with pytest.raises(ValueError):
        decode_plan(json.dumps(changed), supplied)


async def fail_initial(f, title):
    with Script(reply(),reply()) as script:
        first = await f.submit(title, routing="new",operation="brainstorm")
        assert not script.bodies
        assert await run_once(f.sessions, f.worker)
    assert (await f.state())["tasks"][0]["status"] == "FAILED"
    return first


@scenario
async def test_recorded_retry(f):
    if not TRACE.exists():
        pytest.skip("Private planner recording unavailable")
    call = json.loads(TRACE.read_text(encoding="utf-8-sig"))
    data = json.loads(call["input"]["messages"][-1]["content"])
    title = data["user_message"]
    original = TRACE.parent.parent / "replay-relations/calls.json"
    if not original.exists():
        pytest.skip("Private generation recording unavailable")
    replies = [r["output"]["choices"][0]["message"] for r in json.loads(original.read_text(encoding="utf-8-sig"))
               if r["status"] == 200 and r["step"] in ("generate/model","generate/repair")]
    initial = next(r["output"]["choices"][0]["message"] for r in json.loads(original.read_text(encoding="utf-8-sig"))
                   if r["status"] == 200 and r["step"] == "planner")
    with Script(initial, reply(), reply()):
        first = await f.submit(title, routing="auto")
        assert await run_once(f.sessions,f.worker)
    assert (await f.state())["tasks"][0]["status"] == "FAILED"
    params = dict(task_id=first["task_id"],routing=data["dialogue"]["selection"],expected_revision=1,
                  expected_status=data["tasks"][0]["status"],request_id=str(uuid4()))
    with Script(*replies) as script:
        script.patch.setenv("STUDIO_STREAM_DRAFTS","1")
        result = await f.submit(title, **params)
        assert result["task_id"] == first["task_id"] and result["revision"] == 2
        assert not result["context"]["planner"] and not script.bodies
        assert (await f.submit(title, **params)) == result
        assert await run_once(f.sessions,f.worker)
        assert len(script.bodies) == 2
    state = await f.state()
    task, = state["tasks"]
    assert task["status"] == "REVIEW" and state["knowledge_revision"] == 0
    assert len(task["operations"]) == 3 and "4 条关系" in task["activity"][-1]["notice"]
    if report := os.getenv("STUDIO_CONVERSATION_REPORT"):
        out = Path(report)
        out.mkdir(parents=True, exist_ok=True)
        (out/"planner_retry.json").write_text(json.dumps(dict(recording=TRACE.parent.name, task=task["id"],
            revisions=[1,2], original_run=first["run_id"],retry_run=result["run_id"],planner_calls=0,
            recorded_generation_responses=len(script.bodies),status=task["status"],notice=task["activity"][-1]["notice"],
            formal_revision=state["knowledge_revision"]),ensure_ascii=False,indent=2),encoding="utf8")


@scenario
async def test_explicit_retry_is_fenced(f):
    title = "Urban Ecology"
    first = await fail_initial(f,title)
    params = dict(task_id=first["task_id"],routing="reference",expected_revision=1,expected_status="FAILED",
                  operation="retry",content="重新执行上次失败的请求",request_id=str(uuid4()))
    with Script() as script:
        result = await f.submit(**params)
        assert result["revision"] == 2 and result["task_id"] == first["task_id"]
        assert not script.bodies
        stale = await f.client.post(f.url+"/messages",json=dict(params,request_id=str(uuid4())))
        assert stale.status_code in (409,422)
        separate = await f.submit(title, routing="new",operation="brainstorm")
        assert separate["task_id"] != result["task_id"]
    async with f.sessions() as db:
        records = await rows(db, """SELECT v.instructions,v.message_id,r.request_message_id,r.status
            FROM studio_task_revision v JOIN studio_agent_run r ON v.task_id=r.task_id AND v.number=r.revision
            WHERE v.task_id=CAST(:id AS uuid) ORDER BY v.number""", id=result["task_id"])
    old, new = records
    assert old["instructions"] == new["instructions"] == [title]
    assert old["message_id"] == new["message_id"]
    assert str(new["request_message_id"]) == result["message_id"]
    assert old["status"] == "FAILED" and new["status"] == "QUEUED"

    # The isolated database is shared by the suite's workers. Consume both queued jobs.
    assert await run_once(f.sessions,f.worker)
    assert await run_once(f.sessions,f.worker)


@scenario
async def test_failed_edit_requires_explicit_retry(f):
    first = await f.submit("声学", routing="new",operation="brainstorm")
    assert await run_once(f.sessions,f.worker)
    task = first["task_id"]
    await f.submit("继续完善当前任务", routing="reference", task_id=task)
    with Script(READY, reply(), reply()):
        assert await run_once(f.sessions,f.worker)
    assert (await f.state())["tasks"][0]["status"] == "FAILED"
    with Script() as script:
        wrong = await f.client.post(f.url+"/messages", json=dict(task_id=task,content="声学",routing="auto",
                                                                request_id=str(uuid4())))
        assert wrong.status_code == 422 and wrong.json()["code"] == "RETRY_ACTION_REQUIRED"
        retry = await f.submit("重新执行上次失败的请求", routing="reference", operation="retry",
                               expected_revision=2,expected_status="FAILED",task_id=task)
        assert retry["revision"] == 3 and task == retry["task_id"] and not script.bodies
    async with f.sessions() as db:
        items = await rows(db, """SELECT instructions,dependency_results,message_id FROM studio_task_revision
            WHERE task_id=CAST(:id AS uuid) AND number IN (2,3)""",id=task)
        assert len(items) == 2 and items[0] == items[1]
    assert await run_once(f.sessions,f.worker)
