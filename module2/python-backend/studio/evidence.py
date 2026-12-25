from uuid import UUID, uuid4

from .db import Problem, execute, fingerprint, one
from .documents import sha256, utf16_size


def locate(chunk, quote: str, observation_id):
    start = chunk["content"].find(quote)
    if start < 0 or not quote.strip():
        raise ValueError("引文与来源分块正文不一致")
    offset = chunk["start_offset"] + utf16_size(chunk["content"][:start])
    return {
        "document_id": str(chunk["document_id"]), "chunk_id": str(chunk["id"]),
        "observation_id": str(observation_id) if observation_id is not None else None, "filename": chunk["original_filename"],
        "document_sha256": chunk["document_sha256"], "chunk_sha256": chunk["content_sha256"],
        "quote": quote, "start": offset, "end": offset + utf16_size(quote),
        "page": chunk["page_start"], "section": chunk["section_path"],
    }


def candidate_citations(operations):
    for operation in operations:
        yield from operation.get("evidence", [])
        for relation in operation.get("relations", []):
            yield from relation.get("evidence", [])


async def verify(db, candidate, graph_id, owner, citation):
    chunk = await one(db, """SELECT d.id AS document_id,d.content_sha256 AS document_sha256,
        d.original_filename,c.id,c.content,c.content_sha256,c.start_offset,c.end_offset,c.page_start,c.section_path,
        o.output
        FROM v1_document_import d JOIN v1_document_chunk c ON c.document_id=d.id
        JOIN studio_tool_observation o ON o.id=:obs AND o.run_id=:run AND o.revision=:revision
        JOIN studio_agent_run r ON r.id=o.run_id AND r.generation=o.generation
        WHERE d.id=:document AND c.id=:chunk AND d.graph_id=:graph AND d.owner_user_id=:owner
        AND d.payload_purged_at IS NULL AND o.tool='read_document' FOR SHARE OF d,c""",
        obs=UUID(citation["observation_id"]), run=candidate["run_id"], revision=candidate["revision"],
        document=UUID(citation["document_id"]), chunk=UUID(citation["chunk_id"]), graph=graph_id, owner=owner)
    if not chunk or chunk["output"] != {"document_id": citation["document_id"], "chunk_id": citation["chunk_id"],
                                        "sha256": citation["chunk_sha256"]}:
        raise Problem(409, "证据来源已清理、发生变化或未被当前运行读取")
    if sha256(chunk["content"].encode()) != chunk["content_sha256"]:
        raise Problem(409, "证据分块校验失败")
    try:
        resolved = locate(chunk, citation["quote"], citation["observation_id"])
    except ValueError as error:
        raise Problem(409, "证据引文已失效") from error
    if resolved != citation or resolved["end"] > chunk["end_offset"]:
        raise Problem(409, "证据定位已变化")


async def bind(db, candidate, graph_id, owner, operations):
    checked = set()
    for operation in operations:
        entity = UUID(operation.get("entity_id") or operation["id"])
        is_concept = operation["kind"].endswith("CONCEPT")
        for citation in operation.get("evidence", []):
            identity = fingerprint(citation)
            if identity not in checked:
                await verify(db, candidate, graph_id, owner, citation)
                checked.add(identity)
            await record_binding(db, candidate["id"], graph_id, operation["id"], citation,
                                 concept=entity if is_concept else None, relation=None if is_concept else entity)


async def record_binding(db, change_set_id, graph_id, operation_id, citation, *, concept=None, relation=None):
    # A source span has one provenance identity for an entity, or one shared identity for the graph.
    scope = "LEGACY_ENTITY" if concept or relation else "GRAPH_SHARED"
    key = fingerprint([str(graph_id), str(concept or relation), citation["chunk_id"],
                       citation["start"], citation["end"]])
    evidence = await one(db, """INSERT INTO v1_evidence
        (id,graph_id,source_id,concept_id,relation_id,locator,excerpt,verification_status,
         chunk_id,start_offset,end_offset,page_number,section_path,support_type,evidence_key,evidence_scope)
        VALUES (:id,:graph,:source,:concept,:relation,:locator,:quote,'UNVERIFIED',
                :chunk,:start,:end,:page,:section,'INFERRED',:key,:scope)
        ON CONFLICT (evidence_key) WHERE evidence_key IS NOT NULL DO NOTHING RETURNING id""",
        id=uuid4(), graph=graph_id, source=UUID(citation["document_id"]), concept=concept, relation=relation,
        locator=f"{citation['section']}:{citation['start']}-{citation['end']}",
        quote=citation["quote"], chunk=UUID(citation["chunk_id"]), start=citation["start"], end=citation["end"],
        page=citation["page"], section=citation["section"], key=key, scope=scope)
    if evidence is None:
        evidence = await one(db, "SELECT id FROM v1_evidence WHERE evidence_key=:key", key=key)
    await execute(db, """INSERT INTO studio_evidence_binding(change_set_id,operation_id,evidence_id,observation_id)
        VALUES (:change,:operation,:evidence,:obs) ON CONFLICT DO NOTHING""", change=change_set_id,
        operation=UUID(operation_id), evidence=evidence["id"], obs=UUID(citation["observation_id"]))
    return str(evidence["id"])
