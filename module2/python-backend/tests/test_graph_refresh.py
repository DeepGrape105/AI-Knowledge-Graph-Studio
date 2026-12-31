from unittest.mock import patch
from uuid import uuid4

from studio.agent import Agent
from studio.db import execute, one
from studio.worker import claim, finish, run_once
from test_draft_outcomes import Script, reply
from test_studio import scenario


async def advance(f):
    async with f.sessions.begin() as db:
        await execute(db, "UPDATE v1_graph SET knowledge_revision=knowledge_revision+1 WHERE id=:g", g=f.graph)


@scenario
async def test_another_chat_approves_during_generation(f):
    await f.submit("声学", routing="new", operation="brainstorm")
    with Script(reply(concepts=[dict(label="声学"), dict(label="频率")])):
        assert await run_once(f.sessions, f.worker)
    a = (await f.state())["tasks"][0]
    url, body = f.finalize(a)
    f.chat = uuid4()
    f.url = f"{f.base}/{f.chat}"
    assert (await f.client.post(f.base, json=dict(id=str(f.chat), title="B"))).status_code == 200
    b = await f.submit("频率", routing="auto")
    original = Agent.generate_candidate
    responses = []

    async def during(agent, context, research):
        result = await original(agent, context, research)
        responses.append(await f.client.post(url, json=body))
        return result

    def expansion(name):
        return reply(concepts=[dict(label=name)], relations=[
            dict(source="频率", target=name, label="单位为", category="RELATED_TO")])

    with Script(expansion("旧单位"), expansion("赫兹")) as script:
        with patch.object(Agent, "generate_candidate", during):
            assert await run_once(f.sessions, f.worker)
        assert responses and responses[0].status_code == 200
        task = (await f.state())["tasks"][0]
        assert task["status"] == "WORKING" and task["activity"][-1]["stage"] == "graph_refresh"
        assert await run_once(f.sessions, uuid4())
    state = await f.state()
    task = state["tasks"][0]
    assert task["status"] == "REVIEW" and task["run_id"] == b["run_id"]
    assert task["base_knowledge_revision"] == state["knowledge_revision"] == 1
    labels = {o["label"] for o in task["operations"]}
    assert "赫兹" in labels and "旧单位" not in labels
    assert any(o["kind"] == "BIND_CONCEPT" and o["label"] == "频率" for o in task["operations"])
    async with f.sessions() as db:
        budget = await one(db, "SELECT model_calls FROM studio_run_budget WHERE run_id=:id", id=b["run_id"])
        assert budget["model_calls"] == len(script.bodies) == 2
        result = await one(db, "SELECT count(*) AS n FROM studio_change_set WHERE run_id=:id", id=b["run_id"])
        assert result["n"] == 1


@scenario
async def test_publication_race_and_late_worker(f):
    await f.submit("脑暴：地质")
    old = await claim(f.sessions, f.worker)
    await advance(f)
    await finish(f.sessions, old, [{"kind": "CREATE_CONCEPT", "label": "过期"}])
    await finish(f.sessions, old, error_code="STALE_GRAPH")
    assert await run_once(f.sessions, uuid4())
    task = (await f.state())["tasks"][0]
    assert task["status"] == "REVIEW" and task["base_knowledge_revision"] == 1
    assert [a["stage"] for a in task["activity"]].count("graph_refresh") == 1


@scenario
async def test_limit_survives_reclaims(f):
    await f.submit("脑暴：语言学")
    for _ in range(3):
        await advance(f)
        assert await run_once(f.sessions, uuid4())
    task = (await f.state())["tasks"][0]
    assert task["status"] == "FAILED"
    assert [a["stage"] for a in task["activity"]] == ["graph_refresh", "graph_refresh", "graph_busy"]
    assert not await claim(f.sessions, f.worker)


@scenario
async def test_unchanged_graph_does_not_retry_snapshot_failure(f):
    await f.submit("脑暴：建筑")
    run = await claim(f.sessions, f.worker)
    await finish(f.sessions, run, error_code="STALE_GRAPH")
    assert (await f.state())["tasks"][0]["status"] == "FAILED"


@scenario
async def test_stop_while_refresh_queued(f):
    t = await f.submit("脑暴：设计")
    await advance(f)
    assert await run_once(f.sessions, f.worker)
    url = f.url + "/tasks/" + t["task_id"] + "/stop?revision=1&run_id=" + t["run_id"]
    assert (await f.client.post(url)).status_code == 200
    assert not await claim(f.sessions, f.worker)
    assert (await f.state())["tasks"][0]["stopped"]


@scenario
async def test_before_model_registration_does_not_spend_old_budget(f):
    from studio.step_executor import StepExecutor
    await f.submit("脑暴：城市规划")
    register = StepExecutor.register_request

    async def race(executor, *args):
        await advance(f)
        return await register(executor, *args)

    with Script() as script, patch.object(StepExecutor, "register_request", race):
        assert await run_once(f.sessions, f.worker)
        assert not script.bodies
    task = (await f.state())["tasks"][0]
    assert task["status"] == "WORKING" and task["activity"][-1]["stage"] == "graph_refresh"
    assert await run_once(f.sessions, f.worker)
    assert (await f.state())["tasks"][0]["status"] == "REVIEW"


