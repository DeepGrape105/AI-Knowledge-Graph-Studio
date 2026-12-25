"""Run with backend venv. No external Provider or existing database is used."""
import argparse
import json
import logging
import math
import os
from pathlib import Path
import statistics
import sys
import time
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent/"agent"))
import runner
import runtime
sys.path.insert(0, str(runner.BACKEND/"tests"))
from test_draft_outcomes import Script, reply
from test_step_execution import attach
from test_studio import scenario
from studio import retrieval as R
from studio.agent import Agent
from studio.db import execute, one, rows
from studio.provider import Provider, Budget
from studio.step_executor import StepFailed
from studio.task_context import build_context
from studio.worker import run_once

SOURCE = "晴天，甲泵输送5升清水。巡检暗号是紫杉。"
NODES = {
    "pv":("光伏发电","将日光转换成电力"),"inv":("逆变器","将直流电转换为交流电"),
    "grid":("配电网","末端配电"),"panel":("太阳能电池板","光电转换"),
    "device":("PV-101","设备编号"),"si":("硅","半导体材料"),"mppt":("最大功率点跟踪","优化工作点"),
    "bridge":("长虹","桥梁"),"plant":("长虹","工厂"),"decoy":("PV-1010","备用机")}
EDGES = {"in":("pv","inv","直流接入"),"out":("inv","grid","并网输出")}
ALIASES = [("pv","日能站",True),("pv","太阳能发电",True),("mppt","MPPT",True),("pv","未确认外号",False)]
IDS = {key:UUID(int=i) for i,key in enumerate([*NODES,*EDGES],1)}


async def seed(f):
    await attach(f,SOURCE)
    fact=dict(description=SOURCE.split("。")[0]+"。",conditions=["晴天"],quantities=["5升"],quotes=[SOURCE],
              participants=[dict(mention=s,role=r,concept=s) for s,r in (("甲泵","ACTOR"),("清水","TARGET"))])
    with Script(reply(concepts=[dict(label=s,quotes=[SOURCE]) for s in ("甲泵","清水")],assertions=[fact])):
        assert await run_once(f.sessions,f.worker)
    task=(await f.state())["tasks"][0]
    url,body=f.finalize(task)
    assert (await f.client.post(url,json=body)).status_code==200
    async with f.sessions.begin() as db:
        for k,(label,definition) in NODES.items():
            await execute(db,"INSERT INTO v1_concept(id,graph_id,label,definition) VALUES (:i,:g,:l,:d)",
                          i=IDS[k],g=f.graph,l=label,d=definition)
        for k,(s,t,label) in EDGES.items():
            await execute(db,"""INSERT INTO v1_relation(id,graph_id,source_concept_id,target_concept_id,label)
                          VALUES (:i,:g,:s,:t,:l)""",i=IDS[k],g=f.graph,s=IDS[s],t=IDS[t],l=label)
        for k,label,confirmed in ALIASES:
            await execute(db,"""INSERT INTO v1_concept_alias(id,graph_id,concept_id,alias,normalized_alias,confirmed)
                          VALUES (:i,:g,:c,:l,:n,:ok)""",i=uuid4(),g=f.graph,c=IDS[k],l=label,n=label.lower(),ok=confirmed)
        await execute(db,"""INSERT INTO v1_concept(id,graph_id,label,updated_at)
                      SELECT md5('noise'||i)::uuid,:g,'样本'||i,now()+i*interval '1 second'
                      FROM generate_series(1,256) i""",g=f.graph)
        foreign=uuid4()
        await execute(db,"""INSERT INTO v1_graph(id,owner_user_id,creation_request_id,title,box_state)
                      VALUES (:g,:o,:i,'foreign','DRAFT')""",g=foreign,o=uuid4(),i=uuid4())
        await execute(db,"INSERT INTO v1_concept(id,graph_id,label) VALUES (:i,:g,'异图机密')",i=uuid4(),g=foreign)
        await execute(db,"""INSERT INTO v1_concept(id,graph_id,label)
                      SELECT md5('outside'||i)::uuid,:g,'外部'||i FROM generate_series(1,5000) i""",g=foreign)
        for table in ("v1_concept","v1_concept_alias","v1_relation","v1_evidence"):
            await execute(db,"ANALYZE "+table)
        rev=await one(db,"SELECT knowledge_revision AS n FROM v1_graph WHERE id=:g",g=f.graph)
        aid=await one(db,"SELECT id FROM v1_canonical_assertion WHERE graph_id=:g",g=f.graph)
        names={str(v):k for k,v in IDS.items()}
        names[str(aid["id"])]="pump"
        for x in await rows(db,"SELECT id,label FROM v1_concept WHERE graph_id=:g",g=f.graph):
            names.setdefault(str(x["id"]),x["label"])
    return dict(graph_id=f.graph,owner_user_id=f.owner,base_knowledge_revision=rev["n"]),names


def ranked(graph,names):
    result={k:[names[str(x["id"])] for x in graph[k]] for k in ("concepts","relations","assertions")}
    quotes=[x["excerpt"] for x in graph.get("evidence",[])]
    quotes.extend(x["excerpt"] for a in graph["assertions"] for x in a.get("evidence",[]))
    result["evidence"]=["span"] if SOURCE in quotes else []
    return result


