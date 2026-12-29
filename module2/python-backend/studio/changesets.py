from uuid import UUID

from .assertion_apply import apply_assertions
from .assertions import KINDS
from .db import Problem, execute, fingerprint, one
from .evidence import bind
from . import graph_restore
from .models import Concept, Relation
from .repositories import chat, event, graph
from .review import check_approvals
from .relation_quality import coded, check_formal_paths
from .snapshots import review_snapshot_v2


async def remove(db, graph_id, operations):
    concepts = [UUID(op["entity_id"]) for op in operations if op["kind"] == "DELETE_CONCEPT"]
    relations = [UUID(op["entity_id"]) for op in operations if op["kind"] == "DELETE_RELATION"]
    blocked = await one(db, """SELECT
        EXISTS (SELECT 1 FROM v1_relation WHERE graph_id=:graph AND deleted_at IS NULL
            AND (source_concept_id=ANY(CAST(:concepts AS uuid[])) OR target_concept_id=ANY(CAST(:concepts AS uuid[])))
            AND NOT (id=ANY(CAST(:relations AS uuid[]))))
        OR EXISTS (SELECT 1 FROM v1_assertion_participant WHERE graph_id=:graph AND removed_at IS NULL
            AND concept_id=ANY(CAST(:concepts AS uuid[])))
        OR EXISTS (SELECT 1 FROM v1_evidence WHERE graph_id=:graph
            AND (concept_id=ANY(CAST(:concepts AS uuid[])) OR relation_id=ANY(CAST(:relations AS uuid[]))))
        OR EXISTS (SELECT 1 FROM v1_annotation WHERE graph_id=:graph AND deleted_at IS NULL
            AND concept_id=ANY(CAST(:concepts AS uuid[]))) AS value
        """, graph=graph_id, concepts=concepts, relations=relations)
    if blocked["value"]:
        raise Problem(409, "恢复会移除其他关系、断言、证据或笔记正在引用的实体")
    for table, items in (("v1_relation", relations), ("v1_concept", concepts)):
        updated = await execute(db, f"""UPDATE {table}
            SET deleted_at=now(),updated_at=now(),entity_version=entity_version+1
            WHERE graph_id=:graph AND deleted_at IS NULL AND id=ANY(CAST(:ids AS uuid[]))""",
                                graph=graph_id, ids=items)
        if updated.rowcount != len(items):
            raise Problem(409, "恢复目标已变化")


async def apply_creates(db, graph_id, operations):
    entities = {op["id"]: UUID(op.get("entity_id") or op["id"]) for op in operations}
    db.add_all([Concept(id=UUID(op["id"]), graph_id=graph_id, label=op["label"],
                        definition=op["definition"] or None)
                for op in operations if op["kind"] == "CREATE_CONCEPT"])
    await db.flush()
    db.add_all([Relation(id=UUID(op["id"]), graph_id=graph_id, source_concept_id=entities[op["source"]],
                         target_concept_id=entities[op["target"]], label=op["label"], category=op["category"])
                for op in operations if op["kind"] == "CREATE_RELATION"])
    await db.flush()


async def verify_entities(db, graph_id, operations):
    for op in operations:
        if op["kind"] not in {"BIND_CONCEPT", "BIND_RELATION"}:
            continue
        table = "v1_concept" if op["kind"] == "BIND_CONCEPT" else "v1_relation"
        row = await one(db, f"""SELECT entity_version FROM {table} WHERE id=:id AND graph_id=:graph
                             AND deleted_at IS NULL FOR SHARE""", id=UUID(op["entity_id"]), graph=graph_id)
        if not row or row["entity_version"] != op["entity_version"]:
            raise Problem(409, "证据绑定目标已变化，请重新生成候选")


