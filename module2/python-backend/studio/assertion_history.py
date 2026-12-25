from uuid import UUID, uuid4

from .assertions import load
from .db import Problem, fingerprint, rows
from .documents import sha256
from .history import publish_restore, restore_replay
from .repositories import chat, graph


BINDING_KEYS = ("evidenceId", "evidenceScope", "participantRelationId", "relationType")


def binding_key(binding):
    return tuple(binding[key] for key in BINDING_KEYS)


def changes(current, target):
    result = {key: {"from": current[key], "to": target[key]} for key in ("description", "factType", "deleted")
              if current[key] != target[key]}
    for name, key in (("participants", lambda item: item["id"]), ("relations", lambda item: item["id"]),
                      ("evidenceBindings", binding_key)):
        before = {key(item): {k: v for k, v in item.items() if k != "bindingId"} for item in current[name]}
        after = {key(item): {k: v for k, v in item.items() if k != "bindingId"} for item in target[name]}
        result[name] = {
            "added": [value for item, value in after.items() if item not in before],
            "removed": [value for item, value in before.items() if item not in after],
            "modified": [{"from": before[item], "to": value} for item, value in after.items()
                         if item in before and before[item] != value],
        }
    return result


def citation_valid(fact):
    if fact["source_kind"] == "DOCUMENT_IMPORT" and not fact["document_available"]:
        return False
    if not fact["chunk_id"]:
        return True
    text = fact["chunk_content"]
    if text is None or sha256(text.encode()) != fact["chunk_hash"]:
        return False
    if fact["start_offset"] is None or fact["end_offset"] is None:
        return False
    start = fact["start_offset"] - fact["chunk_start"]
    end = fact["end_offset"] - fact["chunk_start"]
    if start < 0 or end <= start or fact["end_offset"] > fact["chunk_end"]:
        return False
    try:
        return text.encode("utf-16-le")[start * 2:end * 2].decode("utf-16-le") == fact["excerpt"]
    except UnicodeDecodeError:
        return False


async def dependencies(db, graph_id, target, *, lock=False):
    concept_ids = sorted({UUID(item["conceptId"]) for item in target["participants"] if item["conceptId"]})
    evidence_ids = sorted({UUID(item["evidenceId"]) for item in target["evidenceBindings"]})
    concepts = await rows(db, """SELECT id,label,entity_version,deleted_at IS NOT NULL AS deleted FROM v1_concept
        WHERE graph_id=:graph AND id=ANY(CAST(:ids AS uuid[])) ORDER BY id""" + (" FOR SHARE" if lock else ""),
                          graph=graph_id, ids=concept_ids)
    if lock and evidence_ids:
        # The existing Apply path locks Evidence before its Source. Document cleanup
        # locks the document and then its chunks, so acquire the same ordering.
        for sql in (
            """SELECT e.id FROM v1_evidence e WHERE e.graph_id=:graph AND e.id=ANY(CAST(:ids AS uuid[]))
               ORDER BY e.id FOR SHARE""",
            """SELECT s.id FROM v1_source_document s WHERE s.graph_id=:graph AND EXISTS (
                 SELECT 1 FROM v1_evidence e WHERE e.graph_id=s.graph_id AND e.source_id=s.id
                 AND e.id=ANY(CAST(:ids AS uuid[]))) ORDER BY s.id FOR SHARE""",
            """SELECT d.id FROM v1_document_import d WHERE d.graph_id=:graph AND EXISTS (
                 SELECT 1 FROM v1_evidence e WHERE e.graph_id=d.graph_id AND e.source_id=d.id
                 AND e.id=ANY(CAST(:ids AS uuid[]))) ORDER BY d.id FOR SHARE""",
            """SELECT c.id FROM v1_document_chunk c WHERE EXISTS (
                 SELECT 1 FROM v1_evidence e WHERE e.graph_id=:graph AND e.source_id=c.document_id
                 AND e.chunk_id=c.id AND e.id=ANY(CAST(:ids AS uuid[]))) ORDER BY c.id FOR SHARE""",
        ):
            await rows(db, sql, graph=graph_id, ids=evidence_ids)
    proofs = await rows(db, """SELECT e.id,s.id AS source_id,s.source_ref AS source_name,s.source_kind,
        e.evidence_scope,e.verification_status,e.excerpt,e.locator,e.chunk_id,e.start_offset,e.end_offset,
        e.page_number,e.section_path,e.evidence_key AS evidence_hash,
        d.raw_content IS NOT NULL AND d.payload_purged_at IS NULL AS document_available,
        d.content_sha256 AS document_hash,c.content_sha256 AS chunk_hash,c.content AS chunk_content,
        c.start_offset AS chunk_start,c.end_offset AS chunk_end
        FROM v1_evidence e JOIN v1_source_document s ON (s.graph_id,s.id)=(e.graph_id,e.source_id)
        LEFT JOIN v1_document_import d ON (d.graph_id,d.id)=(s.graph_id,s.id)
        LEFT JOIN v1_document_chunk c ON (c.document_id,c.id)=(d.id,e.chunk_id)
        WHERE e.graph_id=:graph AND e.id=ANY(CAST(:ids AS uuid[])) ORDER BY e.id""",
                       graph=graph_id, ids=evidence_ids)
    for proof in proofs:
        proof["valid"] = citation_valid(proof)
        proof.pop("chunk_content")
        for key in ("id", "source_id", "chunk_id"):
            if proof[key]:
                proof[key] = str(proof[key])
    concept_map = {str(row["id"]): {**row, "id": str(row["id"])} for row in concepts}
    proof_map = {row["id"]: row for row in proofs}
    blockers = []
    for participant in target["participants"]:
        concept_id = participant["conceptId"]
        if concept_id and (concept_id not in concept_map or concept_map[concept_id]["deleted"]):
            blockers.append({"message": f"参与概念「{participant['mentionText']}」已删除或不可用",
                             "concept_id": concept_id})
    for binding in target["evidenceBindings"]:
        proof = proof_map.get(binding["evidenceId"])
        if not proof or not proof["valid"] or proof["evidence_scope"] != binding["evidenceScope"]:
            blockers.append({"message": "证据来源或引文定位不可用", "binding_id": binding["bindingId"]})
    return {"concepts": concept_map, "evidence": proof_map, "blockers": blockers}


