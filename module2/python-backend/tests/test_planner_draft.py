import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from studio.db import Problem
from studio.brainstorm import empty_topic
from studio.intent import plan_message
from studio.message_plan import compile_plan
from studio.planner_draft import PlannerDraft
from studio.provider import Provider
from studio.schemas import Message


def test_empty_topic_preserves_existing_knowledge_documents_and_admission(monkeypatch):
    monkeypatch.setenv("STUDIO_FAST_BRAINSTORM", "1")
    run = dict(intent="BRAINSTORM", revision=1, base_knowledge_revision=0, instructions=["脑暴：光伏发电"])
    ctx = dict(task=dict(action="CREATE_TASK"), subgraph=dict(concepts=[]))
    assert empty_topic(run, ctx, False)
    assert not empty_topic(run, ctx, True)
    assert not empty_topic(dict(run, base_knowledge_revision=1), ctx, False)
    assert not empty_topic(dict(run, revision=2), ctx, False)
    monkeypatch.setenv("STUDIO_ADMISSION_ENABLED", "1")
    assert not empty_topic(run, ctx, False)


def test_explicit_brainstorm_skips_only_planning(monkeypatch):
    monkeypatch.setenv("STUDIO_FAST_BRAINSTORM", "1")
    monkeypatch.setenv("STUDIO_MODEL_URL", "https://example.invalid")
    monkeypatch.setenv("STUDIO_MODEL_NAME", "test")
    async def unexpected(*args, **kwargs):
        pytest.fail("A single explicit topic needs no planning request")
    monkeypatch.setattr(Provider, "request", unexpected)
    message = Message(request_id=uuid4(), content="脑暴：光伏发电")
    action, = asyncio.run(plan_message(message, {})).actions
    assert (action.kind, action.content) == ("CREATE_TASK", message.content)


def test_compound_brainstorm_reports_planner_rate_limit(monkeypatch):
    monkeypatch.setenv("STUDIO_FAST_BRAINSTORM", "1")
    monkeypatch.setenv("STUDIO_MODEL_URL", "https://example.invalid")
    monkeypatch.setenv("STUDIO_MODEL_NAME", "test")

    async def limited(*args, **kwargs):
        httpx.Response(429, request=httpx.Request("POST", "https://example.invalid")).raise_for_status()

    monkeypatch.setattr(Provider, "request", limited)
    message = Message(request_id=uuid4(), content="脑暴：光伏发电。再解释什么是逆变器？")
    with pytest.raises(Problem) as exc:
        asyncio.run(plan_message(message, {}))
    assert exc.value.code == "PLANNER_RATE_LIMITED"


def test_planner_draft_exposes_discriminated_kinds_and_no_internal_identifiers():
    schema = PlannerDraft.model_json_schema()
    action_schema = schema["properties"]["actions"]["items"]
    assert set(action_schema["discriminator"]["mapping"]) == {"QUESTION", "CREATE_TASK", "IMPROVE",
                                                                "FOLLOW_UP", "DOCUMENT"}
    assert set(schema["$defs"]["DraftImprove"]["properties"]["target"]["discriminator"]["mapping"]) == {
        "task_ref", "named_task", "selected_task", "unresolved", "none",
    }
    assert schema["$defs"]["DraftDependency"]["properties"]["action_index"]["type"] == "integer"
    encoded = json.dumps(schema)
    assert all(f'"{key}"' not in encoded for key in ("id", "action_id", "target_task_id", "task_from", "uuid",
                                                     "use_selected_task", "mode"))


@pytest.mark.parametrize("action", [
    {"kind": "QUESTION", "id": str(uuid4())},
    {"kind": "QUESTION", "mode": "STEER"},
    {"kind": "QUESTION", "timing": "redirect"},
    {"kind": "IMPROVE", "target": {"kind": "selected_task"}, "target_task_id": str(uuid4())},
    {"kind": "IMPROVE", "target": {"kind": "selected_task", "name": "另一任务"}},
    {"kind": "IMPROVE", "target": {"kind": "named_task", "name": "储能", "selected": True}},
    {"kind": "CREATE_TASK", "depends_on": [{"action_id": str(uuid4())}]},
    {"kind": "CREATE_TASK", "depends_on": [{"action_index": str(uuid4())}]},
])
def test_planner_draft_rejects_internal_fields_modes_and_mixed_targets(action):
    with pytest.raises(ValidationError):
        PlannerDraft.model_validate({"actions": [{"content": "请求", **action}]})


def test_compile_draft_resolves_ordinals_to_server_generated_ids():
    draft = PlannerDraft.model_validate({"actions": [
        {"kind": "CREATE_TASK", "content": "构建候选", "depends_on": [{"action_index": 2, "result": "ANSWER"}]},
        {"kind": "QUESTION", "content": "多少概念？"},
    ]})
    plan = compile_plan(draft)
    question, create = plan.ordered()
    assert question.kind == "QUESTION" and create.kind == "CREATE_TASK"
    assert all(len(action.id) == 32 and int(action.id, 16) >= 0 for action in plan.actions)
    assert create.depends_on[0].action_id == question.id
    assert {action.id for action in plan.actions}.isdisjoint(action.id for action in compile_plan(draft).actions)


@pytest.mark.parametrize("count", [0, 9])
def test_planner_draft_rejects_action_count_outside_limits(count):
    with pytest.raises(ValidationError):
        PlannerDraft.model_validate({"actions": [{"kind": "QUESTION", "content": "查询"}] * count})


