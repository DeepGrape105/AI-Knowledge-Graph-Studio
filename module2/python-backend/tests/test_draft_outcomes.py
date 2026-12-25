import json
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from studio.candidate_draft import CandidateDraft, compile_draft
from studio.db import one, rows
from studio.provider import Provider
from studio.worker import run_once
from test_studio import scenario
from test_step_execution import attach

REPLIES = Path(__file__).with_name("v37-replies.json")


def previous(case):
    return json.loads(REPLIES.read_text(encoding="utf8"))[case]


def draft(**values):
    return CandidateDraft(outcome="CANDIDATES", **values)


@pytest.mark.parametrize("case", ["follow", "rejected", "tail", "isolation", "duplicate", "invalid-args"])
def test_v37_unexplained_empty_is_never_success(case):
    data = json.loads(previous(case)["content"])
    with pytest.raises(ValueError, match="Empty draft"):
        compile_draft(draft(**data))


@pytest.mark.parametrize("case", ["long","document","process","wrong-value"])
def test_v37_invalid_structure_not_silently_repaired(case):
    with pytest.raises(ValueError):
        compile_draft(draft(**json.loads(previous(case)["content"])))


def test_named_refs_and_facts():
    process = dict(description="晴天甲泵输送5升水", conditions=["晴天"], quantities=["5升"],
                   participants=[dict(mention="泵",role="ACTOR",concept="甲泵"),
                                 dict(mention="水",role="TARGET",concept="水")],
                   relations=[dict(source="泵",target="水",predicate="PRECEDES")])
    data = dict(concepts=[dict(label=s) for s in ["水","晴天","甲泵"]],
                relations=[dict(source="甲泵",target="水",label="输送",category="RELATED_TO")],
                assertions=[process])
    graph = compile_draft(draft(**data))
    assert graph["relations"][0]["source"] == 2
    assert graph["assertions"][0]["participants"][0]["concept"] == 2
    assert graph["assertions"][0]["relations"][0]["source"] == 0
    process["relations"][0]["target"] = "晴天"
    with pytest.raises(ValueError,match="resolve exactly once"):
        compile_draft(draft(**data))
    process["description"] = "甲泵输送水"
    with pytest.raises(ValueError,match="quantities"):
        compile_draft(draft(**data))


class Script:
    def __init__(self, *answers):
        self.answers = iter(answers)
        self.bodies = []

    def __enter__(self):
        self.patch = pytest.MonkeyPatch()
        self.patch.setenv("STUDIO_MODEL_URL", "https://fixture.invalid")
        self.patch.setenv("STUDIO_MODEL_NAME", "fixture")

        async def post(provider, endpoint, body, *args):
            self.bodies.append(body)
            answer = next(self.answers)
            return httpx.Response(200, json={"choices":[{"message":answer}],"usage":{"total_tokens":12}})

        self.patch.setattr(Provider,"post",post)
        return self

    def __exit__(self,*args):
        self.patch.undo()


def reply(**values):
    return {"content":json.dumps(values,ensure_ascii=False)}


READY = {"content":"ready"}
GOOD = reply(outcome="CANDIDATES",concepts=[{"label":"海风"}])


@scenario
async def test_clarification_and_resume(f):
    task = await f.submit("海风")
    with Script(READY,previous("follow"),reply(outcome="NEED_CLARIFICATION",message="哪个海域？")) as script:
        assert await run_once(f.sessions,f.worker)
    state = await f.state()
    row = state["tasks"][0]
    assert row["status"]=="RESPONDED" and row["outcome"]=="NEED_CLARIFICATION"
    assert not row["change_set_id"] and state["messages"][-1]["content"]=="哪个海域？"
    assert len(script.bodies)==3 and "outcome" in script.bodies[-1]["messages"][-1]["content"]
    updated = await f.submit("补充当前选中的任务，东海",task_id=task["task_id"])
    assert updated["task_id"]==task["task_id"] and updated["revision"]==2
    with Script(READY, GOOD) as more:
        assert await run_once(f.sessions,f.worker)
    assert "哪个海域" in more.bodies[0]["messages"][1]["content"]
    row=(await f.state())["tasks"][0]
    assert row["status"]=="REVIEW" and row["outcome"]=="CANDIDATES"
    url,body=f.finalize(row)
    assert (await f.client.post(url,json=body)).status_code==200


@scenario
async def test_document_repair_with_evidence(f):
    await attach(f,"叶绿体吸收光能。")
    corrected = reply(outcome="CANDIDATES",concepts=[{"label":"叶绿体","quotes":["叶绿体吸收光能"]}])
    with Script(previous("document"),corrected) as script:
        assert await run_once(f.sessions,f.worker)
    row=(await f.state())["tasks"][0]
    assert row["status"]=="REVIEW" and row["operations"][0]["evidence"][0]["quote"]=="叶绿体吸收光能"
    assert len(script.bodies)==2
    async with f.sessions() as db:
        saved=await rows(db,"SELECT step_key,status FROM studio_agent_step WHERE task_id=:task AND chunk_id IS NOT NULL",
                         task=row["id"])
    assert len(saved)==2 and all(s["status"]=="SUCCEEDED" for s in saved)


@scenario
async def test_reasoned_document_abstention(f):
    await attach(f,"仅供排版。")
    with Script(reply(outcome="INSUFFICIENT_EVIDENCE",message="该文档没有相关事实，请补充资料。")):
        assert await run_once(f.sessions,f.worker)
    row=(await f.state())["tasks"][0]
    assert row["outcome"]=="INSUFFICIENT_EVIDENCE" and row["operations"] is None


