import hashlib
from uuid import UUID

from .db import Problem, one, rows
from .graph_service import DIVISIONS, edit, owned, snapshot, write_note, write_positions

FIELDS = {"concepts": ("label", "definition", "disambiguation"),
          "relations": ("label", "category", "sourceConceptId", "targetConceptId"),
          "assertions": ("description", "factType", "deleted", "entityVersion")}


async def state_at(db, graph_id, domain, revision):
    if not 0 <= revision <= 9223372036854775807:
        raise Problem(404, "历史修订不存在")
    row = await one(db, f"""SELECT {DIVISIONS[domain]} AS head,
        CASE WHEN :revision<={DIVISIONS[domain]} THEN studio_history_state_at(:id,:domain,:revision) END AS state
        FROM v1_graph WHERE id=:id""", id=graph_id, domain=domain, revision=revision)
    if revision > row["head"]:
        raise Problem(404, "历史修订不存在")
    if row["state"] is None:
        raise Problem(409, "历史检查点或历史日志不完整")
    state = row["state"]
    if domain == "KNOWLEDGE" and "evidence" not in state:
        state["evidence"] = await legacy_evidence(db, graph_id, revision, state)
    return state


async def legacy_evidence(db, graph_id, revision, state):
    evidence = await rows(db, """SELECT jsonb_build_object('id',e.id,'sourceId',e.source_id,'conceptId',e.concept_id,
        'relationId',e.relation_id,'locator',e.locator,'excerpt',e.excerpt,'verificationStatus',e.verification_status,
        'chunkId',e.chunk_id,'changeOperationId',e.change_operation_id,'startOffset',e.start_offset,'endOffset',e.end_offset,
        'pageNumber',e.page_number,'sectionPath',e.section_path,'supportType',e.support_type,'evidenceKey',e.evidence_key)
        AS value, (SELECT min(t.revision) FROM (
            SELECT b.knowledge_revision_after AS revision FROM v1_change_audit_batch b
            JOIN v1_change_audit_item i ON i.audit_batch_id=b.id WHERE b.graph_id=e.graph_id AND i.operation_id=e.change_operation_id
            UNION ALL SELECT r.result_knowledge_revision FROM studio_evidence_binding b
            JOIN studio_finalize_receipt r ON r.change_set_id=b.change_set_id WHERE b.evidence_id=e.id
        ) t) AS dated
        FROM v1_evidence e WHERE e.graph_id=:graph AND
        (e.concept_id=ANY(CAST(:concepts AS uuid[])) OR e.relation_id=ANY(CAST(:relations AS uuid[]))) ORDER BY e.id""",
        graph=graph_id, concepts=[UUID(item["id"]) for item in state["concepts"]],
        relations=[UUID(item["id"]) for item in state["relations"]])
    if any(row["dated"] is None for row in evidence):
        raise Problem(409, "旧版证据缺少可定位的应用记录")
    return [row["value"] for row in evidence if row["dated"] <= revision]


async def current_knowledge(db, graph_id):
    row = await one(db, "SELECT v1_history_state(:graph,'KNOWLEDGE') AS state", graph=graph_id)
    return row["state"]


async def history_list(db, graph_id, owner, domain, before):
    await owned(db, graph_id, owner)
    return await rows(db, """SELECT CAST(:name AS varchar) AS domain,h.revision,min(h.created_at) AS "createdAt",
        CASE WHEN h.revision=0 THEN '初始状态' WHEN max(h.source_kind)='HISTORY_RESTORE' THEN '历史恢复'
             WHEN max(h.source_kind)='CHANGESET' THEN '候选应用' ELSE '手动编辑' END AS summary,
        coalesce((SELECT s.change_set_id FROM studio_finalize_receipt s JOIN studio_chat c ON c.id=s.chat_id
            JOIN studio_change_set candidate ON candidate.id=s.change_set_id
            WHERE :name='KNOWLEDGE' AND c.graph_id=:graph AND s.result_knowledge_revision=h.revision
              AND candidate.base_knowledge_revision<h.revision ORDER BY s.created_at LIMIT 1),
            (SELECT a.change_set_id FROM v1_change_audit_batch a WHERE :name='KNOWLEDGE' AND a.graph_id=:graph
             AND a.knowledge_revision_after=h.revision ORDER BY a.applied_at LIMIT 1)) AS "changeSetId"
        FROM (SELECT revision,created_at,NULL::varchar AS source_kind
              FROM v1_revision_checkpoint WHERE graph_id=:graph AND domain=:name
              UNION ALL SELECT revision,created_at,source_kind FROM v1_revision_journal WHERE graph_id=:graph AND domain=:name) h
        WHERE h.revision<:before GROUP BY h.revision ORDER BY h.revision DESC LIMIT 50""",
        graph=graph_id, name=domain, before=before)


async def preview(db, graph_id, owner, revision):
    current = await snapshot(db, graph_id, owner)
    state = await state_at(db, graph_id, "KNOWLEDGE", revision)
    concept_ids = {str(item["id"]) for item in state["concepts"]}
    return {"snapshot": {**current,
        "graph": {**current["graph"], "knowledgeRevision": revision},
        "concepts": state["concepts"], "relations": state["relations"],
        "positions": [p for p in current["positions"] if str(p["conceptId"]) in concept_ids]},
        "evidence": state.get("evidence", []),
        "assertionHistory": {name: state.get(name, []) for name in
                             ("assertions", "assertionParticipants", "participantRelations", "assertionBindings")},
        "assertionEvidenceAvailability": await evidence_availability(db, graph_id, state.get("assertionBindings", [])),
        "currentViewFallback": True}


