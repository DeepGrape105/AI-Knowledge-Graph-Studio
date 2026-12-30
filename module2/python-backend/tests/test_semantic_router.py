"""Real output compatibility, semantic compilation and server-bound node choices."""
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from studio.intent import decode_plan
from studio.worker import run_once
from test_studio import scenario
from test_draft_outcomes import Script, reply

ROOT = Path(__file__).resolve().parents[3] / "evaluation/private"


def test_semantic_request_dependencies_are_compiled():
    supplied = dict(dialogue={},tasks=[],user_message="先解释共振，再根据回答创建图谱")
    plan = decode_plan(json.dumps(dict(intent="general",text="先解释共振",then=[
        dict(intent="create",text="再根据回答创建图谱",use_answer=True)])), supplied)
    first, second = plan.ordered()
    assert first.kind == "QUESTION" and not first.depends_on
    assert second.kind == "CREATE_TASK" and second.depends_on[0].action_id == first.id
    assert second.depends_on[0].result == "ANSWER"
    with pytest.raises(ValueError):
        decode_plan(json.dumps(dict(intent="create",depends_on=[dict(action_index=1)])),supplied)


@pytest.mark.parametrize("result", ["ANSWER","TASK","CANDIDATE"])
def test_single_result_dependency_cannot_be_removed(result):
    with pytest.raises(ValueError):
        decode_plan(json.dumps(dict(actions=[dict(kind="CREATE_TASK",content="x",
                   depends_on=[dict(action_index=1,result=result)])])))


@scenario
async def test_compact_intent_routes(f):
    with Script(reply(intent="create",subject="潮汐")) as calls:
        t = await f.submit("潮汐",routing="auto")
        prompt = calls.bodies[0]["messages"][0]["content"]
        assert "action_index" not in prompt and "SemanticRequest" in prompt
    assert await run_once(f.sessions,f.worker)
    with Script(reply(intent="improve",target="T1")):
        update = await f.submit("可以再深入一点吗？",task_id=t["task_id"],routing="auto")
        assert update["task_id"] == t["task_id"] and update["revision"] == 2
    assert await run_once(f.sessions,f.worker)
    with Script(reply(intent="lookup")):
        question = await f.submit("别修改图谱，列出候选", task_id=t["task_id"],routing="auto")
    assert "answer" in question and (await f.state())["tasks"][0]["revision"] == 2


@scenario
async def test_recorded_node_selection(f):
    path = ROOT/"replay-expansion/planner.json"
    if not path.exists():
        pytest.skip("private planner trace missing")
    call = json.loads(path.read_text(encoding="utf-8-sig"))
    supplied = json.loads(call["input"]["messages"][-1]["content"])
    raw = call["output"]["choices"][0]["message"]["content"]
    action, = decode_plan(raw,supplied).actions
    assert action.kind == "CREATE_TASK" and not action.depends_on
    subject = supplied["user_message"]
    title = supplied["tasks"][0]["topic"]
    topic = await f.submit(title,routing="new",operation="brainstorm")
    with Script(reply(concepts=[dict(label=title),dict(label=subject,definition="样例定义")])):
        assert await run_once(f.sessions,f.worker)
    other = await f.submit("统计学",routing="new",operation="brainstorm")
    with Script(reply(concepts=[dict(label="统计学"),dict(label="概率模型",definition="用概率分布描述不确定性。")])):
        assert await run_once(f.sessions,f.worker)
    before = await f.state()
    assert len(before["network"]) == 2
    args = dict(task_id=other["task_id"],expected_revision=1,expected_status="REVIEW",routing="auto")
    with Script() as calls:
        result = await f.submit(subject,**args)
        assert not calls.bodies
    assert result["task_id"] == topic["task_id"] and result["revision"] == 2
    assert result["context"]["labels"] == [subject] and not result["context"]["planner"]
    assert result["context"]["source"] == "network"
    assert (await f.state())["network"] == before["network"]
    links = [dict(source=subject,target="贝叶斯学习",label="包括",category="HAS_SUBTYPE"),
             dict(source="贝叶斯学习",target="概率模型",label="采用",category="USES")]
    with Script(reply(concepts=[dict(label="贝叶斯学习",definition="以观测数据更新先验分布。")],relations=links)) as script:
        assert await run_once(f.sessions,f.worker)
    context = json.loads(script.bodies[0]["messages"][1]["content"])["context"]
    assert context["expand_node"]["label"]==subject
    assert "概率模型" in [n["label"] for n in context["network_neighbors"]]
    state = await f.state()
    tasks = {t["id"]:t for t in state["tasks"]}
    assert len(tasks) == 2 and state["knowledge_revision"] == 0
    assert tasks[other["task_id"]] == next(t for t in before["tasks"] if t["id"]==other["task_id"])
    ops = tasks[topic["task_id"]]["operations"]
    assert ops and len(state["network"])==2
    assert all(op in ops for t in before["tasks"] if t["id"]==topic["task_id"] for op in t["operations"])
    assert next(o for o in ops if o["label"]=="概率模型")["definition"]=="用概率分布描述不确定性。"
    names={o["id"]:o["label"] for o in ops}
    edges = [[names[o["source"]],o["label"],names[o["target"]]] for o in ops if o["kind"]=="CREATE_RELATION"]
    assert edges == [[o["source"],o["label"],o["target"]] for o in links]
    if report := os.getenv("STUDIO_CONVERSATION_REPORT"):
        out = Path(report)
        out.mkdir(exist_ok=True,parents=True)
        (out/"network_expansion.json").write_text(json.dumps(dict(recording=path.parent.name, subject=subject,
            planner_calls=len(calls.bodies),tasks=len(tasks),target_revision=result["revision"],
            simulated_edges=edges,formal_revision=state["knowledge_revision"]),ensure_ascii=False,indent=2),encoding="utf8")


