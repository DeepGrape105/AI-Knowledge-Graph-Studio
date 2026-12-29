import json

from test_studio import scenario
from test_draft_outcomes import Script, reply, READY
from studio.worker import run_once
from studio.expansion import target


def test_explicit_node_overrides_other_mentions():
    assert target("扩展光能和电能", ["光能","电能"]) is None
    assert target("电能再深入一点\n引用节点「光能」", ["光能","电能"]) == "光能"


def proposal(labels, edges):
    return reply(concepts=[dict(label=l) for l in labels],
                 relations=[dict(source=s, target=t, label="关联", category="RELATED_TO") for s,t in edges])


@scenario
async def test_expand_keeps_tail_and_repairs_unrelated_graph(f):
    a = await f.submit("脑暴：光伏发电", routing="auto")
    labels = ["光能", "电能"] + [f"组件{i}" for i in range(16)]
    with Script(READY, proposal(labels, list(zip(labels,labels[1:])))):
        assert await run_once(f.sessions,f.worker)
    assert len((await f.state())["tasks"][0]["operations"]) == 35
    await f.submit("光能再深入一点", routing="auto", task_id=a["task_id"])
    wrong = proposal(["逆变器","交流电"], [("逆变器","交流电")])
    good = proposal(["光子"], [("光能","光子")])
    with Script(wrong,good) as script:
        assert await run_once(f.sessions,f.worker)
    context = json.loads(script.bodies[0]["messages"][1]["content"])["context"]
    assert context["expand_node"]["label"] == "光能"
    assert len(script.bodies)==2
    task=(await f.state())["tasks"][0]
    assert task["status"]=="REVIEW"
    ops=task["operations"]
    assert len(ops)==37
    assert "光子" in [o["label"] for o in ops]
    await f.submit("发散电能", routing="auto", task_id=a["task_id"])
    with Script(proposal(["电场"], [("电能","电场")])):
        assert await run_once(f.sessions,f.worker)
    task=(await f.state())["tasks"][0]
    assert len(task["operations"])==39
    url, body = f.finalize(task)
    assert (await f.client.post(url,json=body)).status_code==200
    await f.submit("发散光能", routing="auto", task_id=a["task_id"])
    with Script(proposal(["辐照度"], [("光能","辐照度")])) as script:
        assert await run_once(f.sessions,f.worker)
    assert json.loads(script.bodies[0]["messages"][1]["content"])["context"]["expand_node"]["origin"]=="formal"
    task=(await f.state())["tasks"][0]
    assert any(o["kind"]=="BIND_CONCEPT" and o["label"]=="光能" for o in task["operations"])


def test_old_goal_is_not_a_constraint():
    from studio.expansion import focused_task
    task = {"constraints": [{"revision": 3, "text": "加入扰动观察法在光照突变时误判方向的原因，保留原有核心概念"}]}
    assert focused_task(task)["constraints"] == [{"revision": 3, "text": "保留原有核心概念"}]
