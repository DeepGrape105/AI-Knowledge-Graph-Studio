"""Replace a stale review without replaying chat messages or applying prior decisions."""
from uuid import uuid4

from . import assertion_history, graph_restore
from .db import Problem, execute, one
from .intent_policy import TaskDecision
from .repositories import chat, event, graph
from .snapshots import review_snapshot_v2
from .task_service import schedule


async def restore_operations(db, graph_id, owner, candidate):
    old = candidate["operations"]
    if len(old) == 1 and "history_revision" not in old[0] and old[0].get("restore"):
        target = old[0]["restore"]
        fresh = await assertion_history.preview(db, graph_id, owner, target["id"], target["entityVersion"])
        selected = {item["bindingId"] for item in target["evidenceBindings"]}
        desired = fresh["target"]
        desired["evidenceBindings"] = [item for item in desired["evidenceBindings"] if item["bindingId"] in selected]
        if len(desired["evidenceBindings"]) != len(selected):
            raise Problem(409, "历史证据已变化，请在断言历史中重新选择")
        return [assertion_history.restore_operation(fresh["current"], desired, fresh["dependencies"])]
    # A legacy undo targets the state immediately before its original publication.
    revision = old[0].get("history_revision", candidate["base_knowledge_revision"] - 1)
    planner = graph_restore.RestorePlanner(db, graph_id, revision,
        await graph_restore.state_at(db, graph_id, "KNOWLEDGE", revision),
        await graph_restore.current_knowledge(db, graph_id))
    roots = [item for item in old if item.get("history_selected")] or old
    for item in roots:
        kind = item["kind"].split("_")[-1]
        identity = item.get("entity_id") or item["target_id"]
        bindings = [entry["bindingId"] for entry in item.get("restore", {}).get("evidenceBindings", [])]
        operation = await planner.include(kind, identity, bindings)
        if operation:
            operation["history_selected"] = True
    return await planner.expand()


async def regenerate(db, graph_id, chat_id, owner, candidate_id):
    await chat(db, graph_id, chat_id, owner, lock=True)
    current = await graph(db, graph_id, owner, lock=True)
    row = await one(db, """SELECT c.*, t.intent, t.status AS task_status, t.revision AS task_revision,
        v.message_id, v.instructions, v.dependency_results
        FROM studio_change_set c JOIN studio_agent_task t ON t.id=c.task_id
        JOIN studio_task_revision v ON v.task_id=t.id AND v.number=c.revision
        WHERE c.id=:id AND t.chat_id=:chat FOR UPDATE OF t""", id=candidate_id, chat=chat_id)
    if not row:
        raise Problem(404, "审核批次不存在")
    task_id, number = row["task_id"], row["revision"] + 1
    # The immutable candidate ID is the idempotency key. Concurrent retries cannot queue twice.
    if row["status"] == "SUPERSEDED" and row["task_revision"] >= number:
        return {"task_id": str(task_id), "revision": row["task_revision"]}
    if row["status"] != "PENDING" or row["task_status"] != "REVIEW" or row["task_revision"] != row["revision"]:
        raise Problem(409, "当前候选已结束，请刷新会话")
    base = current["knowledge_revision"]
    if base <= row["base_knowledge_revision"]:
        raise Problem(409, "当前候选已基于最新图谱")
    if row["intent"] != "RESTORE":
        decision = TaskDecision("IMPROVE", row["instructions"], row["dependency_results"],
                                task_id=task_id, revision=number, mode="RESTART")
        await schedule(db, chat_id, row["message_id"], base, decision, action_id="regenerate")
    else:
        operations = await restore_operations(db, graph_id, owner, row)
        if not operations:
            raise Problem(409, "图谱已与目标版本一致，无需恢复")
        await execute(db, """INSERT INTO studio_task_revision(task_id,number,message_id,instructions,
            base_knowledge_revision,mode) VALUES (:task,:n,:message,:instructions,:base,'RESTART')""",
            task=task_id, n=number, message=row["message_id"], instructions=row["instructions"],
            base=base, json_fields=("instructions",))
        await execute(db, "UPDATE studio_change_set SET status='SUPERSEDED' WHERE id=:id", id=candidate_id)
        await execute(db, "UPDATE studio_agent_task SET revision=:n WHERE id=:task", n=number, task=task_id)
        new_id = uuid4()
        digest = review_snapshot_v2(graph_id, task_id, number, base, operations)
        await execute(db, """INSERT INTO studio_change_set(id,task_id,revision,base_knowledge_revision,
            operations,snapshot_hash,status,snapshot_version) VALUES (:id,:task,:n,:base,:ops,:hash,'PENDING',2)""",
            id=new_id, task=task_id, n=number, base=base, ops=operations, hash=digest, json_fields=("ops",))
        await event(db, chat_id, "candidate", task_id=str(task_id), revision=number, change_set_id=str(new_id),
                    base_knowledge_revision=base, snapshot_hash=digest, snapshot_version=2, operations=operations)
    return {"task_id": str(task_id), "revision": number}
