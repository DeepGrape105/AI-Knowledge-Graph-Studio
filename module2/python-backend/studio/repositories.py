from uuid import UUID

from .db import Problem, execute, one


async def graph(db, graph_id: UUID, owner: UUID, *, lock=False):
    sql = """SELECT id, title, knowledge_revision FROM v1_graph
             WHERE id=:id AND owner_user_id=:owner AND deleted_at IS NULL"""
    row = await one(db, sql + (" FOR UPDATE" if lock else ""), id=graph_id, owner=owner)
    if row is None:
        raise Problem(404, "图谱不存在")
    return row


async def chat(db, graph_id: UUID, chat_id: UUID, owner: UUID, *, lock=False):
    sql = """SELECT c.* FROM studio_chat c
             JOIN v1_graph g ON g.id=c.graph_id AND g.deleted_at IS NULL
             WHERE c.id=:id AND c.graph_id=:graph AND c.owner_user_id=:owner"""
    row = await one(db, sql + (" FOR UPDATE OF c" if lock else ""), id=chat_id, graph=graph_id, owner=owner)
    if row is None:
        raise Problem(404, "会话不存在")
    return row


async def event(db, chat_id: UUID, event_type: str, **payload):
    # Callers serialize writers by locking this chat before allocating an SSE ID.
    await execute(db, """INSERT INTO studio_event_log(chat_id,event_type,payload,created_at)
        VALUES (:id,:kind,:data,clock_timestamp())""",
                  id=chat_id, kind=event_type, data=payload, json_fields=("data",))


async def queue(db, task_id: UUID, run_id: UUID, number: int, *, request_message_id=None):
    await execute(db, """INSERT INTO studio_agent_run(id,task_id,revision,status,available_at,request_message_id)
        VALUES (:id,:task,:number,'QUEUED',clock_timestamp(),:message)""",
                  id=run_id, task=task_id, number=number, message=request_message_id)
