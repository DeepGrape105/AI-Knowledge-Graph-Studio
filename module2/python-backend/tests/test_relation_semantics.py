"""Provider fixtures, no outbound calls."""
import json
from typing import get_args
import pytest

from studio import generation, relation_quality as quality
from studio.schemas import RelationCategory
from studio.db import rows
from studio.worker import run_once
from test_draft_outcomes import Script, reply, READY
from test_studio import scenario


def draft():
    names=["机器学习","监督学习","无监督学习"]
    return dict(concepts=[dict(label=name,definition="机器学习的一种类型，通过数据训练。" if i else "通过数据训练模型")
                          for i,name in enumerate(names)],relations=[
        dict(source=names[0],target=n,label="IS_A",category="IS_A") for n in names[1:]])


@scenario
async def test_batch_relation_fix_and_publish(f):
    await f.submit("机器学习",routing="auto")
    fixed=[dict(source="监督学习",target="机器学习",label="是一种",category="IS_A"),
           dict(source="机器学习",target="无监督学习",label="包含学习范式",category="HAS_SUBTYPE")]
    with Script(READY,reply(**draft()),reply(relations=fixed)) as script:
        assert await run_once(f.sessions,f.worker)
    assert len(script.bodies)==3
    assert "Never copy an enum" in script.bodies[1]["messages"][0]["content"]
    assert len(json.loads(script.bodies[-1]["messages"][1]["content"])["relations"])==2
    task=(await f.state())["tasks"][0]
    assert task["status"]=="REVIEW"
    ops=task["operations"]
    names={o["id"]:o["label"] for o in ops}
    edges=[o for o in ops if o["kind"]=="CREATE_RELATION"]
    assert [dict(source=names[e["source"]],target=names[e["target"]],label=e["label"],category=e["category"])
            for e in edges]==fixed
    assert not any(e.get("semantic_review") for e in edges)
    u,b=f.finalize(task)
    r=await f.client.post(u,json=b)
    assert r.status_code==200,r.text
    async with f.sessions() as db:
        records=await rows(db,"SELECT label,category FROM v1_relation WHERE graph_id=:g",g=f.graph)
    assert {(r["label"],r["category"]) for r in records}=={(e["label"],e["category"]) for e in fixed}
    from studio.db import Problem
    async with f.sessions() as db:
        nodes=await rows(db,"SELECT id::text AS id,label FROM v1_concept WHERE graph_id=:g",g=f.graph)
        bound=[dict(kind="BIND_CONCEPT",id=n["label"],entity_id=n["id"]) for n in nodes]
        reverse=dict(kind="CREATE_RELATION",id="new",source="机器学习",target="监督学习",category="IS_A")
        with pytest.raises(Problem):
            await quality.check_formal_paths(db,f.graph,[*bound,reverse])
        await quality.check_formal_paths(db,f.graph,[*bound,dict(reverse,category="HAS_SUBTYPE")])


def test_scoped_repair_and_direction():
    data=draft()
    data["relations"][0]["label"]="属于"
    data["relations"][1]["label"]="isA"
    raw=json.dumps(data,ensure_ascii=False)
    with pytest.raises(quality.RelationError) as exc:
        generation.parse(raw,"D","ideas")
    fix=generation.correction(raw,exc.value,"D","ideas")
    assert fix["indexes"]==[0,1]
    for changed in [data["relations"],data["relations"][:1],
                    [dict(data["relations"][0],target="无监督学习"),data["relations"][1]]]:
        with pytest.raises(ValueError):
            generation.parse(json.dumps(dict(relations=changed)),"D","ideas",repair=fix)


def test_free_predicates_and_cycles():
    assert all(quality.coded(s) for s in get_args(RelationCategory))
    assert not any(quality.coded(s) for s in ("通过热交换调节","uses","produces","is a","依赖于"))
    def edge(i,a,b,k):
        return dict(id=i,kind="CREATE_RELATION",source=a,target=b,label="是一种",category=k)
    prior=[edge("1","a","b","IS_A"),edge("2","c","b","HAS_SUBTYPE")]
    quality.validate_hierarchy(prior)
    with pytest.raises(ValueError):
        quality.validate_hierarchy([*prior,edge("3","c","a","IS_A")],prior)
    quality.validate_hierarchy([*prior,edge("3","c","a","PART_OF")],prior)
    delta=[dict(kind="CREATE_CONCEPT",id=i,label=i) for i in "ab"]+[prior[0]]
    quality.annotate(delta)
    assert delta[-1]["semantic_review"]["status"]=="verify"


@scenario
async def test_unsupported_second_fix_only_keeps_concepts(f):
    await f.submit("脑暴：分类",routing="auto")
    with Script(READY,reply(**draft()),reply(relations=draft()["relations"])) as calls:
        assert await run_once(f.sessions,f.worker)
    item=(await f.state())["tasks"][0]
    assert len(calls.bodies)==3 and item["status"]=="REVIEW"
    assert "2 条关系" in item["activity"][-1]["notice"]
    assert [op["kind"] for op in item["operations"]] == ["CREATE_CONCEPT"] * 3

def test_cross_domain_direction_and_public_preview():
    from studio.live_draft import project
    pair=dict(source="乐器",target="弦乐器",category="IS_A",label="是一种")
    raw=dict(concepts=[dict(label="乐器"),dict(label="弦乐器",definition="弦乐器是乐器的一种。")],relations=[pair])
    with pytest.raises(quality.RelationError):
        generation.parse(json.dumps(raw),"D","ideas")
    pair.update(label="IS_A")
    assert "relations" not in project(json.dumps(raw))
    pair.update(label="分为",category="HAS_SUBTYPE")
    assert generation.parse(json.dumps(raw),"D","ideas")["relations"][0]["label"]=="分为"
    pair.update(label="是组成部分",category="PART_OF")
    raw["concepts"][1]["definition"]="乐器的组成部分。"
    with pytest.raises(quality.RelationError):
        generation.parse(json.dumps(raw),"D","ideas")


