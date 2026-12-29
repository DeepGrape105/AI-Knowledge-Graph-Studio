import asyncio
import json
import os
import time
from unittest.mock import patch
from uuid import uuid4

import httpx
import jwt
import pytest

from studio.api import app, event_stream
from studio.db import database, execute, one, rows
from studio.intent import route
from studio.message_plan import compile_plan
from studio.migrate import migrate
from studio.planner_draft import PlannerDraft
from studio.provider import Provider
from studio.worker import LeaseLost, claim, finish, record, run_once


class Fixture:
    async def prepare(self, monkeypatch, stack, *, offline=True):
        url = os.getenv("STUDIO_TEST_DATABASE_URL")
        if not url:
            pytest.skip("Set STUDIO_TEST_DATABASE_URL to an isolated PostgreSQL database")
        key = "synthetic-studio-test-signing-key-32-bytes"
        monkeypatch.setenv("STUDIO_DATABASE_URL", url)
        monkeypatch.setenv("JWT_SECRET", key)
        monkeypatch.setenv("STUDIO_DEMO_PASSWORD", "synthetic-studio-password")
        monkeypatch.delenv("STUDIO_DEMO_PASSWORD_HASH", raising=False)
        if offline:
            monkeypatch.delenv("STUDIO_MODEL_URL", raising=False)
            monkeypatch.delenv("STUDIO_EMBEDDING_URL", raising=False)
        self.engine, self.sessions = database()
        stack.push_async_callback(self.engine.dispose)
        await migrate(self.engine)
        self.graph, self.chat, self.owner, self.worker = (uuid4() for _ in range(4))
        async with self.sessions.begin() as db:
            await execute(db, """INSERT INTO v1_graph(id,owner_user_id,creation_request_id,title,box_state)
                                 VALUES (:id,:owner,:id,'Test graph','DRAFT')""", id=self.graph, owner=self.owner)
        await stack.enter_async_context(app.router.lifespan_context(app))
        from devtools.server import app as viewer
        viewer.state.sessions = self.sessions
        viewer.state.dev_key = str(uuid4())
        viewer.state.owner = self.owner
        self.dev = await stack.enter_async_context(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=viewer), base_url="http://test",
            headers={"X-Developer-Key": viewer.state.dev_key}))
        self.base = f"/api/studio/graphs/{self.graph}/chats"
        self.url = f"{self.base}/{self.chat}"
        self.client = await stack.enter_async_context(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", headers={
                "Authorization": "Bearer " + jwt.encode({"sub": str(self.owner), "exp": time.time() + 300},
                                                        key, algorithm="HS256")
            }))
        assert (await self.client.post(self.base, json={"id": str(self.chat), "title": "Test chat"})).status_code == 200

    async def submit(self, content, **kwargs):
        body = {"request_id": str(uuid4()), "content": content, **kwargs}
        response = await self.client.post(self.url + "/messages", json=body)
        assert response.status_code == 200, response.text
        return response.json()

    async def state(self):
        result = await self.client.get(self.url)
        assert result.status_code == 200, result.text
        return result.json()

    def finalize(self, task, **overrides):
        url = f"{self.url}/changesets/{task['change_set_id']}/finalize"
        body = {"request_id": str(uuid4()), "snapshot_hash": task["snapshot_hash"],
                "decisions": {item["id"]: "APPROVED" for item in task["operations"]}, **overrides}
        return url, body


def scenario(action=None, *, offline=True):
    from contextlib import AsyncExitStack

    if action is None:
        return lambda action: scenario(action, offline=offline)

    def run(monkeypatch):
        async def verify():
            async with AsyncExitStack() as stack:
                fixture = Fixture()
                await fixture.prepare(monkeypatch, stack, offline=offline)
                await action(fixture)
        asyncio.run(verify())
    return run


def internal_plan(actions):
    return compile_plan(PlannerDraft.model_validate({"actions": actions}))


def test_intent():
    assert route("脑暴：电网储能", False) == "CREATE_TASK"
    assert route("文档抽取：光伏转换", True) == "DOCUMENT"
    assert route("新任务：氢能", True) == "CREATE_TASK"
    assert route("补充电池回收", True) == "IMPROVE"
    assert route("修改当前任务", True) == "IMPROVE"
    assert route("Edit the selected task", True) == "IMPROVE"
    assert route("什么是储能？", True) == "QUESTION"


@pytest.mark.parametrize("dependencies", [
    [{"action_index": 3}],
    [{"action_index": 2}],
    [{"action_index": 1}, {"action_index": 1}],
    [{"action_index": 1, "result": "CANDIDATE"}],
])
def test_plan_rejects_invalid_dependencies(dependencies):
    with pytest.raises(ValueError):
        internal_plan([
            {"kind": "QUESTION", "content": "图谱有多少概念"},
            {"kind": "CREATE_TASK", "content": "拓展储能", "depends_on": dependencies},
        ])


def test_policy_rejects_dependency_on_async_candidate():
    from studio.db import Problem
    from studio.intent_policy import validate_plan

    plan = internal_plan([
        {"kind": "CREATE_TASK", "content": "探索储能"},
        {"kind": "CREATE_TASK", "content": "为前一批候选生成实例",
         "depends_on": [{"action_index": 1, "result": "CANDIDATE"}]},
    ])
    with pytest.raises(Problem) as error:
        validate_plan(plan, "探索储能并为生成结果补充实例", None)
    assert error.value.status == 422 and error.value.code == "INTENT_POLICY_REJECTED"
    assert "先单独提交「探索储能」" in error.value.detail
    assert "再提交「为前一批候选生成实例」" in error.value.detail


@scenario
async def test_composite_plan_consumes_answer_and_preserves_document_scope(f):
    payload = "电池用于储能。"
    planned = [
        {"kind": "DOCUMENT", "content": "抽取原文中的关系", "source_text": payload,
         "depends_on": [{"action_index": "2", "result": "ANSWER"}]},
        {"kind": "QUESTION", "content": "图谱有多少概念"},
        {"kind": "IMPROVE", "content": "另外纳入电池回收", "target": {"kind": "none"},
         "depends_on": [{"action_index": 1, "result": "TASK"}]},
    ]
    calls = []

    async def model_request(_self, url, body, key, output_limit):
        assert body["response_format"] == {"type": "json_object"}
        assert "tools" not in body
        calls.append(json.loads(body["messages"][1]["content"]))
        return {"choices": [{"message": {"content": json.dumps({"actions": planned})}}]}, 100

    request = str(uuid4())
    content = f"先统计现有概念，再根据结果抽取原文中的关系，另外关注回收：{payload}"
    with patch.dict(os.environ, {"STUDIO_MODEL_URL": "https://example.invalid", "STUDIO_MODEL_NAME": "test",
                                 "STUDIO_MODEL_JSON_SCHEMA": "0"}):
        with patch.object(Provider, "request", new=model_request):
            result = await f.submit(content, request_id=request)
            assert await f.submit(content, request_id=request) == result
    assert len(calls) == 1 and calls[0]["user_message"] == content and calls[0]["tasks"] == []
    count, document, extend = result["actions"]
    assert [action["kind"] for action in result["actions"]] == ["QUESTION", "DOCUMENT", "IMPROVE"]
    assert document["depends_on"] == [{"action_id": count["action_id"], "result": "ANSWER"}]
    assert extend["depends_on"] == [{"action_id": document["action_id"], "result": "TASK"}]
    assert "0 个概念" in count["answer"] and "task_id" not in count
    assert result["intent"] == "COMPOSITE" and result["task_id"] == extend["task_id"]
    assert extend["mode"] == "STEER" and extend["revision"] == 2 and extend["run_id"] == document["run_id"]
    async with f.sessions() as db:
        revisions = await rows(db, """SELECT instructions,attachment_message_id,dependency_results
            FROM studio_task_revision WHERE task_id=:id ORDER BY number""", id=document["task_id"])
        events = await rows(db, """SELECT event_type,payload FROM studio_event_log
            WHERE chat_id=:chat ORDER BY id""", chat=f.chat)
    assert revisions[0]["instructions"] == ["抽取原文中的关系"]
    assert revisions[1]["instructions"] == ["抽取原文中的关系", "另外纳入电池回收"]
    assert revisions[0]["dependency_results"] == revisions[1]["dependency_results"] == [
        {"action_id": count["action_id"], "answer": count["answer"]},
    ]
    assert str(revisions[0]["attachment_message_id"]) == result["message_id"]
    assert revisions[1]["attachment_message_id"] is None
    assert [entry["payload"]["action_id"] for entry in events] == [a["action_id"] for a in result["actions"]]
    assert await run_once(f.sessions, f.worker)
    tasks = {task["id"]: task for task in (await f.state())["tasks"]}
    assert all(task["status"] == "REVIEW" for task in tasks.values())
    assert any(op.get("evidence") for op in tasks[document["task_id"]]["operations"])