async def preview(db, graph_id, owner, assertion_id, version):
    graph_state = await graph(db, graph_id, owner, lock=True)
    current = await load(db, graph_id, assertion_id)
    target = await load(db, graph_id, assertion_id, version)
    if not current or not target:
        raise Problem(404, "指定的断言历史版本不存在")
    facts = await dependencies(db, graph_id, target)
    state = {"knowledge_revision": graph_state["knowledge_revision"], "current": current,
             "target": target, "dependencies": facts}
    return {**state, "changes": changes(current, target), "preview_hash": fingerprint(state)}


async def propose(db, graph_id, chat_id, owner, assertion_id, version, body):
    await chat(db, graph_id, chat_id, owner, lock=True)
    selected = sorted(str(value) for value in body.binding_ids)
    digest = fingerprint([str(assertion_id), version, body.preview_hash, selected])
    replay = await restore_replay(db, chat_id, body.request_id, digest)
    if replay is not None:
        return replay
    observed = await preview(db, graph_id, owner, assertion_id, version)
    if observed["preview_hash"] != body.preview_hash:
        raise Problem(409, "断言历史预览已变化，请重新读取")
    target = observed["target"]
    available = {item["bindingId"]: item for item in target["evidenceBindings"]}
    if not set(selected) <= available.keys():
        raise Problem(422, "只能选择目标历史版本中的证据绑定")
    restored = {**target, "evidenceBindings": [item for item in target["evidenceBindings"] if item["bindingId"] in selected]}
    compared = changes(observed["current"], restored)
    if not ({"description", "factType", "deleted"} & compared.keys()
            or any(any(compared[key].values()) for key in ("participants", "relations", "evidenceBindings"))):
        raise Problem(409, "当前断言已经与所选恢复内容一致")
    operation = restore_operation(observed["current"], restored, observed["dependencies"])
    return await publish_restore(db, graph_id, chat_id, body.request_id, digest, observed["knowledge_revision"],
                                 [operation], f"恢复断言版本 {version} · {operation['label']}")


def restore_operation(current, restored, facts):
    selected = {item["bindingId"] for item in restored["evidenceBindings"]}
    selected_proofs = {item["evidenceId"] for item in restored["evidenceBindings"]}
    sealed = {"concepts": facts["concepts"],
              "evidence": {key: value for key, value in facts["evidence"].items() if key in selected_proofs},
              "blockers": [item for item in facts["blockers"] if not item.get("binding_id") or item["binding_id"] in selected]}
    positions = {item["id"]: index for index, item in enumerate(restored["participants"])}
    return {
        "id": str(uuid4()), "kind": "DELETE_ASSERTION" if restored["deleted"] else "UPDATE_ASSERTION",
        "label": restored["description"] or "历史断言", "description": restored["description"],
        "target_id": restored["id"], "fact_type": restored["factType"], "base_assertion": current,
        "participants": [{"id": item["id"], "role": item["role"], "mention": item["mentionText"],
                          "concept_id": item["conceptId"], "concept_operation": None}
                         for item in restored["participants"]],
        "relations": [{"id": item["id"], "predicate": item["predicate"], "evidence": [],
                       "source": positions[item["fromParticipantId"]], "target": positions[item["toParticipantId"]]}
                      for item in restored["relations"]],
        "evidence": [], "restore": restored, "restore_dependencies": sealed,
        "blockers": [item["message"] for item in sealed["blockers"]],
    }
async def verify_restore(db, graph_id, operation):
    source = operation["restore"]
    historical = await load(db, graph_id, source["id"], source["entityVersion"])
    selected = {item["bindingId"] for item in source["evidenceBindings"]}
    if not historical:
        raise Problem(409, "恢复目标历史版本已失效")
    historical["evidenceBindings"] = [item for item in historical["evidenceBindings"] if item["bindingId"] in selected]
    if historical != source:
        raise Problem(409, "恢复目标的历史内容发生变化，请重新生成候选")
    facts = await dependencies(db, graph_id, source, lock=True)
    if facts["blockers"] or facts != operation["restore_dependencies"]:
        raise Problem(409, "恢复依赖的概念或证据已变化，请重新生成候选")
