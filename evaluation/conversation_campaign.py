"""Opt-in campaign. Default mode validates and writes the scenario manifest only."""
import argparse
import asyncio
from contextlib import AsyncExitStack
from html import escape
import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch
from uuid import uuid4

import httpx
import jwt
import pytest

from conversation_cases import manifest
from conversation_semantics import semantic_review
from conversation_judge import judge
from conversation_meter import Meter

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT/"module2/python-backend"
sys.path[:0] = [str(BASE),str(BASE/"tests"),str(ROOT/"evaluation/retrieval")]
from vector_db import isolated
from test_studio import Fixture
from test_recorded_conversations import edge_snapshot
from studio import relation_quality, topics
from studio.db import execute,rows
from studio.worker import claim,finish,run_once

OUT=ROOT/"evaluation/private/task11-campaign"
MODEL="Qwen/Qwen3-8B"
DOC="层状复合材料由增强层和基体组成。增强层承担拉伸载荷。基体传递剪切应力。界面脱粘会降低层间强度。"


def dump(path, obj):
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj,ensure_ascii=False,indent=2,default=str),encoding="utf8")
    tmp.replace(path)


def render():
    html=['<!doctype html><meta charset=utf-8><title>Agent 综合验收</title>',
          '<style>body{font:16px/1.7 system-ui;margin:4vw;background:#f3f6fa;color:#163450}details{padding:12px;background:white;margin:6px}pre{white-space:pre-wrap;overflow-wrap:anywhere}</style>',
          '<h1>Agent 综合验收 · Qwen/Qwen3-8B</h1><p>第一阶段 10 轮 / 80,000 Token　全程 250,000 Token / 50 次 HTTP。未执行不计为成功。展开查看原始输入、响应与变更。</p>']
    simulated=OUT.name=="task11-controlled"
    if simulated:
        html[0]=html[0].replace("Agent 综合验收","受控流程演练")
        html[1]="<h1>受控流程演练</h1><p>全部响应由本地脚本提供。各组独立运行，未访问真实上游，Token 为模拟值。</p>"
    records=[]
    for case in manifest():
        path=OUT/(case["turn"]+".json")
        item=json.loads(path.read_text(encoding="utf8")) if path.exists() else case
        records.append(item)
        status=item.get("result","未执行")
        html.append(f'<details><summary>{case["turn"]}　{escape(status)}　{escape(case["text"])}</summary>'
                    f'<pre>{escape(json.dumps(item,ensure_ascii=False,indent=2))}</pre></details>')
    review=semantic_review(OUT,records)
    done=[r for r in records if "result" in r]
    summary=dict(completed=sum(r["result"]=="通过" for r in done),unexecuted=len(records)-len(done),
                 wrong_target_writes=sum(len(r.get("assessment",{}).get("wrong_target_writes",[])) for r in done),
                 outside_plan=sum(len(r.get("assessment",{}).get("outside_plan",[])) for r in done),
                 outside_schedule=sum(len(r.get("assessment",{}).get("outside_schedule",[])) for r in done),
                 sources={s:sum(r.get("sources",[]).count(s) for r in done)
                          for s in ("llm_planner","research","candidate","answer")},
                 attempts=sum(len(r.get("calls",[])) for r in done),
                 tokens=sum(c["debit"] for r in done for c in r.get("calls",[])),
                 unknown=sum(c["state"]=="UNKNOWN" for r in done for c in r.get("calls",[])))
    summary["mode"]="controlled" if simulated else "live"
    summary["failed_or_interrupted"]=len(done)-summary["completed"]
    dump(OUT/"summary.json",summary)
    html.insert(1,f"<pre>{escape(json.dumps(summary,ensure_ascii=False,indent=2))}</pre>")
    html.append(f"<details><summary>原始关系审阅</summary><pre>{escape(json.dumps(review,ensure_ascii=False,indent=2))}</pre></details>")
    (OUT/"report.html").write_text("".join(html),encoding="utf8")


