"""Offline replay. Existing model outputs enter Provider.post via Script, never the network."""
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from test_studio import scenario
from test_draft_outcomes import Script
from studio.worker import run_once
from studio.db import rows
from studio import relation_quality


def edge_snapshot(ops):
    names = {o["id"]:o["label"] for o in ops if o["kind"].endswith("CONCEPT")}
    return [dict(source=names.get(o["source"],o["source"]),target=names.get(o["target"],o["target"]),
                 label=o["label"],category=o["category"],review=o.get("semantic_review"))
            for o in ops if o["kind"]=="CREATE_RELATION"]


ROOT = Path(__file__).resolve().parents[3]
PRIVATE = ROOT / "evaluation/private"


def index(ops):
    names = {o["id"]:o["label"] for o in ops if o["kind"].endswith("CONCEPT")}
    return {o["label"]:o["definition"] for o in ops if o["kind"]=="CREATE_CONCEPT"}, {
        (names[o["source"]],o["label"],names[o["target"]]):o["category"] for o in ops if o["kind"]=="CREATE_RELATION"}


async def replay(f, stamp):
    source=PRIVATE/("topic-live-20261229-"+stamp)/"conversation.json"
    if not source.exists():
        pytest.skip("requires local recorded conversation "+stamp)
    trace=json.loads(source.read_text(encoding="utf8"))
    before=[]
    original=[]
    initial_revision = (await f.state())["knowledge_revision"]
    target=None
    ledger=[]
    for i,t in enumerate(trace["turns"],1):
        expected_kind = ("CREATE_TASK" if i==1 else "QUESTION" if i in (2,4,len(trace["turns"])) else "IMPROVE")
        expected_target = target if target else "new"
        prior_tasks = {o["id"]:o for o in (await f.state())["tasks"]}
        raw,marked=[],[]
        annotate=relation_quality.annotate
        def capture(ops):
            annotate(ops)
            marked.extend(edge_snapshot(ops))
        text=t["request"]["content"]
        answer=await f.submit(text,routing="auto",task_id=target)
        calls=t["calls"]
        previous=before
        changed=[]
        research=0
        if t["task"]:
            if target:
                assert answer["task_id"]==target
            target=answer["task_id"]
            outputs=[call["payload"]["output"]["choices"][0]["message"] for call in calls]
            for output in outputs:
                raw.extend(json.loads(output["content"]).get("relations",[]))
            with patch.object(relation_quality,"annotate",capture), patch.dict(os.environ,STUDIO_FAST_BRAINSTORM="1",STUDIO_STREAM_DRAFTS="1"):
                with Script(*outputs) as mock:
                    assert await run_once(f.sessions,f.worker)
            assert len(mock.bodies)==len(calls)
            current=next(o for o in (await f.state())["tasks"] if o["id"]==target)
            assert current["status"]=="REVIEW", (i,current["status"])
            before=current["operations"]
            assert before[:len(previous)]==previous
            old_defs,old_edges=index(original)
            original=t["task"]["operations"]
            defs,edges=index(original)
            changed=[label for label in old_defs if old_defs[label]!=defs.get(label)]
            current_defs,current_edges=index(before)
            assert set(current_defs)==set(defs) and set(current_edges)==set(edges)
            if stamp=="170940" and i==7:
                assert "光伏电池" in changed
                assert current_defs["光伏电池"]==index(previous)[0]["光伏电池"]
            async with f.sessions() as db:
                steps=await rows(db,"SELECT step_key FROM studio_agent_step WHERE task_id=:task AND revision=:n",
                                 task=target,n=current["revision"])
            research=sum(s["step_key"].startswith("research/") and s["step_key"].endswith("/model") for s in steps)
        else:
            assert answer.get("answer") and "task_id" not in answer
        state=await f.state()
        assert state["knowledge_revision"]==initial_revision
        d=answer["context"]
        strict = (answer["intent"]==t["response"]["intent"] and not any(o not in before for o in previous)
                  and state["knowledge_revision"]==t["knowledge_revision"]
                  and (bool(t["task"]) or not calls and bool(answer.get("answer"))))
        changed_tasks=[o["id"] for o in state["tasks"] if o!=prior_tasks.get(o["id"])]
        assert answer["actions"][0]["kind"]==expected_kind
        assert changed_tasks == ([] if expected_kind=="QUESTION" else [target])
        ledger.append(dict(strict=strict,expected_intent=expected_kind,expected_target=expected_target,
            planned_target=d["topic_id"] or "new",scheduled_target=answer.get("task_id"),actually_modified=changed_tasks,created_tasks=[k for k in changed_tasks if k not in prior_tasks],
            raw_relations=raw,marked_relations=marked,candidate_relations=edge_snapshot(before),
turn=i,input=text,route=d["source"],planner=d["planner"],kind=answer["actions"][0]["kind"],
            target=target,refs=d["references"],messages=d["messages"],labels=d["labels"],
            provider_calls=len(calls),paid_calls=0,original_tokens=sum(c["payload"]["output"]["usage"]["total_tokens"] for c in calls),
            research_rounds=research,previous_size=len(previous),size=len(before),old_fields_changed=changed,
            unauthorized_changes=[o["id"] for o in previous if o not in before],
            added=[o["label"] for o in before[len(previous):]],formal_revision=state["knowledge_revision"],
            semantic_flags=[(o["label"],o["semantic_review"]) for o in before[len(previous):] if o.get("semantic_review")]))
    if report:=os.getenv("STUDIO_CONVERSATION_REPORT"):
        out=Path(report)
        out.mkdir(parents=True,exist_ok=True)
        (out/(stamp+".json")).write_text(json.dumps(ledger,ensure_ascii=False,indent=2),encoding="utf8")


@scenario
async def test_baseline(f):
    await replay(f,"133329")


@scenario
async def test_incremental(f):
    await replay(f,"170940")