@scenario
async def test_policy_rechecks_finalized_task_after_planning(f):
    from sqlalchemy.exc import IntegrityError

    from studio import conversation

    parent = await f.submit("探索区域储能")
    assert await run_once(f.sessions, f.worker)
    task = (await f.state())["tasks"][0]
    planning, release = asyncio.Event(), asyncio.Event()

    async def plan(body, context, upload):
        assert context["tasks"][0]["status"] == "REVIEW"
        planning.set()
        await release.wait()
        return internal_plan([
            {"kind": "FOLLOW_UP", "content": body.content, "target": {"kind": "named_task", "name": "探索区域储能"}},
        ])

    with patch.object(conversation, "plan_message", new=plan):
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            pending = group.create_task(f.submit("继续探索区域储能中的电池回收"))
            await planning.wait()
            url, body = f.finalize(task)
            response = await f.client.post(url, json=body)
            assert response.status_code == 200, response.text
            release.set()
    result = pending.result()
    assert result["mode"] == "START" and result["task_id"] != parent["task_id"]
    assert result["actions"][0]["kind"] == "FOLLOW_UP"
    assert result["parent_task_id"] == parent["task_id"]
    tasks = {task["id"]: task for task in (await f.state())["tasks"]}
    assert tasks[parent["task_id"]]["status"] == "FINALIZED" and tasks[parent["task_id"]]["revision"] == 1
    assert tasks[result["task_id"]]["parent_task_id"] == parent["task_id"]
    blocked = await f.client.post(f.url + "/messages", json={
        "request_id": str(uuid4()), "content": "修改当前任务，聚焦电池", "task_id": parent["task_id"], "mode": "RESTART",
    })
    assert blocked.status_code == 409
    with pytest.raises(IntegrityError):
        async with f.sessions.begin() as db:
            await execute(db, "UPDATE studio_agent_task SET status='WORKING' WHERE id=:id", id=parent["task_id"])
    assert await run_once(f.sessions, f.worker)


@scenario
async def test_policy_rejects_cross_chat_target_atomically(f):
    from studio import conversation

    foreign_chat = str(uuid4())
    assert (await f.client.post(f.base, json={"id": foreign_chat, "title": "Another chat"})).status_code == 200
    response = await f.client.post(f"{f.base}/{foreign_chat}/messages", json={
        "request_id": str(uuid4()), "content": "探索电网",
    })
    assert response.status_code == 200, response.text
    foreign_task = response.json()["task_id"]
    before = await f.state()

    async def plan(body, context, upload):
        assert not context["tasks"]
        return internal_plan([
            {"kind": "QUESTION", "content": "图谱有多少概念"},
            {"kind": "CREATE_TASK", "content": "探索电网"},
            {"kind": "IMPROVE", "content": "为当前选中的任务补充储能", "target": {"kind": "selected_task"}},
        ])

    with patch.object(conversation, "plan_message", new=plan):
        response = await f.client.post(f.url + "/messages", json={
            "request_id": str(uuid4()), "content": "先回答并开始工作，然后修改当前选中的任务", "task_id": foreign_task,
        })
    assert response.status_code == 404 and response.json()["code"] == "INTENT_POLICY_REJECTED"
    assert await f.state() == before
    assert await run_once(f.sessions, f.worker)


@scenario
async def test_explicit_mode_preserves_compound_intents_and_resolves_task_target(f):
    first = await f.submit("探索储能")
    selected = await f.submit("新任务：风电")
    question = {"kind": "QUESTION", "content": "图谱有多少概念？"}
    edit = {"kind": "IMPROVE", "content": "补充应用场景"}
    actions = [question]

    async def model_request(_self, url, body, key, output_limit):
        raw_context = body["messages"][1]["content"]
        context = json.loads(raw_context)
        assert "ui_mode" not in context and selected["task_id"] not in raw_context and first["task_id"] not in raw_context
        assert [(t["topic"], t["selected"]) for t in context["tasks"]] == [("新任务：风电", True), ("探索储能", False)]
        return {"choices": [{"message": {"content": json.dumps({"actions": actions})}}]}, 100

    modes = {"mode": "DEFER", "task_id": selected["task_id"]}
    with patch.dict(os.environ, {"STUDIO_MODEL_URL": "https://example.invalid", "STUDIO_MODEL_NAME": "test"}):
        with patch.object(Provider, "request", new=model_request):
            only_question = await f.submit("图谱有多少概念？", **modes)
            assert only_question["intent"] == "QUESTION" and "task_id" not in only_question
            actions = [question, {**edit, "target": {"kind": "unresolved"}}]
            before = await f.state()
            unclear = await f.client.post(f.url + "/messages", json={
                "request_id": str(uuid4()), "content": "统计概念并改一下之前那个任务", **modes,
            })
            assert unclear.status_code == 422 and unclear.json()["code"] == "INTENT_CLARIFICATION_REQUIRED"
            assert await f.state() == before
            actions = [question, {**edit, "target": {"kind": "named_task", "name": "探索储能"}}]
            specific = await f.submit("统计概念并补充储能应用场景", **modes)
            assert specific["intent"] == "COMPOSITE" and specific["task_id"] == first["task_id"]
            assert specific["mode"] == "STEER" and specific["run_id"] == first["run_id"]
            actions = [question, {**edit, "content": "为当前选中的任务补充应用场景",
                                  "target": {"kind": "selected_task"}}]
            deferred = await f.submit("统计概念并补充当前任务的应用场景", **modes)
            assert deferred["actions"][0]["intent"] == "QUESTION"
            assert deferred["mode"] == "DEFER" and deferred["run_id"] == selected["run_id"]
            assert deferred["task_id"] == selected["task_id"] and deferred["revision"] == 2
    tasks = {task["id"]: task for task in (await f.state())["tasks"]}
    assert tasks[first["task_id"]]["revision"] == 2
    assert tasks[selected["task_id"]]["revision"] == 1 and tasks[selected["task_id"]]["deferred_revision"] == 2
    for _ in range(3):
        assert await run_once(f.sessions, f.worker)


@scenario
async def test_duplicate_named_targets_require_clarification_even_with_ui_selection(f):
    from studio import conversation

    first = await f.submit("探索储能")
    await f.submit("探索储能")
    before = await f.state()

    async def plan(body, context, upload):
        return internal_plan([
            {"kind": "IMPROVE", "content": body.content, "target": {"kind": "named_task", "name": "探索储能"}},
        ])

    with patch.object(conversation, "plan_message", new=plan):
        response = await f.client.post(f.url + "/messages", json={
            "request_id": str(uuid4()), "content": "补充探索储能任务", "task_id": first["task_id"],
        })
    assert response.status_code == 422 and response.json()["code"] == "INTENT_CLARIFICATION_REQUIRED"
    assert await f.state() == before
    selected = await f.submit("补充当前选中任务的场景", task_id=first["task_id"])
    assert selected["task_id"] == first["task_id"] and selected["revision"] == 2
    for _ in range(2):
        assert await run_once(f.sessions, f.worker)


@scenario
async def test_semantic_state_transitions_and_modes_only_apply_to_improve(f):
    from studio import conversation

    parent = await f.submit("探索储能系统")
    assert await run_once(f.sessions, f.worker)
    state = await f.state()
    before = state["tasks"][0]
    assert before["status"] == "REVIEW"
    selected = parent["task_id"]

    async def follow_up(body, context, upload):
        return internal_plan([
            {"kind": "FOLLOW_UP", "target": {"kind": "selected_task"}, "content": body.content},
        ])

    with patch.object(conversation, "plan_message", new=follow_up):
        response = await f.client.post(f.url + "/messages", json={
            "request_id": str(uuid4()), "content": "续接当前选中的任务", "task_id": selected, "mode": "RESTART",
        })
    assert response.status_code == 409 and "尚未终结" in response.json()["detail"]
    assert await f.state() == state

    url, finalize_body = f.finalize(before, decisions={op["id"]: "REJECTED" for op in before["operations"]})
    assert (await f.client.post(url, json=finalize_body)).status_code == 200
    finalized = (await f.state())["tasks"][0]
    result = await f.client.post(f.url + "/messages", json={
        "request_id": str(uuid4()), "content": "修改当前任务，增加回收场景", "task_id": selected,
    })
    assert result.status_code == 409 and "已终结" in result.json()["detail"]
    assert (await f.state())["tasks"] == [finalized]

    for mode in ("STEER", "RESTART", "DEFER"):
        question = await f.submit("图谱有多少概念？", task_id=selected, mode=mode)
        assert [action["kind"] for action in question["actions"]] == ["QUESTION"]
        assert "task_id" not in question and (await f.state())["tasks"] == [finalized]

    child = await f.submit("请续接当前选中的任务，补充储能回收场景", task_id=selected, mode="STEER")
    independent = await f.submit("新任务：探索风电", task_id=selected, mode="DEFER")
    assert [child["actions"][0]["kind"], independent["actions"][0]["kind"]] == ["FOLLOW_UP", "CREATE_TASK"]
    assert child["mode"] == independent["mode"] == "START"
    assert child["revision"] == independent["revision"] == 1
    assert child["parent_task_id"] == selected and "parent_task_id" not in independent
    tasks = {task["id"]: task for task in (await f.state())["tasks"]}
    assert tasks[selected] == finalized
    assert tasks[child["task_id"]]["parent_task_id"] == selected
    assert tasks[independent["task_id"]]["parent_task_id"] is None
    assert await run_once(f.sessions, f.worker)
    assert await run_once(f.sessions, f.worker)


