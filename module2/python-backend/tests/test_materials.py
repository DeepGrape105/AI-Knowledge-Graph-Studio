import os
import time
import jwt
from uuid import uuid4
from studio.retention import sweep

from studio.db import execute
from studio.worker import run_once
from test_draft_outcomes import Script, READY, reply
from test_step_execution import attach
from test_studio import scenario

TEXT = "操作卡要求设备停机后自动断电，应急电话 010-12345678。"
REQUEST = "仅按共享资料返回一个概念，定义包含应急电话"
ANSWER = reply(concepts=[dict(label="操作卡",definition="设备停机后断电，应急电话 010-12345678。")])


@scenario
async def test_materials(f):
    source = f.url
    doc = await attach(f,TEXT)
    catalog = f.base.removesuffix("/chats")+"/shared-materials"
    assert (await f.client.get(catalog)).json()==[]
    assert await run_once(f.sessions,f.worker)
    item, = (await f.client.get(catalog)).json()
    assert item["message_id"]==doc["message_id"] and item["title"]=="Test chat"
    assert TEXT not in str(item)
    other = str(uuid4())
    assert (await f.client.get(catalog.replace(str(f.graph),other))).status_code==404
    f.chat = uuid4()
    f.url = f"{f.base}/{f.chat}"
    assert (await f.client.post(f.base,json=dict(id=str(f.chat),title="目标"))).status_code==200
    selection = [item["message_id"]]
    for content,ids in [("图谱有多少概念？",selection),(REQUEST,selection*9)]:
        assert (await f.client.post(f.url+"/messages",json=dict(content=content,request_id=str(uuid4()),
                                                                shared_attachment_ids=ids))).status_code==422
    await f.submit(REQUEST,shared_attachment_ids=selection)
    with Script(READY,ANSWER):
        assert await run_once(f.sessions,f.worker)
    task = (await f.state())["tasks"][0]
    assert task["status"]=="REVIEW",task
    path = "/changesets/"+task["change_set_id"]+"/references"
    assert (await f.client.get(source+path)).status_code==404
    token = jwt.encode(dict(sub=str(uuid4()),exp=time.time()+120),os.environ["JWT_SECRET"],algorithm="HS256")
    for endpoint in (catalog,f.url+path):
        assert (await f.client.get(endpoint,headers={"Authorization":"Bearer "+token})).status_code==404
    async with f.sessions.begin() as db:
        await execute(db,"""INSERT INTO v1_graph(id,owner_user_id,creation_request_id,title,box_state)
            VALUES (:id,:owner,:id,'Same user','DRAFT')""",id=other,owner=f.owner)
    assert (await f.client.get(catalog.replace(str(f.graph),other))).json()==[]
    other_base = f.base.replace(str(f.graph),other)
    chat = str(uuid4())
    assert (await f.client.post(other_base,json=dict(id=chat,title="跨图"))).status_code==200
    assert (await f.client.post(other_base+"/"+chat+"/messages",json=dict(content=REQUEST,
        request_id=str(uuid4()),shared_attachment_ids=selection))).status_code==422
    async def read():
        result = await f.client.get(f.url+path)
        assert result.status_code==200 and result.headers["cache-control"]=="no-store"
        return result.json()
    data = await read()
    assert data["windows"] and data["windows"][0]["preview"]==TEXT,data
    assert not data["windows"][0]["can_cite"] and data["windows"][0]["title"]==item["title"]
    assert any(h["field"]=="definition" for h in data["hints"]), data
    assert not task["operations"][0].get("evidence")
    for change in ["UPDATE studio_document_grant SET document_sha256=repeat('0',64) WHERE source_message_id=:id",
                   "UPDATE studio_attachment SET purged_at=now(),document_id=NULL WHERE message_id=:id",
                   "DELETE FROM studio_document_grant WHERE source_message_id=:id"]:
        async with f.sessions.begin() as db:
            await execute(db,change,id=doc["message_id"])
        missing = await read()
        assert missing["unavailable"] and not missing["windows"] and TEXT not in str(missing)
        async with f.sessions.begin() as db:
            await execute(db,"UPDATE studio_document_grant SET document_sha256=:sha WHERE source_message_id=:id",
                          id=doc["message_id"],sha=item["sha256"])


@scenario
async def test_retention_with_shared_review(f):
    doc = await attach(f,TEXT)
    assert await run_once(f.sessions,f.worker)
    original = (await f.state())["tasks"][0]
    url,body = f.finalize(original,decisions={op["id"]:"REJECTED" for op in original["operations"]})
    assert (await f.client.post(url,json=body)).status_code==200
    await f.submit(REQUEST,shared_attachment_ids=[doc["message_id"]])
    with Script(READY,ANSWER):
        assert await run_once(f.sessions,f.worker)
    task = (await f.state())["tasks"][0]
    endpoint = f.url+"/changesets/"+task["change_set_id"]+"/references"
    assert (await f.client.get(endpoint)).json()["windows"]
    async with f.sessions.begin() as db:
        await execute(db,"UPDATE v1_document_import SET created_at=now()-interval '10 days' WHERE graph_id=:g",g=f.graph)
    assert await sweep(f.sessions,7)>=1
    result = (await f.client.get(endpoint)).json()
    assert result["unavailable"] and not result["windows"]
    assert (await f.client.get(f.base.removesuffix("/chats")+"/shared-materials")).json()==[]
    assert (await f.client.post(f.url+"/messages",json=dict(content=REQUEST,request_id=str(uuid4()),
                  shared_attachment_ids=[doc["message_id"]]))).status_code==422


def test_warning_binding_by_content_and_direction():
    from studio.materials import warnings
    checks = [dict(field=["relations",0],status="UNKNOWN",basis="relation semantics need review"),
              dict(field=["assertions",0,"participants",0,"role"],status="UNKNOWN",basis="check role")]
    graph = dict(_checks=checks,concepts=[dict(label="甲"),dict(label="乙")],
                 relations=[dict(label="连接",source=0,target=1,category="OTHER")],
                 assertions=[dict(description="甲连接乙",participants=[dict(role="ACTOR",mention="甲")])])
    ops = [dict(id="b",kind="CREATE_CONCEPT",label="乙"),dict(id="a",kind="CREATE_CONCEPT",label="甲"),
           dict(id="r",kind="CREATE_RELATION",label="连接",category="OTHER",source="a",target="b"),
           dict(id="s",kind="CREATE_ASSERTION",label="甲连接乙",**graph["assertions"][0])]
    assert [h["operation"] for h in warnings(graph,ops)]==["r","s"]
    ops[2].update(source="b",target="a")
    assert not warnings(graph,[*ops,dict(ops[3],id="dup")])
