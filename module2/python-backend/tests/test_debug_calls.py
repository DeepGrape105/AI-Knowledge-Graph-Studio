from uuid import uuid4

import pytest

from studio import worker
from studio.debug_calls import clean, bounded
from test_studio import scenario
from test_workflow_replay import ModelStub


@scenario
async def test_product_cannot_open_developer_routes(f):
    base = f.url.split("/chats/")[0]
    for url in [base+"/developer/runs", f.url+"/developer/attempts", f.url+"/runtime-metrics",
                f.url+f"/runs/{uuid4()}/diagnostics", f.url+f"/developer/calls/{uuid4()}"]:
        assert (await f.client.get(url)).status_code == 404
        assert (await f.dev.get(url, headers={"X-Developer-Key": "", "Authorization": f.client.headers["Authorization"]})).status_code == 401
    assert (await f.dev.get("/api/graphs")).status_code == 200


def test_clean(monkeypatch):
    monkeypatch.setenv("STUDIO_MODEL_KEY", "private-value")
    assert "private-value" not in clean("nested private-value")
    assert "abc123" not in clean("Authorization: Bearer abc123")
    assert "abc123" not in clean({"password": "abc123"})["password"]
    assert "已截断" in bounded("a"*70000)


@scenario
async def test_planner_capture(f):
    planner = ModelStub(candidate={"actions":[{"kind":"CREATE_TASK","content":"建立合成图谱"}]})
    async with planner.serve(embedding=False) as patch:
        patch.setenv("STUDIO_DEBUG_CALLS","1")
        task = await f.submit("建立合成图谱")
        response = await f.dev.get(f.url+"/developer/attempts?run_id="+task["run_id"])
        call, = response.raise_for_status().json()
        assert call["step_key"] == "planner/model" and call["total_tokens"] == 17
        endpoint = f.url+"/developer/calls/"+call["trace_id"]
        data = (await f.dev.get(endpoint)).raise_for_status().json()
        assert data["input"]["messages"][0]["role"] == "system"
        assert data["output"]["choices"]
        async with f.sessions.begin() as db:
            from studio.db import execute
            await execute(db, "UPDATE studio_debug_call SET started_at=now()-interval '25 hours'")
        assert (await f.dev.get(endpoint)).status_code == 404
        old, = (await f.dev.get(f.url+"/developer/attempts?run_id="+task["run_id"])).json()
        assert old["http_status"] == 200 and not old.get("trace_id")
    assert await worker.run_once(f.sessions, f.worker)


@scenario
async def test_rejected_plan(f):
    planner = ModelStub(candidate={"actions":[{"kind":"DOCUMENT","content":"抽取","source_text":"不存在的文档"}]})
    async with planner.serve(embedding=False) as patch:
        patch.setenv("STUDIO_DEBUG_CALLS","1")
        request = str(uuid4())
        result = await f.client.post(f.url+"/messages", json={"request_id":request,"content":"生成节点"})
        assert result.status_code == 422
        base = f.url.split("/chats/")[0]
        history = await f.dev.get(base+"/developer/runs?status=ERRORS&q="+request)
        assert history.json()["items"][0]["status"] == "PLAN"
        step, = (await f.dev.get(f.url+"/developer/attempts?request_id="+request)).json()
        assert step["http_status"] == 200 and step["status"] == "FAILED"
        call = await f.dev.get(f.url+"/developer/calls/"+step["trace_id"])
        assert call.json()["application_error"]["status"] == 422


@scenario
async def test_capture(f):
    base = f.url.split("/chats/")[0]
    task = await f.submit("脑暴：光伏发电")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("STUDIO_DEBUG_CALLS", "1")
        stub = ModelStub()
        stub.fail_once = {"research/1": 429}
        async with stub.serve(embedding=False):
            assert await worker.run_once(f.sessions, f.worker)
        listing = (await f.dev.get(base+"/developer/runs?q="+task["run_id"])).raise_for_status().json()
        assert listing["items"][0]["id"] == task["run_id"]
        url = f.url+"/developer/attempts?run_id="
        assert (await f.dev.get(url+str(uuid4()))).status_code == 404
        attempts = (await f.dev.get(url+task["run_id"])).raise_for_status().json()
        call, = [a for a in attempts if a["http_status"] == 429]
        endpoint = f.url+"/developer/calls/"+call["trace_id"]
        response = await f.dev.get(endpoint)
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["input"]["messages"] and response.json()["output"] is not None
        patch.setenv("STUDIO_DEBUG_CALLS", "0")
        assert (await f.dev.get(endpoint)).status_code == 404
    from test_step_execution import advance_retry_clock
    await advance_retry_clock(f, task)
    async with stub.serve(embedding=False):
        assert await worker.run_once(f.sessions, f.worker)