@scenario
async def test_tool_repair_and_no_change(f):
    task=await f.submit("湿地")
    assert await run_once(f.sessions,f.worker)
    await f.submit("补充当前选中的任务，核对历史",task_id=task["task_id"])
    fix={"tool_calls":[{"id":"retry","function":{"name":"read_task_context",
          "arguments":json.dumps(dict(scope="task",resource="instruction",revision=1))}}]}
    bad=previous("exception")
    bad["tool_calls"][0]["function"]["arguments"]=json.dumps(dict(scope="task",resource="feedback",revision=1))
    with Script(bad,fix,READY,reply(outcome="NO_CHANGE",message="核查后无需新增。")) as script:
        assert await run_once(f.sessions,f.worker)
    row=(await f.state())["tasks"][0]
    assert row["outcome"]=="NO_CHANGE" and not row["change_set_id"]
    assert len(script.bodies)==4 and "instruction" in script.bodies[1]["messages"][-1]["content"]
    assert script.bodies[2]["messages"][-1]["role"]=="tool"


@scenario
async def test_no_unbounded_repair(f):
    await f.submit("海风")
    with Script(READY,previous("tail"),previous("tail")) as script:
        assert await run_once(f.sessions,f.worker)
    assert len(script.bodies)==3 and (await f.state())["tasks"][0]["status"]=="FAILED"

@scenario
async def test_repair_committed_then_lease_lost(f):
    from studio.step_executor import LeaseLost, StepExecutor
    from test_workflow_replay import expire

    task = await f.submit("海风")
    complete = StepExecutor.complete
    lost = []

    async def interrupt(self, *args, **kwargs):
        state = await complete(self, *args, **kwargs)
        if state["step_key"] == "generate/repair" and state["status"] == "SUCCEEDED":
            lost.append(True)
            raise LeaseLost
        return state

    with Script(READY, previous("duplicate"), GOOD) as script:
        with patch.object(StepExecutor,"complete",interrupt):
            assert await run_once(f.sessions,f.worker)
        assert lost == [True]
        await expire(f,task["run_id"])
        assert await run_once(f.sessions,f.worker)
    assert len(script.bodies)==3
    assert (await f.state())["tasks"][0]["status"]=="REVIEW"
    async with f.sessions() as db:
        counts=await one(db,"SELECT model_calls FROM studio_run_budget WHERE run_id=:r",r=task["run_id"])
    assert counts["model_calls"]==3


@scenario
async def test_repair_budget_denied_before_dispatch(f):
    await f.submit("海风")
    with Script(READY,previous("isolation")) as script:
        script.patch.setenv("STUDIO_AGENT_RUN_MAX_MODEL_CALLS","2")
        assert await run_once(f.sessions,f.worker)
    assert len(script.bodies)==2
    row=(await f.state())["tasks"][0]
    assert row["status"]=="FAILED" and not row["outcome"]
    async with f.sessions() as db:
        step=await one(db,"SELECT error_code FROM studio_agent_step WHERE task_id=:t AND step_key='generate/repair'",
                       t=row["id"])
    assert step["error_code"]=="RUN_MODEL_BUDGET"


@scenario
async def test_no_quote_invention_after_correction(f):
    await attach(f,"叶绿体吸收光能。")
    wrong=reply(outcome="CANDIDATES",concepts=[dict(label="叶绿体",quotes=["产生光能"])])
    with Script(wrong,wrong) as script:
        assert await run_once(f.sessions,f.worker)
    assert len(script.bodies)==2
    assert "引文" in script.bodies[1]["messages"][-1]["content"]
    assert (await f.state())["tasks"][0]["status"]=="FAILED"

@scenario
async def test_chunk_repair_replay_after_commit(f):
    from studio.step_executor import LeaseLost, StepExecutor
    from test_workflow_replay import expire

    task = await attach(f,"叶绿体吸收光能。")
    complete = StepExecutor.complete
    lost = []

    async def interrupt(self, *args, **kwargs):
        state = await complete(self, *args, **kwargs)
        if state["step_key"].startswith("document.repair/") and state["status"] == "SUCCEEDED":
            lost.append(True)
            raise LeaseLost
        return state

    fixed = reply(outcome="CANDIDATES", concepts=[dict(label="光能",quotes=["吸收光能"])])
    with Script(previous("document"),fixed) as script:
        with patch.object(StepExecutor,"complete",interrupt):
            assert await run_once(f.sessions,f.worker)
        assert lost == [True]
        await expire(f,task["run_id"])
        assert await run_once(f.sessions,f.worker)
    assert len(script.bodies)==2 and (await f.state())["tasks"][0]["status"]=="REVIEW"


@scenario
async def test_tool_repair_cannot_redirect_scope(f):
    task=await f.submit("湿地")
    assert await run_once(f.sessions,f.worker)
    await f.submit("补充当前选中的任务，核对历史",task_id=task["task_id"])
    bad=previous("exception")
    fix={"tool_calls":[{"id":"retry","function":{"name":"read_task_context",
          "arguments":json.dumps(dict(scope="parent",resource="instruction",revision=2))}}]}
    with Script(bad,fix) as script:
        assert await run_once(f.sessions,f.worker)
    assert len(script.bodies)==2 and (await f.state())["tasks"][0]["status"]=="FAILED"


def test_quantity_and_condition_guard():
    fact = dict(description="晴天甲泵输送50升水",quotes=["晴天甲泵输送5升水"],
                participants=[dict(role="ACTOR",mention="甲泵"),dict(role="TARGET",mention="水")])
    with pytest.raises(ValueError,match="measured values"):
        compile_draft(draft(assertions=[fact]),{"content":"晴天甲泵输送5升水"})
    fact["description"]="甲泵输送5升水"
    fact["conditions"]=["晴天"]
    with pytest.raises(ValueError,match="conditions"):
        compile_draft(draft(assertions=[fact]),{"content":"晴天甲泵输送5升水"})