@scenario
async def test_semantic_selection_requires_positive_reference_in_message_and_action(f):
    from studio import conversation

    original = await f.submit("探索储能系统")
    before = await f.state()
    draft_content = "给当前选中的任务补充回收场景"
    draft_target = {"kind": "selected_task"}

    async def plan(body, context, upload):
        return internal_plan([
            {"kind": "IMPROVE", "target": draft_target, "content": draft_content},
        ])

    async def send(content, **overrides):
        return await f.client.post(f.url + "/messages", json={
            "request_id": str(uuid4()), "content": content, "task_id": original["task_id"],
            "mode": "RESTART", **overrides,
        })

    async def assert_clarification(response):
        assert response.status_code == 422, response.text
        assert response.json()["code"] == "INTENT_CLARIFICATION_REQUIRED"
        assert await f.state() == before

    await assert_clarification(await send("补充一个任务的回收场景"))
    await assert_clarification(await send("修改另一项任务，补充回收场景"))
    with patch.object(conversation, "plan_message", new=plan):
        await assert_clarification(await send("给上次提到的任务补充回收场景"))
        await assert_clarification(await send("别改当前选中的任务，补充之前的任务"))
        await assert_clarification(await send("补充当前任务还是上一个任务，我不确定"))
        await assert_clarification(await send("给当前选中的任务补充回收场景", task_id=None))
        draft_content = "给另一项任务补充回收场景"
        await assert_clarification(await send("先回答当前任务的进度，然后给另一项任务补充回收场景"))
        draft_target = {"kind": "none"}
        await assert_clarification(await send("补充回收场景"))
        draft_target = {"kind": "named_task", "name": "不存在的任务"}
        await assert_clarification(await send("修改不存在的任务"))
    assert await run_once(f.sessions, f.worker)


@scenario
async def test_semantic_document_inline_preserves_source_punctuation_and_evidence(f):
    source = "设备：变压器转换电压。"
    result = await f.submit(f"抽取: {source}", mode="DEFER")
    assert result["actions"][0]["kind"] == "DOCUMENT" and result["mode"] == "START"
    async with f.sessions() as db:
        attachment = await one(db, "SELECT payload FROM studio_attachment WHERE message_id=:id",
                               id=result["message_id"])
    assert attachment["payload"] == source.encode()
    assert await run_once(f.sessions, f.worker)
    task = (await f.state())["tasks"][0]
    assert task["status"] == "REVIEW" and task["parent_task_id"] is None
    assert any(citation["quote"] == source for op in task["operations"] for citation in op.get("evidence", []))


@scenario
async def test_long_dependency_result_reaches_workflow_separately(f):
    from studio.agent import Agent
    from studio import conversation

    labels = [f"term_{index}" for index in range(5)]
    async with f.sessions.begin() as db:
        for label in labels:
            await execute(db, "INSERT INTO v1_concept(id,graph_id,label,definition) VALUES (:id,:graph,:label,:text)",
                          id=uuid4(), graph=f.graph, label=label, text="x" * 420)
    instruction = "构建候选 " + "甲" * 2000

    async def plan(body, context, upload):
        return internal_plan([
            {"kind": "QUESTION", "content": "解释 " + " ".join(labels)},
            {"kind": "CREATE_TASK", "content": instruction, "depends_on": [{"action_index": 1, "result": "ANSWER"}]},
        ])

    with patch.object(conversation, "plan_message", new=plan):
        result = await f.submit("查询五个概念并基于答复构建候选")
    answer = result["actions"][0]["answer"]
    assert len(answer) > 1800
    async with f.sessions() as db:
        revision = await one(db, "SELECT instructions FROM studio_task_revision WHERE task_id=:id",
                             id=result["task_id"])
    assert revision["instructions"] == [instruction]
    contexts = []
    original = Agent.generate

    async def capture(agent, context, research, chunk=None):
        contexts.append(context)
        return await original(agent, context, research, chunk)

    with patch.object(Agent, "generate", new=capture):
        assert await run_once(f.sessions, f.worker)
    assert contexts[0]["instructions"] == [instruction]
    assert contexts[0]["dependency_results"] == [{"action_id": result["actions"][0]["action_id"], "answer": answer}]
    assert (await f.state())["tasks"][0]["status"] == "REVIEW"


@scenario
async def test_multiple_candidate_tasks_and_candidate_dependency_roll_back_everything(f):
    from studio import conversation

    actions = [
        {"kind": "QUESTION", "content": "图谱有多少概念？"},
        {"kind": "CREATE_TASK", "content": "探索储能"},
        {"kind": "CREATE_TASK", "content": "探索风电"},
    ]

    async def plan(body, context, upload):
        return internal_plan(actions)

    before = await f.state()
    with patch.object(conversation, "plan_message", new=plan):
        response = await f.client.post(f.url + "/messages", json={
            "request_id": str(uuid4()), "content": "查询后生成两份独立候选",
        })
        assert response.status_code == 422 and "一个任务" in response.json()["detail"]
        assert response.json()["code"] == "INTENT_POLICY_REJECTED"
        assert await f.state() == before
        actions[-1]["depends_on"] = [{"action_index": 2, "result": "CANDIDATE"}]
        response = await f.client.post(f.url + "/messages", json={
            "request_id": str(uuid4()), "content": "生成储能候选后，用其内容探索风电",
        })
        assert response.status_code == 422 and "先单独提交「探索储能」" in response.json()["detail"]
        assert await f.state() == before
    async with f.sessions() as db:
        assert not await rows(db, """SELECT r.id FROM studio_agent_run r JOIN studio_agent_task t
            ON r.task_id=t.id WHERE t.chat_id=:chat""", chat=f.chat)


@pytest.mark.parametrize("upstream", [
    [], {"choices": []}, {"choices": [None]}, {"choices": [{"message": []}]},
    {"choices": [{"message": {"content": {}}, "finish_reason": []}]},
    {"choices": [{"message": {"content": {}}, "finish_reason": "stop"}]},
    {"choices": [{"message": {"content": "{"}, "finish_reason": "stop"}]},
    {"choices": [{"message": {"content": "{}"}, "finish_reason": "length"}]},
    httpx.InvalidURL("bad config"),
    httpx.ReadTimeout("upstream timeout"),
])
def test_planner_distinguishes_malformed_provider_timeout_and_availability(monkeypatch, upstream):
    from studio.db import Problem
    from studio.intent import plan_message
    from studio.schemas import Message

    async def model_request(*args, **kwargs):
        if isinstance(upstream, Exception):
            raise upstream
        return upstream, 100

    monkeypatch.setenv("STUDIO_MODEL_URL", "https://example.invalid")
    monkeypatch.setenv("STUDIO_MODEL_NAME", "test")
    monkeypatch.setattr(Provider, "request", model_request)
    with pytest.raises(Problem) as error:
        asyncio.run(plan_message(Message(request_id=uuid4(), content="解释概念"), {}))
    expected = (504, "PLANNER_TIMEOUT") if isinstance(upstream, httpx.ReadTimeout) else (
        (503, "PLANNER_PROVIDER_UNAVAILABLE") if isinstance(upstream, httpx.InvalidURL)
        else (502, "PLANNER_PROTOCOL_ERROR")
    )
    assert (error.value.status, error.value.code) == expected


@pytest.mark.parametrize("usage", [None, [1], {"total_tokens": True}, {"total_tokens": "42"}, {"total_tokens": 42}])
def test_provider_usage_accepts_positive_integer_or_estimates(monkeypatch, usage):
    from studio.provider import Budget

    monkeypatch.setenv("STUDIO_MODEL_NAME", "test")
    message = {"content": '{"actions":[{"kind":"QUESTION","content":"解释概念"}]}'}

    async def model_request(*args, **kwargs):
        return {"choices": [{"message": message}], "usage": usage}, 100

    monkeypatch.setattr(Provider, "request", model_request)
    budget = Budget()
    plan = asyncio.run(Provider(None, budget).call([], schema=PlannerDraft))
    assert plan.actions[0].kind == "QUESTION"
    assert budget.tokens == (42 if usage == {"total_tokens": 42} else
                             100 + len(json.dumps(message, ensure_ascii=False).encode()))


