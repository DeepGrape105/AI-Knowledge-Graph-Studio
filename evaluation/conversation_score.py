"""Score the local fallback separately from controlled Planner contract tests and recorded runs.
Run from the repository root with module2/python-backend/.venv/Scripts/python.exe.
"""
import json
from conversation_judge import judge
import os
import sys
from uuid import UUID,uuid4
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"module2/python-backend"),str(ROOT/"module2/python-backend/tests")]
from studio.schemas import Message
from studio.db import Problem
from studio import topics
from studio.relation_quality import assess
from test_conversation11 import CASES
from studio.planner_draft import PlannerDraft

OUT=ROOT/"evaluation/private/task11-02"


def classify():
    primary,alternate=UUID(int=1),UUID(int=2)
    results=[]
    for i,(text,kind,task,_) in enumerate(CASES,1):
        domain = "潮汐能" if "潮汐" in text else "光伏发电"
        alt = "海洋生态" if "海洋" in text else "卷积神经网络"
        body = Message(request_id=uuid4(),task_id=primary,routing="auto",content=text)
        ctx = {"graph_revision":0,"refs":[], "history":[dict(id=UUID(int=3),role="assistant",content="梯度下降"),
                                     dict(id=UUID(int=4),role="assistant",content="反向传播")],
               "tasks":[dict(id=tid,topic="脑暴："+label,intent="BRAINSTORM",status="REVIEW",revision=3,deferred_revision=None)
                        for tid,label in [(primary,domain),(alternate,"帮我构建"+alt+"知识图谱")]]}
        row=dict(case=i,text=text,expected=kind,expected_target=task,planner_called=False,
                 model_calls=0,tokens=0,research_rounds=0,formal_revision=None,field_diff=None)
        try:
            fast=topics.shortcut(body,ctx)
            bound,plan=topics.bind(body,ctx,fast or topics.offline(body,ctx),"explicit" if fast else "offline")
            d=plan.decision
            row.update(kind=plan.actions[0].kind,topics=[t["topic"] for t in ctx["tasks"]],target={primary:"current",alternate:"other",None:"new"}[bound.task_id],
                       source=d["source"],strategy=d["strategy"],messages=d["messages"],labels=d["labels"],
                       previous_version=d["previous"],clarified=False)
        except Problem as e:
            row.update(kind=None,target=None,clarified=True,error=e.code)
        row.update(planned_target=row["target"],scheduled_target=None,actually_modified=None,
                   execution="routing_only")
        row["intent_ok"]=kind==row["kind"]
        row["target_ok"]=task==row["target"]
        row["wrong_write"]=row["kind"] in ("CREATE_TASK","IMPROVE") and (not row["target_ok"] or kind=="QUESTION")
        results.append(row)
    return results


def report():
    cases=classify()
    traces=[json.loads((OUT/(id+".json")).read_text(encoding="utf8")) for id in ("133329","170940")]
    for stamp,trace in zip(("133329","170940"),traces):
        original=json.loads((OUT.parent/("topic-live-20261229-"+stamp)/"conversation.json").read_text(encoding="utf8"))
        for event,raw in zip(trace,original["turns"],strict=True):
            if event["input"]!=raw["request"]["content"]:
                raise ValueError("回放轮次不匹配")
            event["source"]="recorded_replay"
            event["recorded_calls"]=[dict(input=c["payload"]["input"],output=c["payload"]["output"])
                                     for c in raw["calls"]]
    transitions=[t for ts in traces for t in ts if t["kind"]=="IMPROVE"]
    tests=[("由","IS_A","invalid"),("具有","IS_A","invalid"),("存储","CAUSES","verify"),
           ("是一种","IS_A","consistent"),("包含","PART_OF","invalid"),
           ("属于","IS_A","consistent"),("输送","CAUSES","verify"),("组成","IS_A","invalid"),
           ("contains","IS_A","invalid"),("传递信号","RELATED_TO","consistent")]
    relations=[dict(label=l,category=c,expected=s,actual=assess(dict(label=l,category=c))[0]) for l,c,s in tests]
    controlled=json.loads((OUT/"planner.json").read_text(encoding="utf8"))
    played=[t for ts in traces for t in ts]
    for t in controlled+played:
        t["assessment"]=judge(t)
    counts=dict(
        replay_wrong_task_writes=sum(len(t["assessment"]["wrong_target_writes"]) for t in played),
        outside_plan=sum(len(t["assessment"]["outside_plan"]) for t in controlled+played),
        outside_schedule=sum(len(t["assessment"]["outside_schedule"]) for t in controlled+played),
        controlled_plan_matches=sum(t["assessment"]["plan_matches"] for t in controlled),
        controlled_dispatch=len(controlled),
        wrong_task_writes=sum(len(t["assessment"]["wrong_target_writes"]) for t in controlled),
        controlled_unauthorized=sum(len(t["unauthorized_changes"]) for t in controlled),
        offline_intent=[sum(c["intent_ok"] for c in cases),len(cases)],
        offline_target=[sum(c["target_ok"] for c in cases),len(cases)],
        offline_wrong_write_plans=sum(c["wrong_write"] for c in cases),
        offline_unnecessary_clarification=[sum(c["clarified"] for c in cases),len(cases)],
        old_operation_instances=sum(t["previous_size"] for t in transitions),
        unauthorized_changes=sum(len(t["unauthorized_changes"]) for t in transitions),
        preservation=[sum(not t["unauthorized_changes"] for t in transitions),len(transitions)],
        predicate_triage=[sum(r["expected"]==r["actual"] for r in relations),len(relations)],
        recorded_tokens=[sum(t["original_tokens"] for t in ts) for ts in traces],
        replayed_responses=sum(t["provider_calls"] for ts in traces for t in ts),
        strict_replay=[sum(t["strict"] for ts in traces for t in ts),sum(map(len,traces))],
        paid_calls=0)
    counts["sources"]=dict(
        shortcut=sum(t["route"] in ("explicit","ui") for t in played),
        offline_replay=sum(t["route"]=="offline" for t in played),
        controlled_planner=len(controlled),classification_only=len(cases),
        live_planner=0,live_research=0,live_candidate=0)
    output=dict(metrics=counts,offline_cases=cases,predicate_triage=relations,recorded=traces,controlled=controlled,
                limits="Offline fallback classification and recorded output replay. Does not measure live Planner accuracy or scientific truth.")
    (OUT/"scores.json").write_text(json.dumps(output,ensure_ascii=False,indent=2),encoding="utf8")
    print(json.dumps(counts,ensure_ascii=False))
    if (not all(c["intent_ok"] and c["target_ok"] for c in cases)
        or any(not t["assessment"][key] for t in controlled+played
               for key in ("plan_matches","schedule_matches","effect_matches"))
        or any(t["unauthorized_changes"] for t in controlled+played)
        or any(not t["strict"] for t in played)
        or any(r["expected"]!=r["actual"] for r in relations)):
        raise SystemExit("离线验收存在差异，请查看 scores.json")


if __name__=="__main__":
    report()