@scenario
async def test_ambiguous_formal_and_candidate(f):
    from studio.db import execute
    task = await f.submit("植物",routing="new",operation="brainstorm")
    with Script(reply(concepts=[dict(label="根",definition="候选定义")])):
        assert await run_once(f.sessions,f.worker)
    async with f.sessions.begin() as db:
        await execute(db, """INSERT INTO v1_concept(id,graph_id,label,definition,entity_version)
            VALUES (:id,:graph,'根','正式定义',1)""",id=uuid4(),graph=f.graph)
    with Script() as script:
        result = await f.submit("根",task_id=task["task_id"],routing="auto")
        assert result["context"]["references"][0]["kind"]=="formal"
        assert not script.bodies
    with Script(reply(concepts=[dict(label="根毛")],relations=[
            dict(source="根",target="根毛",label="具有",category="HAS_PART")])):
        assert await run_once(f.sessions,f.worker)
    tasks={t["id"]:t for t in (await f.state())["tasks"]}
    ops=tasks[result["task_id"]]["operations"]
    assert ops and any(o["kind"]=="BIND_CONCEPT" and o["label"]=="根" for o in ops)
    assert tasks[task["task_id"]]["revision"]==1
    separate = await f.submit("根",routing="new",operation="brainstorm")
    assert separate["task_id"] != task["task_id"]
    assert await run_once(f.sessions,f.worker)


@scenario
async def test_graph_shared_between_chats_without_editing_sibling(f):
    old = await f.submit("声学",routing="new",operation="brainstorm")
    with Script(reply(concepts=[dict(label="声学"),dict(label="频率")])):
        assert await run_once(f.sessions,f.worker)
    initial = await f.state()
    f.chat = uuid4()
    f.url = f"{f.base}/{f.chat}"
    assert (await f.client.post(f.base,json=dict(id=str(f.chat),title="另一次对话"))).status_code == 200
    other = await f.state()
    import time
    from studio.api import event_stream
    stream = event_stream(f.sessions, f.chat, int(other["cursor"]), time.time()+5,scope=(f.graph,f.owner))
    try:
        assert (await anext(stream)).startswith("event: knowledge_revision")
        signal = await anext(stream)
        assert signal.startswith("event: network_revision") and "id:" not in signal
        assert "声学" not in signal and "频率" not in signal
    finally:
        await stream.aclose()
    assert other["network"]==initial["network"] and not other["messages"] and not other["tasks"]
    with Script() as calls:
        result = await f.submit("频率",routing="auto")
        assert not calls.bodies and result["task_id"]!=old["task_id"]
    with Script(reply(concepts=[dict(label="赫兹")],relations=[
            dict(source="频率",target="赫兹",label="单位为",category="RELATED_TO")])):
        assert await run_once(f.sessions,f.worker)
    final = await f.state()
    assert final["tasks"][0]["status"]=="REVIEW" and len(final["network"])==2
    assert initial["network"][0] in final["network"]


@scenario
async def test_semantic_cross_topic_target_and_explicit_question(f):
    topics=[]
    for name in ("生物学","地理学"):
        task = await f.submit(name,routing="new",operation="brainstorm")
        topics.append(task["task_id"])
        with Script(reply(concepts=[dict(label=name),dict(label=name+"基础")])):
            assert await run_once(f.sessions,f.worker)
    before = await f.state()
    with Script(reply(intent="explain",subject="生物学基础"),dict(content="概念说明")):
        answer = await f.submit("只解释生物学基础",task_id=topics[1],routing="auto")
    assert answer["answer"] and (await f.state())["tasks"]==before["tasks"]
    with Script(reply(intent="expand",subject="生物学基础")):
        changed = await f.submit("请进一步扩展生物学基础",task_id=topics[1],routing="auto")
    assert changed["task_id"]==topics[0] and changed["context"]["planner"]
    assert changed["context"]["network_focus"]
    assert await run_once(f.sessions,f.worker)