@scenario
async def test_document_reuses_original_attachment(f):
    from test_step_execution import attach
    await attach(f, "# A\n电池用于储能。")
    await advance(f)
    assert await run_once(f.sessions, f.worker)
    assert await run_once(f.sessions, f.worker)
    task = (await f.state())["tasks"][0]
    assert task["status"] == "REVIEW" and task["base_knowledge_revision"] == 1
    assert any("储能" in (op.get("definition") or "") for op in task["operations"])


@scenario
async def test_steer_supersedes_refresh(f):
    t = await f.submit("脑暴：机械传动")
    await advance(f)
    assert await run_once(f.sessions, f.worker)
    await advance(f)
    await f.submit("修改当前任务，聚焦齿轮", task_id=t["task_id"], mode="STEER")
    assert await run_once(f.sessions, f.worker)
    task = (await f.state())["tasks"][0]
    assert task["status"] == "REVIEW" and task["base_knowledge_revision"] == 2
    assert task["revision"] == 2 and not any(a["stage"] == "graph_refresh" for a in task["activity"])


@scenario
async def test_deleted_reference_never_retargeted(f):
    entity = uuid4()
    async with f.sessions.begin() as db:
        await execute(db, """INSERT INTO v1_concept(id,graph_id,label,definition)
            VALUES (:id,:g,'种子','植物器官')""", id=entity, g=f.graph)
    t = await f.submit("种子", routing="auto")
    assert t["context"]["network_focus"]
    async with f.sessions.begin() as db:
        await execute(db, "UPDATE v1_concept SET deleted_at=now() WHERE id=:id", id=entity)
        await execute(db, """INSERT INTO v1_concept(id,graph_id,label,definition)
            VALUES (:id,:g,'种子','随机数参数')""", id=uuid4(), g=f.graph)
    await advance(f)
    assert await run_once(f.sessions, f.worker)
    assert await run_once(f.sessions, f.worker)
    task = (await f.state())["tasks"][0]
    assert task["status"] == "FAILED" and task["activity"][-1]["stage"] == "reference_changed"


async def formal_focus(f):
    entity = uuid4()
    async with f.sessions.begin() as db:
        await execute(db, """INSERT INTO v1_concept(id,graph_id,label,definition)
            VALUES (:id,:g,'频率','原定义')""", id=entity, g=f.graph)
    task = await f.submit("频率", routing="auto")
    assert task["context"]["network_focus"]
    return entity, task


async def revise_definition(f, entity):
    async with f.sessions.begin() as db:
        await execute(db, """UPDATE v1_concept SET definition='修订后的定义',
            entity_version=entity_version+1 WHERE id=:id""", id=entity)
        await execute(db, "UPDATE v1_graph SET knowledge_revision=knowledge_revision+1 WHERE id=:g", g=f.graph)


def unit_reply(label):
    return reply(concepts=[dict(label=label)], relations=[
        dict(source="频率", target=label, label="单位为", category="RELATED_TO")])


@scenario
async def test_retry_after_refresh_uses_effective_revision(f):
    entity, task = await formal_focus(f)
    await revise_definition(f, entity)
    assert await run_once(f.sessions, f.worker)
    refreshed = await claim(f.sessions, f.worker)
    assert refreshed["base_knowledge_revision"] == 1
    await finish(f.sessions, refreshed, error_code="NETWORK_ERROR")
    retry = await f.submit("重新执行上次失败的请求", task_id=task["task_id"], routing="reference",
                           operation="retry", expected_revision=1, expected_status="FAILED")
    assert retry["revision"] == 2
    with Script(unit_reply("赫兹")) as script:
        assert await run_once(f.sessions, f.worker)
    assert "修订后的定义" in str(script.bodies) and "原定义" not in str(script.bodies)
    assert (await f.state())["tasks"][0]["status"] == "REVIEW"


@scenario
async def test_regeneration_refreshes_formal_focus(f):
    entity, _ = await formal_focus(f)
    with Script(unit_reply("赫兹")):
        assert await run_once(f.sessions, f.worker)
    old = (await f.state())["tasks"][0]
    assert old["status"] == "REVIEW"
    await revise_definition(f, entity)
    url = f.url + "/changesets/" + old["change_set_id"] + "/regenerate"
    assert (await f.client.post(url)).status_code == 200
    with Script(unit_reply("千赫兹")) as script:
        assert await run_once(f.sessions, f.worker)
    assert "修订后的定义" in str(script.bodies) and "原定义" not in str(script.bodies)
    task = (await f.state())["tasks"][0]
    assert task["status"] == "REVIEW" and task["base_knowledge_revision"] == 1
    bound = next(op for op in task["operations"] if op["kind"] == "BIND_CONCEPT")
    assert bound["entity_id"] == str(entity) and bound["existing_definition"] == "修订后的定义"
    async with f.sessions() as db:
        history = await one(db, "SELECT operations FROM studio_change_set WHERE id=:id", id=old["change_set_id"])
    assert history["operations"] == old["operations"]
    url, body = f.finalize(task)
    assert (await f.client.post(url, json=body)).status_code == 200
