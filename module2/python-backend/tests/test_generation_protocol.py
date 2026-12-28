import json
from unittest.mock import patch

import pytest

from studio import generation as gen
from studio.agent import Agent
from studio.chunk_runtime import extraction_inputs
from studio.provider import Provider, Budget
from studio.worker import run_once
from test_draft_outcomes import Script, READY, GOOD, reply
from test_studio import scenario
from test_step_execution import attach
from test_workflow_replay import expire
from studio.step_executor import LeaseLost, StepExecutor

CONTEXT = dict(intent="BRAINSTORM",instructions=["仅生成海风"],subgraph={})
DOC = dict(content="盐溶于水。",start_offset=0,document_id="doc",id="src",original_filename="test",
           document_sha256="doc",content_sha256="src",section_path="",page_start=1,end_offset=5)


def test_topic_depth_guidance_excludes_documents_and_restricted_sources(monkeypatch):
    monkeypatch.setenv("STUDIO_FAST_BRAINSTORM", "1")
    context = dict(CONTEXT, instructions=["脑暴：光伏发电"], task={"action": "CREATE_TASK"})
    def system(ctx, chunk=None):
        return gen.render(ctx, [], chunk, "D")[0]["content"]
    assert "non-topic nodes" in system(context)
    assert "non-topic nodes" not in system(context, DOC)
    assert "non-topic nodes" not in system(dict(context, scope={"kind": "open", "source": "graph"}))
    monkeypatch.setenv("STUDIO_FAST_BRAINSTORM", "0")
    assert "non-topic nodes" not in system(context)


def test_forms_and_configuration(monkeypatch):
    monkeypatch.setenv("STUDIO_GENERATION_VARIANT","C")
    assert gen.variant()=="C"
    monkeypatch.setenv("STUDIO_MODEL_URL","https://fixture.invalid")
    monkeypatch.setenv("STUDIO_MODEL_NAME","fixture")
    agent=Agent(None,dict(instructions=["抽取"],base_knowledge_revision=1),Provider(None,Budget()),None,None,None,None)
    hashes=[]
    for mode in "ABCD":
        agent.protocol=mode
        hashes.append(extraction_inputs(agent,CONTEXT,[DOC])[0][0][0].input_hash)
    assert len(set(hashes))==4
    assert gen.profile(CONTEXT,False)=="ideas"
    assert gen.profile({**CONTEXT,"instructions":["补充过程断言"]},False)=="process"
    form=gen.schema("D","ideas").model_json_schema()
    assert not {"assertions","outcome"} & form["properties"].keys()
    assert "quotes" not in str(form)
    assert "target_id" not in str(gen.schema("D","document").model_json_schema())
    assert "target_id" in str(gen.schema("D","process").model_json_schema())
    assert gen.render(CONTEXT,[],None,"C")==gen.render(CONTEXT,[],None,"D")
    assert "intent" in CONTEXT
    assert "BRAINSTORM" not in gen.encode(gen.render(CONTEXT,[],None,"D"))


@pytest.mark.parametrize("status",["NO_CHANGE","INSUFFICIENT_EVIDENCE","NEED_CLARIFICATION"])
def test_stops(status):
    data=dict(stop=status,message="需要指定海域")
    assert gen.parse(gen.encode(data),"D","ideas")["outcome"]==status
    for bad in (dict(stop=status),dict(**data,concepts=[dict(label="x")]),{},dict(outcome="BRAINSTORM")):
        with pytest.raises(ValueError):
            gen.parse(gen.encode(bad),"D","ideas")


def test_normalize_only_unambiguous_candidate():
    data=dict(concepts=[dict(label="海风")])
    for value in (data,dict(**data,outcome="BRAINSTORM"),dict(**data,outcome="CANDIDATES")):
        assert gen.parse(gen.encode(value),"D","ideas")["concepts"][0]["label"]=="海风"
    for value in (dict(**data,outcome="invented"),dict(**data,outcome=None),
                  dict(**data,outcome="NO_CHANGE"),dict(**data,assertions=[{"action":"DELETE"}])):
        with pytest.raises(ValueError):
            gen.parse(gen.encode(value),"D","ideas")


def repair_for(data,kind="ideas",doc=None):
    raw=gen.encode(data)
    with pytest.raises(ValueError) as error:
        gen.parse(raw,"D",kind,doc)
    return gen.correction(raw,error.value,"D",kind)


