"""Task 11-02. Planner protocol fixtures and actual PostgreSQL dispatch."""
import json
from uuid import uuid4
from copy import deepcopy
import pytest
from test_studio import scenario
from test_draft_outcomes import Script, reply, READY
from studio.db import rows
from studio.worker import run_once, claim, finish
from studio.patches import merge, edit_snapshot
from studio.relation_quality import assess
from studio.db import Problem
from studio.answers import describe

CASES = [
 [
  "可以再深入一点吗？",
  "IMPROVE",
  "current",
  "add"
 ],
 [
  "帮我构建的这版有哪些概念？",
  "QUESTION",
  "current",
  "lookup"
 ],
 [
  "继续完善卷积神经网络",
  "IMPROVE",
  "other",
  "add"
 ],
 [
  "别修改图谱，只解释一下这个概念",
  "QUESTION",
  "current",
  "explain"
 ],
 [
  "先不管这个，我们研究计算机网络",
  "CREATE_TASK",
  "new",
  "add"
 ],
 [
  "别再扩展光能，解释一下就好",
  "QUESTION",
  "current",
  "explain"
 ],
 [
  "只解释，不用再深入光能",
  "QUESTION",
  "current",
  "explain"
 ],
 [
  "把刚才解释的反向传播加进去。",
  "IMPROVE",
  "current",
  "add"
 ],
 [
  "把前面讲的两个概念都加入图谱。",
  "IMPROVE",
  "current",
  "add"
 ],
 [
  "结合上一版候选和刚才的回答继续完善。",
  "IMPROVE",
  "current",
  "add"
 ],
 [
  "为什么这两个概念有关联？",
  "QUESTION",
  "current",
  "explain"
 ],
 [
  "当前候选有哪些断言？",
  "QUESTION",
  "current",
  "lookup"
 ],
 [
  "哪些关系缺少证据？",
  "QUESTION",
  "current",
  "lookup"
 ],
 [
  "什么是最大功率点跟踪？",
  "QUESTION",
  "current",
  "general"
 ],
 [
  "只解释这个概念，不要修改图谱。",
  "QUESTION",
  "current",
  "explain"
 ],
 [
  "继续完善海洋生态",
  "IMPROVE",
  "other",
  "add"
 ],
 [
  "另起一个话题，研究宋代瓷器",
  "CREATE_TASK",
  "new",
  "add"
 ],
 [
  "发散潮汐能",
  "IMPROVE",
  "current",
  "expand"
 ]
]


def planned(text, kind, selection, strategy, **kwargs):
    action = dict(content=text,kind=kind,semantics=dict(strategy=strategy,**kwargs))
    if kind=="IMPROVE":
        action["target"] = (dict(kind="selected_task") if selection=="current" else
                           dict(kind="named_task",name="脑暴："+("海洋生态" if "海洋" in text else "卷积神经网络")))
    return reply(actions=[action])


async def create(f,name):
    t = await f.submit("脑暴："+name,routing="auto")
    assert await run_once(f.sessions,f.worker)
    return t["task_id"]


async def ask_error(f,text,**kwargs):
    return await f.client.post(f.url+"/messages",json=dict(content=text,request_id=str(uuid4()),routing="auto",**kwargs))


