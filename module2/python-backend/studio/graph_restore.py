from collections import deque
from uuid import UUID, uuid4, uuid5

from .assertion_history import changes, dependencies, restore_operation
from .assertions import load
from .db import Problem, execute, fingerprint, one, rows
from .graph_history import FIELDS, current_knowledge, index, state_at
from .graph_schemas import RestoreObject
from .graph_service import concept_fields, owned, relation_fields, toggle_deleted
from .history import publish_restore, restore_replay
from .repositories import chat


FIELD_NAMES = {"CONCEPT": "concepts", "RELATION": "relations", "ASSERTION": "assertions"}
TABLES = {"CONCEPT": "v1_concept", "RELATION": "v1_relation"}


async def storage_state(db, graph_id, kind, entity_id):
    table = TABLES[kind]
    columns = ("label,definition,disambiguation" if kind == "CONCEPT" else
               'label,category,source_concept_id::text AS "sourceConceptId",target_concept_id::text AS "targetConceptId"')
    return await one(db, f"""SELECT id::text,entity_version AS "entityVersion",deleted_at IS NOT NULL AS deleted,
        {columns} FROM {table} WHERE graph_id=:graph AND id=:id""", graph=graph_id, id=UUID(entity_id))


class RestorePlanner:
    def __init__(self, db, graph_id, revision, target, current):
        self.db, self.graph_id, self.revision = db, graph_id, revision
        self.target = {kind: index(target, name) for kind, name in FIELD_NAMES.items()}
        self.current = {kind: index(current, name) for kind, name in FIELD_NAMES.items()}
        self.operations = {}
        self.pending = deque()

    async def include(self, kind, entity_id, selected=None, *, required=False, force_hide=False):
        key = (kind, entity_id)
        if key in self.operations:
            return self.operations[key]
        old, live = self.target[kind].get(entity_id), self.current[kind].get(entity_id)
        if not old and not live and not (required or force_hide):
            raise Problem(404, "所选历史对象不存在于该图谱")
        if kind == "ASSERTION":
            operation = await self.assertion(entity_id, old, live, selected)
        else:
            operation = await self.entity(kind, entity_id, old if not force_hide else None, live, force_hide)
        checked = operation
        if operation:
            operation["history_revision"] = self.revision
            operation.setdefault("blockers", [])
            operation["depends_on"] = []
            self.pending.append(operation)
        self.operations[key] = checked
        if len(self.operations) > 600:
            raise Problem(422, "恢复的对象及依赖超出单批审核上限")
        return operation

    async def entity(self, kind, entity_id, old, live, force_hide):
        if not old and not live and not force_hide:
            return None
        if old and live and all(old.get(key) == live.get(key) for key in FIELDS[FIELD_NAMES[kind]]):
            return None
        stored = await storage_state(self.db, self.graph_id, kind, entity_id)
        if stored is None:
            raise Problem(409, "历史对象身份不可用，无法安全恢复")
        if force_hide and stored["deleted"]:
            return None
        return {"id": str(uuid4()), "kind": f"RESTORE_{kind}" if old else f"DELETE_{kind}",
                "entity_id": entity_id, "label": (old or stored)["label"], "history_entity": old,
                "history_before": stored}

    async def assertion(self, entity_id, old, live, selected):
        current = await load(self.db, self.graph_id, entity_id)
        if current is None:
            if old or live:
                raise Problem(409, "断言根身份不可用")
            return None
        if old is None:
            if current["deleted"]:
                return None
            return {"id": str(uuid4()), "kind": "DELETE_ASSERTION", "target_id": entity_id,
                    "label": current["description"] or "删除断言", "description": current["description"],
                    "fact_type": current["factType"], "base_assertion": current,
                    "participants": [], "relations": [], "evidence": []}
        target = await load(self.db, self.graph_id, entity_id, old["entityVersion"])
        if not target:
            raise Problem(409, "目标断言版本不可用")
        available = {item["bindingId"] for item in target["evidenceBindings"]}
        keep = set(str(item) for item in selected) if selected is not None else available
        if not keep <= available:
            raise Problem(422, "证据绑定必须来自目标断言版本")
        target["evidenceBindings"] = [item for item in target["evidenceBindings"] if item["bindingId"] in keep]
        delta = changes(current, target)
        if not ({"description", "factType", "deleted"} & delta.keys()
                or any(any(delta[key].values()) for key in ("participants", "relations", "evidenceBindings"))):
            return None
        return restore_operation(current, target, await dependencies(self.db, self.graph_id, target))

    @staticmethod
    def depend(operation, other):
        if other and other["id"] not in operation["depends_on"]:
            operation["depends_on"].append(other["id"])

    async def require_concept(self, operation, concept_id):
        key = ("CONCEPT", concept_id)
        if concept_id not in self.current["CONCEPT"] and key not in self.operations:
            await self.include(*key, required=True)
        other = self.operations.get(key)
        if other and other["history_entity"]:
            self.depend(operation, other)
            return other
        if other or concept_id not in self.current["CONCEPT"]:
            operation["blockers"].append(f"恢复需要有效概念 {concept_id}")
        return None

    async def concept_removal(self, operation):
        entity_id = operation["entity_id"]
        for relation_id, relation in self.current["RELATION"].items():
            if entity_id in (relation["sourceConceptId"], relation["targetConceptId"]):
                related = await self.include("RELATION", relation_id, required=True)
                desired = related["history_entity"] if related else relation
                if desired and entity_id in (desired["sourceConceptId"], desired["targetConceptId"]):
                    operation["blockers"].append("恢复后的关系仍引用此概念")
                self.depend(operation, related)
        assertions = await rows(self.db, """SELECT DISTINCT a.id FROM v1_canonical_assertion a
            JOIN v1_assertion_version_participant m
              ON (m.graph_id,m.assertion_id,m.entity_version)=(a.graph_id,a.id,a.entity_version)
            JOIN v1_assertion_participant p ON (p.graph_id,p.assertion_id,p.id)=(m.graph_id,m.assertion_id,m.participant_id)
            WHERE a.graph_id=:graph AND a.deleted_at IS NULL AND p.concept_id=:id ORDER BY a.id""",
                                graph=self.graph_id, id=UUID(entity_id))
        for assertion in assertions:
            related = await self.include("ASSERTION", str(assertion["id"]), required=True)
            if not related or any(p.get("concept_id") == entity_id for p in related["participants"]):
                operation["blockers"].append("恢复后的断言仍引用此概念")
            self.depend(operation, related)

    async def concept_revival(self, operation):
        entity_id = operation["entity_id"]
        if entity_id in self.current["CONCEPT"]:
            return
        incident = await rows(self.db, """SELECT id,source_concept_id,target_concept_id FROM v1_relation
            WHERE graph_id=:graph AND deleted_at IS NULL
            AND (source_concept_id=:id OR target_concept_id=:id) ORDER BY id""", graph=self.graph_id, id=UUID(entity_id))
        for relation in incident:
            relation_id = str(relation["id"])
            if ("RELATION", relation_id) in self.operations:
                # A selected relation may reuse this endpoint. Only deletions
                # must be approved before the endpoint can become visible.
                other = self.operations[("RELATION", relation_id)]
                if other and other["kind"] == "DELETE_RELATION":
                    self.depend(operation, other)
                elif other and other["kind"] == "RESTORE_RELATION" and relation_id not in self.current["RELATION"]:
                    self.depend(operation, other)
                continue
            other_endpoints = {str(relation["source_concept_id"]), str(relation["target_concept_id"])} - {entity_id}
            if all(endpoint in self.current["CONCEPT"] or
                   (self.operations.get(("CONCEPT", endpoint)) or {}).get("history_entity") for endpoint in other_endpoints):
                hidden = await self.include("RELATION", relation_id, required=True, force_hide=True)
                self.depend(operation, hidden)

    async def expand(self):
        while self.pending:
            operation = self.pending.popleft()
            kind = operation["kind"]
            if kind == "RESTORE_RELATION":
                desired = operation["history_entity"]
                for key, field in (("source", "sourceConceptId"), ("target", "targetConceptId")):
                    related = await self.require_concept(operation, desired[field])
                    operation[key] = related["id"] if related else desired[field]
            elif kind == "DELETE_CONCEPT":
                await self.concept_removal(operation)
            elif operation.get("restore") and not operation["restore"]["deleted"]:
                facts = operation["restore_dependencies"]
                for participant in operation["participants"]:
                    concept_id = participant["concept_id"]
                    if not concept_id:
                        continue
                    other = await self.require_concept(operation, concept_id)
                    if other:
                        participant["concept_operation"] = other["id"]
                        prior = other["history_before"]
                        facts["concepts"][concept_id] = {"id": concept_id, "deleted": False,
                            "label": other["history_entity"]["label"], "entity_version": prior["entityVersion"] + 1}
                        facts["blockers"] = [item for item in facts["blockers"] if item.get("concept_id") != concept_id]
                operation["blockers"] = [item["message"] for item in facts["blockers"]] + [
                    item for item in operation["blockers"] if item.startswith("恢复需要")]
        for operation in list(self.operations.values()):
            if operation and operation["kind"] == "RESTORE_CONCEPT":
                await self.concept_revival(operation)
        return [operation for operation in self.operations.values() if operation]


