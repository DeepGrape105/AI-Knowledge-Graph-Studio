import json
from copy import deepcopy
from uuid import UUID, uuid4

from . import hybrid
from .assertions import verify_target
from .changesets import verify_entities
from .db import execute, one, rows
from .documents import sha256
from .evidence import candidate_citations, locate
from .retrieval import require_current_graph
from .step_executor import StepFailed


async def load_observations(db, run, ids):
    records = await rows(db, """SELECT id,result FROM studio_agent_step WHERE task_id=:task AND revision=:revision
        AND status='SUCCEEDED' AND id=ANY(CAST(:ids AS uuid[]))""",
                         task=run["task_id"], revision=run["revision"], ids=ids)
    by_id = {row["id"]: row["result"] for row in records}
    if set(ids) != by_id.keys():
        raise StepFailed("OBSERVATION_MISSING")
    return [(result["tool"], result["input"], json.loads(result["output_json"]))
            for result in (by_id[id_] for id_ in ids)]


def observed_assertions(observations):
    return {str(assertion["id"]) for name, _, output in observations if name == "search_graph"
            for assertion in output["assertions"]}


async def insert_observation(db, run, name, arguments, output):
    observation = uuid4()
    await execute(db, """INSERT INTO studio_tool_observation(id,run_id,revision,generation,tool,input,output)
        VALUES (:id,:run,:revision,:generation,:tool,:args,:output)""",
                  id=observation, run=run["id"], revision=run["revision"], generation=run["generation"],
                  tool=name, args=arguments, output=output, json_fields=("args", "output"))
    return observation


async def bind_document_observations(db, run, operations, document_reads):
    citations = list(candidate_citations(operations))
    if not citations and not document_reads:
        return
    source = await one(db, """SELECT a.document_id FROM studio_attachment a JOIN studio_task_revision v
        ON v.attachment_message_id=a.message_id WHERE v.task_id=:task AND v.number<=:revision
        AND a.purged_at IS NULL ORDER BY v.number DESC LIMIT 1""", task=run["task_id"], revision=run["revision"])
    if not source or not source["document_id"]:
        raise StepFailed("SOURCE_CHANGED")
    if any(citation["chunk_id"] not in document_reads for citation in citations):
        raise StepFailed("SOURCE_CHANGED")
    chunk_ids = [UUID(id_) for id_ in document_reads]
    chunks = await rows(db, """SELECT d.id AS document_id,d.content_sha256 AS document_sha256,d.original_filename,
        c.id,c.content,c.content_sha256,c.start_offset,c.end_offset,c.page_start,c.section_path,c.sequence_no
        FROM v1_document_import d JOIN v1_document_chunk c ON c.document_id=d.id
        WHERE d.id=:document AND d.graph_id=:graph AND d.owner_user_id=:owner AND d.payload_purged_at IS NULL
        AND c.status='EXTRACTED' AND c.id=ANY(CAST(:chunks AS uuid[])) ORDER BY c.sequence_no FOR SHARE OF d,c""",
                        document=source["document_id"], graph=run["graph_id"], owner=run["owner_user_id"],
                        chunks=chunk_ids)
    sources = {str(chunk["id"]): chunk for chunk in chunks}
    if (len(sources) != len(chunk_ids)
            or any(sha256(chunk["content"].encode()) != chunk["content_sha256"]
                   or chunk["content_sha256"] != document_reads[str(chunk["id"])] for chunk in chunks)):
        raise StepFailed("SOURCE_CHANGED")
    for citation in citations:
        chunk = sources[citation["chunk_id"]]
        try:
            begin = (citation["start"] - chunk["start_offset"]) * 2
            end = (citation["end"] - chunk["start_offset"]) * 2
            if not 0 <= begin < end or citation["end"] > chunk["end_offset"]:
                raise ValueError("Invalid document citation offsets")
            quote = chunk["content"].encode("utf-16-le")[begin:end].decode("utf-16-le")
            if sha256(quote.encode()) != citation.pop("quote_sha256"):
                raise ValueError("Document quote has changed")
            citation["quote"] = quote
            valid = locate(chunk, quote, None)
        except ValueError as error:
            raise StepFailed("SOURCE_CHANGED") from error
        if valid != citation or valid["end"] > chunk["end_offset"]:
            raise StepFailed("SOURCE_CHANGED")
    bound = {}
    for chunk in chunks:
        id_ = str(chunk["id"])
        bound[id_] = str(await insert_observation(db, run, "read_document", {"sequence": chunk["sequence_no"] + 1},
                                                  {"document_id": str(chunk["document_id"]), "chunk_id": id_,
                                                   "sha256": chunk["content_sha256"]}))
    for citation in citations:
        citation["observation_id"] = bound[citation["chunk_id"]]


async def stage_publication(db, run, operations, observation_ids, document_reads):
    await require_current_graph(db, run)
    observations = await load_observations(db, run, observation_ids)
    observed = observed_assertions(observations)
    operations = deepcopy(operations)
    # Previously validated assertion updates must still be identical and pass verify_target below.
    edit = run.get("edit") or {}
    if edit.get("snapshot_hash"):
        prior = await one(db, """SELECT operations FROM studio_change_set WHERE task_id=:task
             AND revision<:revision AND snapshot_hash=:digest AND status='SUPERSEDED'""",
             task=run["task_id"],revision=run["revision"],digest=edit["snapshot_hash"])
        if not prior:
            raise StepFailed("STALE_GRAPH")
        for old in prior["operations"]:
            if old.get("target_id"):
                before = deepcopy(old)
                for citation in candidate_citations([before]):
                    citation["observation_id"] = None
                    citation["quote_sha256"] = sha256(citation.pop("quote").encode())
                if before in operations:
                    observed.add(old["target_id"])
    await verify_entities(db, run["graph_id"], operations)
    for operation in operations:
        target = operation.get("target_id")
        if target and not operation.get("duplicate") and target not in observed:
            raise StepFailed("OBSERVATION_MISSING")
        await verify_target(db, run["graph_id"], operation)
    for name, arguments, output in observations:
        if name in ("read_document","search_graph"):
            await hybrid.verify(db,run,output)
        await insert_observation(db, run, name, arguments, output)
    await bind_document_observations(db, run, operations, document_reads)
    return operations
