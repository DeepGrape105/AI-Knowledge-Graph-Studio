from uuid import uuid4

from .db import Problem, execute, fingerprint, one
from .repositories import chat, event, queue


async def retry_document(db, graph_id, chat_id, owner, task_id, request_id):
    await chat(db, graph_id, chat_id, owner, lock=True)
    digest = fingerprint({"retry_document": str(task_id)})
    replay = await one(db, "SELECT fingerprint,response FROM studio_chat_message WHERE chat_id=:chat AND request_id=:req",
                       chat=chat_id, req=request_id)
    if replay:
        if replay["fingerprint"] != digest:
            raise Problem(409, "请求 ID 已用于其他操作")
        return replay["response"]
    task = await one(db, """SELECT id,revision FROM studio_agent_task WHERE id=:id AND chat_id=:chat
        AND intent='DOCUMENT' AND status='FAILED' FOR UPDATE""", id=task_id, chat=chat_id)
    if not task:
        raise Problem(409, "仅可重试失败的文档任务")
    attachment = await one(db, """SELECT a.purged_at,a.document_id FROM studio_task_revision v
        JOIN studio_attachment a ON a.message_id=v.attachment_message_id WHERE v.task_id=:id AND v.number<=:revision
        ORDER BY v.number DESC LIMIT 1""", id=task_id, revision=task["revision"])
    if not attachment or attachment["purged_at"]:
        raise Problem(410, "源附件已清理，请重新上传")
    if attachment["document_id"]:
        document = await one(db, """SELECT payload_purged_at FROM v1_document_import WHERE id=:id FOR SHARE""",
                             id=attachment["document_id"])
        if document["payload_purged_at"]:
            raise Problem(410, "源文档已清理，请重新上传")
    await execute(db, """UPDATE studio_chunk_extraction SET attempts=0,error_code=NULL
        WHERE task_id=:id AND revision=:revision AND result IS NULL""", id=task_id, revision=task["revision"])
    reset = await execute(db, """UPDATE studio_agent_step SET status='PENDING',attempt_count=0,error_code=NULL,
        next_attempt_at=NULL,updated_at=clock_timestamp()
        WHERE task_id=:id AND revision=:revision
        AND status IN ('FAILED','RETRY_WAIT','PENDING')""", id=task_id, revision=task["revision"])
    run_id = uuid4()
    await execute(db, "UPDATE studio_agent_task SET status='WORKING' WHERE id=:id", id=task_id)
    if reset.rowcount:
        await event(db, chat_id, "step", task_id=str(task_id), run_id=str(run_id), revision=task["revision"],
                    status="PENDING", reset_count=reset.rowcount)
    result = {"task_id": str(task_id), "run_id": str(run_id), "revision": task["revision"], "mode": "RETRY"}
    message_id = uuid4()
    await execute(db, """INSERT INTO studio_chat_message(id,chat_id,request_id,role,content,intent,fingerprint,response)
        VALUES (:id,:chat,:req,'user','重试文档抽取','DOCUMENT',:digest,:result)""", id=message_id, chat=chat_id,
        req=request_id, digest=digest, result=result, json_fields=("result",))
    await queue(db, task_id, run_id, task["revision"], request_message_id=message_id)
    await event(db, chat_id, "queued", message_id=str(message_id), **result)
    return result