async def seed(f, title, labels, link=False):
    # Explicit preconditions only. No provider mock, no changes to assessed generation.
    text=title if title.startswith("脑暴：") else "脑暴："+title
    a=await f.submit(text,routing="auto")
    run=await claim(f.sessions,f.worker)
    ops=[dict(id=str(uuid4()),kind="CREATE_CONCEPT",label=name,definition=name+"的测试定义",evidence=[])
         for name in labels]
    if link:
        ops.append(dict(id=str(uuid4()),kind="CREATE_RELATION",source=ops[0]["id"],target=ops[1]["id"],
                        label="相关",category="RELATED_TO",evidence=[]))
    await finish(f.sessions,run,operations=ops)
    if not title.startswith("脑暴："):
        async with f.sessions.begin() as db:
            await execute(db,"UPDATE studio_task_revision SET instructions=:v WHERE task_id=CAST(:t AS uuid) AND number=1",
                          v=[title],t=a["task_id"],json_fields=("v",))
    item=await task(f,a["task_id"])
    if item["status"]!="REVIEW" or len(item["operations"])!=len(ops):
        raise RuntimeError("fixture publication failed")
    return item["id"]


async def task(f, tid):
    return next(t for t in (await f.state())["tasks"] if t["id"]==tid)


async def finalize(f,tid):
    url,body=f.finalize(await task(f,tid))
    (await f.client.post(url,json=body)).raise_for_status()


async def setup(f,group):
    aliases={}
    if group in (6,7):
        formal=await seed(f,"脑暴：正式样本",["湿地"])
        await finalize(f,formal)
        if group==7:
            aliases["cnn"]=await seed(f,"帮我构建卷积神经网络知识图谱",["卷积神经网络"])
            for i in range(12):
                await seed(f,"脑暴：备忘"+str(i),["备忘"+str(i)])
            for i in range(2):
                await seed(f,"脑暴：海洋生态",["海洋生态"])
            aliases["pv"]=await seed(f,"脑暴：光伏发电",["光伏发电"])
        aliases["eco"]=await seed(f,"脑暴：生态保护",["湿地","栖息地"]+[f"样地{i}" for i in range(97)],True)
    return aliases


def verified_relinks(changes):
    # The publisher may replace observation IDs when rebinding the same document chunk.
    # Retain the raw change in the report and compare all remaining evidence fields.
    rebound=[]
    for key, fields in changes.items():
        if set(fields)!={"evidence"}:
            continue
        before,after=fields["evidence"]
        if not before or not after or not all(x.get("observation_id") and x.get("chunk_id")
                                               for x in before+after):
            continue
        def stable(evidence):
            return [{k:v for k,v in e.items() if k!="observation_id"} for e in evidence]
        if stable(before)==stable(after):
            rebound.append(key)
    return rebound


def delta(old,new):
    a,b=({o["id"]:o for o in ops} for ops in (old,new))
    return dict(added=[b[i] for i in b.keys()-a.keys()],removed=[a[i] for i in a.keys()-b.keys()],
                changed={i:{k:[a[i].get(k),b[i].get(k)] for k in a[i].keys()|b[i].keys()
                            if a[i].get(k)!=b[i].get(k) or (k in a[i])!=(k in b[i])}
                         for i in a.keys()&b.keys() if a[i]!=b[i]})


def versions(state):
    return {t["id"]:[t["revision"],t["status"],t.get("operations"),t.get("deferred_revision")] for t in state["tasks"]}


def request(case,tid,before):
    what=case["feature"]
    body=dict(request_id=str(uuid4()),content=case["text"],routing="auto",task_id=tid)
    item=next((t for t in before["tasks"] if t["id"]==tid),{})
    if what in ("quotes","history"):
        body["message_ids"]=[m["id"] for m in before["messages"] if m["role"]=="assistant"][-(2 if what=="quotes" else 1):]
        if len(body["message_ids"])!=(2 if what=="quotes" else 1):
            raise ValueError("missing prior answers")
    if what in ("same","define","delete","nodes","evidence"):
        ops=[o for o in item["operations"] if o["kind"]=="CREATE_CONCEPT"]
        if what=="evidence":
            ops=[o for o in ops if o.get("evidence")]
        if what=="nodes":
            ops=[o for o in ops if o["label"] in ("白矮星","中子星")]
        if what in ("same","delete","define"):
            ops=[o for o in ops if o["label"]==("栖息地" if what=="define" else "湿地")]
        count=2 if what=="nodes" else 1
        if len(ops)<count:
            raise ValueError("missing expected reference")
        body.update(routing="reference",references=[dict(kind="candidate",task_id=tid,id=o["id"],
                    version=item["revision"]) for o in ops[:count]])
        if what!="nodes":
            body["operation"]={"same":"explain","evidence":"define"}.get(what,what)
    if what=="restore":
        body.update(routing="reference",base_revision=1)
    return body

