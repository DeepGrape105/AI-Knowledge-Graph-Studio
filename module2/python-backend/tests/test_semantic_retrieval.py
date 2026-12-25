import json
from uuid import UUID,uuid4
from unittest.mock import patch

import pytest

from studio import hybrid, local_bge, retrieval, semantic_index as idx
from studio.db import execute, one, rows
from studio.step_executor import StepFailed
from studio.worker import run_once
from test_draft_outcomes import Script,reply
from test_step_execution import attach
from test_studio import scenario


@scenario
async def test_index_fencing_recovery_and_staleness(f):
    cid=uuid4()
    async with f.sessions.begin() as db:
        await execute(db,"INSERT INTO v1_concept(id,graph_id,label) VALUES(:i,:g,'测试设备')",i=cid,g=f.graph)
    async def change(sql):
        async with f.sessions.begin() as db:
            await execute(db,sql,i=cid)

    vector=[[1.0]+[0.0]*511]
    await idx.reconcile(f.sessions,f.graph)
    first=await idx.claim(f.sessions,f.graph)
    assert first and not await idx.claim(f.sessions,f.graph)
    await change("UPDATE studio_semantic_index SET retry_at=now()-interval '1 minute' WHERE object_id=:i")
    second=await idx.claim(f.sessions,f.graph)
    assert await idx.complete(f.sessions,first,vector)==0
    await change("UPDATE v1_concept SET definition='新说明',entity_version=entity_version+1 WHERE id=:i")
    assert await idx.complete(f.sessions,second,vector)==0
    await idx.reconcile(f.sessions,f.graph)
    third=await idx.claim(f.sessions,f.graph)
    assert "新说明" in third[0]["body"]
    assert await idx.complete(f.sessions,third,vector)==1
    assert await idx.complete(f.sessions,third,vector)==0
    await idx.reconcile(f.sessions,f.graph)
    assert not await idx.claim(f.sessions,f.graph)
    async with f.sessions() as db:
        pgvector=(await one(db,"SELECT to_regtype('vector') IS NOT NULL AS ok"))["ok"]
        hits=await hybrid.dense(db,f.graph,vector[0],{})
        assert (cid in hits["concept"])==pgvector
        assert not await hybrid.dense(db,uuid4(),vector[0],{})
    with patch.object(local_bge,"MODEL","new-test-profile"):
        await idx.reconcile(f.sessions,f.graph)
        assert await idx.claim(f.sessions,f.graph)
        async with f.sessions() as db:
            assert not await hybrid.dense(db,f.graph,vector[0],{})
    await change("UPDATE v1_concept SET deleted_at=now() WHERE id=:i")
    async with f.sessions() as db:
        assert not await hybrid.dense(db,f.graph,vector[0],{})
    await idx.reconcile(f.sessions,f.graph)
    await change("UPDATE v1_concept SET deleted_at=NULL WHERE id=:i")
    await idx.reconcile(f.sessions,f.graph)
    assert await idx.claim(f.sessions,f.graph)


@scenario
async def test_authorized_documents_and_worker_observation(f):
    text="资料。" * 80 + "海洋温差驱动海水淡化。设备 X-910。"
    doc=await attach(f,text)
    assert await run_once(f.sessions,f.worker)
    async with f.sessions() as db:
        chunk=await one(db,"""SELECT c.id FROM v1_document_chunk c JOIN studio_attachment a
            ON a.document_id=c.document_id WHERE a.message_id=:m""",m=doc["message_id"])
        rev=await one(db,"SELECT knowledge_revision FROM v1_graph WHERE id=:g",g=f.graph)
    def scope(task):
        return dict(graph_id=f.graph,owner_user_id=f.owner,chat_id=f.chat,task_id=UUID(task["task_id"]),
                    revision=1,base_knowledge_revision=rev["knowledge_revision"])
    private=await f.submit("脑暴：海洋")
    async with f.sessions() as db:
        assert not await hybrid.window(db,scope(private),chunk["id"])
        assert (await hybrid.window(db,scope(doc),chunk["id"]))[0]["scope"]=="attachment"
    assert await run_once(f.sessions,f.worker)
    invalid=await f.client.post(f.url+"/messages",json=dict(request_id=str(uuid4()),content="脑暴：海洋",
                                                            shared_attachment_ids=[str(uuid4())]))
    assert invalid.status_code==422
    shared=await f.submit("脑暴：海水淡化",shared_attachment_ids=[doc["message_id"]])
    async with f.sessions() as db:
        allowed=await hybrid.documents(db,scope(shared))
        scores={chunk["id"]:(1,.9)}
        assert not await hybrid.chunks(db,allowed,["x-91"],scores,"D","x-91")
        exact=await hybrid.chunks(db,allowed,["x-910"],scores,"D","x-910")
        assert exact[0]["reason"]=="exact_token" and "X-910" in exact[0]["preview"]
        hit=await hybrid.window(db,scope(shared),chunk["id"],2)
        assert hit[0]["scope"]=="shared" and not hit[0]["can_cite"] and hit[0]["preview"]==text[2:]
        assert not await hybrid.window(db,{**scope(shared),"chat_id":uuid4()},chunk["id"])
    call={"id":"window","type":"function","function":{"name":"read_document",
          "arguments":json.dumps(dict(chunk_id=str(chunk["id"])))}}
    with Script({"tool_calls":[call]},{"content":"ready"},reply(concepts=[dict(label="淡水")])) as script:
        assert await run_once(f.sessions,f.worker)
    assert "海洋温差驱动海水淡化" in script.bodies[0]["messages"][1]["content"]
    assert text in script.bodies[1]["messages"][-1]["content"]
    async with f.sessions.begin() as db:
        obs=await rows(db,"SELECT output FROM studio_tool_observation WHERE run_id=:r",r=shared["run_id"])
        assert obs and text not in str(obs)
        await execute(db,"DELETE FROM studio_document_grant WHERE task_id=:task",task=shared["task_id"])
        with pytest.raises(StepFailed):
            await hybrid.verify(db,scope(shared),hit)


@scenario
async def test_no_model_call_inside_qa_and_local_failure_fallback(f):
    async with f.sessions.begin() as db:
        await execute(db,"INSERT INTO v1_concept(id,graph_id,label,definition) VALUES(:i,:g,'灯塔','指引航向')",
                      i=uuid4(),g=f.graph)
        rev=await one(db,"SELECT knowledge_revision FROM v1_graph WHERE id=:g",g=f.graph)
    run=dict(graph_id=f.graph,owner_user_id=f.owner,base_knowledge_revision=rev["knowledge_revision"])
    with patch.object(local_bge,"profile",return_value="offline"),patch.object(local_bge,"encode",side_effect=OSError) as m:
        assert "指引航向" in (await f.submit("灯塔是什么？"))["answer"]
        assert not m.called
        assert (await retrieval.subgraph(f.sessions,run,"灯塔",None))["concepts"][0]["label"]=="灯塔"
        assert m.call_count==1
