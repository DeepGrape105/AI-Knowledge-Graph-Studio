import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from studio import workflow
from studio.agent import Agent
from studio.candidates import offline_document
from studio.chunk_runtime import extraction_inputs
from studio.db import execute, one
from studio.provider import Budget, Provider
from studio.candidate_draft import CandidateDraft
from studio.worker import run_once
from test_step_execution import attach
from test_studio import scenario


def agent_for_hashes(monkeypatch):
    monkeypatch.setenv("STUDIO_MODEL_URL", "https://model.invalid/v1/chat/completions")
    monkeypatch.setenv("STUDIO_MODEL_NAME", "fixture-model")
    monkeypatch.delenv("STUDIO_MODEL_JSON_SCHEMA", raising=False)
    monkeypatch.delenv("STUDIO_MODEL_NO_THINKING", raising=False)
    run = {"graph_id": uuid4(), "base_knowledge_revision": 7, "instructions": ["extract"],
           "generation": 1, "lease_owner": uuid4(), "claim_count": 1}
    return Agent(None, run, Provider(None, Budget()), None, None, None, None)


def test_online_chunk_hash_covers_actual_prompt_schema_profile_content_and_upstream(monkeypatch):
    agent = agent_for_hashes(monkeypatch)
    chunk = {"id": uuid4(), "document_id": uuid4(), "document_sha256": "document", "content_sha256": "chunk",
             "content": "First source", "start_offset": 0, "end_offset": 12, "page_start": 1, "section_path": "A"}
    context = {"subgraph": {"concepts": [{"label": "upstream"}]}, "instructions": ["extract"]}

    def identity(source=chunk, ctx=context):
        return extraction_inputs(agent, ctx, [source])[0][0]

    baseline, predecessor = identity()
    assert predecessor is None
    agent.run.update(generation=19, lease_owner=uuid4(), claim_count=8)
    assert identity() == (baseline, predecessor)
    assert identity({**chunk, "content": "Changed bytes"})[0] != baseline
    assert identity({**chunk, "document_sha256": "different document"})[0] != baseline
    assert identity(ctx={**context, "dependency_results": ["changed"]})[0] != baseline
    agent.run["base_knowledge_revision"] += 1
    assert identity()[0] != baseline
    agent.run["base_knowledge_revision"] -= 1
    with monkeypatch.context() as patch:
        patch.setenv("STUDIO_MODEL_NAME", "replacement-model")
        patch.setenv("STUDIO_MODEL_JSON_SCHEMA", "1")
        assert identity()[0] != baseline
    with monkeypatch.context() as patch:
        render = agent.generation_messages

        def changed_prompt(*args):
            messages = render(*args)
            messages[0]["content"] = "Changed system instructions. " + messages[0]["content"]
            return messages

        patch.setattr(agent, "generation_messages", changed_prompt)
        changed, incompatible = identity()
        assert changed != baseline and incompatible is None
    with monkeypatch.context() as patch:
        schema = CandidateDraft.model_json_schema()
        patch.setattr(CandidateDraft, "model_json_schema", lambda: {**schema, "description": "new schema"})
        assert identity()[0] != baseline


def test_graph_tool_identity_ignores_owner_changes_and_tracks_tool_args_and_embedding_profile(monkeypatch):
    agent = agent_for_hashes(monkeypatch)
    seen = []

    async def step(identity, _operation, **_options):
        seen.append(identity)
        return {"id": uuid4(), "result": {"output_json": "{}"}}

    monkeypatch.setattr(agent, "step", step)

    async def verify():
        for query in ("one", "one", "two", "one"):
            await agent.observe("research/1/tool/1", "search_graph", {"query": query}, tool=True)
            agent.run.update(generation=12, lease_owner=uuid4())
            if query == "two":
                monkeypatch.setenv("STUDIO_EMBEDDING_URL", "https://embedding.invalid/v1/embeddings")
                monkeypatch.setenv("STUDIO_EMBEDDING_MODEL", "embedding-v2")

    asyncio.run(verify())
    assert seen[0] == seen[1] and seen[2] != seen[0] and seen[3] != seen[0]


def test_generate_identity_tracks_research_output_and_validate_hashes_actual_source(monkeypatch):
    agent = agent_for_hashes(monkeypatch)
    seen = []

    async def step(identity, _operation):
        seen.append(identity)
        return {"result": {}}

    monkeypatch.setattr(agent, "step", step)
    ctx = {"subgraph": {}, "instructions": ["topic"]}
    research = [{"role": "tool", "content": "first result", "tool_call_id": "one"}]
    asyncio.run(agent.generate_candidate(ctx, research))
    agent.run.update(generation=17, lease_owner=uuid4())
    asyncio.run(agent.generate_candidate(deepcopy(ctx), deepcopy(research)))
    asyncio.run(agent.generate_candidate(ctx, [{**research[0], "content": "changed result"}]))
    assert seen[0] == seen[1] and seen[2] != seen[0]
    first = workflow.validation_source({"content": "first", "content_sha256": "unchanged label"})
    changed = workflow.validation_source({"content": "changed", "content_sha256": "unchanged label"})
    assert first != changed and "content" not in first


@scenario
async def test_matching_online_v38_chunk_step_preserves_existing_success(f):
    task = await attach(f, "# A\n电池用于储能。")
    runtime = workflow.plan_chunks

    async def seed_v33(agent, context, chunks):
        (chunk,) = chunks
        (identity, previous), = extraction_inputs(agent, context, chunks)[0]
        assert previous is None
        async with f.sessions.begin() as db:
            await agent.lock(db)
            await execute(db, """INSERT INTO studio_agent_step(id,task_id,revision,step_key,input_hash,
                 document_id,chunk_id,status,attempt_count,last_attempt_no,result)
                 VALUES (:id,:task,1,:key,:hash,:doc,:chunk,'SUCCEEDED',2,2,:result)""",
                          id=uuid4(), task=agent.run["task_id"], key=identity.key, hash=identity.input_hash,
                          doc=chunk["document_id"], chunk=chunk["id"], result=offline_document(chunk["content"]),
                          json_fields=("result",))
        return await runtime(agent, context, chunks)

    async def must_reuse(*_args, **_kwargs):
        pytest.fail("the compatible V38 model result was called again")

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("STUDIO_MODEL_URL", "https://model.invalid/v1/chat/completions")
        patch.setenv("STUDIO_MODEL_NAME", "fixture-model")
        patch.setattr(workflow, "plan_chunks", seed_v33)
        patch.setattr(Agent, "generate", must_reuse)
        assert await run_once(f.sessions, f.worker)
    assert (await f.state())["tasks"][0]["status"] == "REVIEW"
    async with f.sessions() as db:
        saved = await one(db, """SELECT s.attempt_count,b.model_calls FROM studio_agent_step s
            JOIN studio_agent_run r ON r.task_id=s.task_id JOIN studio_run_budget b ON b.run_id=r.id
            WHERE s.task_id=CAST(:task AS uuid) AND s.chunk_id IS NOT NULL""", task=task["task_id"])
    assert saved == {"attempt_count": 2, "model_calls": 0}