async def perform(f,case,aliases,record,meter,cache):
    group,feature,kind=case["group"],case["feature"],case["expected_intent"]
    tid=aliases.get(case["selected"])
    expected=case["expected_alias"]
    target=aliases[expected] if expected and expected!="new" else expected
    if feature=="child":
        await finalize(f,tid)
    before=await f.state()
    previous=versions(before)
    record.update(expected_target=target,selected_task=tid,formal_before=before["knowledge_revision"],
                  before=previous,planned_target=None,scheduled_target=None,actually_modified=[])
    body=request(case,tid,before)
    record["request"]=body
    if kind=="STOP":
        held=cache["claim"]
        r=await f.client.post(f.url+f"/tasks/{tid}/stop?revision={held['revision']}&run_id={held['id']}")
    elif kind=="DOCUMENT":
        record["document"]=DOC
        r=await f.client.post(f.url+"/attachments",data={"request_id":body["request_id"],"content":case["text"]},
                              files={"attachment":("source.md",DOC.encode(),"text/markdown")})
    else:
        r=await f.client.post(f.url+"/messages",json=body)
    result=r.json()
    d=result.get("context",{})
    record.update(http=r.status_code,response=result,route=d,route_source=d.get("source") or record.get("route_source"),
                  scheduled_target=result.get("task_id"),planned_target=d.get("topic_id") or record.get("planned_target"))
    actual_kind=(result.get("actions") or [{}])[0].get("kind")
    if actual_kind in ("CREATE_TASK","DOCUMENT"):
        record["planned_target"]="new"
    scheduled=record["scheduled_target"]
    if kind=="STOP":
        record.update(planned_target=tid,scheduled_target=tid,route_source="ui")
    if scheduled and r.is_success:
        if not ((kind in ("CREATE_TASK","DOCUMENT","FOLLOW_UP") and scheduled not in previous)
                or (kind=="IMPROVE" and scheduled==target)):
            raise ValueError("unexpected scheduling")
        if case["turn"]=="5.1":
            cache["claim"]=await claim(f.sessions,f.worker)
        else:
            if feature=="recover":
                lost=await claim(f.sessions,uuid4())
                async with f.sessions.begin() as db:
                    await execute(db,"UPDATE studio_agent_run SET lease_until=clock_timestamp()-interval '1 second' WHERE id=:r",r=lost["id"])
            async with asyncio.timeout(360):
                while (await task(f,scheduled))["status"]=="WORKING" and not meter.blocked:
                    if not await run_once(f.sessions,f.worker):
                        await asyncio.sleep(.4)
    after=await f.state()
    current=versions(after)
    changed=sorted(k for k in current.keys()|previous.keys() if current.get(k)!=previous.get(k))
    record.update(actually_modified=changed,created_tasks=sorted(current.keys()-previous.keys()),
                  after=current,formal_after=after["knowledge_revision"])
    assessment=record["assessment"]=judge(record)
    ok=(r.is_success and actual_kind==kind and assessment["plan_matches"] and assessment["schedule_matches"]
        and assessment["effect_matches"] and not assessment["outside_plan"])
    if kind=="CLARIFY":
        ok=r.status_code==422 and "INTENT_CLARIFICATION_REQUIRED" in r.text and not changed
    if kind=="REJECT":
        ok=r.status_code==422 and ("证据" if feature=="evidence" else "引用") in r.text and not changed
    if kind=="QUESTION":
        ok=ok and bool(result.get("answer"))
    if kind=="STOP":
        ok=r.is_success and changed==[tid] and (await task(f,tid))["stopped"]
        ok=ok and not await finish(f.sessions,cache["claim"],operations=[{"kind":"CREATE_CONCEPT"}])
    if feature=="running":
        ok=ok and current[tid][1]=="WORKING"
    if scheduled:
        item=await task(f,scheduled)
        ops=item.get("operations") or []
        old=(previous.get(scheduled) or [None,None,[]])[2] or []
        if feature in ("history","restore"):
            base=1 if feature=="restore" else 2
            old=cache["first"] if feature=="restore" else cache["second"]
            ok=ok and d.get("base_revision")==base
        if feature=="quotes":
            cache["second"]=ops
        changes=record["delta"]=delta(old,ops)
        record["candidate_relations"]=edge_snapshot(ops)
        if feature=="define":
            key=body["references"][0]["id"]
            ok=ok and changes["changed"]=={key:{"definition":[next(o["definition"] for o in old if o["id"]==key),case["text"]]}} and not changes["added"]
        else:
            rebound=verified_relinks(changes["changed"]) if group==4 else []
            record["evidence_relinks"]=rebound
            ok=ok and not (set(changes["changed"])-set(rebound))
        ok=ok and not changes["removed"]
        if case["turn"] in ("1.4","1.5") or feature=="nodes":
            labels=({"1.4":["光能"],"1.5":["电能"]}.get(case["turn"]) or ["白矮星","中子星"])
            ids={o["label"]:o["id"] for o in old if o["kind"].endswith("CONCEPT")}
            endpoints={op[side] for op in changes["added"] if op["kind"].endswith("RELATION")
                       for side in ("source","target")}
            record["expanded"]={label:ids.get(label) in endpoints for label in labels}
            ok=ok and all(record["expanded"].values())
        if feature=="child":
            ok=ok and result.get("parent_task_id")==target
        if case["turn"]!="5.1":
            ok=ok and item["status"]=="REVIEW" and bool(ops)
            if kind=="IMPROVE" and feature!="define":
                ok=ok and bool(changes["added"])
        if kind=="DOCUMENT":
            ok=ok and any(o["kind"]=="CREATE_ASSERTION" and o.get("evidence") for o in ops)
        if feature=="quotes":
            ok=ok and set(body["message_ids"])<=set(d.get("messages",[]))
        if feature=="nodes":
            ok=ok and len(d.get("references",[]))==2
        if kind in ("CREATE_TASK","DOCUMENT"):
            aliases[feature]=scheduled
            cache["first"]=ops
        async with f.sessions() as db:
            steps=await rows(db,"SELECT step_key,status,error_code,CASE WHEN step_key LIKE 'research/%/tool/%' THEN result END AS observation FROM studio_agent_step WHERE task_id=CAST(:t AS uuid) AND revision=:v",t=scheduled,v=item["revision"])
            runs=await rows(db,"SELECT claim_count,takeover_count FROM studio_agent_run WHERE id=CAST(:r AS uuid)",r=result["run_id"])
        record.update(steps=steps,runs=runs)
        keys=[s["step_key"] for s in steps if s["status"]=="SUCCEEDED" and s["step_key"].startswith("research/")]
        record.update(research_rounds=sum(k.endswith("/model") for k in keys),tools=sum("/tool/" in k for k in keys))
        if feature=="research":
            ok=ok and record["research_rounds"]>0 and any(
                (s["observation"] or {}).get("tool")=="search_graph" for s in steps)
        if feature=="recover":
            ok=ok and runs[0]["takeover_count"]>0
    return bool(ok and not meter.blocked and after["knowledge_revision"]==before["knowledge_revision"])