@scenario
async def test_planning_claim_deduplicates_concurrent_submission_and_validates_fingerprint(f):
    from studio import conversation

    planning, follower, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original_wait = conversation.wait_for_claim
    waits, calls = 0, 0

    async def wait(*args):
        nonlocal waits
        waits += 1
        if waits == 2:
            follower.set()
        return await original_wait(*args)

    async def plan(body, context, upload):
        nonlocal calls
        calls += 1
        planning.set()
        await release.wait()
        return internal_plan([{"kind": "CREATE_TASK", "content": body.content}])

    body = {"request_id": str(uuid4()), "content": "探索海上风电"}
    with patch.object(conversation, "plan_message", new=plan), patch.object(conversation, "wait_for_claim", new=wait):
        async with asyncio.timeout(8), asyncio.TaskGroup() as group:
            first = group.create_task(f.client.post(f.url + "/messages", json=body))
            await planning.wait()
            second = group.create_task(f.client.post(f.url + "/messages", json=body))
            await follower.wait()
            mismatch = await f.client.post(f.url + "/messages", json={**body, "content": "探索太阳能"})
            assert mismatch.status_code == 409 and calls == 1
            release.set()
    assert first.result().status_code == second.result().status_code == 200
    assert first.result().json() == second.result().json() and calls == 1
    assert len((await f.state())["tasks"]) == 1
    async with f.sessions() as db:
        assert not await rows(db, "SELECT request_id FROM studio_message_planning_claim WHERE chat_id=:chat", chat=f.chat)
        assert len(await rows(db, "SELECT id FROM studio_event_log WHERE chat_id=:chat", chat=f.chat)) == 1
    assert await run_once(f.sessions, f.worker)


@scenario
async def test_planning_claim_failure_releases_lease_for_same_fingerprint(f):
    from studio import conversation
    from studio.db import Problem

    planning, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def plan(body, context, upload):
        nonlocal calls
        calls += 1
        if calls == 1:
            planning.set()
            await release.wait()
            raise Problem(503, "模拟规划失败")
        return internal_plan([{"kind": "QUESTION", "content": "图谱有多少概念？"}])

    body = {"request_id": str(uuid4()), "content": "请告诉我图谱概念数"}
    with patch.object(conversation, "plan_message", new=plan):
        async with asyncio.timeout(8), asyncio.TaskGroup() as group:
            first = group.create_task(f.client.post(f.url + "/messages", json=body))
            await planning.wait()
            second = group.create_task(f.client.post(f.url + "/messages", json=body))
            release.set()
        assert first.result().status_code == 503 and second.result().status_code == 200
        replay = await f.client.post(f.url + "/messages", json=body)
        assert replay.json() == second.result().json() and calls == 2
    assert len((await f.state())["messages"]) == 2


@scenario
async def test_expired_claim_fences_stale_plan_and_replays_winning_receipt(f):
    from studio import conversation
    from studio.db import Problem

    for stale_fails in (False, True):
        stale_planning, fresh_planning = asyncio.Event(), asyncio.Event()
        release_stale, release_fresh = asyncio.Event(), asyncio.Event()
        calls = 0

        async def plan(body, context, upload):
            nonlocal calls
            calls += 1
            if calls == 1:
                stale_planning.set()
                await release_stale.wait()
                if stale_fails:
                    raise Problem(503, "旧规划器失败")
                return internal_plan([{"kind": "CREATE_TASK", "content": "过期计划"}])
            fresh_planning.set()
            await release_fresh.wait()
            return internal_plan([{"kind": "QUESTION", "content": "图谱有多少概念？"}])

        body = {"request_id": str(uuid4()), "content": "请告诉我图谱概念数"}
        with patch.object(conversation, "plan_message", new=plan):
            async with asyncio.timeout(8), asyncio.TaskGroup() as group:
                stale = group.create_task(f.client.post(f.url + "/messages", json=body))
                await stale_planning.wait()
                async with f.sessions.begin() as db:
                    await execute(db, """UPDATE studio_message_planning_claim
                        SET lease_until=clock_timestamp()-interval '1 second'
                        WHERE chat_id=:chat AND request_id=:request""", chat=f.chat, request=body["request_id"])
                fresh = group.create_task(f.client.post(f.url + "/messages", json=body))
                await fresh_planning.wait()
                if stale_fails:
                    release_fresh.set()
                    assert (await fresh).status_code == 200
                    release_stale.set()
                    assert (await stale).json() == fresh.result().json()
                else:
                    release_stale.set()
                    assert (await stale).status_code == 503
                    release_fresh.set()
                    assert (await fresh).status_code == 200
            replay = await f.client.post(f.url + "/messages", json=body)
            assert replay.json() == fresh.result().json() and calls == 2
    state = await f.state()
    assert not state["tasks"] and len(state["messages"]) == 4


@scenario
async def test_two_concurrent_refinements_append_revisions_to_same_task(f):
    from studio import conversation

    task = await f.submit("探索区域储能")
    both_planning = asyncio.Event()
    calls = 0

    async def plan(body, context, upload):
        nonlocal calls
        assert context["tasks"][0]["revision"] == 1
        calls += 1
        if calls == 2:
            both_planning.set()
        await both_planning.wait()
        return internal_plan([
            {"kind": "IMPROVE", "target": {"kind": "named_task", "name": "探索区域储能"}, "content": body.content},
        ])

    with patch.object(conversation, "plan_message", new=plan):
        async with asyncio.timeout(8):
            edits = await asyncio.gather(f.submit("补充回收"), f.submit("补充电网调度"))
    assert sorted(edit["revision"] for edit in edits) == [2, 3]
    assert all(edit["run_id"] == task["run_id"] for edit in edits)
    async with f.sessions() as db:
        revisions = await rows(db, """SELECT number,instructions FROM studio_task_revision
            WHERE task_id=:id ORDER BY number""", id=task["task_id"])
        runs = await rows(db, "SELECT status,revision,generation FROM studio_agent_run WHERE task_id=:id",
                          id=task["task_id"])
    assert revisions[2]["instructions"][:2] == revisions[1]["instructions"]
    assert set(revisions[2]["instructions"][1:]) == {"补充回收", "补充电网调度"}
    assert runs == [{"status": "QUEUED", "revision": 3, "generation": 2}]
    assert await run_once(f.sessions, f.worker)


@scenario
async def test_finalize_loses_race_to_refinement_committing_under_chat_lock(f):
    from studio import changesets, message_dispatcher

    task = await f.submit("探索区域储能")
    assert await run_once(f.sessions, f.worker)
    url, body = f.finalize((await f.state())["tasks"][0])
    scheduled, finalizing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original_schedule = message_dispatcher.schedule
    original_chat = changesets.chat

    async def schedule(*args, **kwargs):
        result = await original_schedule(*args, **kwargs)
        scheduled.set()
        await release.wait()
        return result

    async def finalize_chat(*args, **kwargs):
        finalizing.set()
        return await original_chat(*args, **kwargs)

    with patch.object(message_dispatcher, "schedule", new=schedule), patch.object(changesets, "chat", new=finalize_chat):
        async with asyncio.timeout(8), asyncio.TaskGroup() as group:
            edit = group.create_task(f.submit("补充当前任务的电网约束", task_id=task["task_id"]))
            await scheduled.wait()
            final = group.create_task(f.client.post(url, json=body))
            await finalizing.wait()
            release.set()
    assert edit.result()["mode"] == "RESTART" and edit.result()["revision"] == 2
    assert final.result().status_code == 409
    assert await run_once(f.sessions, f.worker)


