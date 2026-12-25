import asyncio
import json
import pytest
from studio.context_budget import estimate, fit
from studio.candidate_draft import CandidateDraft
from studio.step_executor import StepFailed
from studio.task_context import ContextRead, read_context
from studio.db import one
from studio.worker import run_once
from test_studio import scenario
from test_workflow_replay import ModelStub, call_tool
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from test_step_execution import advance_retry_clock
from studio import workflow
from studio.agent import Agent
from studio.provider import Provider,Budget

CASES = {
    "follow": ["继续当前选中的任务，补充限制条件"],
    "long": ["光合作用","必须包含叶绿体"] + [f"补充实验{i}" for i in range(10)],
    "override": ["光合作用","范围：植物","范围：藻类"],
    "tail": ["光合作用","背景"*1000+"。必须保留光反应"],
    "document": ["提取植物知识"],
}

async def render(name):
    doc = name == "document"
    run = dict(intent="DOCUMENT" if doc else "BRAINSTORM", instructions=CASES[name],
               revision=len(CASES[name]),parent_task_id="p" if name=="follow" else None)
    chunks = [{"content":"叶绿体吸收光能。"}] if doc else []
    parent = dict(goal="光合作用", revision=1, operations=3, rejected=1) if name=="follow" else None
    agent = Agent(None,run,Provider(None,Budget()),AsyncMock(),AsyncMock(return_value=([],chunks,parent)),None,None)
    state = await workflow.prepare({},SimpleNamespace(context=agent))
    c = state["context"]
    c["subgraph"] = dict(concepts=[],relations=[],assertions=[])
    return dict(query=state["query"], research=[] if doc else await agent.research(c),
                tools=agent.tools(), generate=agent.generation_messages(c,[],chunks[0] if doc else None))

BEFORE = json.loads(Path(__file__).with_name("context_before.json").read_text(encoding="utf8"))


def profile(patch):
    patch.setenv("STUDIO_MODEL_NAME", "fixture")
    patch.setenv("STUDIO_MODEL_URL", "https://fixture.invalid")
    patch.setenv("STUDIO_CONTEXT_TOKENS", "64000")
    patch.delenv("STUDIO_MODEL_JSON_SCHEMA", raising=False)
    patch.delenv("STUDIO_MODEL_NO_THINKING", raising=False)


@pytest.mark.parametrize("name", CASES)
def test_delivery(monkeypatch, name):
    profile(monkeypatch)
    record = asyncio.run(render(name))
    assert record == asyncio.run(render(name))
    if name != "override":
        assert record["query"] != BEFORE[name]["query"]
    c = json.loads(record["generate"][1]["content"])["context"]
    if name == "document":
        assert not record["tools"] and not record["research"]
        assert "叶绿体" in record["generate"][1]["content"]
        return
    assert json.loads(record["research"][1]["content"]) == {**c,"intent":"BRAINSTORM"}
    assert "intent" not in c
    assert len(record["tools"]) == 3
    assert "光合作用" in record["query"] and "光合作用" in record["generate"][1]["content"]
    assert c["instructions"][-1] == CASES[name][-1]
    if name == "override":
        assert c["task"]["constraints"] == [{"revision":3, "text":"范围：藻类"}]
        assert "范围：植物" not in record["query"]
    if name == "long":
        assert c["task"]["constraints"][0]["text"] == "必须包含叶绿体"
    if name == "follow":
        assert c["task"]["parent"]["rejected"] == 1
        assert c["prior_candidate"] == []


def test_budget(monkeypatch):
    profile(monkeypatch)
    p = Provider(None, Budget())
    r = asyncio.run(render("long"))
    messages = r["research"]
    original = json.loads(messages[1]["content"])
    cost = estimate(p.request_body(messages, tools=r["tools"]))
    monkeypatch.setenv("STUDIO_CONTEXT_TOKENS",str(cost+80))
    large = messages + [{"role":"assistant","content":None,"tool_calls":[{"id":"a"}]},
                        {"role":"tool","tool_call_id":"a","content":"大"*2000}]
    fitted = fit(p,large,tools=r["tools"])
    assert len(fitted)==2 and len(large)==4
    assert json.loads(fitted[1]["content"])["instructions"] == original["instructions"]
    assert estimate(p.request_body(fitted,tools=r["tools"])) <= cost+80
    monkeypatch.setenv("STUDIO_CONTEXT_TOKENS","100")
    with pytest.raises(StepFailed) as exc:
        asyncio.run(render("tail"))
    assert exc.value.code=="CONTEXT_BUDGET_EXCEEDED"