async def group_run(cases,db,meter,check=False):
    async with AsyncExitStack() as stack:
        mp=stack.enter_context(pytest.MonkeyPatch.context())
        mp.setenv("STUDIO_TEST_DATABASE_URL",db)
        f=Fixture()
        await f.prepare(mp,stack,offline=False)
        f.client.headers["Authorization"]="Bearer "+jwt.encode({"sub":str(f.owner),"exp":time.time()+7200},
                                                              os.environ["JWT_SECRET"],algorithm="HS256")
        group=cases[0]["group"]
        aliases=await setup(f,group)
        cache={}
        if group==6:
            cache["first"]=(await task(f,aliases["eco"]))["operations"]
        for case in cases:
            if check and case["feature"] not in ("same","define","delete"):
                continue
            meter.turn=case["turn"]
            path=OUT/(meter.turn+".json")
            row=dict(case,result="中断",marked_relations=[])
            original_bind=topics.bind
            def observe(body,ctx,plan,source):
                row["route_source"]=source
                catalog=topics.scope(ctx)
                row["topics"]={k:dict(id=str(t["id"]),topic=t["topic"],revision=t["revision"],status=t["status"])
                               for k,t in catalog.items()}
                for action in plan.actions:
                    if action.target:
                        row["raw_target"]=action.target.model_dump()
                        if action.target.kind=="task_ref" and action.target.ref in catalog:
                            row["planned_target"]=str(catalog[action.target.ref]["id"])
                        if action.target.kind=="selected_task" and body.task_id:
                            row["planned_target"]=str(body.task_id)
                return original_bind(body,ctx,plan,source)
            annotate=relation_quality.annotate
            def capture(ops):
                annotate(ops)
                row["marked_relations"].extend(edge_snapshot(ops))
            if not check:
                dump(path,row)
            try:
                with patch.object(relation_quality,"annotate",capture),patch.object(topics,"bind",observe):
                    passed=await perform(f,case,aliases,row,meter,cache)
                row["result"]="通过" if passed else "失败"
            except Exception as exc:
                row.update(error=type(exc).__name__,detail=str(exc)[:350],result="异常")
                if "before" in row:
                    state=await f.state()
                    current=versions(state)
                    row.update(after=current,formal_after=state["knowledge_revision"],
                               actually_modified=sorted(k for k in current.keys()|row["before"].keys()
                                                        if current.get(k)!=row["before"].get(k)))
            finally:
                if "actually_modified" in row:
                    if "after" in row:
                        row["created_tasks"]=sorted(row["after"].keys()-row["before"].keys())
                    row["assessment"]=judge(row)
                calls=meter.calls()
                row["sources"]=[c["source"] for c in calls]
                if not check and row["result"]=="通过":
                    if row.get("route_source")=="offline":
                        row["result"]="错误回退"
                    if row.get("route_source")=="planner" and "llm_planner" not in row["sources"]:
                        row["result"]="规划调用缺失"
                    if (row["expected_intent"] in ("CREATE_TASK","DOCUMENT","IMPROVE","FOLLOW_UP")
                            and row["feature"]!="define" and row["turn"]!="5.1" and "candidate" not in row["sources"]):
                        row["result"]="生成调用缺失"
                row.update(calls=calls,totals=meter.totals(),raw_relations=[
                    e for c in calls if c["source"]=="candidate" and isinstance(c["parsed"],dict)
                    for e in (c["parsed"].get("relations") or []) if isinstance(e,dict)])
                if meter.blocked:
                    row["result"]="预算停止"
                if not check:
                    dump(path,row)
                    render()
            if row["result"]!="通过":
                if check:
                    print(row.get("http"),row.get("detail"),row.get("assessment"),str(row.get("response"))[:180])
                raise RuntimeError("Stopped at "+meter.turn+" · "+row["result"])
        meter.turn=None