async def evidence_availability(db, graph_id, bindings):
    if not bindings:
        return []
    observed = await rows(db, """SELECT e.id AS "evidenceId",e.source_id AS "sourceId",s.id IS NOT NULL AS "sourceExists",
        true AS "evidenceExists",CASE WHEN s.id IS NULL THEN 'SOURCE_MISSING'
          WHEN d.payload_purged_at IS NOT NULL THEN 'PURGED'
          WHEN d.raw_content IS NOT NULL THEN 'READABLE' ELSE 'UNKNOWN' END AS "originalAvailability"
        FROM v1_evidence e LEFT JOIN v1_source_document s ON (s.graph_id,s.id)=(e.graph_id,e.source_id)
        LEFT JOIN v1_document_import d ON (d.graph_id,d.source_document_id)=(s.graph_id,s.id)
        WHERE e.graph_id=:graph AND e.id=ANY(CAST(:ids AS uuid[]))""",
        graph=graph_id, ids=list({UUID(item["evidenceId"]) for item in bindings}))
    by_evidence = {str(item["evidenceId"]): item for item in observed}
    return [{"bindingId": item["id"], **by_evidence.get(item["evidenceId"], {
        "evidenceId": item["evidenceId"], "sourceId": None, "sourceExists": False,
        "evidenceExists": False, "originalAvailability": "EVIDENCE_MISSING",
    })} for item in bindings]


def index(state, field):
    return {item["id"]: item for item in state.get(field, [])}


def object_diff(old, current, fields=None):
    def compare(item):
        return {key: item.get(key) for key in fields} if fields else item
    return {"added": sorted(current.keys() - old.keys()), "removed": sorted(old.keys() - current.keys()),
            "changed": sorted(key for key in old.keys() & current.keys() if compare(old[key]) != compare(current[key]))}


async def diff(db, graph_id, owner, revision, against=None):
    graph = await owned(db, graph_id, owner, lock="FOR SHARE")
    old = await state_at(db, graph_id, "KNOWLEDGE", revision)
    latest = graph["knowledgeRevision"] if against is None else against
    current = await current_knowledge(db, graph_id) if against is None else await state_at(db, graph_id, "KNOWLEDGE", latest)
    before, after = index(old, "assertions"), index(current, "assertions")
    ids = before.keys() & after.keys()
    return {"historicalRevision": revision, "currentRevision": latest,
            **{field: object_diff(index(old, field), index(current, field), FIELDS[field])
               for field in ("concepts", "relations")},
            "assertions": {
                "facts": object_diff(before, after, FIELDS["assertions"]),
                **{label: object_diff(index(old, field), index(current, field)) for label, field in
                   (("participants", "assertionParticipants"), ("participantRelations", "participantRelations"),
                    ("bindings", "assertionBindings"))},
                "softDeleted": sorted(key for key in ids if not before[key]["deleted"] and after[key]["deleted"]),
                "restored": sorted(key for key in ids if before[key]["deleted"] and not after[key]["deleted"]),
                "bindingOnlyVersions": binding_only_versions(old, current, before, after),
            }}


def binding_only_versions(old, current, before, after):
    def members(state, field, ignore):
        grouped = {}
        for row in state.get(field, []):
            grouped.setdefault(row["assertionId"], set()).add(tuple(sorted(
                (key, value) for key, value in row.items() if key not in ignore)))
        return grouped
    ignore = {"entityVersion"}
    fields = ("assertionParticipants", "participantRelations")
    member_maps = [(members(old, field, ignore), members(current, field, ignore)) for field in fields]
    ignored_bindings = {"id", "entityVersion", "changeSetId", "operationId", "reviewLogId", "reviewerUserId",
                        "auditBatchId", "auditItemId", "applyRequestId"}
    old_bindings = members(old, "assertionBindings", ignored_bindings)
    new_bindings = members(current, "assertionBindings", ignored_bindings)
    return sorted(key for key in before.keys() & after.keys()
        if before[key]["entityVersion"] != after[key]["entityVersion"]
        and all(before[key][field] == after[key][field] for field in ("description", "factType", "deleted"))
        and all(left.get(key) == right.get(key) for left, right in member_maps)
        and old_bindings.get(key) != new_bindings.get(key))


async def restore_domain(db, graph_id, owner, domain, revision, body, concept_id=None):
    await owned(db, graph_id, owner, archived=True)
    state = await state_at(db, graph_id, domain, revision)
    content = ""
    if concept_id:
        entry = next((item for item in state["annotations"] if item["conceptId"] == str(concept_id)), None)
        content = entry["content"] if entry else ""
    key = (f"annotation:{graph_id}:{revision}:{concept_id}:{body.expectedRevision}:{content}"
           if concept_id else f"view:{graph_id}:{revision}:{body.expectedRevision}")

    async def restore():
        if domain == "ANNOTATION":
            await write_note(db, graph_id, owner, concept_id, content)
        else:
            await write_positions(db, graph_id, state["positions"], replace=True)
    return await edit(db, graph_id, owner, domain, body.expectedRevision, body.clientRequestId,
                      hashlib.sha256(key.encode()).hexdigest(), restore, source="HISTORY_RESTORE")
