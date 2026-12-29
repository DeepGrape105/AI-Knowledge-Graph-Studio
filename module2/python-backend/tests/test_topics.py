from uuid import uuid4

from test_studio import scenario
from studio.worker import run_once


@scenario
async def test_topic_lifecycle(f):
    a = await f.submit("脑暴：光伏发电", routing="auto")
    assert await run_once(f.sessions, f.worker)
    ref = dict(routing="auto", task_id=a["task_id"])
    q = await f.submit("刚才的候选有哪些？", **ref)
    assert "待审核候选" in q["answer"]
    edit = await f.submit("把刚才的解释也加进去", **ref)
    assert edit["task_id"] == a["task_id"] and edit["revision"] == 2
    assert await run_once(f.sessions, f.worker)
    task = (await f.state())["tasks"][0]
    assert task["versions"] == [1]
    assert (await f.client.get(f.url + "/tasks/" + a["task_id"] + "/versions/1")).json()["operations"]
    branch = await f.submit("更具体一点", routing="reference", task_id=a["task_id"], base_revision=1)
    assert branch["revision"] == 3
    assert await run_once(f.sessions, f.worker)
    task = (await f.state())["tasks"][0]
    assert task["versions"] == [2, 1]
    url, data = f.finalize(task)
    assert (await f.client.post(url, json=data)).status_code == 200
    child = await f.submit("继续深入", **ref)
    assert child["parent_task_id"] == a["task_id"] and child["task_id"] != a["task_id"]
    assert await run_once(f.sessions, f.worker)


@scenario
async def test_clarify_and_replay(f):
    a = await f.submit("脑暴：光伏", routing="auto")
    b = await f.submit("脑暴：储能", routing="auto", task_id=a["task_id"])
    body = dict(content="再深入一点", routing="auto", request_id=str(uuid4()))
    r = await f.client.post(f.url + "/messages", json=body)
    assert r.status_code == 422 and r.json()["code"] == "INTENT_CLARIFICATION_REQUIRED"
    assert len((await f.state())["messages"]) == 2
    body.update(request_id=str(uuid4()), routing="reference", task_id=a["task_id"])
    r = await f.client.post(f.url + "/messages", json=body)
    assert r.json()["task_id"] == a["task_id"]
    assert (await f.client.post(f.url + "/messages", json=body)).json() == r.json()
    assert (await f.submit("继续完善光伏", routing="auto", task_id=b["task_id"]))["task_id"] == a["task_id"]
    r = await f.client.post(f.url + "/messages", json={**body, "request_id": str(uuid4()), "task_id": str(uuid4())})
    assert r.status_code == 422
    for _ in range(2):
        assert await run_once(f.sessions, f.worker)

def test_draft_labels():
    from studio.generation import draft_labels
    ops = [{"kind": "CREATE_CONCEPT", "id": "draft-a", "label": "电池"},
           {"kind": "CREATE_CONCEPT", "id": "draft-b", "label": "储能"},
           {"kind": "CREATE_RELATION", "id": "draft-c", "source": "draft-a", "target": "draft-b",
            "label": "用于"}]
    data = draft_labels(ops)
    assert data[-1] == {"kind": "CREATE_RELATION", "source": "电池", "target": "储能", "label": "用于"}
    assert "draft-" not in str(data) and ops[0]["id"] == "draft-a"


def test_partial_additions_keep_draft_only_for_open_scope():
    from studio.generation import include_prior
    context = {"instructions": ["再深入一点"], "scope": {"kind": "open", "source": "proposal"},
               "prior_candidate": [{"kind": "CREATE_CONCEPT", "label": "电池", "total": 3},
                                   {"kind": "CREATE_CONCEPT", "label": "储能"},
                                   {"kind": "CREATE_RELATION", "source": "电池", "target": "储能",
                                    "label": "用于", "category": "RELATED_TO"}]}
    data = {"concepts": [{"label": "效率"}], "relations": []}
    include_prior(data, context)
    include_prior(data, context)
    assert len(data["concepts"]) == 3 and len(data["relations"]) == 1
    for text in ("删掉电池再加逆变器", "只保留效率", "改成光伏"):
        data = {"concepts": [{"label": "效率"}], "relations": []}
        include_prior(data, {**context, "instructions": [text]})
        assert len(data["concepts"]) == 1