def main():
    import tempfile
    parser=argparse.ArgumentParser()
    modes=parser.add_mutually_exclusive_group()
    modes.add_argument("--phase",type=int,choices=[1,2])
    modes.add_argument("--check",action="store_true")
    args=parser.parse_args()
    OUT.mkdir(parents=True,exist_ok=True)
    cases=manifest()
    if len([c for c in cases if c["phase"]==1])!=10:
        raise ValueError("invalid plan")
    plan=OUT/"manifest.json"
    if plan.exists() and json.loads(plan.read_text(encoding="utf8"))!=cases:
        raise ValueError("scenario manifest changed")
    dump(plan,cases)
    render()
    if not args.phase and not args.check:
        print("Prepared",len(cases),"turns. No upstream calls.")
        return
    endpoint=os.getenv("STUDIO_MODEL_URL","")
    key=os.getenv("STUDIO_MODEL_KEY","")
    if args.phase:
        if (os.getenv("TASK11_APPROVED")!=f"Qwen/Qwen3-8B:phase{args.phase}"
                or not key or endpoint!="https://api.siliconflow.cn/v1/chat/completions"):
            raise SystemExit("Requires phase-specific authorization and configured SiliconFlow credentials")
        if args.phase==2 and (not (OUT/"phase1.complete").exists() or not (OUT/"attempts.sqlite").exists()):
            raise SystemExit("Phase one must complete before phase two")
        (OUT/f"phase{args.phase}.started").touch(exist_ok=False)
    for name in list(os.environ):
        if name.startswith(("STUDIO_","SILICONFLOW_","TASK11_")):
            os.environ.pop(name)
    if args.phase:
        os.environ.update(STUDIO_MODEL_URL=endpoint,STUDIO_MODEL_KEY=key,STUDIO_MODEL_NAME=MODEL,
                          STUDIO_MODEL_NO_THINKING="1",STUDIO_DEBUG_CALLS="1")
    with tempfile.TemporaryDirectory() as td:
        meter=Meter((OUT if args.phase else Path(td))/"attempts.sqlite",args.phase or 1,
                    endpoint if args.phase else "https://fixture.invalid/")
        try:
            with meter.intercept():
                for g in ([6,7] if args.check else sorted({c["group"] for c in cases if c["phase"]==args.phase})):
                    with isolated() as db:
                        asyncio.run(group_run([c for c in cases if c["group"]==g],db,meter,args.check))
            if args.phase:
                (OUT/f"phase{args.phase}.complete").touch(exist_ok=False)
            print("Verified",meter.totals())
        finally:
            meter.db.close()


if __name__=="__main__":
    main()