@scenario
async def test_chat_qa_apply_and_append_only_restore(f):
    result = await f.submit("图谱有多少概念？")
    assert result["intent"] == "QUESTION" and "0 个概念" in result["answer"]
    assert not (await f.state())["tasks"]
    request = str(uuid4())
    result = await f.submit("脑暴：电网储能", request_id=request)
    assert result == await f.submit("脑暴：电网储能", request_id=request)
    invalid = await f.client.post(f.url + "/messages", json={"request_id": request, "content": "其他内容"})
    assert invalid.status_code == 409
    assert await run_once(f.sessions, f.worker)
    task = (await f.state())["tasks"][0]
    assert task["status"] == "REVIEW"
    url, body = f.finalize(task)
    concept = next(item for item in task["operations"] if item["kind"] == "CREATE_CONCEPT")
    body["decisions"][concept["id"]] = "REJECTED"
    response = await f.client.post(url, json=body)
    assert response.status_code == 422, response.text
    for operation in task["operations"]:
        if concept["id"] in (operation.get("source"), operation.get("target")):
            body["decisions"][operation["id"]] = "REJECTED"
    changed, replay = await asyncio.gather(f.client.post(url, json=body), f.client.post(url, json=body))
    assert changed.status_code == replay.status_code == 200, changed.text
    assert changed.json() == replay.json() and changed.json()["knowledge_revision"] == 1
    assert (await f.client.post(url, json={**body, "request_id": str(uuid4())})).status_code == 409
    restore = await f.client.post(f"{f.url}/restore/{task['change_set_id']}", params={"request_id": str(uuid4())})
    assert restore.status_code == 200, restore.text
    target = next(item for item in (await f.state())["tasks"] if item["id"] == restore.json()["task_id"])
    restore_url, restore_body = f.finalize(target)
    response = await f.client.post(restore_url, json=restore_body)
    assert response.status_code == 200, response.text
    assert response.json()["knowledge_revision"] == 2
    assert (await f.client.post(url, json=body)).json()["knowledge_revision"] == 1
    async with f.sessions() as db:
        history = await rows(db, """SELECT revision FROM v1_revision_journal
                                    WHERE graph_id=:id AND domain='KNOWLEDGE' ORDER BY revision""", id=f.graph)
        counts = await one(db, """SELECT count(*) FILTER (WHERE deleted_at IS NULL) AS live, count(*) AS all_rows
                                  FROM v1_concept WHERE graph_id=:id""", id=f.graph)
    assert history == [{"revision": 1}, {"revision": 2}]
    assert counts == {"live": 0, "all_rows": 3}


@scenario
async def test_refinement_and_stale_snapshot(f):
    result = await f.submit("探索储能")
    assert await run_once(f.sessions, f.worker)
    old = (await f.state())["tasks"][0]
    stale_url, stale_body = f.finalize(old)
    improved = await f.submit("补充当前任务的电池回收", task_id=result["task_id"])
    assert improved["revision"] == 2 and improved["run_id"] != result["run_id"]
    assert (await f.client.post(stale_url, json=stale_body)).status_code == 409
    assert await run_once(f.sessions, f.worker)
    task = (await f.state())["tasks"][0]
    url, body = f.finalize(task)
    async with f.sessions.begin() as db:
        await execute(db, "UPDATE v1_graph SET knowledge_revision=1 WHERE id=:id", id=f.graph)
    assert (await f.client.post(url, json=body)).status_code == 409
    reject = {item["id"]: "REJECTED" for item in task["operations"]}
    response = await f.client.post(url, json={**body, "decisions": reject})
    assert response.status_code == 200 and response.json()["knowledge_revision"] == 1
    assert (await f.state())["tasks"][0]["status"] == "FINALIZED"


@scenario
async def test_lease_reclaim_steer_and_defer(f):
    result = await f.submit("探索图数据库")
    left, right = await asyncio.gather(claim(f.sessions, uuid4()), claim(f.sessions, uuid4()))
    first = left or right
    assert bool(left) != bool(right)
    async with f.sessions.begin() as db:
        await execute(db, "UPDATE studio_agent_run SET lease_until=now()-interval '1 second' WHERE id=:id",
                      id=first["id"])
    reclaimed = await claim(f.sessions, uuid4())
    assert reclaimed["id"] == first["id"] and reclaimed["generation"] > first["generation"]
    with pytest.raises(LeaseLost):
        await record(f.sessions, first, "search_graph", {"query": "stale"}, [])
    stale_operations = [{"id": str(uuid4()), "kind": "CREATE_CONCEPT", "label": "不可发布的旧候选"}]
    await finish(f.sessions, first, stale_operations)
    assert (await f.state())["tasks"][0]["status"] == "WORKING"
    steered = await f.submit("修改当前任务，聚焦关系约束", task_id=result["task_id"], mode="STEER")
    assert steered["run_id"] == result["run_id"] and steered["revision"] == 2
    await finish(f.sessions, reclaimed, stale_operations)
    assert (await f.state())["tasks"][0]["revision"] == 2
    async with f.sessions() as db:
        assert not await rows(db, "SELECT id FROM studio_change_set WHERE task_id=:id", id=result["task_id"])
        assert not await rows(db, """SELECT id FROM studio_event_log WHERE chat_id=:id
            AND event_type='candidate'""", id=f.chat)
    deferred = await f.submit("补充当前任务的索引", task_id=result["task_id"], mode="DEFER")
    assert deferred["revision"] == 3
    assert await run_once(f.sessions, f.worker)
    task = (await f.state())["tasks"][0]
    assert task["status"] == "WORKING" and task["revision"] == 3 and task["change_set_id"] is None
    assert await run_once(f.sessions, f.worker)
    task = (await f.state())["tasks"][0]
    assert task["status"] == "REVIEW" and task["revision"] == 3


@scenario
async def test_scope_and_event_replay(f):
    await f.submit("抽取：输电线传输电能。变压器调整电压。")
    cursor = int((await f.state())["cursor"])
    await run_once(f.sessions, f.worker)
    stream = event_stream(f.sessions, f.chat, cursor, time.time() + 10)
    try:
        frames = []
        async with asyncio.timeout(3):
            async for frame in stream:
                frames.append(frame)
                if "event: candidate" in frame:
                    break
        assert "event: progress" in frames[0] and "event: candidate" in frames[-1]
        assert all(int(frame.splitlines()[0][4:]) > cursor for frame in frames)
    finally:
        await stream.aclose()
    other_graph = str(uuid4())
    response = await f.client.get(f.url.replace(str(f.graph), other_graph))
    assert response.status_code == 404
    assert (await f.client.get(f.url, headers={"Authorization": "Bearer garbage"})).status_code == 401


@scenario
async def test_multiple_chats_tasks_and_active_restart(f):
    second_chat = str(uuid4())
    assert (await f.client.post(f.base, json={"id": second_chat, "title": "Another chat"})).status_code == 200
    first = await f.submit("探索能源")
    second = await f.submit("新任务：风电", task_id=first["task_id"])
    restarted = await f.submit("修改当前任务，聚焦电网", task_id=first["task_id"], mode="RESTART")
    assert restarted["run_id"] != first["run_id"] and restarted["revision"] == 2
    assert restarted["task_id"] == first["task_id"] != second["task_id"]
    assert await run_once(f.sessions, f.worker)
    assert await run_once(f.sessions, f.worker)
    state = await f.state()
    assert len(state["tasks"]) == 2 and all(task["status"] == "REVIEW" for task in state["tasks"])
    other_url = f"{f.base}/{second_chat}"
    assert (await f.client.get(other_url)).json()["tasks"] == []
    url, body = f.finalize(state["tasks"][0])
    assert (await f.client.post(url.replace(f.url, other_url), json=body)).status_code == 404


@scenario
async def test_attachment_evidence_and_formal_identity(f):
    async def extract(header):
        source = f"# {header}\n电池用于储能。"
        parameters = {"request_id": str(uuid4()), "content": "提取设备与用途"}
        files = {"attachment": ("source.md", source.encode(), "text/markdown")}
        response = await f.client.post(f.url + "/attachments", data=parameters, files=files)
        assert response.status_code == 200, response.text
        replay = await f.client.post(f.url + "/attachments", data=parameters, files=files)
        assert replay.json() == response.json()
        assert await run_once(f.sessions, f.worker)
        return next(item for item in (await f.state())["tasks"] if item["id"] == response.json()["task_id"])

    task = await extract("⚡能源")
    assert task["status"] == "REVIEW" and len(task["operations"]) == 3
    citations = [op["evidence"][0] for op in task["operations"]]
    assert all(c["quote"] == "电池用于储能。" and c["section"] == "⚡能源" for c in citations)
    assert citations[0]["start"] == len("# ⚡能源\n".encode("utf-16-le")) // 2
    trace = await f.client.get(f"{f.url}/changesets/{task['change_set_id']}/observations")
    assert any(item["tool"] == "read_document" for item in trace.json())
    url, body = f.finalize(task)
    async with f.sessions.begin() as db:
        original = await one(db, "SELECT content FROM v1_document_chunk WHERE id=CAST(:id AS uuid)",
                             id=citations[0]["chunk_id"])
        await execute(db, "UPDATE v1_document_chunk SET content='changed' WHERE id=CAST(:id AS uuid)",
                      id=citations[0]["chunk_id"])
    response = await f.client.post(url, json=body)
    assert response.status_code == 409, response.text
    async with f.sessions.begin() as db:
        count = await one(db, "SELECT count(*) FROM v1_concept WHERE graph_id=:id", id=f.graph)
        assert count["count"] == 0
        await execute(db, "UPDATE v1_document_chunk SET content=:quote WHERE id=CAST(:id AS uuid)",
                      quote=original["content"], id=citations[0]["chunk_id"])
    assert (await f.client.post(url, json=body)).status_code == 200
    next_task = await extract("第二个来源")
    assert {op["kind"] for op in next_task["operations"]} == {"BIND_CONCEPT", "BIND_RELATION"}
    next_url, next_body = f.finalize(next_task)
    assert (await f.client.post(next_url, json=next_body)).status_code == 200
    async with f.sessions() as db:
        bindings = await one(db, """SELECT count(*) FILTER (WHERE e.concept_id IS NOT NULL) AS concepts,
                count(*) FILTER (WHERE e.relation_id IS NOT NULL) AS relations, count(DISTINCT e.source_id) AS sources
                FROM studio_evidence_binding b JOIN v1_evidence e ON e.id=b.evidence_id WHERE e.graph_id=:id""",
                             id=f.graph)
        assert bindings == {"concepts": 4, "relations": 2, "sources": 2}


