import json
from copy import deepcopy
from uuid import uuid4

import pytest

from studio import generation as gen, task_scope as scope
from studio.db import rows
from studio.worker import run_once
from test_draft_outcomes import Script, reply
from test_step_execution import attach
from test_studio import scenario


def setup(text, graph, doc=None, research=()):
    context = dict(instructions=[text], task=dict(action="DOCUMENT" if doc else "CREATE_TASK"), subgraph=graph)
    c, r = scope.project(context, research, bool(doc))
    kind = gen.profile(c, bool(doc), r)
    messages = gen.render(c, r, doc, "D")
    return kind, json.loads(messages[1]["content"])


def parse(data, request, doc=None, fix=None, checks=None):
    kind, view = request
    return gen.parse(gen.encode(data), "D", kind, doc, fix, view=view, findings=checks)


def chunk(source):
    return dict(content=source, id=str(uuid4()), document_id=str(uuid4()), original_filename="sample",
                start_offset=0, section_path="", page_start=None, document_sha256="a", content_sha256="b")


def test_tool_projection_is_local_and_never_promotes_history():
    key = str(uuid4())
    target = dict(id=key, entity_version=7, label="设备", definition="样本")
    graph = dict(concepts=[target], relations=[dict(id="noise")])
    tools = [dict(role="assistant", tool_calls=[dict(id=str(i), function=dict(name=n)) for i,n in
             enumerate(["search_graph", "read_task_context"])]),
             dict(role="tool", tool_call_id="0", content=gen.encode(graph)),
             dict(role="tool", tool_call_id="1", content=gen.encode(dict(concepts=[target])))]
    original = deepcopy(tools)
    text = "仅按图中资料返回一个概念候选，复用已有正式名称和原定义"
    request = setup(text, {}, research=tools)
    kind, view = request
    assert list(gen.models(kind)[1]) == ["concepts"]
    assert view["context"]["subgraph"] == {"concepts": [target]}
    assert tools == original and len(view["tool_research"]) == 2
    draft = dict(concepts=[dict(label="设备", definition="样本", existing_id=key)])
    assert parse(draft, request)["concepts"][0]["existing_id"] == key
    with pytest.raises(scope.Violation, match="UNKNOWN_REFERENCE"):
        parse(draft, setup(text, {}, research=[tools[0], tools[-1]]))
    with pytest.raises(scope.Violation, match="AMBIGUOUS"):
        parse(draft, setup(text, dict(concepts=[target, dict(target, id=str(uuid4()))])))
    with pytest.raises(scope.Violation, match="COUNT"):
        parse(dict(concepts=[*draft["concepts"], dict(label="额外")]), request)


def test_no_unrequested_edit_or_guessing():
    ref = str(uuid4())
    records = dict(assertions=[dict(id=ref, entity_version=4)])
    data = dict(assertions=[dict(action="DELETE", target_id=ref)])
    for prompt in ("脑暴新方向", "不要删除断言", "是否删除断言？", "只生成概念"):
        with pytest.raises(scope.Violation, match="UNAUTHORIZED_EDIT"):
            parse(data, setup(prompt, records))
    assert parse(data, setup("请删除断言 " + ref, records))["assertions"][0]["target_id"] == ref
    with pytest.raises(scope.Violation, match="EDIT_TARGET"):
        parse(data, setup("删除断言 " + str(uuid4()), records))
    with pytest.raises(scope.Violation, match="EDIT_TARGET"):
        parse(data, setup("删除断言", dict(assertions=[*records["assertions"], dict(id=str(uuid4()))])))


def test_closed_shared_phone_patch_and_unknown():
    key = str(uuid4())
    hit = dict(scope="shared", id=key, preview="应急电话 7685。柜号 76850。")
    request = setup("仅按共享资料返回一个概念，定义包含应急电话", dict(chunks=[hit]))
    wrong = dict(label="卡片", definition="电话是76850")
    draft = dict(concepts=[wrong])
    with pytest.raises(scope.Violation) as err:
        parse(draft, request)
    fix = gen.correction(gen.encode(draft), err.value, "D", request[0])
    assert fix["only"] == ["definition"] and fix["errors"][0]["field"][-1] == "phone"
    with pytest.raises(ValueError):
        parse(dict(wrong, definition="电话7685", label="另一个"), request, fix=fix)
    with pytest.raises(ValueError):
        parse(dict(wrong, definition="电话7686"), request, fix=fix)
    checks = []
    assert parse(dict(wrong, definition="电话7685"), request, fix=fix, checks=checks)
    assert {c["status"] for c in checks} == {"UNKNOWN", "SUPPORTED"}
    with pytest.raises(scope.Violation, match="UNKNOWN_REFERENCE"):
        parse(dict(concepts=[dict(wrong, existing_id=key)]), request)