@scenario
async def test_planner_boundary(f):
    ids = [await create(f,"光伏发电"), (await f.submit(LONG,routing="auto"))["task_id"]]
    assert await run_once(f.sessions,f.worker)
    ids.append(await create(f,"海洋生态"))
    log=[]
    for i,(text,kind,selected,strategy) in enumerate(CASES[:-1]):
        expected = ids[2 if "海洋" in text else 1] if selected=="other" else ids[0] if selected=="current" else "new"
        answers = [planned(text,kind,selected,strategy)]
        if strategy in ("explain","general"):
            answers.append({"content":"概念解释"})
        before = await f.state()
        with Script(*answers) as calls:
            result = await f.submit(text,routing="auto",task_id=ids[0])
            assert len(calls.bodies)==len(answers)
            assert result["context"]["source"]=="planner"
            assert json.loads(calls.bodies[0]["messages"][1]["content"])["user_message"]==text
        assert result["actions"][0]["kind"]==kind
        if kind=="QUESTION":
            assert "task_id" not in result
            assert (await f.state())["tasks"]==before["tasks"]
        else:
            if selected=="other":
                assert result["task_id"] == ids[2 if '海洋' in text else 1]
            elif selected=="current":
                assert result["task_id"]==ids[0]
            else:
                assert result["task_id"] not in ids
            assert await run_once(f.sessions,f.worker)
        after=await f.state()
        def snapshot(tasks):
            return {t["id"]:t.get("operations") or [] for t in tasks}
        previous,current=snapshot(before["tasks"]),snapshot(after["tasks"])
        prior=previous.get(result.get("task_id"),[])
        next_ops=current.get(result.get("task_id"),[])
        def versions(state):
            return {t["id"]:(t["revision"],t["status"],t.get("operations")) for t in state["tasks"]}
        old_state,new_state=versions(before),versions(after)
        changed=sorted(k for k in set(old_state)|set(new_state) if old_state.get(k)!=new_state.get(k))
        assert changed == ([] if kind=="QUESTION" else [result["task_id"]])
        assert set(changed)<={result.get("task_id")}
        assert after["knowledge_revision"]==before["knowledge_revision"]
        d=result["context"]
        log.append(dict(text=text,source="controlled_planner",expected_target=expected,
             expected_intent=kind,planned_target=d["topic_id"] or "new",scheduled_target=result.get("task_id"),
             created_tasks=sorted(set(current)-set(previous)),actually_modified=changed,raw_target=d.get("requested_target"),planner=d["planner"],intent=result["actions"][0]["kind"],
             target=d["topic_id"],scheduled=result.get("task_id"),references=d["references"],messages=d["messages"],
             planner_and_answer_calls=len(calls.bodies),worker="offline",research_rounds=0,
             tokens=None,paid_calls=0,provider_fixture=True,changed_tasks=changed,
             added=[o["label"] for o in next_ops if o not in prior],unauthorized_changes=[o["id"] for o in prior if o not in next_ops],
             formal_revision=after["knowledge_revision"]))
    import os
    from pathlib import Path
    if report:=os.getenv("STUDIO_CONVERSATION_REPORT"):
        out=Path(report)
        out.mkdir(parents=True,exist_ok=True)
        (out/"planner.json").write_text(json.dumps(log,ensure_ascii=False,indent=2),encoding="utf8")
    with Script(planned("扩展","IMPROVE","current","expand")):
        r=await ask_error(f,"别再扩展光能，解释一下就好",task_id=ids[0])
        assert r.status_code==422


@scenario
async def test_references_history_and_edits(f):
    tid = await create(f,"潮汐能")
    def ref(task,i=0):
        return dict(id=task["operations"][i]["id"],kind="candidate",version=task["revision"],task_id=tid)
    first=(await f.state())["tasks"][0]
    node=ref(first)
    msg=await f.submit("这版候选有多少个概念？",routing="auto",task_id=tid)
    assert msg["context"]["source"]=="explicit"
    second=await f.submit("解释这些节点",routing="auto",operation="explain",task_id=tid,references=[node])
    assert "answer" in second
    ids=[m["id"] for m in (await f.state())["messages"] if m["role"]=="assistant"]
    assert len(ids)==2
    await f.submit("这是新定义",routing="reference",task_id=tid,operation="define",references=[node])
    assert await run_once(f.sessions,f.worker)
    task=(await f.state())["tasks"][0]
    assert task["operations"][0]["definition"]=="这是新定义"
    assert task["operations"][1:]==first["operations"][1:]
    assert (await ask_error(f,"解释",task_id=tid,references=[node])).status_code==409
    assert (await ask_error(f,"解释",task_id=tid,message_ids=[str(uuid4())])).status_code==422
    assert (await ask_error(f,"解释",task_id=tid,references=[dict(node,kind="formal",task_id=None)])).status_code==409
    text="结合上一版候选和刚才的回答继续完善。"
    with Script(planned(text,"IMPROVE","current","add",previous_version=True)) as calls:
        r=await f.submit(text,routing="auto",task_id=tid,message_ids=ids)
        assert r["context"]["base_revision"]==1
        assert r["context"]["messages"]==ids
    assert await run_once(f.sessions,f.worker)
    assert (await f.state())["tasks"][0]["operations"][:len(first["operations"])]==first["operations"]
    async with f.sessions() as db:
        rev=await rows(db,"SELECT dependency_results FROM studio_task_revision WHERE task_id=:t AND number=3",t=tid)
    assert len(rev[0]["dependency_results"])==2