def test_verbatim_quotes_and_budgets():
    from studio.candidates import citations
    from studio.provider import Budget, BudgetExceeded

    with pytest.raises(ValueError, match="不一致"):
        citations(["fabricated quote"], ({"content": "verified text"}, uuid4()))
    with pytest.raises(ValueError, match="需要"):
        citations([], ({"content": "verified text"}, uuid4()))
    budget = Budget(max_tools=1, max_tokens=40)
    budget.take_tool()
    with pytest.raises(BudgetExceeded):
        budget.take_tool()
    with pytest.raises(BudgetExceeded):
        budget.take_call("x" * 40, 10)


def test_pdf_text_locator():
    from io import BytesIO

    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    from studio.documents import inspect, parse

    pdf = PdfWriter()
    page = pdf.add_blank_page(width=300, height=300)
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 14 Tf 10 80 Td (Converter supports storage.) Tj ET")
    page[NameObject("/Contents")] = pdf._add_object(stream)
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({
            NameObject("/F1"): DictionaryObject({
                NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }),
        }),
    })
    buffer = BytesIO()
    pdf.write(buffer)
    upload = inspect("source.pdf", "application/pdf", buffer.getvalue())
    text, chunks = parse(upload.payload, upload.format)
    assert text.strip() == "Converter supports storage."
    assert chunks[0]["page"] == 1 and chunks[0]["start"] == 0


@scenario
async def test_assertion_aggregate_versions_and_retention(f):
    from studio.agent import Agent
    from studio.retention import sweep

    response = await f.client.post(f.url + "/attachments",
        data={"request_id": str(uuid4()), "content": "抽取过程断言"},
        files={"attachment": ("assertion.md", "# 阶段\n转换器用于能量转换。".encode(), "text/markdown")})
    assert response.status_code == 200, response.text
    assert await run_once(f.sessions, f.worker)
    candidate = next(item for item in (await f.state())["tasks"] if item["id"] == response.json()["task_id"])
    assert candidate["status"] == "REVIEW" and candidate["snapshot_version"] == 2, candidate
    root = next(item for item in candidate["operations"] if item["kind"] == "CREATE_ASSERTION")
    concept = root["participants"][0]["concept_operation"]
    url, payload = f.finalize(candidate)
    response = await f.client.post(url, json={**payload, "decisions": {**payload["decisions"], concept: "REJECTED"}})
    assert response.status_code == 422
    response = await f.client.post(url, json=payload)
    assert response.status_code == 200, response.text
    assertion_id = root["id"]
    assertion_url = f"/api/studio/graphs/{f.graph}/assertions/{assertion_id}"
    current = (await f.client.get(assertion_url)).json()
    assert current["entityVersion"] == 1 and len(current["evidenceBindings"]) == 2
    assert any(row["participantRelationId"] for row in current["evidenceBindings"])
    assert current["relations"][0]["predicate"] == "COMPLEMENTS"
    assert any(row["evidenceScope"] == "GRAPH_SHARED" for row in current["evidenceBindings"])

    async def model_update(self, context, research, chunk=None):
        return {"concepts": [{"label": "转换器"}, {"label": "能量转换"}], "relations": [],
                "assertions": [{"action": "UPDATE", "target_id": assertion_id, "description": "更新后的转换过程",
                    "participants": [{"role": "ACTOR", "mention": "转换器", "concept": 0},
                                     {"role": "TARGET", "mention": "能量转换", "concept": 1}],
                    "relations": [{"source": 0, "target": 1, "predicate": "COMPLEMENTS"}]}]}

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Agent, "generate", model_update)
        result = await f.submit(f"新任务：更新断言 {assertion_id}")
        assert await run_once(f.sessions, f.worker)
    target = next(item for item in (await f.state())["tasks"] if item["id"] == result["task_id"])
    assert target["status"] == "REVIEW", target
    url, payload = f.finalize(target)
    response = await f.client.post(url, json=payload)
    assert response.status_code == 200, response.text
    updated = (await f.client.get(assertion_url)).json()
    assert updated["entityVersion"] == 2 and updated["relations"] == current["relations"]
    assert updated["participants"] == current["participants"]
    assert updated["evidenceBindings"] == current["evidenceBindings"]

    async def model_delete(self, context, research, chunk=None):
        return {"concepts": [], "relations": [],
                "assertions": [{"action": "DELETE", "target_id": assertion_id}]}

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Agent, "generate", model_delete)
        result = await f.submit(f"新任务：删除断言 {assertion_id}")
        assert await run_once(f.sessions, f.worker)
    target = next(item for item in (await f.state())["tasks"] if item["id"] == result["task_id"])
    assert target["status"] == "REVIEW", target
    url, payload = f.finalize(target)
    assert (await f.client.post(url, json=payload)).status_code == 200
    deleted = (await f.client.get(assertion_url)).json()
    assert deleted["entityVersion"] == 3 and deleted["deleted"] and not deleted["participants"]
    versions = (await f.client.get(assertion_url + "/versions")).json()
    assert [row["knowledge_revision"] for row in versions] == [3, 2, 1]

    result = await f.submit("抽取：无引用的测试资料。")
    assert await run_once(f.sessions, f.worker)
    target = next(item for item in (await f.state())["tasks"] if item["id"] == result["task_id"])
    source_id = target["operations"][0]["evidence"][0]["document_id"]
    async with f.sessions.begin() as db:
        await execute(db, "UPDATE v1_document_import SET created_at=now()-interval '10 days' WHERE graph_id=:id", id=f.graph)
    assert await sweep(f.sessions, 7) == 0  # pending review is still a reference
    url, payload = f.finalize(target, decisions={item["id"]: "REJECTED" for item in target["operations"]})
    assert (await f.client.post(url, json=payload)).status_code == 200
    assert await sweep(f.sessions, 7) == 1
    async with f.sessions() as db:
        retained = await rows(db, "SELECT id,payload_purged_at FROM v1_document_import WHERE graph_id=:id", id=f.graph)
        proof = await one(db, "SELECT count(*) FROM v1_assertion_apply_proof WHERE graph_id=:id", id=f.graph)
    assert {str(row["id"]) for row in retained if row["payload_purged_at"]} == {source_id}
    assert proof["count"] == 3


@scenario
async def test_document_chunk_retries_preserve_saved_results(f):
    from collections import Counter

    from studio.agent import Agent

    original = Agent.generate
    calls = Counter()
    active = 0
    peak = 0
    failing = True
    first_pair = asyncio.Event()

    async def fail_one(self, context, research, chunk=None):
        nonlocal active, peak
        section = chunk["section_path"]
        calls[section] += 1
        active += 1
        peak = max(peak, active)
        try:
            if section in {"A", "B"} and calls[section] == 1:
                if active == 2:
                    first_pair.set()
                await asyncio.wait_for(first_pair.wait(), 5)
            if failing and section == "B":
                raise TimeoutError("simulated transient failure")
            return await original(self, context, research, chunk)
        finally:
            active -= 1

    response = await f.client.post(f.url + "/attachments", data={"request_id": str(uuid4())},
        files={"attachment": ("large.md", "# A\n电池用于储能。\n# B\n导线连接电网。\n# C\n发电机支持调峰。".encode(),
                              "text/markdown")})
    task_id = response.json()["task_id"]
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("STUDIO_DOCUMENT_CONCURRENCY", "2")
        patch.setenv("STUDIO_DOCUMENT_SLICE_CHUNKS", "2")
        patch.setattr(Agent, "generate", fail_one)
        patch.setattr("studio.retry_policy.uniform", lambda _lower, upper: upper)
        assert await run_once(f.sessions, f.worker)
        old = await claim(f.sessions, uuid4())
        async with f.sessions.begin() as db:
            await execute(db, "UPDATE studio_agent_run SET lease_until=now()-interval '1 second' WHERE id=:id",
                          id=old["id"])
            await execute(db, """UPDATE studio_agent_step SET next_attempt_at=clock_timestamp()
                WHERE task_id=CAST(:task AS uuid) AND status='RETRY_WAIT'""", task=task_id)
        assert await run_once(f.sessions, f.worker)
        assert not await run_once(f.sessions, f.worker)
        async with f.sessions.begin() as db:
            await execute(db, "UPDATE studio_agent_run SET available_at=clock_timestamp() WHERE id=:id", id=old["id"])
            await execute(db, """UPDATE studio_agent_step SET next_attempt_at=clock_timestamp()
                WHERE task_id=CAST(:task AS uuid) AND status='RETRY_WAIT'""", task=task_id)
        assert await run_once(f.sessions, f.worker)
        assert (await f.state())["tasks"][0]["status"] == "FAILED"
        assert calls == {"A": 1, "B": 3, "C": 1} and peak == 2
        failing = False
        retry = f"{f.url}/tasks/{task_id}/retry?request_id={uuid4()}"
        first = await f.client.post(retry)
        assert first.status_code == 200 and (await f.client.post(retry)).json() == first.json()
        assert await run_once(f.sessions, f.worker)
    assert (await f.state())["tasks"][0]["status"] == "REVIEW"
    assert calls == {"A": 1, "B": 4, "C": 1}