async def retrieve(f,run,q,semantic=False):
    nodes=await R.search_nodes(f.sessions,run,q,semantic=semantic)
    # Deliberately perfect reranker, to isolate preselection loss.
    vectors=None
    if semantic and nodes:
        vectors=[[1,0]]+[[1,0] if n["label"]=="光伏发电" else [0,1] for n in nodes]
    return await R.expand_graph(f.sessions,run,q,nodes,vectors)


def render(run,q,graph):
    ctx=build_context(dict(intent="BRAINSTORM",instructions=[q],revision=1),[],[],None)["context"]
    ctx["subgraph"]=graph
    with patch.dict(os.environ,{"STUDIO_MODEL_URL":"https://fixture.invalid","STUDIO_MODEL_NAME":"fixture"}):
        agent=Agent(None,run,Provider(None,Budget()),None,None,None,None)
        return json.loads(agent.generation_messages(ctx,[])[1]["content"])["context"]["subgraph"]


async def measure(f,data):
    run,names=await seed(f)
    results=[]
    plans=[]
    async def planned(db,sql,**params):
        plan=await rows(db,"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "+sql,**params)
        plans.append(dict(sql=sql,plan=plan[0]["QUERY PLAN"]))
        return await rows(db,sql,**params)
    with patch.object(R,"rows",planned):
        await retrieve(f,run,"日能站")
    for key,q,kind,gold,*qa in data:
        record=dict(id=key,query=q,kind=kind,gold=gold)
        if kind!="count":
            times=[]
            for _ in range(3):
                t=time.perf_counter()
                graph=await retrieve(f,run,q,key=="pool")
                times.append(round(1000*(time.perf_counter()-t),3))
            hits=ranked(graph,names)
            context=ranked(render(run,q,graph),names)
            record.update(hits=hits,context=context,ms=times)
            assert "异图机密" not in str(graph)
            if gold:
                ranks=[i+1 for i,h in enumerate(hits[kind]) if h in gold]
                record.update(recall5=len(set(gold)&set(hits[kind][:5]))/len(gold),
                              rr=1/min(ranks) if ranks else 0,
                              context_recall=len(set(gold)&set(context[kind]))/len(gold))
                if kind in ("assertions","evidence"):
                    record["evidence"]=bool(context["evidence"])
                if key in ("hop1","hop2","direction","edge"):
                    edges={(names[str(e["source_concept_id"])],names[str(e["target_concept_id"])],e["label"])
                           for e in graph["relations"]}
                    record["path"]=all(EDGES[k] in edges for k in gold)
            else:
                record["false_positive"]=any(hits.values())
        if qa:
            result=await f.submit(qa[0])
            assert result["intent"]=="QUESTION"
            answer=result["answer"]
            record.update(question=qa[0],answer=answer,outcome=result["actions"][0].get("outcome"),qa_ok=qa[1] in answer or qa[1]==result["actions"][0].get("outcome"))
        results.append(record)
    try:
        await retrieve(f,dict(run,owner_user_id=uuid4()),"光伏发电")
    except StepFailed as exc:
        assert exc.code=="STALE_GRAPH"
    else:
        raise AssertionError("owner check")
    latency=sorted(t for r in results for t in r.get("ms",[]))
    metrics={}
    for k in ("recall5","rr","context_recall","path","evidence","false_positive","qa_ok"):
        vs=[int(r[k]) if isinstance(r[k],bool) else r[k] for r in results if k in r]
        if vs:
            metrics[k]=[round(statistics.mean(vs),4),len(vs)]
    return dict(metrics=metrics,p50=statistics.median(latency),p95=latency[math.ceil(.95*len(latency))-1],
                cases=results,owner_denied=True,no_foreign_hits=True,plans=plans)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--holdout",action="store_true")
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new output path")
    data=json.loads((HERE/("holdout.json" if args.holdout else "dev.json")).read_text(encoding="utf8"))
    logging.disable(logging.INFO)
    @scenario
    async def check(f):
        report=await measure(f,data)
        report["fixture_hash"]=runner.digest(Path(__file__).read_text(encoding="utf8"))
        report["data_hash"]=runner.digest([data,NODES,EDGES,ALIASES,SOURCE])
        report["source_hash"]=runner.digest([Path(m.__file__).read_text(encoding="utf8") for m in (R,question_handler)])
        print(report["metrics"],report["p50"],report["p95"])
        for r in report["cases"]:
            print(r["id"],r.get("recall5"),str(r.get("answer",""))[:85])
        with args.output.open("x",encoding="utf8") as file:
            json.dump(report,file,ensure_ascii=False,indent=2,default=str)

    from studio import question_handler
    with runtime.isolated_database() as url,pytest.MonkeyPatch.context() as mp:
        mp.setenv("STUDIO_TEST_DATABASE_URL",url)
        mp.setenv("STUDIO_GENERATION_VARIANT","D")
        mp.setenv("STUDIO_ADMISSION_ENABLED","0")
        mp.setenv("STUDIO_CONTEXT_TOKENS","64000")
        check(mp)


if __name__=="__main__":
    main()