@scenario
async def test_stop_fence_and_concurrent_question(f):
    t=await f.submit("脑暴：机械传动",routing="auto")
    run=await claim(f.sessions,f.worker)
    assert str(run["id"])==t["run_id"]
    q=await f.submit("正式图谱有多少个概念？",routing="auto",task_id=t["task_id"])
    assert "answer" in q and (await f.state())["tasks"][0]["status"]=="WORKING"
    url=f.url+"/tasks/"+t["task_id"]+"/stop?revision=1&run_id="+t["run_id"]
    for _ in range(2):
        assert (await f.client.post(url)).status_code==200
    assert not await finish(f.sessions,run,operations=[{"kind":"CREATE_CONCEPT"}])
    assert (await f.state())["tasks"][0]["stopped"]
    assert (await ask_error(f,"继续完善",task_id=t["task_id"],expected_status="WORKING")).status_code==422
    await f.submit("继续完善",routing="auto",task_id=t["task_id"])
    assert await run_once(f.sessions,f.worker)


@pytest.mark.parametrize("n",[29,30,31,60,100])
def test_snapshot(n):
    old=[dict(kind="CREATE_CONCEPT",id=str(i),label="细胞"+str(i),definition="原定义") for i in range(n-3)]
    old += [dict(kind="BIND_CONCEPT",id="a",label="细胞膜",entity_id="entity",entity_version=3),
            dict(kind="CREATE_RELATION",id="b",source="a",target="0",category="PART_OF",label="构成"),
            dict(kind="CREATE_ASSERTION",id="c",label="陈述",participants=[dict(concept_operation="a",role="ACTOR",mention="膜")],
                 evidence=[dict(chunk_id="doc",chunk_sha256="hash",filename="研究.txt",quote="膜")])]
    frozen=deepcopy(old)
    for j in range(3):
        old=merge(old,[dict(kind="CREATE_CONCEPT",label="细胞0",id="ref",definition="非法"),
                       dict(kind="CREATE_CONCEPT",label="新"+str(j),id="n"+str(j),definition=""),
                       dict(kind="CREATE_RELATION",id="r"+str(j),label="关联",source="ref",target="n"+str(j))])
        assert old[:n]==frozen and old[-1]["source"]=="0"
    assert len(old)==n+6
    assert "研究.txt" in describe(dict(revision=1,status="PENDING",operations=old),"当前候选有哪些断言？")
    with pytest.raises(Problem):
        edit_snapshot(old,dict(strategy="delete",operation="0"))
    assert len(edit_snapshot(old,dict(strategy="delete",operation="b")))==len(old)-1


def test_capacity_and_relations():
    with pytest.raises(ValueError):
        merge([dict(id=str(i),kind="CREATE_CONCEPT",label=str(i)) for i in range(600)],
              [dict(id="new",kind="CREATE_CONCEPT",label="new")])
    for label,category,expected in [("由","IS_A","invalid"),("具有","IS_A","invalid"),
            ("存储","CAUSES","verify"),("是一种","IS_A","consistent"),("属于","IS_A","consistent"),
            ("包含","PART_OF","invalid"),("促进","RELATED_TO","consistent")]:
        assert assess(dict(label=label,category=category))[0]==expected

@scenario
async def test_document_snapshot_evidence_rebind(f):
    from test_step_execution import attach
    await attach(f,"叶绿体吸收光能。")
    phrase="叶绿体吸收光能"
    with Script(reply(concepts=[dict(label="叶绿体",quotes=[phrase])],relations=[])):
        assert await run_once(f.sessions,f.worker)
    first=(await f.state())["tasks"][0]
    tid=first["id"]
    assert first["status"]=="REVIEW"
    await f.submit("继续完善，加入原文中的光能",task_id=tid,routing="auto")
    with Script(reply(concepts=[dict(label="光能",quotes=[phrase])],relations=[])):
        assert await run_once(f.sessions,f.worker)
    next_task=(await f.state())["tasks"][0]
    assert next_task["status"]=="REVIEW" and len(next_task["operations"])==2
    first_op=first["operations"][0]
    kept=next_task["operations"][0]
    assert kept["evidence"][0].pop("observation_id") != first_op["evidence"][0].pop("observation_id")
    assert first_op==kept
    # Finalization validates the new observation and the original source.
    url,data=f.finalize(next_task)
    r=await f.client.post(url,json=data)
    assert r.status_code==200,r.text