@scenario
async def test_document_exceeds_previous_chunk_limit(f):
    sections = "\n".join(f"# Section {i}\nConverter {i} supports storage" for i in range(27))
    response = await f.client.post(f.url + "/attachments", data={"request_id": str(uuid4())},
        files={"attachment": ("many-sections.md", sections.encode(), "text/markdown")})
    assert response.status_code == 200, response.text
    for _ in range(5):
        assert await run_once(f.sessions, f.worker)
        task = (await f.state())["tasks"][0]
        if task["status"] == "REVIEW":
            break
    assert task["status"] == "REVIEW", task
    assert len([item for item in task["operations"] if item["kind"] == "CREATE_RELATION"]) == 27
    async with f.sessions() as db:
        counts = await one(db, """SELECT count(*) AS count,max(attempts) AS max_attempts FROM studio_chunk_extraction
            WHERE task_id=CAST(:id AS uuid) AND result IS NOT NULL""", id=response.json()["task_id"])
    assert counts == {"count": 27, "max_attempts": 1}


def test_confirmed_aliases_share_one_candidate_dependency():
    from studio.candidates import merge_resolved_aliases

    operations = [
        {"id": "canonical", "kind": "BIND_CONCEPT", "entity_id": "same", "evidence": []},
        {"id": "alias", "kind": "BIND_CONCEPT", "entity_id": "same", "evidence": [{"quote": "Source"}]},
        {"id": "target", "kind": "CREATE_CONCEPT", "evidence": []},
        {"id": "rel1", "kind": "CREATE_RELATION", "source": "canonical", "target": "target",
         "label": "Supports", "category": "SUPPORTS", "evidence": []},
        {"id": "rel2", "kind": "CREATE_RELATION", "source": "alias", "target": "target",
         "label": "supports", "category": "SUPPORTS", "evidence": [{"quote": "Evidence"}]},
        {"id": "claim", "kind": "CREATE_ASSERTION", "participants": [{"concept_operation": "alias"}]},
    ]
    merge_resolved_aliases(operations)
    assert [op["id"] for op in operations] == ["canonical", "target", "rel1", "claim"]
    assert operations[0]["evidence"] == [{"quote": "Source"}]
    assert operations[2]["evidence"] == [{"quote": "Evidence"}]
    assert operations[3]["participants"][0]["concept_operation"] == "canonical"


async def assertion_history_seed(f):
    from studio.agent import Agent

    response = await f.client.post(f.url + "/attachments",
        data={"request_id": str(uuid4()), "content": "抽取过程断言"},
        files={"attachment": ("origin.md", "# 原始\n旧设备用于转换。".encode(), "text/markdown")})
    assert response.status_code == 200, response.text
    assert await run_once(f.sessions, f.worker)
    candidate = (await f.state())["tasks"][0]
    assertion = next(op for op in candidate["operations"] if op["kind"] == "CREATE_ASSERTION")
    url, payload = f.finalize(candidate)
    result = await f.client.post(url, json=payload)
    assert result.status_code == 200, result.text
    assertion_id = assertion["id"]
    assertion_url = f"/api/studio/graphs/{f.graph}/assertions/{assertion_id}"

    async def delete(self, context, research, chunk=None):
        return {"concepts": [], "relations": [], "assertions": [{"action": "DELETE", "target_id": assertion_id}]}

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Agent, "generate", delete)
        await f.submit(f"新任务：删除断言 {assertion_id}")
        assert await run_once(f.sessions, f.worker)
    candidate = (await f.state())["tasks"][0]
    url, payload = f.finalize(candidate)
    result = await f.client.post(url, json=payload)
    assert result.status_code == 200, result.text
    return assertion_id, assertion_url


@scenario
async def test_history_restore_selected_binding_creates_new_version(f):
    assertion_id, assertion_url = await assertion_history_seed(f)
    response = await f.client.get(assertion_url + "/versions/1")
    assert response.status_code == 200, response.text
    preview = response.json()
    target = preview["target"]
    assert preview["current"]["deleted"] and preview["current"]["entityVersion"] == 2
    assert target["description"] == "旧设备用于转换。" and target["knowledgeRevision"] == 1
    assert len(preview["changes"]["participants"]["added"]) == 2
    assert len(preview["changes"]["relations"]["added"]) == 1
    chosen = next(item for item in target["evidenceBindings"] if item["participantRelationId"])
    restore = f"{f.url}/assertions/{assertion_id}/versions/1/restore"
    body = {"request_id": str(uuid4()), "preview_hash": preview["preview_hash"], "binding_ids": [chosen["bindingId"]]}
    wrong = await f.client.post(restore, json={**body, "binding_ids": [str(uuid4())]})
    assert wrong.status_code == 422
    stale = await f.client.post(restore, json={**body, "preview_hash": "0" * 64})
    assert stale.status_code == 409
    proposed = await f.client.post(restore, json=body)
    assert proposed.status_code == 200, proposed.text
    assert proposed.json() == (await f.client.post(restore, json=body)).json()
    assert (await f.client.get(assertion_url)).json()["entityVersion"] == 2
    candidate = next(task for task in (await f.state())["tasks"] if task["id"] == proposed.json()["task_id"])
    assert candidate["snapshot_version"] == 2
    assert candidate["operations"][0]["restore"]["evidenceBindings"] == [chosen]
    url, payload = f.finalize(candidate)
    async with f.sessions.begin() as db:
        chunk = await one(db, """SELECT c.id,c.content FROM v1_evidence e JOIN v1_document_chunk c
            ON (c.document_id,c.id)=(e.source_id,e.chunk_id) WHERE e.id=CAST(:id AS uuid)""", id=chosen["evidenceId"])
        await execute(db, "UPDATE v1_document_chunk SET content='changed' WHERE id=:id", id=chunk["id"])
    assert (await f.client.post(url, json=payload)).status_code == 409
    assert (await f.client.get(assertion_url)).json()["entityVersion"] == 2
    async with f.sessions.begin() as db:
        await execute(db, "UPDATE v1_document_chunk SET content=:text WHERE id=:id", text=chunk["content"], id=chunk["id"])
    result = await f.client.post(url, json=payload)
    assert result.status_code == 200 and result.json()["knowledge_revision"] == 3, result.text
    assert result.json() == (await f.client.post(url, json=payload)).json()
    assert (await f.client.post(url, json={**payload, "request_id": str(uuid4())})).status_code == 409
    restored = (await f.client.get(assertion_url)).json()
    assert restored["entityVersion"] == 3 and not restored["deleted"]
    assert restored["description"] == target["description"]
    assert restored["participants"] == target["participants"] and restored["relations"] == target["relations"]
    assert restored["evidenceBindings"] == [{key: val for key, val in chosen.items() if key != "bindingId"}]
    old_target = (await f.client.get(assertion_url + "/versions/1")).json()["target"]
    assert old_target == target and len(old_target["evidenceBindings"]) == 2
    async with f.sessions() as db:
        proof = await one(db, """SELECT c.source_type,c.source_context,p.candidate_snapshot FROM v1_graph_change_set c
            JOIN v1_assertion_apply_proof p ON p.change_set_id=c.id WHERE c.id=CAST(:id AS uuid)""",
                          id=candidate["change_set_id"])
    assert proof["source_type"] == "HISTORY_RESTORE"
    assert proof["source_context"]["restoredVersions"][0]["bindingIds"] == [chosen["bindingId"]]
    clauses = proof["candidate_snapshot"]["operationId"]
    assert clauses == candidate["operations"][0]["id"]


