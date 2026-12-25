"""Canonical PROCESS aggregates shared with the V14–V23 history and review contracts."""
from collections import Counter
from uuid import UUID

from .db import Problem, execute, fingerprint, one, rows

KINDS = {"CREATE_ASSERTION", "UPDATE_ASSERTION", "DELETE_ASSERTION"}


async def load(db, graph_id, assertion_id, version=None):
    row = await one(db, """SELECT jsonb_build_object(
        'id',a.id,'graphId',a.graph_id,'factType',a.fact_type,'description',a.description,
        'entityVersion',v.entity_version,'deleted',a.deleted_at IS NOT NULL,
        'participants',coalesce((SELECT jsonb_agg(
            jsonb_build_object('id',p.id,'role',p.role,'displayOrder',p.display_order,
            'identityState',p.identity_state,'conceptId',p.concept_id,'mentionText',p.mention_text,'removed',false)
            ORDER BY p.role,p.display_order,p.id)
            FROM v1_assertion_version_participant m JOIN v1_assertion_participant p
              ON (p.graph_id,p.assertion_id,p.id)=(m.graph_id,m.assertion_id,m.participant_id)
            WHERE (m.graph_id,m.assertion_id,m.entity_version)=(a.graph_id,a.id,v.entity_version)), '[]'::jsonb),
        'relations',coalesce((SELECT jsonb_agg(jsonb_build_object('id',r.relation_id,'fromParticipantId',
            r.from_participant_id,'toParticipantId',r.to_participant_id,'predicate',r.predicate,'removed',false)
            ORDER BY r.relation_id) FROM v1_assertion_version_relation r
            WHERE (r.graph_id,r.assertion_id,r.entity_version)=(a.graph_id,a.id,v.entity_version)), '[]'::jsonb),
        'evidenceBindings',coalesce((SELECT jsonb_agg(jsonb_build_object('evidenceId',b.evidence_id,
            'bindingId',b.id,'evidenceScope',b.evidence_scope,'relationType',b.relation_type,'participantRelationId',
            b.participant_relation_id,'excerpt',e.excerpt,'locator',e.locator,'sourceId',e.source_id)
            ORDER BY b.evidence_id,b.participant_relation_id,b.relation_type)
            FROM v1_assertion_evidence_binding b JOIN v1_evidence e ON e.id=b.evidence_id
            WHERE (b.graph_id,b.assertion_id,b.entity_version)=(a.graph_id,a.id,v.entity_version)),
            '[]'::jsonb)) AS value, v.knowledge_revision
        FROM v1_canonical_assertion a JOIN v1_assertion_version v
        ON (v.graph_id,v.assertion_id,v.entity_version)=(a.graph_id,a.id,coalesce(:version,a.entity_version))
        WHERE a.graph_id=:graph AND a.id=:id""", graph=graph_id, id=UUID(str(assertion_id)), version=version)
    if not row:
        return None
    value = row["value"]
    if version is None:
        for binding in value["evidenceBindings"]:
            binding.pop("bindingId")
        return value
    history = await one(db, "SELECT studio_assertion_history_root(:graph,:id,:revision) AS root",
                        graph=graph_id, id=UUID(str(assertion_id)), revision=row["knowledge_revision"])
    root = history["root"]
    if not root or root["entityVersion"] != version or root["knowledgeRevision"] != row["knowledge_revision"]:
        raise Problem(409, "断言版本与知识历史记录不一致")
    return {**value, **root}


def members_for(operation, entities, prior):
    by_role = Counter()
    old_participants = {member_key(item): item["id"] for item in prior.get("participants", [])}
    members = []
    for item in operation["participants"]:
        role = item["role"]
        concept = entities.get(item["concept_operation"])
        member = {"id": item["id"], "role": role, "displayOrder": by_role[role],
                  "identityState": "BOUND" if concept else "UNRESOLVED", "conceptId": concept,
                  "mentionText": item["mention"], "removed": False}
        by_role[role] += 1
        member["id"] = old_participants.get(member_key(member), member["id"])
        members.append(member)
    old_relations = {relation_key(item): item["id"] for item in prior.get("relations", [])}
    relations = []
    for item in operation["relations"]:
        relation = {"id": item["id"], "predicate": item["predicate"], "fromParticipantId": members[item["source"]]["id"],
                    "toParticipantId": members[item["target"]]["id"], "removed": False}
        relation["id"] = old_relations.get(relation_key(relation), relation["id"])
        relations.append(relation)
    return members, relations


def member_key(item):
    return item["role"], item["displayOrder"], item["conceptId"], item["mentionText"]


def relation_key(item):
    pair = (item["fromParticipantId"], item["toParticipantId"])
    return item["predicate"], *(sorted(pair) if item["predicate"] == "COMPLEMENTS" else pair)


