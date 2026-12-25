from .db import execute, rows


async def sweep(sessions, days: int, limit=25):
    if days <= 0:
        return 0
    count = 0
    async with sessions.begin() as db:
        sources = await rows(db, """SELECT d.id,d.graph_id,d.owner_user_id FROM v1_document_import d
            JOIN v1_source_document s ON s.id=d.id AND s.graph_id=d.graph_id
            WHERE d.payload_purged_at IS NULL AND s.metadata->>'importedBy'='python-chat'
            AND d.created_at < now()-:days*interval '1 day'
            AND NOT EXISTS (SELECT 1 FROM v1_evidence e WHERE e.graph_id=d.graph_id AND e.source_id=d.id)
            AND NOT EXISTS (SELECT 1 FROM studio_attachment a JOIN studio_task_revision v ON v.attachment_message_id=a.message_id
                            JOIN studio_agent_task t ON t.id=v.task_id WHERE a.document_id=d.id
                            AND t.status IN ('WORKING','REVIEW'))
            ORDER BY d.created_at,d.id LIMIT :limit FOR UPDATE OF d SKIP LOCKED""", days=days, limit=limit)
        for source in sources:
            # A finalization may have obtained the source lock while this scan waited.
            # Recheck references with a fresh statement before deleting any payload.
            safe = await rows(db, """SELECT id FROM v1_document_import d WHERE d.id=:id
                AND NOT EXISTS (SELECT 1 FROM v1_evidence e WHERE e.graph_id=d.graph_id AND e.source_id=d.id)
                AND NOT EXISTS (SELECT 1 FROM studio_attachment a JOIN studio_task_revision v ON v.attachment_message_id=a.message_id
                                JOIN studio_agent_task t ON t.id=v.task_id WHERE a.document_id=d.id
                                AND t.status IN ('WORKING','REVIEW'))
                AND NOT EXISTS (SELECT 1 FROM v1_document_model_call c WHERE c.document_id=d.id)""", id=source["id"])
            if not safe:
                continue
            await execute(db, """DELETE FROM studio_semantic_index i USING v1_document_chunk c
                WHERE i.kind='chunk' AND i.object_id=c.id AND c.document_id=:id""", id=source["id"])
            await execute(db, "DELETE FROM studio_document_grant WHERE document_id=:id", id=source["id"])
            await execute(db, "DELETE FROM v1_document_chunk WHERE document_id=:id", id=source["id"])
            await execute(db, """UPDATE v1_document_import SET raw_content=NULL,parsed_text=NULL,
                parsed_metadata='{}',aggregate_result='{}',payload_purged_at=now(),updated_at=now()
                WHERE id=:id""", id=source["id"])
            await execute(db, """INSERT INTO v1_document_purge_audit(document_id,graph_id,owner_user_id,outcome,reason)
                VALUES (:id,:graph_id,:owner_user_id,'PURGED','PYTHON_UNREFERENCED_TERMINAL_PAYLOAD')""", **source)
            count += 1
    async with sessions.begin() as db:
        chats = await rows(db, """SELECT c.id FROM studio_chat c WHERE EXISTS (
            SELECT 1 FROM studio_agent_task t JOIN studio_task_revision v ON v.task_id=t.id
            JOIN studio_attachment a ON a.message_id=v.attachment_message_id
            WHERE t.chat_id=c.id AND t.status IN ('FAILED','FINALIZED') AND a.payload IS NOT NULL
            AND a.created_at < now()-:days*interval '1 day')
            ORDER BY c.id LIMIT :limit FOR UPDATE OF c SKIP LOCKED""", days=days, limit=limit)
        for chat in chats:
            purged = await execute(db, """UPDATE studio_attachment a SET payload=NULL,purged_at=now()
                FROM studio_task_revision v JOIN studio_agent_task t ON t.id=v.task_id
                WHERE v.attachment_message_id=a.message_id AND t.chat_id=:chat AND t.status IN ('FAILED','FINALIZED')
                AND a.payload IS NOT NULL AND a.created_at < now()-:days*interval '1 day'""",
                                   chat=chat["id"], days=days)
            count += purged.rowcount
    return count