async def finalize(db, graph_id, chat_id, owner, candidate_id, body):
    await chat(db, graph_id, chat_id, owner, lock=True)
    decisions = body.model_dump(mode="json")["decisions"]
    digest = fingerprint({"candidate": str(candidate_id), "snapshot": body.snapshot_hash, "decisions": decisions})
    receipt = await one(db, """SELECT change_set_id,fingerprint,result_knowledge_revision
                              FROM studio_finalize_receipt WHERE chat_id=:chat AND request_id=:request""",
                        chat=chat_id, request=body.request_id)
    if receipt:
        if receipt["fingerprint"] != digest:
            raise Problem(409, "请求 ID 已用于另一份审核")
        return {"change_set_id": candidate_id, "knowledge_revision": receipt["result_knowledge_revision"]}

    current = await graph(db, graph_id, owner, lock=True)
    candidate = await one(db, """SELECT c.*,t.status AS task_status,t.revision AS task_revision,t.intent
                                FROM studio_change_set c JOIN studio_agent_task t ON t.id=c.task_id
                                WHERE c.id=:id AND t.chat_id=:chat""", id=candidate_id, chat=chat_id)
    if not candidate:
        raise Problem(404, "审核批次不存在")
    if (candidate["status"] != "PENDING" or candidate["task_status"] != "REVIEW"
            or candidate["revision"] != candidate["task_revision"] or candidate["snapshot_hash"] != body.snapshot_hash):
        raise Problem(409, "审核快照已失效或任务已终结")
    operations = candidate["operations"]
    if candidate["snapshot_version"] == 2 and review_snapshot_v2(
            graph_id, candidate["task_id"], candidate["revision"], candidate["base_knowledge_revision"], operations
    ) != body.snapshot_hash:
        raise Problem(409, "审核操作与 V2 快照不一致")
    if decisions.keys() != {op["id"] for op in operations}:
        raise Problem(422, "必须提交当前批次每项操作的审核结果")
    approved = [op for op in operations if decisions[op["id"]] == "APPROVED"]
    revision = current["knowledge_revision"]
    if approved:
        check_approvals(approved, decisions)
        if candidate["intent"]!="RESTORE":
            if any(op["kind"]=="CREATE_RELATION" and coded(op["label"]) for op in approved):
                raise Problem(422,"关系名称是内部类别，请拒绝该关系或重新生成候选")
        if revision != candidate["base_knowledge_revision"]:
            raise Problem(409, "正式图谱已有新修订，请重新生成候选", code="STALE_KNOWLEDGE")
        joint = candidate["intent"] == "RESTORE" and all("history_revision" in op for op in approved)
        if joint:
            await graph_restore.verify_entities(db, graph_id, approved)
            await graph_restore.write_entities(db, graph_id, approved)
        elif candidate["intent"] == "RESTORE":
            legacy_removals = [op for op in approved if op["kind"] in {"DELETE_CONCEPT", "DELETE_RELATION"}]
            if legacy_removals:
                await remove(db, graph_id, legacy_removals)
        else:
            await verify_entities(db, graph_id, approved)
            await check_formal_paths(db, graph_id, approved)
            await apply_creates(db, graph_id, approved)
            await bind(db, candidate, graph_id, owner, [op for op in approved if op["kind"] not in KINDS])
        await apply_assertions(db, candidate, graph_id, owner, approved, revision + 1)
        if joint:
            await graph_restore.write_entities(db, graph_id, approved, delete_concepts=True)
        revision += 1
        # The V1–V23 trigger records the new Knowledge Revision in this transaction.
        await execute(db, "UPDATE v1_graph SET knowledge_revision=:n,updated_at=now() WHERE id=:id",
                      n=revision, id=graph_id)
        await execute(db, """UPDATE v1_revision_journal SET source_kind=:source,operation_id=:request,
            change_set_id=(SELECT id FROM v1_graph_change_set WHERE id=:candidate)
            WHERE graph_id=:graph AND domain='KNOWLEDGE' AND revision=:revision""", graph=graph_id,
            revision=revision, source="HISTORY_RESTORE" if candidate["intent"] == "RESTORE" else "CHANGESET",
            request=body.request_id, candidate=candidate_id)
    await execute(db, """INSERT INTO studio_finalize_receipt
                         (change_set_id,chat_id,request_id,fingerprint,snapshot_hash,decisions,result_knowledge_revision)
                         VALUES (:id,:chat,:request,:digest,:hash,:decisions,:n)""",
                  id=candidate_id, chat=chat_id, request=body.request_id, digest=digest,
                  hash=body.snapshot_hash, decisions=decisions, n=revision, json_fields=("decisions",))
    await execute(db, "UPDATE studio_change_set SET status='FINALIZED' WHERE id=:id", id=candidate_id)
    await execute(db, "UPDATE studio_agent_task SET status='FINALIZED' WHERE id=:id", id=candidate["task_id"])
    await event(db, chat_id, "finalized", task_id=str(candidate["task_id"]),
                change_set_id=str(candidate_id), knowledge_revision=revision)
    return {"change_set_id": candidate_id, "knowledge_revision": revision}