def test_compile_draft_rejects_cycle_and_task_dependency_with_named_target():
    cyclic = PlannerDraft.model_validate({"actions": [
        {"kind": "QUESTION", "content": "查询", "depends_on": [{"action_index": 2}]},
        {"kind": "CREATE_TASK", "content": "生成", "depends_on": [{"action_index": 1}]},
    ]})
    with pytest.raises(ValueError, match="循环"):
        compile_plan(cyclic)
    mixed = PlannerDraft.model_validate({"actions": [
        {"kind": "CREATE_TASK", "content": "生成"},
        {"kind": "IMPROVE", "content": "改进", "target": {"kind": "named_task", "name": "现有任务"},
         "depends_on": [{"action_index": 1, "result": "TASK"}]},
    ]})
    with pytest.raises(ValueError, match="任务目标"):
        compile_plan(mixed)


def send_draft(monkeypatch, responses, calls, *, schema=False):
    monkeypatch.setenv("STUDIO_MODEL_URL", "https://example.invalid")
    monkeypatch.setenv("STUDIO_MODEL_NAME", "test")
    monkeypatch.setenv("STUDIO_MODEL_JSON_SCHEMA", str(int(schema)))
    pending = iter(responses)

    async def request(_self, endpoint, body, key, output_limit):
        calls.append(body)
        return {"choices": [{"message": {"content": next(pending)}}]}, 100

    monkeypatch.setattr(Provider, "request", request)
    return asyncio.run(plan_message(Message(request_id=uuid4(), content="查询储能"), {}))


@pytest.mark.parametrize("schema", [False, True])
def test_planner_normalizes_fence_and_decimal_ordinal_without_model_repair(monkeypatch, schema):
    content = json.dumps({"actions": [
        {"kind": "QUESTION", "content": "多少概念？"},
        {"kind": "CREATE_TASK", "content": "生成候选", "depends_on": [{"action_index": "1", "result": "ANSWER"}]},
    ]})
    fence = chr(96) * 3
    calls = []
    plan = send_draft(monkeypatch, [f"{fence}json\n{content}\n{fence}"], calls, schema=schema)
    assert plan.actions[1].depends_on[0].action_id == plan.actions[0].id
    assert len(calls) == 1
    response_format = calls[0]["response_format"]
    assert response_format["type"] == ("json_schema" if schema else "json_object")
    if schema:
        assert response_format["json_schema"]["name"] == "PlannerDraft"
        assert response_format["json_schema"]["schema"] == PlannerDraft.model_json_schema()


def test_planner_allows_one_comma_only_repair(monkeypatch):
    malformed = '{"actions":[{"kind":"QUESTION" "content":"查询储能"}]}'
    calls = []
    plan = send_draft(monkeypatch, [malformed, malformed.replace('" "content"', '","content"')], calls)
    assert [action.kind for action in plan.actions] == ["QUESTION"]
    assert len(calls) == 2 and calls[1]["messages"][-2]["content"] == malformed


def test_planner_rejects_repair_that_changes_target(monkeypatch):
    malformed = '{"actions":[{"kind":"IMPROVE" "content":"补充储能","target":{"kind":"unresolved"}}]}'
    corrected = malformed.replace('" "content"', '","content"').replace("unresolved", "selected_task")
    calls = []
    with pytest.raises(Problem) as error:
        send_draft(monkeypatch, [malformed, corrected], calls)
    assert (error.value.status, error.value.code) == (502, "PLANNER_PROTOCOL_ERROR")
    assert len(calls) == 2


@pytest.mark.parametrize("raw", [
    '{"actions":[{"kind":"QUESTION","kind":"CREATE_TASK","content":"查询储能"}]}',
    '{"actions":[{"kind":"QUESTION","content":"查询储能","mode":"STEER"}]}',
    '{"actions":[{"kind":"IMPROVE","content":"储能","target":{"kind":"selected_task","name":"另一个任务"}}]}',
])
def test_planner_does_not_repair_semantic_protocol_conflicts(monkeypatch, raw):
    calls = []
    with pytest.raises(Problem) as error:
        send_draft(monkeypatch, [raw], calls)
    assert (error.value.status, error.value.code) == (502, "PLANNER_PROTOCOL_ERROR")
    assert len(calls) == 1


def test_single_normalized_subject_only_skips_empty_unconstrained_research():
    edit = dict(normalization="new_subject", research="auto", strategy="add")
    run = dict(intent="BRAINSTORM", revision=1, base_knowledge_revision=0, instructions=["乐器"], edit=edit)
    ctx = dict(task=dict(action="CREATE_TASK"), subgraph=dict(concepts=[]))
    assert empty_topic(run, ctx, False)
    assert not empty_topic(run, ctx, True)
    assert not empty_topic(run, dict(ctx, dependency_results=["earlier"]), False)
    assert not empty_topic(dict(run,base_knowledge_revision=1), ctx, False)
    assert not empty_topic(dict(run,edit=dict(edit,research="required")), ctx, False)
    assert not empty_topic(dict(run,edit=dict(edit,references=["prior"])), ctx, False)


def test_planner_trailing_separator_is_local(monkeypatch):
    calls = []
    raw = '{"actions":[{"kind":"QUESTION","content":"数组 ,] 和 ,} 是什么",},],}'
    plan = send_draft(monkeypatch, [raw], calls)
    assert len(calls) == 1 and plan.actions[0].content == "数组 ,] 和 ,} 是什么"