@scenario
async def test_scoped_history_and_observation(f):
    from uuid import uuid4
    parent = await f.submit("光合作用")
    assert await run_once(f.sessions,f.worker)
    task = (await f.state())["tasks"][0]
    url, body = f.finalize(task, decisions={op["id"]:"REJECTED" for op in task["operations"]})
    assert (await f.client.post(url,json=body)).status_code == 200
    other = await f.submit("光合作用")
    assert await run_once(f.sessions,f.worker)
    child = await f.submit("继续当前选中的任务，增加条件",task_id=parent["task_id"])
    args = dict(scope="parent",resource="candidate",revision=1,operation=1)
    stub = ModelStub([call_tool("read_task_context",args,"ctx")])
    stub.fail_once = {"generate": 503}
    attempts = []
    original = Provider.call

    async def capture(provider, messages, **options):
        if options.get("schema") is not None:
            attempts.append(messages)
        return await original(provider, messages, **options)

    async with stub.serve(embedding=False):
        with patch.object(Provider, "call", capture):
            assert await run_once(f.sessions, f.worker)
            await advance_retry_clock(f, child)
            assert await run_once(f.sessions, f.worker)
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert stub.calls["research/1"] == stub.calls["research/2"] == 1
    payload = json.loads(attempts[0][1]["content"])
    assert payload["context"]["task"]["parent"]["goal"] == "光合作用"
    assert payload["context"]["subgraph"]["concepts"] == []
    assert "REJECTED" in payload["tool_research"][-1]["content"]
    second_chat = uuid4()
    assert (await f.client.post(f.base, json={"id": str(second_chat), "title": "Test chat"})).status_code == 200
    async with f.sessions() as db:
        obs = await one(db, """SELECT o.output FROM studio_tool_observation o
            JOIN studio_agent_run r ON r.id=o.run_id WHERE r.task_id=:id AND o.tool='read_task_context'""",
            id=child["task_id"])
        assert obs["output"]["decision"] == "REJECTED"
        assert obs["output"]["candidate"]["id"] == task["operations"][0]["id"]
        run=dict(chat_id=f.chat,task_id=child["task_id"],graph_id=f.graph,owner_user_id=f.owner,revision=1)
        assert (await read_context(db,run,{**args,"resource":"instruction"}))["instruction"]=="光合作用"
        for change in (dict(task_id=other["task_id"]),dict(chat_id=second_chat),dict(owner_user_id=uuid4())):
            assert await read_context(db,{**run,**change},args)=={"available":False}
        assert await read_context(db,run,{**args,"scope":"task","revision":2})=={"available":False}
    with pytest.raises(ValueError):
        ContextRead(**args,task_id=other["task_id"])

def metrics(record):
    p = Provider(None, Budget(max_output=2500))
    messages = record["research"] + record["generate"]
    tools = record["tools"]
    requests = [p.request_body(record["generate"], schema=CandidateDraft)]
    if tools:
        requests.append(p.request_body(record["research"], tools=tools))
    return dict(chars=sum(len(m["content"]) for m in messages),
                tool_bytes=len(json.dumps(tools, ensure_ascii=False).encode()) if tools else 0,
                input_estimate=sum(estimate(b)-b["max_tokens"] for b in requests))


def test_report(monkeypatch):
    profile(monkeypatch)
    for name, old in BEFORE.items():
        new = asyncio.run(render(name))
        for stage in ("research", "generate"):
            if not new[stage]:
                continue
            assert new[stage][0]["role"] == "system"
            assert new[stage][1]["role"] == "user"
        print(name, metrics(old), metrics(new))
        if name == "follow":
            print(old["generate"][1]["content"], new["generate"][1]["content"])
    for tag, records in [("before", BEFORE), ("after", {k: asyncio.run(render(k)) for k in CASES})]:
        def delivered(name, text):
            return all(text in records[name][stage][1]["content"] for stage in ("research","generate"))
        goals = sum(delivered(k,"光合作用") for k in ("follow","long","tail","override"))
        retained = sum(delivered(k,text) for k,text in [
            ("long","必须包含叶绿体"), ("tail","必须保留光反应"), ("override","范围：藻类")])
        print(tag, goals, retained)
        assert (goals,retained) == ((2,1) if tag=="before" else (4,3))


def test_isolated_tasks_and_create_tools(monkeypatch):
    profile(monkeypatch)
    from studio.task_context import build_context
    for topic, foreign in [("地球", "火星"), ("火星", "地球")]:
        run = dict(intent="BRAINSTORM", revision=1, instructions=[topic], original_request=topic+"必须保留尾部")
        state = build_context(run, [], [], None)
        agent = Agent(None, run, Provider(None, Budget()), None, None, None, None)
        assert len(agent.tools()) == 2
        c = state["context"]
        assert c["task"]["action"] == "CREATE_TASK"
        for messages in (asyncio.run(agent.research(c)), agent.generation_messages(c,[])):
            assert foreign not in messages[1]["content"]
            assert topic+"必须保留尾部" in messages[1]["content"]
