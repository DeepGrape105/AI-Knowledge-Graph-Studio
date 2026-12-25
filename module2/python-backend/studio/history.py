from uuid import uuid4

from .db import Problem, execute, fingerprint, one, rows
from .repositories import chat, event, graph
from .snapshots import review_snapshot_v2


async def knowledge_history(db, graph_id, owner, before):
    await graph(db, graph_id, owner)
    return await rows(db, """SELECT history.revision,min(history.created_at) AS created_at FROM (
        SELECT revision,created_at FROM v1_revision_checkpoint WHERE graph_id=:id AND domain='KNOWLEDGE'
        UNION ALL
        SELECT revision,created_at FROM v1_revision_journal WHERE graph_id=:id AND domain='KNOWLEDGE'
        ) history WHERE history.revision < :before GROUP BY history.revision
        ORDER BY history.revision DESC LIMIT 50""", id=graph_id, before=before)


async def restore_candidate(db, graph_id, chat_id, owner, source_id, request_id):
    await chat(db, graph_id, chat_id, owner, lock=True)
    digest = fingerprint({"restore": str(source_id)})
    previous = await restore_replay(db, chat_id, request_id, digest)
    if previous is not None:
        return previous
    current = await graph(db, graph_id, owner, lock=True)
    source = await one(db, """SELECT c.operations,t.intent,r.decisions,r.result_knowledge_revision
        FROM studio_change_set c JOIN studio_finalize_receipt r ON r.change_set_id=c.id
        JOIN studio_agent_task t ON t.id=c.task_id JOIN studio_chat ch ON ch.id=t.chat_id
        WHERE ch.graph_id=:graph AND c.id=:id""", graph=graph_id, id=source_id)
    base = current["knowledge_revision"]
    if not source or source["intent"] == "RESTORE" or source["result_knowledge_revision"] != base:
        raise Problem(409, "仅可撤回当前知识修订中由 Python 批次新增的实体")
    applied = [op for op in source["operations"] if source["decisions"][op["id"]] == "APPROVED"]
    if any(op["kind"].endswith("ASSERTION") for op in applied):
        raise Problem(409, "包含断言的批次需要通过完整断言聚合恢复")
    if any(op.get("evidence") for op in applied):
        raise Problem(409, "此批次包含正式证据，请在知识历史中审核恢复范围")
    operations = [{"id": str(uuid4()), "kind": op["kind"].replace("CREATE_", "DELETE_"),
                   "label": op["label"], "entity_id": op["id"]}
                  for op in applied if op["kind"].startswith("CREATE_")]
    if not operations:
        raise Problem(409, "所选批次没有发布实体")
    return await publish_restore(db, graph_id, chat_id, request_id, digest, base, operations,
                                 f"撤回候选批次 {source_id}")


async def restore_replay(db, chat_id, request_id, digest):
    previous = await one(db, """SELECT response,fingerprint FROM studio_chat_message
        WHERE chat_id=:chat AND request_id=:request""", chat=chat_id, request=request_id)
    if previous and previous["fingerprint"] != digest:
        raise Problem(409, "请求 ID 已用于另一条消息")
    return previous["response"] if previous else None


async def publish_restore(db, graph_id, chat_id, request_id, digest, base, operations, content):
    message_id, task_id, candidate_id = uuid4(), uuid4(), uuid4()
    result = {"task_id": str(task_id), "change_set_id": str(candidate_id)}
    await execute(db, """INSERT INTO studio_chat_message(id,chat_id,request_id,role,content,intent,fingerprint,response)
        VALUES (:id,:chat,:request,'user',:content,'RESTORE',:digest,:response)""",
                  id=message_id, chat=chat_id, request=request_id, content=content,
                  digest=digest, response=result, json_fields=("response",))
    await execute(db, """INSERT INTO studio_agent_task(id,chat_id,intent,status,revision)
        VALUES (:id,:chat,'RESTORE','REVIEW',1)""", id=task_id, chat=chat_id)
    await execute(db, """INSERT INTO studio_task_revision(task_id,number,message_id,instructions,
        base_knowledge_revision,mode) VALUES (:task,1,:message,:instructions,:base,'START')""",
                  task=task_id, message=message_id, instructions=[content],
                  base=base, json_fields=("instructions",))
    snapshot_hash = review_snapshot_v2(graph_id, task_id, 1, base, operations)
    await execute(db, """INSERT INTO studio_change_set(id,task_id,revision,base_knowledge_revision,
        operations,snapshot_hash,status,snapshot_version) VALUES (:id,:task,1,:base,:ops,:hash,'PENDING',2)""",
                  id=candidate_id, task=task_id, base=base, ops=operations, hash=snapshot_hash, json_fields=("ops",))
    await event(db, chat_id, "candidate", **result, revision=1, snapshot_hash=snapshot_hash,
                base_knowledge_revision=base, snapshot_version=2, operations=operations)
    return result