@scenario
async def test_multiple_targets_and_research(f):
    t=await f.submit("脑暴：地球科学",routing="auto")
    with Script(READY,reply(concepts=[dict(label="板块"),dict(label="地幔")],relations=[])):
        assert await run_once(f.sessions,f.worker)
    task=(await f.state())["tasks"][0]
    refs=[dict(id=n["id"],kind="candidate",version=1,task_id=t["task_id"]) for n in task["operations"]]
    await f.submit("扩展节点",routing="reference",references=refs,operation="expand",task_id=t["task_id"])
    with Script(reply(concepts=[dict(label="俯冲带")],relations=[
        dict(source="板块",target="俯冲带",label="形成",category="RELATED_TO"),
        dict(source="俯冲带",target="地幔",label="延伸至",category="RELATED_TO")])) as script:
        assert await run_once(f.sessions,f.worker)
    assert len(script.bodies)==1
    second=(await f.state())["tasks"][0]
    assert second["status"]=="REVIEW" and len(second["operations"])==5
    text="请结合已有知识，补充火山"
    with Script(planned(text,"IMPROVE","current","add",research="required")):
        await f.submit(text,task_id=t["task_id"],routing="auto")
    with Script(READY,reply(concepts=[dict(label="火山")],relations=[])) as research:
        assert await run_once(f.sessions,f.worker)
    assert "tools" in research.bodies[0] and len(research.bodies)==2
    assert (await f.state())["tasks"][0]["operations"][:5]==second["operations"]


@scenario
async def test_finalize_while_planning(f):
    from unittest.mock import patch
    from studio.provider import Provider
    import httpx
    import os
    tid=await create(f,"森林生态")
    task=(await f.state())["tasks"][0]
    url,body=f.finalize(task)
    text="请继续完善"
    async def during_plan(*args):
        assert (await f.client.post(url,json=body)).status_code==200
        return httpx.Response(200,json={"choices":[{"message":planned(text,"IMPROVE","current","add")}],
                                       "usage":{"total_tokens":20}})
    with patch.dict(os.environ,STUDIO_MODEL_URL="https://fixture.invalid",STUDIO_MODEL_NAME="fixture"),patch.object(Provider,"post",during_plan):
        r=await ask_error(f,text,task_id=tid)
    assert r.status_code in (409,422)
    assert len((await f.state())["tasks"])==1
    with Script(planned(text,"IMPROVE","current","add")):
        after=await f.submit(text,routing="auto",task_id=tid)
    assert after["parent_task_id"]==tid and after["task_id"]!=tid
    assert await run_once(f.sessions,f.worker)


@scenario
async def test_structured_reference_same_name(f):
    tid=await create(f,"海风")
    first=(await f.state())["tasks"][0]
    u,b=f.finalize(first)
    assert (await f.client.post(u,json=b)).status_code==200
    second=await create(f,"海风")
    item=(await f.state())["tasks"][0]["operations"][0]
    assert item["kind"]=="BIND_CONCEPT"
    ref=dict(id=item["entity_id"],kind="formal",version=item["entity_version"])
    answer=await f.submit("解释这个概念",routing="auto",operation="explain",task_id=second,references=[ref])
    assert "待审核" not in answer["answer"]
    assert (await ask_error(f,"解释",task_id=second,references=[dict(ref,version=ref["version"]+1)])).status_code==409
    candidate=dict(id=item["id"],kind="candidate",task_id=second,version=1)
    answer=await f.submit("解释这个概念",routing="auto",operation="explain",task_id=second,references=[candidate])
    assert "待审核" in answer["answer"]


@scenario
async def test_compound_qa_and_prior_answers(f):
    tid=await create(f,"神经网络")
    text="先解释反向传播，再把解释加入这版"
    with Script(reply(actions=[dict(kind="QUESTION",content="什么是反向传播",semantics=dict(strategy="general")),
                  dict(kind="IMPROVE",content="加入反向传播",target=dict(kind="selected_task"),
                       depends_on=[dict(action_index=1,result="ANSWER")],semantics=dict(strategy="add"))]),
                {"content":"通过链式法则计算梯度。"}) as script:
        result=await f.submit(text,routing="auto",task_id=tid)
    assert len(script.bodies)==2 and result["task_id"]==tid and result["answer"]=="通过链式法则计算梯度。"
    async with f.sessions() as db:
        rev=await rows(db,"SELECT dependency_results FROM studio_task_revision WHERE task_id=:t AND number=2",t=tid)
    assert rev[0]["dependency_results"][0]["answer"]==result["answer"]
    assert await run_once(f.sessions,f.worker)

LONG = "帮我构建卷积神经网络知识图谱"