@scenario
async def test_recorded_partial(f):
    import os
    from pathlib import Path
    run = "replay-relations"
    path = Path(__file__).resolve().parents[3] / "evaluation/private" / run / "calls.json"
    if not path.exists():
        pytest.skip("Private trace unavailable")
    calls = json.loads(path.read_text(encoding="utf-8-sig"))
    successful = {c["step"]:c["output"]["choices"][0]["message"] for c in calls if c["status"] == 200}
    import httpx
    from studio.retry_policy import DOCUMENT_RETRY
    limited = [c for c in calls if c["status"] == 429]
    assert len(limited) == 7
    for call in limited:
        response = httpx.Response(429, json=call["output"], request=httpx.Request("POST","https://fixture.invalid"))
        with pytest.raises(httpx.HTTPStatusError) as error:
            response.raise_for_status()
        assert DOCUMENT_RETRY.classify(error.value).retry_after == "61"
    stages = ["planner","generate/model","generate/repair"]
    original = json.loads(successful["generate/model"]["content"])
    with Script(*(successful[k] for k in stages)) as script:
        script.patch.setenv("STUDIO_STREAM_DRAFTS","1")
        result = await f.submit("人工智能",routing="auto")
        assert result["context"]["normalization"] == "new_subject"
        assert await run_once(f.sessions,f.worker)
    assert len(script.bodies) == 3
    repair = json.loads(script.bodies[-1]["messages"][1]["content"])
    assert len(repair["errors"]) == 4 and all(len(e) >= 2 for e in repair["errors"])
    state = await f.state()
    task = state["tasks"][0]
    assert task["status"] == "REVIEW" and state["knowledge_revision"] == 0
    assert "4 条关系" in task["activity"][-1]["notice"]
    ops = task["operations"]
    assert len(ops) == 3 and all(o["kind"] == "CREATE_CONCEPT" for o in ops)
    assert {o["label"]:o["definition"] for o in ops} == {c["label"]:c["definition"] for c in original["concepts"]}
    u, b = f.finalize(task)
    assert (await f.client.post(u,json=b)).status_code == 200
    async with f.sessions() as db:
        assert not await rows(db,"SELECT id FROM v1_relation WHERE graph_id=:g",g=f.graph)
    if report := os.getenv("STUDIO_CONVERSATION_REPORT"):
        out = Path(report)
        out.mkdir(parents=True, exist_ok=True)
        (out/"relation_replay.json").write_text(json.dumps(dict(run=run, recorded=[(c["step"],c["status"]) for c in calls],
            replayed=stages, errors=repair["errors"], notice=task["activity"][-1]["notice"], operations=ops,
            formal_relations_after_test_review=0), ensure_ascii=False, indent=2))


@scenario
async def test_mixed_correction_preserves_safe_edges(f):
    await f.submit("脑暴：乐器",routing="auto")
    proposal = dict(concepts=[dict(label=x) for x in ["吉他","乐器","弦","琴身"]],relations=[
        dict(source="吉他",target="乐器",label="IS_A",category="IS_A"),
        dict(source="吉他",target="弦",label="HAS_PART",category="HAS_PART"),
        dict(source="吉他",target="琴身",label="包含",category="HAS_PART")])
    fixed = [dict(proposal["relations"][0],label="是一种"),dict(proposal["relations"][1],target="琴身")]
    with Script(READY, reply(**proposal), reply(relations=fixed)):
        assert await run_once(f.sessions,f.worker)
    task = (await f.state())["tasks"][0]
    assert "1 条关系" in task["activity"][-1]["notice"]
    assert [o["label"] for o in task["operations"] if o["kind"]=="CREATE_RELATION"] == ["是一种","包含"]


@pytest.mark.parametrize("scope", [
    dict(kind="edge"), dict(source="chunk"), dict(source="shared"), dict(source="graph"),
    dict(counts={"relations": 2}), dict(action="UPDATE"), dict(copy_edges=True)])
def test_isolation_does_not_relax_explicit_contract(scope):
    raw = json.dumps(draft())
    with pytest.raises(quality.RelationError) as exc:
        generation.parse(raw, "D", "ideas")
    repair = generation.correction(raw, exc.value, "D", "ideas")
    contract = dict(kind="open", action="CREATE", source="proposal", counts={}) | scope
    with pytest.raises(ValueError, match="endpoint pair"):
        changed = draft()["relations"]
        changed[0]["target"] = "other"
        generation.parse_candidate(json.dumps(dict(relations=changed)), "D", "ideas", None, repair,
                                   view={"context":{"scope":contract}}, findings=[])


def test_transitive_reverse_is_not_inferred_from_proposed_edges():
    concepts = [dict(label="Instrument"), dict(label="Horn", definition="A type of Instrument."),
                dict(label="Flugelhorn", definition="A type of Horn.")]
    edge = dict(source="Instrument",target="Flugelhorn",label="is a type of",category="IS_A")
    with pytest.raises(quality.RelationError):
        quality.check_model(dict(concepts=concepts,relations=[edge]))
    quality.check_model(dict(concepts=concepts,relations=[dict(edge, source="Flugelhorn",target="Instrument")]))
    concepts[1]["definition"] = "Not a type of Instrument."
    quality.check_model(dict(concepts=concepts,relations=[edge]))