def test_local_scope_and_complete_revalidation():
    edge=dict(label="吹向",source="海风",target="陆",category="RELATED_TO")
    proposal=dict(concepts=[dict(label="海风",definition="do not transmit"),dict(label="陆地")],relations=[edge])
    fix=repair_for(proposal)
    assert fix["path"]==["relations",0]
    messages=gen.render(CONTEXT,[],None,"D",fix)
    assert "do not transmit" not in str(messages)
    assert "陆地" in str(messages)
    good=gen.encode({**edge,"target":"陆地"})
    graph=gen.parse(good,"D","ideas",repair=fix)
    assert graph["relations"][0]["target"]==1
    assert graph["concepts"][0]["definition"]=="do not transmit"
    for bad in (proposal,edge,dict(edge,target="海风"),dict(edge,target="陆地",label="改变语义")):
        with pytest.raises(ValueError):
            gen.parse(gen.encode(bad),"D","ideas",repair=fix)
    assert repair_for(dict(assertions=[dict(action="UPDATE",target_id="bad")]),"process") is None


def test_quote_patch_cannot_touch_items_or_invent_citations():
    fix=repair_for(dict(concepts=[dict(label=s,quotes=[s]) for s in ("盐","水")]),"document",DOC)
    assert len(fix["quotes_only"])==2
    for values in (["盐溶于水。"],["盐溶于水。","错误"]):
        with pytest.raises(ValueError):
            gen.parse(gen.encode(dict(replacements=values)),"D","document",DOC,fix)
    assert len(gen.parse(gen.encode(dict(replacements=[DOC["content"]]*2)),"D","document",DOC,fix)["concepts"])==2


def test_no_fabricated_source_or_quantity_change():
    fix=repair_for(dict(concepts=[dict(label="海风",quotes=["无来源"])]))
    assert fix["path"]==["concepts",0]
    with pytest.raises(ValueError):
        gen.parse('{"label":"海风","quotes":["无来源"]}',"D","ideas",repair=fix)
    fact=dict(description="甲泵输送5升水",conditions=["晴天"],quantities=["5升"],
              participants=[dict(role="ACTOR",mention="甲泵"),dict(role="TARGET",mention="水")])
    fix=repair_for(dict(assertions=[fact]),"process")
    assert fix["path"]==["assertions",0]
    with pytest.raises(ValueError):
        gen.parse(gen.encode({**fact,"conditions":[]}),"D","process",repair=fix)
    fixed=gen.encode({**fact,"description":"晴天甲泵输送5升水"})
    assert gen.parse(fixed,"D","process",repair=fix)["assertions"]


@scenario
async def test_one_shared_repair_after_tool(f):
    task=await f.submit("湿地")
    assert await run_once(f.sessions,f.worker)
    await f.submit("补充当前选中的任务，核对历史",task_id=task["task_id"])
    def call(resource):
        return {"tool_calls":[{"id":"t","function":dict(name="read_task_context",
                arguments=gen.encode(dict(scope="task",revision=1,resource=resource)))}]}
    with Script(call("feedback"),call("instruction"),READY,reply(concepts=[]),GOOD) as script:
        assert await run_once(f.sessions,f.worker)
    assert len(script.bodies)==4 and (await f.state())["tasks"][0]["status"]=="FAILED"


@scenario
async def test_quote_only_repair_replays_committed_result(f):
    task=await attach(f,DOC["content"])
    original=StepExecutor.complete
    lost=[]
    async def interrupt(self,*args,**kwargs):
        state=await original(self,*args,**kwargs)
        if state["step_key"].startswith("document.repair/") and state["status"]=="SUCCEEDED":
            lost.append(True)
            raise LeaseLost
        return state
    with Script(reply(concepts=[dict(label="盐",quotes=["盐"])]),reply(replacements=["盐溶于水。"])) as script:
        with patch.object(StepExecutor,"complete",interrupt):
            assert await run_once(f.sessions,f.worker)
        assert lost==[True]
        await expire(f,task["run_id"])
        assert await run_once(f.sessions,f.worker)
    assert len(script.bodies)==2
    assert "replacements" in script.bodies[-1]["messages"][0]["content"]
    row=(await f.state())["tasks"][0]
    assert row["status"]=="REVIEW" and row["operations"][0]["evidence"][0]["quote"]==DOC["content"]
    url,body=f.finalize(row)
    assert (await f.client.post(url,json=body)).status_code==200
