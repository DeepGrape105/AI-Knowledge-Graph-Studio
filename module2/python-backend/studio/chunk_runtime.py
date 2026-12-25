import asyncio
import json
import os
from dataclasses import dataclass

from .agent import encoded
from .candidate_draft import CandidateDraft
from .candidates import combine
from .db import execute, fingerprint, rows
from .documents import sha256
from .schemas import CandidateGraph
from .step_executor import StepInput, StepWaiting

@dataclass
class ChunkBatch:
    entries: list[tuple[dict, StepInput]]
    saved: dict[str, dict]
    pending: list[tuple[dict, StepInput]]
    legacy: dict


class ChunkFailures(Exception):
    def __init__(self, causes):
        self.causes = causes


def extraction_inputs(agent, context, chunks):
    schema = (CandidateDraft if agent.provider.url else CandidateGraph).model_json_schema()
    model = os.getenv("STUDIO_MODEL_NAME")
    url = agent.provider.url
    settings = {name: os.getenv(name) == "1" for name in ("STUDIO_MODEL_JSON_SCHEMA", "STUDIO_MODEL_NO_THINKING")}
    common = fingerprint({"version": "chunk-extraction-v2", "context": json.loads(encoded(context)),
                          "model": model, "url": url, "settings": settings, "schema": schema,
                          "instructions": agent.run["instructions"],
                          "base_knowledge_revision": agent.run["base_knowledge_revision"],
                          "max_output_tokens": agent.provider.budget.max_output})
    identities = []
    for chunk in chunks:
        previous = fingerprint([common, chunk["document_sha256"], chunk["content_sha256"], chunk["content"],
                                chunk["start_offset"], chunk["end_offset"], chunk["page_start"], chunk["section_path"]])
        digest = previous
        if url:
            messages = agent.generation_messages(context, [], chunk)
            digest = fingerprint(["chunk-draft-v2", agent.protocol, previous, messages])
            previous = None  # The V38 wire contract cannot import numeric V33 responses.
        identities.append((StepInput(f"document.extract/{chunk['id']}", digest, chunk["document_id"], chunk["id"]),
                           previous))
    # V31 did not record these settings. Import old checkpoints only in the default configuration.
    legacy = None
    if not url:
        legacy = fingerprint([encoded(context), url, model, schema, "chunk-extraction-v1"])
    return identities, legacy


def repair_identity(agent, context, chunk, identity, correction):
    messages = agent.generation_messages(context, [], chunk, repair=correction)
    return StepInput(f"document.repair/{identity.chunk_id}",
                     fingerprint(["chunk-repair-v2", identity.input_hash, correction, messages]),
                     identity.document_id, identity.chunk_id)


async def plan_chunks(agent, context, chunks):
    run = agent.run
    inputs, legacy_hash = extraction_inputs(agent, context, chunks)
    async with agent.sessions() as db:
        checkpoints = await rows(db, """SELECT step_key,input_hash,result,status,error_code,next_attempt_at,
            next_attempt_at<=clock_timestamp() AS due FROM studio_agent_step
            WHERE task_id=:task AND revision=:revision AND chunk_id IS NOT NULL""",
                                 task=run["task_id"], revision=run["revision"])
        legacy = []
        if legacy_hash:
            legacy = await rows(db, """SELECT chunk_id,result,attempts,error_code FROM studio_chunk_extraction
                WHERE task_id=:task AND revision=:revision AND pipeline_hash=:hash""",
                                task=run["task_id"], revision=run["revision"], hash=legacy_hash)
    by_identity = {(row["step_key"], row["input_hash"]): row for row in checkpoints}
    states = {}
    for chunk, (identity, _) in zip(chunks, inputs):
        state = by_identity.get((identity.key, identity.input_hash), {})
        correction = (state.get("result") or {}).get("correction")
        if correction:
            retry = repair_identity(agent, context, chunk, identity, correction)
            state = by_identity.get((retry.key, retry.input_hash), {})
        states[identity.key] = state
    entries = [(chunk, identity) for chunk, (identity, _) in zip(chunks, inputs)]
    old = {row["chunk_id"]: row for row in legacy}
    pending = [(chunk, identity) for chunk, identity in entries
               if states[identity.key].get("status", "PENDING") == "PENDING" or states[identity.key].get("due")]
    limit = max(1, min(24, int(os.getenv("STUDIO_DOCUMENT_SLICE_CHUNKS", "8"))))
    return ChunkBatch(entries, states, pending[:limit], old)


async def collect_chunks(agent, batch, results):
    states = batch.saved | results
    done = sum(state.get("status") == "SUCCEEDED" for state in states.values())
    await agent.check("extracting", chunk=done, total=len(batch.entries))
    unfinished = [state for state in states.values() if state.get("status") not in {"SUCCEEDED", "FAILED"}]
    if unfinished:
        if results and all(state["status"] == "PENDING" and state["error_code"] == "MODEL_BUDGET"
                           for state in results.values()):
            raise ChunkFailures({key: "MODEL_BUDGET" for key in results})
        due = [state.get("next_attempt_at") for state in unfinished]
        raise StepWaiting(min(due) if all(due) else None)
    failures = {key: {"code": state["error_code"], "input_hash": state["input_hash"]}
                for key, state in states.items() if state["status"] == "FAILED"}
    if failures:
        raise ChunkFailures(failures)

    parts = [(states[identity.key]["result"], (chunk, None)) for chunk, identity in batch.entries]
    return parts


async def extract_one(executor, agent, context, chunk, identity, legacy):
    def validate(value):
        result = CandidateGraph.model_validate(value).model_dump(mode="json")
        combine([(result, (chunk, "validation"))])
        return result

    if legacy and legacy["result"] is not None:
        try:
            legacy = {**legacy, "result": validate(legacy["result"])}
        except ValueError:
            legacy = None

    async def operation():
        async with asyncio.timeout(float(os.getenv("STUDIO_DOCUMENT_CHUNK_TIMEOUT", "65"))):
            result = await agent.generate(context, [], chunk)
            return result if agent.provider.url and isinstance(result, dict) else validate(result)

    async def project(db, state):
        if (state.get("result") or {}).get("correction"):
            return
        # Keep the existing checkpoint table readable by compatibility consumers.
        await execute(db, """INSERT INTO studio_chunk_extraction
            (task_id,revision,document_id,chunk_id,pipeline_hash,attempts,result,error_code)
            VALUES (:task,:revision,:doc,:chunk,:hash,:attempts,NULLIF(:result,'null'::jsonb),:error)
            ON CONFLICT (task_id,revision,chunk_id) DO UPDATE SET pipeline_hash=excluded.pipeline_hash,
            attempts=excluded.attempts,result=excluded.result,error_code=excluded.error_code,updated_at=now()""",
                      task=state["task_id"], revision=state["revision"], doc=identity.document_id,
                      chunk=identity.chunk_id, hash=identity.input_hash, attempts=state["attempt_count"],
                      result=state["result"], error=state["error_code"], json_fields=("result",))

    first = await executor.execute(identity, operation, legacy=legacy, project=project)
    correction = (first.get("result") or {}).get("correction")
    if not correction:
        return first

    async def repair():
        async with asyncio.timeout(float(os.getenv("STUDIO_DOCUMENT_CHUNK_TIMEOUT", "65"))):
            return await agent.generate(context, [], chunk, repair=correction)

    return await executor.execute(repair_identity(agent, context, chunk, identity, correction),
                                  repair, project=project)
