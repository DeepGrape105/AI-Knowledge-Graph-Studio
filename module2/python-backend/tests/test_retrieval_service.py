from uuid import uuid4

import pytest

from studio.db import execute, one
from studio.retrieval import neighbors, retrieve, StepFailed
from studio.worker import run_once
from test_draft_outcomes import Script, reply
from test_step_execution import attach
from test_studio import scenario


@scenario
async def test_quantity_requires_matching_fact_and_source(f):
    source = "晴天，甲泵输送5升清水。巡检暗号是紫杉。"
    await attach(f, source)
    fact = dict(description="晴天，甲泵输送5升清水。", conditions=["晴天"], quantities=["5升"], quotes=[source],
                participants=[dict(mention=s, role=r, concept=s) for s, r in (("甲泵","ACTOR"),("清水","TARGET"))])
    with Script(reply(concepts=[dict(label=s, quotes=[source]) for s in ("甲泵","清水")], assertions=[fact])):
        assert await run_once(f.sessions, f.worker)
    url, body = f.finalize((await f.state())["tasks"][0])
    assert (await f.client.post(url, json=body)).status_code == 200
    for question in ("甲泵输送多少升清水", "晴天输送了多少升清水？"):
        answer = (await f.submit(question))["answer"]
        assert "5升" in answer and "来源" in answer and "个概念" not in answer
    for question in ("雨天甲泵输送多少升清水？", "甲泵输送多少毫升清水？", "甲泵输送多少升汽油？",
                     "甲泵产地是什么？", "清水输送多少升甲泵？"):
        assert (await f.submit(question))["actions"][0]["outcome"] == "INSUFFICIENT_EVIDENCE"
    assert "1 条断言" in (await f.submit("图谱有多少断言？"))["answer"]
    assert "1 条断言" in (await f.submit("图谱有多少断言"))["answer"]


@scenario
async def test_identity_and_graph_boundary(f):
    async with f.sessions.begin() as db:
        rev = await one(db, "SELECT knowledge_revision FROM v1_graph WHERE id=:g", g=f.graph)
        run = dict(graph_id=f.graph, owner_user_id=f.owner, base_knowledge_revision=rev["knowledge_revision"])
        for label in ("光伏", "太阳电池"):
            cid = uuid4()
            await execute(db,"INSERT INTO v1_concept(id,graph_id,label) VALUES (:i,:g,:l)",i=cid,g=f.graph,l=label)
            await execute(db, """INSERT INTO v1_concept_alias(id,graph_id,concept_id,alias,normalized_alias,confirmed)
                                  VALUES (:i,:g,:c,'光电','光电',true)""",i=uuid4(),g=f.graph,c=cid)
        hits = (await retrieve(db,run,"光电"))["concepts"]
        assert len(hits)==2 and all(h["identity"]=="ambiguous" for h in hits)
        assert await neighbors(db, run, [uuid4()]) == []
        for wrong in (dict(owner_user_id=uuid4()),dict(base_knowledge_revision=-1)):
            with pytest.raises(StepFailed):
                await neighbors(db, {**run,**wrong}, [cid])
        await execute(db,"UPDATE v1_concept SET deleted_at=now() WHERE id=:i",i=cid)
        hits = (await retrieve(db,run,"光电"))["concepts"]
        assert len(hits)==1 and hits[0]["identity"]=="unique" and hits[0]["channel"]=="alias"

def test_purged_evidence_is_never_quoted():
    from studio.retrieval import visible_bindings
    source = uuid4()
    for value in (source, str(source)):
        rows = [dict(evidenceId=str(uuid4()), sourceId=value, excerpt="原文", locator="1",
                     participantRelationId=None, relationType=kind) for kind in ("MENTION", "CONTRADICTION")]
        assert visible_bindings(rows, {str(source)}) == []
        assert visible_bindings(rows, {source}) == []
        hits = visible_bindings(rows, set())
        assert hits[0]["relationType"] == "CONTRADICTION" and not hits[0]["can_cite"]