async def resolve_targets(db, graph_id, operations, observed):
    entities = {op["id"]: op.get("entity_id") for op in operations if op["kind"].endswith("CONCEPT")}
    targets = set()
    for op in operations:
        if op["kind"] not in KINDS:
            continue
        resolved = [(p["role"], entities[p["concept_operation"]]) for p in op["participants"]
                    if p["concept_operation"] and entities[p["concept_operation"]]]
        if len(resolved) != len(set(resolved)):
            raise ValueError("断言的同一角色重复引用同一正式概念")
        if op["target_id"] and op["target_id"] not in observed:
            raise ValueError("断言修改目标不在当前图谱上下文中")
        if op["target_id"]:
            op["base_assertion"] = await load(db, graph_id, op["target_id"])
            if not op["base_assertion"] or op["base_assertion"]["deleted"]:
                raise ValueError("断言修改目标已失效")
        else:
            similar = await rows(db, """SELECT id,description,entity_version FROM v1_canonical_assertion
                WHERE graph_id=:graph AND deleted_at IS NULL AND lower(btrim(description))=lower(btrim(:text))
                ORDER BY id LIMIT 6""", graph=graph_id, text=op["description"])
            for item in similar:
                existing = await load(db, graph_id, item["id"])
                # An exact match reuses the root; new evidence creates a revision of the same assertion.
                bound = all(not p["concept_operation"] or entities[p["concept_operation"]] for p in op["participants"])
                members, relations = members_for(op, entities, existing)
                if (bound and {member_key(p) for p in existing["participants"]} == {member_key(p) for p in members}
                        and {relation_key(r) for r in existing["relations"]} == {relation_key(r) for r in relations}):
                    op.update(kind="UPDATE_ASSERTION", target_id=str(item["id"]), base_assertion=existing,
                              duplicate=True)
                    break
            if similar and not op.get("duplicate"):
                op["conflicts"] = [{**item, "id": str(item["id"]), "label": item["description"],
                                    "category": "同名断言的参与实体或关系不同"} for item in similar]
        if op["target_id"]:
            if op["target_id"] in targets:
                raise ValueError("同一批次包含多个针对同一断言的操作")
            targets.add(op["target_id"])


async def verify_target(db, graph_id, operation):
    before = operation.get("base_assertion", {})
    if not before:
        return
    await one(db, "SELECT id FROM v1_canonical_assertion WHERE graph_id=:graph AND id=:id FOR UPDATE",
              graph=graph_id, id=UUID(before["id"]))
    current = await load(db, graph_id, before["id"])
    if fingerprint(current) != fingerprint(before):
        raise Problem(409, "断言已产生新版本，请重新生成候选")


async def write(db, owner, graph_id, assertion_id, revision, state):
    params = {"id": assertion_id, "graph": graph_id, "owner": owner, "version": state["entityVersion"],
              "revision": revision, "description": state["description"], "fact_type": state["factType"],
              "deleted": state["deleted"]}
    if state["entityVersion"] == 1:
        await execute(db, """INSERT INTO v1_canonical_assertion(id,graph_id,owner_user_id,fact_type,description)
            VALUES (:id,:graph,:owner,:fact_type,:description)""", **params)
    await execute(db, """INSERT INTO v1_assertion_version(graph_id,assertion_id,entity_version,knowledge_revision)
        VALUES (:graph,:id,:version,:revision)""", **params)
    for member in state["participants"]:
        fields = {"member": UUID(member["id"]), "role": member["role"], "order": member["displayOrder"],
                  "identity": member["identityState"], "concept": UUID(member["conceptId"]) if member["conceptId"] else None,
                  "mention": member["mentionText"]}
        await execute(db, """INSERT INTO v1_assertion_participant
            (id,graph_id,assertion_id,role,display_order,identity_state,concept_id,mention_text)
            VALUES (:member,:graph,:id,:role,:order,:identity,:concept,:mention)
            ON CONFLICT (id) DO NOTHING""", **params, **fields)
        await execute(db, """INSERT INTO v1_assertion_version_participant
            (graph_id,assertion_id,entity_version,participant_id) VALUES (:graph,:id,:version,:member)""",
                      **params, **fields)
    for relation in state["relations"]:
        fields = {"relation": UUID(relation["id"]), "source": UUID(relation["fromParticipantId"]),
                  "target": UUID(relation["toParticipantId"]), "predicate": relation["predicate"]}
        await execute(db, """INSERT INTO v1_participant_relation
            (id,graph_id,assertion_id,from_participant_id,to_participant_id,predicate)
            VALUES (:relation,:graph,:id,:source,:target,:predicate) ON CONFLICT (id) DO NOTHING""",
                      **params, **fields)
        await execute(db, """INSERT INTO v1_assertion_version_relation
            (graph_id,assertion_id,entity_version,relation_id,from_participant_id,to_participant_id,predicate)
            VALUES (:graph,:id,:version,:relation,:source,:target,:predicate)""", **params, **fields)
    if state["entityVersion"] > 1:
        await execute(db, """UPDATE v1_canonical_assertion SET entity_version=:version,description=:description,
            deleted_at=CASE WHEN :deleted THEN now() ELSE NULL END,updated_at=now()
            WHERE graph_id=:graph AND id=:id AND owner_user_id=:owner""", **params)