def test_ambiguous_even_after_budget_trim_and_hidden_edit():
    row = dict(id=str(uuid4()), label="星河", identity="ambiguous", entity_version=3)
    request = setup("仅按图中资料复用一个概念", dict(concepts=[row]))
    with pytest.raises(scope.Violation, match="AMBIGUOUS"):
        parse(dict(concepts=[dict(label="星河")]), request)
    with pytest.raises(scope.Violation, match="UNAUTHORIZED"):
        parse(dict(concepts=[dict(label="星河")], relations=[dict(action="DELETE")]), request)


def test_directed_edge_reuse_and_negated_document():
    edge = dict(source="设备", target="电网", label="接入", category="OTHER")
    nodes = [dict(label=x) for x in ("设备", "电网")]
    record = dict(id=str(uuid4()), source_label="设备", target_label="电网", label="接入", category="OTHER")
    req = setup("仅按图中资料复用一条原方向关系", dict(relations=[record]))
    assert parse(dict(concepts=nodes, relations=[edge]), req)
    with pytest.raises(scope.Violation, match="CONTRADICTED"):
        parse(dict(concepts=nodes, relations=[dict(edge, source="电网", target="设备")]), req)
    doc = chunk("降温不会导致结冰。")
    req = setup("抽取知识", {}, doc)
    quotes = [doc["content"]]
    with pytest.raises(scope.Violation, match="CONTRADICTED"):
        parse(dict(concepts=[dict(label=x, quotes=quotes) for x in ("降温", "结冰")],
                   relations=[dict(source="降温", target="结冰", category="CAUSES", label="导致",
                                   quotes=quotes)]), req, doc)


def test_projection_preserves_open_and_merge_checks():
    kind, view = setup("自由脑暴多个想法和关系", {})
    assert "relations" in gen.models(kind)[1]
    request = setup("只抽取两个概念和一条因果关系", {}, chunk("风导致浪。"))
    scope_ = request[1]["context"]["scope"]
    with pytest.raises(scope.Violation, match="MERGED_COUNT"):
        scope.check_batch([dict(kind="CREATE_CONCEPT")]*2, scope_)
    scope.check_batch([dict(kind="BIND_CONCEPT")]*2+[dict(kind="CREATE_RELATION")], scope_)


@scenario
async def test_wrong_edge_repair_is_bounded_and_evidence_survives(f):
    text = "降温导致结冰。"
    task = await attach(f, text)
    wrong = dict(source="降温", target="结冰", label="导致", category="IS_A", quotes=[text])
    initial = reply(concepts=[dict(label=l, quotes=[text]) for l in ("降温", "结冰")], relations=[wrong])
    with Script(initial, reply(**dict(wrong, category="CAUSES"))) as script:
        assert await run_once(f.sessions, f.worker)
    assert len(script.bodies) == 2
    correction = json.loads(script.bodies[1]["messages"][1]["content"])
    assert correction["change_only"] == ["category"] and correction["document_chunk"] == text
    row = (await f.state())["tasks"][0]
    assert row["status"] == "REVIEW"
    edge, = [op for op in row["operations"] if op["kind"] == "CREATE_RELATION"]
    assert edge["category"] == "CAUSES" and edge["evidence"][0]["quote"] == text
    async with f.sessions() as db:
        steps = await rows(db, "SELECT result FROM studio_agent_step WHERE task_id=CAST(:id AS uuid) "
                           "AND step_key LIKE 'document.repair/%'", id=task["task_id"])
    assert steps[0]["result"]["_checks"][0]["status"] == "SUPPORTED"
    url, body = f.finalize(row)
    assert (await f.client.post(url, json=body)).status_code == 200


@scenario
async def test_repeat_contradiction_cannot_publish(f):
    text = "降温导致结冰。"
    await attach(f, text)
    wrong = dict(source="降温", target="结冰", label="导致", category="IS_A", quotes=[text])
    initial = reply(concepts=[dict(label=l, quotes=[text]) for l in ("降温", "结冰")], relations=[wrong])
    with Script(initial, reply(**wrong)) as script:
        assert await run_once(f.sessions, f.worker)
    row = (await f.state())["tasks"][0]
    assert len(script.bodies) == 2 and row["status"] == "FAILED" and not row.get("operations")