@scenario
async def test_history_restore_blocks_missing_concept(f):
    assertion_id, assertion_url = await assertion_history_seed(f)
    target = (await f.client.get(assertion_url + "/versions/1")).json()["target"]
    concept = target["participants"][0]["conceptId"]
    async with f.sessions.begin() as db:
        await execute(db, "UPDATE v1_concept SET deleted_at=now() WHERE id=CAST(:id AS uuid)", id=concept)
        await execute(db, "UPDATE v1_graph SET knowledge_revision=3 WHERE id=:graph", graph=f.graph)
    preview = (await f.client.get(assertion_url + "/versions/1")).json()
    assert preview["dependencies"]["blockers"][0]["concept_id"] == concept
    result = await f.client.post(f"{f.url}/assertions/{assertion_id}/versions/1/restore",
        json={"request_id": str(uuid4()), "preview_hash": preview["preview_hash"], "binding_ids": []})
    assert result.status_code == 200, result.text
    candidate = next(task for task in (await f.state())["tasks"] if task["id"] == result.json()["task_id"])
    assert candidate["operations"][0]["blockers"]
    url, payload = f.finalize(candidate)
    blocked = await f.client.post(url, json=payload)
    assert blocked.status_code == 422 and "阻塞" in blocked.json()["detail"]
    rejected = await f.client.post(url, json={**payload, "decisions": {op_id: "REJECTED" for op_id in payload["decisions"]}})
    assert rejected.status_code == 200 and rejected.json()["knowledge_revision"] == 3
    assert (await f.client.get(assertion_url)).json()["entityVersion"] == 2


@scenario
async def test_large_review_rejects_partial_and_blocked_finalization(f):
    text = "\n".join(f"# Part {index}\nUnit {index} supports storage" for index in range(27))
    result = await f.client.post(f.url + "/attachments", data={"request_id": str(uuid4())},
        files={"attachment": ("review.md", text.encode(), "text/markdown")})
    assert result.status_code == 200
    for _ in range(5):
        assert await run_once(f.sessions, f.worker)
        candidate = (await f.state())["tasks"][0]
        if candidate["status"] == "REVIEW":
            break
    assert candidate["status"] == "REVIEW" and len(candidate["operations"]) > 50
    relation = next(op for op in candidate["operations"] if op["kind"] == "CREATE_RELATION")
    url, body = f.finalize(candidate)
    partial = await f.client.post(url, json={**body, "decisions": {relation["id"]: "APPROVED"}})
    assert partial.status_code == 422
    blocked = await f.client.post(url, json={**body, "decisions": {**body["decisions"], relation["source"]: "REJECTED"}})
    assert blocked.status_code == 422
    async with f.sessions() as db:
        persisted = await one(db, "SELECT knowledge_revision FROM v1_graph WHERE id=:id", id=f.graph)
    assert persisted["knowledge_revision"] == 0
    first, replay = await asyncio.gather(f.client.post(url, json=body), f.client.post(url, json=body))
    assert first.status_code == replay.status_code == 200
    assert first.json() == replay.json() and first.json()["knowledge_revision"] == 1


@pytest.mark.skipif(os.getenv("STUDIO_TEST_LIVE_PROVIDER") != "1", reason="live provider opt-in")
@scenario(offline=False)
async def test_live_provider_tools_and_evidence(f):
    assert os.getenv("STUDIO_MODEL_URL") and os.getenv("STUDIO_EMBEDDING_URL")
    async with f.sessions.begin() as db:
        await execute(db, """INSERT INTO v1_concept(id,graph_id,label,definition)
                             VALUES (:id,:graph,'合成储能','虚构测试图谱中的储能技术')""",
                      id=uuid4(), graph=f.graph)
        await execute(db, "UPDATE v1_graph SET knowledge_revision=1 WHERE id=:graph", graph=f.graph)
    result = await f.submit("脑暴：请先调用 search_graph 工具查询合成储能，然后提出两个相关概念。")
    assert await run_once(f.sessions, f.worker)
    state = await f.state()
    task = next(item for item in state["tasks"] if item["id"] == result["task_id"])
    assert task["status"] == "REVIEW", task
    trace = await f.client.get(f"{f.url}/changesets/{task['change_set_id']}/observations")
    assert sum(row["tool"] == "search_graph" for row in trace.json()) >= 2

    result = await f.submit("抽取：功率转换器用于能量转换。")
    assert await run_once(f.sessions, f.worker)
    task = next(item for item in (await f.state())["tasks"] if item["id"] == result["task_id"])
    assert task["status"] == "REVIEW", task
    assert any(op["kind"] == "CREATE_RELATION" and op["evidence"] for op in task["operations"])
    url, body = f.finalize(task)
    response = await f.client.post(url, json=body)
    assert response.status_code == 200 and response.json()["knowledge_revision"] == 2, response.text

@scenario
async def test_regenerate_live_candidate(f):
    await f.submit("脑暴：光伏发电")
    assert await run_once(f.sessions, f.worker)
    state = await f.state()
    old = state["tasks"][0]
    assert old["base_knowledge_revision"] == state["knowledge_revision"] == 0
    regenerate = f.url + "/changesets/" + old["change_set_id"] + "/regenerate"
    assert (await f.client.post(regenerate)).status_code == 409
    stream = event_stream(f.sessions, f.chat, int(state["cursor"]), time.time() + 10, scope=(f.graph, f.owner))
    async with asyncio.timeout(5):
        assert "event: knowledge_revision\ndata: 0" in await anext(stream)
        create = await f.client.post(f"/api/graph/v1/{f.graph}/concepts",
                                     json={"label": "新概念", "expectedKnowledgeRevision": 0})
        assert create.status_code == 200, create.text
        frame = await anext(stream)
        while frame.startswith(":"):
            frame = await anext(stream)
        assert frame == "event: knowledge_revision\ndata: 1\n\n"
    await stream.aclose()
    url, body = f.finalize(old)
    assert (await f.client.post(url, json=body)).json()["code"] == "STALE_KNOWLEDGE"
    pair = await asyncio.gather(f.client.post(regenerate), f.client.post(regenerate))
    assert all(reply.status_code == 200 and reply.json()["revision"] == 2 for reply in pair)
    assert await run_once(f.sessions, f.worker)
    current = await f.state()
    task = current["tasks"][0]
    assert task["status"] == "REVIEW" and task["id"] == old["id"]
    assert task["change_set_id"] != old["change_set_id"] and task["base_knowledge_revision"] == 1
    assert len(current["messages"]) == len(state["messages"])
    assert (await f.client.post(url, json=body)).status_code == 409
    url, body = f.finalize(task)
    applied = await f.client.post(url, json=body)
    assert applied.status_code == 200 and applied.json()["knowledge_revision"] == 2
    assert (await f.client.post(regenerate)).status_code == 200
    assert (await f.state())["tasks"][0]["status"] == "FINALIZED"


@scenario
async def test_regenerate_document_and_restore(f):
    response = await f.client.post(f.url + "/attachments",
        data={"request_id": str(uuid4()), "content": "提取设备与用途"},
        files={"attachment": ("source.md", "电池用于储能。".encode(), "text/markdown")})
    assert response.status_code == 200
    assert await run_once(f.sessions, f.worker)
    old = (await f.state())["tasks"][0]
    async def edit(revision):
        result = await f.client.post(f"/api/graph/v1/{f.graph}/concepts",
            json={"label": f"独立概念{revision}", "expectedKnowledgeRevision": revision})
        assert result.status_code == 200, result.text
    await edit(0)
    assert (await f.client.post(f"{f.url}/changesets/{old['change_set_id']}/regenerate")).status_code == 200
    assert await run_once(f.sessions, f.worker)
    new = (await f.state())["tasks"][0]
    assert new["status"] == "REVIEW" and new["revision"] == 2 and new["base_knowledge_revision"] == 1
    assert new["operations"][0]["evidence"][0]["quote"] == "电池用于储能。"
    await f.submit("脑暴：人工智能")
    assert await run_once(f.sessions, f.worker)
    task = (await f.state())["tasks"][0]
    url, body = f.finalize(task)
    assert (await f.client.post(url, json=body)).status_code == 200
    restore = await f.client.post(f"{f.url}/restore/{task['change_set_id']}", params={"request_id": str(uuid4())})
    assert restore.status_code == 200
    await edit(2)
    result = await f.client.post(f"{f.url}/changesets/{restore.json()['change_set_id']}/regenerate")
    assert result.status_code == 200, result.text
    fresh = (await f.state())["tasks"][0]
    assert fresh["intent"] == "RESTORE" and fresh["revision"] == 2 and fresh["base_knowledge_revision"] == 3
    url, body = f.finalize(fresh)
    applied = await f.client.post(url, json=body)
    assert applied.status_code == 200, applied.text
    assert applied.json()["knowledge_revision"] == 4
