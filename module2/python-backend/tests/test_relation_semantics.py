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
async def test_unsupported_second_fix_never_publishes(f):
    await f.submit("脑暴：分类",routing="auto")
    with Script(READY,reply(**draft()),reply(relations=draft()["relations"])) as calls:
        assert await run_once(f.sessions,f.worker)
    item=(await f.state())["tasks"][0]
    assert len(calls.bodies)==3 and item["status"]=="FAILED" and not item.get("operations")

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