async def propose(db, graph_id, owner, revision, body):
    await owned(db, graph_id, owner)
    objects = body.objects
    if objects is None and body.entityKind and body.entityId:
        objects = [RestoreObject(entityKind=body.entityKind, entityId=body.entityId)]
    if not objects or len({(item.entityKind, item.entityId) for item in objects}) != len(objects):
        raise Problem(422, "请选择不重复的历史对象")
    chat_id = uuid5(graph_id, "studio-knowledge-history")
    await execute(db, """INSERT INTO studio_chat(id,graph_id,owner_user_id,title)
        VALUES (:id,:graph,:owner,'知识历史恢复') ON CONFLICT(id) DO NOTHING""", id=chat_id, graph=graph_id, owner=owner)
    await chat(db, graph_id, chat_id, owner, lock=True)
    digest = fingerprint([revision, body.expectedKnowledgeRevision, [item.model_dump(mode="json") for item in objects]])
    replay = await restore_replay(db, chat_id, body.clientRequestId, digest)
    if replay is not None:
        return {**replay, "chat_id": chat_id, "id": replay["change_set_id"]}
    graph = await owned(db, graph_id, owner, lock="FOR UPDATE")
    if graph["knowledgeRevision"] != body.expectedKnowledgeRevision:
        raise Problem(409, "知识修订已变化，请重新选择恢复对象")
    planner = RestorePlanner(db, graph_id, revision, await state_at(db, graph_id, "KNOWLEDGE", revision),
                             await current_knowledge(db, graph_id))
    for item in objects:
        selected = await planner.include(item.entityKind, str(item.entityId), item.bindingIds)
        if selected:
            selected["history_selected"] = True
    operations = await planner.expand()
    if not operations:
        raise Problem(409, "所选对象已与历史版本一致")
    result = await publish_restore(db, graph_id, chat_id, body.clientRequestId, digest, graph["knowledgeRevision"],
                                   operations, f"从知识修订 {revision} 恢复 {len(objects)} 个所选对象")
    return {**result, "chat_id": chat_id, "id": result["change_set_id"]}


async def verify_entities(db, graph_id, operations):
    for operation in operations:
        if "history_before" not in operation:
            continue
        kind = operation["kind"].rsplit("_", 1)[1]
        if await storage_state(db, graph_id, kind, operation["entity_id"]) != operation["history_before"]:
            raise Problem(409, "恢复对象已变化，请重新生成候选")


async def write_entities(db, graph_id, operations, *, delete_concepts=False):
    if delete_concepts:
        for operation in operations:
            if operation["kind"] == "DELETE_CONCEPT":
                await toggle_deleted(db, graph_id, "CONCEPT", UUID(operation["entity_id"]), deleted=True)
        return
    for kind in ("RESTORE_CONCEPT", "RESTORE_RELATION", "DELETE_RELATION"):
        for operation in operations:
            if operation["kind"] != kind:
                continue
            entity_id = UUID(operation["entity_id"])
            if kind == "DELETE_RELATION":
                await toggle_deleted(db, graph_id, "RELATION", entity_id, deleted=True)
            else:
                apply = concept_fields if kind == "RESTORE_CONCEPT" else relation_fields
                await apply(db, graph_id, entity_id, operation["history_entity"], revive=True)
