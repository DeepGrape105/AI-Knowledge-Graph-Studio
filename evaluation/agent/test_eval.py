import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

import runner
from grader import Case, aggregate, check_tools, grade, prf
from runtime import mock_reply
from studio.agent import TOOLS

DATA, CASES = runner.load()


def artifact(name):
    c = CASES[name]
    body = {"messages": [{"role":"system","content":"sys"},
                         {"role":"user","content":json.dumps(c.delivery, ensure_ascii=False)}]}
    reply = mock_reply(c, "generate", body)
    calls = [{"stage":"generate","body":body,"reply":reply}]
    if not c.source:
        calls.insert(0, {"stage":"research","body":body,"reply":{}})
    return dict(completed=True, calls=calls, query="", observations=[], operations=[], entity_ids=[])


def test_manifest():
    assert len(CASES) == 28
    assert {c.split for c in CASES.values()} == {"dev","holdout"}
    with pytest.raises(ValueError):
        Case(**{**CASES["follow"].model_dump(),"reference":"unverified"})


@pytest.mark.parametrize("case,failure", [
    ("direction","direction"), ("wrong-value","value"), ("wrong-condition","condition"),
    ("invented","authentic"), ("duplicate","unique"), ("rejected","utilization")])
def test_negative_controls(case, failure):
    assert failure in grade(CASES[case], artifact(case))["failures"]


def test_prf_and_aliases():
    scores = prf(["a","b","a"],["a","c"])
    assert scores["f1"] == scores["precision"] == scores["recall"] == .5
    assert prf([],[])["f1"] == 1
    c = CASES["document"]
    t = artifact(c.id)
    answer = t["calls"][-1]["reply"]
    data = json.loads(answer["content"])
    data["concepts"][1]["label"] = "辐射光能"
    answer["content"] = json.dumps(data)
    assert not grade(c,t)["checks"]["concept"]
    assert grade(c,t,{"辐射光能":"光能"})["status"] == "pass"


def test_judge_does_not_override_structure():
    c = CASES["unsupported"]
    t = artifact(c.id)
    score = grade(c,t)
    assert score["pending"] and score["coverage"] == 1 and score["checks"]["authentic"]
    assert not grade(c,t,judge=lambda *_:False)["checks"]["judge"]
    assert grade(c,t,judge=lambda *_:True)["status"] == "fail"
    assert grade(CASES["exception"],artifact("exception"))["status"] == "pending"


def test_bad_endpoint_and_missing_generation():
    t = artifact("document")
    t["calls"][0]["reply"]["content"] = t["calls"][0]["reply"]["content"].replace('"target": 1','"target": 42')
    assert not grade(CASES["document"],t)["checks"]["structure"]
    t["calls"].clear()
    assert not grade(CASES["document"],t)["checks"]["delivery"]


def test_tool_order_and_arguments():
    c = deepcopy(CASES["search"])
    c.required.append(("search_graph",{"query":"风力"}))
    c.tools = list(reversed(c.required))
    t = artifact("search")
    call = t["calls"][0]
    call["body"]["tools"] = TOOLS
    call["reply"] = mock_reply(c, "research", call["body"])
    t["observations"] = [dict(tool=n,input=a,output={}) for n,a in c.required]
    assert check_tools(c,t) == []
    call["reply"]["tool_calls"][0]["function"]["arguments"] = "{}"
    assert "tool_arguments" in check_tools(c,t)


def test_aggregate_and_pending():
    records = [dict(case=k,score=dict(status=s,checks={})) for k, values in
               {"a":["fail","pass"],"b":["pass","pass"],"c":["pending","fail"]}.items() for s in values]
    a = aggregate(records)
    assert (a["first"],a["overall"],a["pass_at_k"],a["pass_power_k"]) == (1/3,.5,2/3,1/3)
    with pytest.raises(ValueError):
        aggregate(records[:-1])


def test_live_guard(monkeypatch):
    args = SimpleNamespace(mode="live",allow_paid=False,model="fixture",context=64000,max_calls=1,max_tokens=1)
    monkeypatch.setenv("SILICONFLOW_API_KEY","test-only")
    with pytest.raises(ValueError):
        runner.configure(args)
    args.allow_paid = True
    monkeypatch.delenv("SILICONFLOW_API_KEY")
    with pytest.raises(ValueError):
        runner.configure(args)


def test_replay_fails_closed():
    with pytest.raises(ValueError, match="duplicate"):
        runner.report(dict(trials=[], k=1, split="dev",dataset_hash=runner.digest(DATA)),CASES,DATA)
    with pytest.raises(ValueError, match="mismatch"):
        runner.report(dict(dataset_hash="stale"),CASES,DATA)