@scenario
async def test_long_title_and_scoped_targets(f):
    first = await f.submit(LONG, routing="auto")
    assert await run_once(f.sessions, f.worker)
    tid = first["task_id"]
    for i in range(12):
        await create(f, f"备忘主题{i}")
    selected = await create(f, "光伏发电")
    text = "继续完善卷积神经网络"
    targets = [(text, None), (text, dict(kind="named_task",name="卷积神经网络")),
               (text, dict(kind="named_task",name=LONG)), ("继续完善 CNN 网络", dict(kind="task_ref",ref="T14")),
               ("继续完善那个用卷积提取特征的模型",dict(kind="task_ref",ref="T14"))]
    for words, target in targets:
        if target:
            with Script(reply(actions=[dict(kind="IMPROVE",content=words,target=target)])) as calls:
                result=await f.submit(words,routing="auto",task_id=selected)
            data=json.loads(calls.bodies[0]["messages"][1]["content"])
            assert data["tasks"][-1]["topic"]==LONG and data["tasks"][-1]["ref"]=="T14"
            assert tid not in json.dumps(data)
        else:
            result=await f.submit(words,routing="auto",task_id=selected)
        assert result["task_id"]==tid
        assert await run_once(f.sessions,f.worker)
    before=(await f.state())["tasks"]
    assert (await ask_error(f,"继续完善 CNN",task_id=selected)).status_code==422
    with Script(reply(actions=[dict(kind="IMPROVE",content="继续完善",target=dict(kind="task_ref",ref="T14"))])):
        assert (await ask_error(f,"继续完善",task_id=selected)).status_code==422
    for ref,mode in [("T1","auto"),("T999","auto"),("T14","reference")]:
        with Script(reply(actions=[dict(kind="IMPROVE",content=text,target=dict(kind="task_ref",ref=ref))])):
            r=await f.client.post(f.url+"/messages",json=dict(request_id=str(uuid4()),content=text,
                                      routing=mode,task_id=selected))
            assert r.status_code==422 and "INTENT_CLARIFICATION_REQUIRED" in r.text
    with Script(planned(text,"IMPROVE","current","add")):
        assert (await ask_error(f,text,task_id=selected)).status_code==422
    assert before==(await f.state())["tasks"]
    await create(f,"卷积神经网络")
    assert (await ask_error(f,text,task_id=selected)).status_code==422
    with Script(reply(actions=[dict(kind="IMPROVE",content=text,target=dict(kind="task_ref",ref="T2"))])):
        assert (await ask_error(f,text,task_id=selected)).status_code==422
    assert (await f.submit(text,routing="reference",task_id=tid))["task_id"]==tid
    assert await run_once(f.sessions,f.worker)


@scenario
async def test_local_ref_follow_up(f):
    first=await f.submit(LONG,routing="auto")
    assert await run_once(f.sessions,f.worker)
    u,b=f.finalize((await f.state())["tasks"][0])
    assert (await f.client.post(u,json=b)).status_code==200
    selected=await create(f,"光伏发电")
    text="继续完善卷积神经网络"
    with Script(reply(actions=[dict(kind="IMPROVE",content=text,target=dict(kind="task_ref",ref="T2"))])):
        result=await f.submit(text,routing="auto",task_id=selected)
    assert result["parent_task_id"]==first["task_id"]
    assert result["task_id"] not in (selected,first["task_id"])
    assert await run_once(f.sessions,f.worker)
    assert (await f.state())["tasks"][0]["status"]=="REVIEW"

@scenario
async def test_subject_with_lookup_does_not_ask_for_missing_task(f):
    for i,name in enumerate(("人工智能","量子光学","Data Science")):
        raw=dict(kind="CREATE_TASK",content=name+"概述",semantics=dict(
            strategy="lookup",nodes=[name],research="auto"),depends_on=[])
        with Script(reply(actions=[raw])) as calls:
            result=await f.submit(name,routing="new" if i else "auto")
        assert len(calls.bodies)==1
        assert result["context"]["normalization"]=="new_subject"
        assert result["context"]["strategy"]=="add" and result["context"]["labels"]==[]
        assert result["actions"][0]["kind"]=="CREATE_TASK"
        assert await run_once(f.sessions,f.worker)
        async with f.sessions() as db:
            record=await rows(db,"SELECT instructions FROM studio_task_revision WHERE task_id=CAST(:t AS uuid)",t=result["task_id"])
        assert record[0]["instructions"]==[name]
    assert (await f.state())["knowledge_revision"]==0


@scenario
async def test_ambiguous_intent_does_not_create_or_offer_invalid_targets(f):
    for text in ("什么是量子光学？","解释量子光学","How does it work","只解释，不修改图谱"):
        with Script(reply(actions=[dict(kind="CREATE_TASK",content=text,
                                       semantics=dict(strategy="lookup",nodes=[text]))])):
            r=await ask_error(f,text)
        assert r.status_code==422
        assert (await f.state())["tasks"]==[]
    assert (await f.submit("量子光学",routing="new",operation="answer")).get("answer")
    assert not (await f.state())["tasks"]
    result=await f.submit("量子光学",routing="new",operation="brainstorm")
    assert result["context"]["source"]=="ui" and result["task_id"]
    assert await run_once(f.sessions,f.worker)
