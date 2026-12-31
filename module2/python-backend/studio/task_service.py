from uuid import uuid4

from .db import execute, one
from .intent_policy import TaskDecision
from .repositories import event, queue
from .retry_policy import DOCUMENT_RETRY
from .step_executor import abandon_attempts


async def schedule(db, chat_id, message_id, base_revision, decision: TaskDecision, *, action_id,
                   attachment_message_id=None, original_message=None):
    task_id = decision.task_id or uuid4()
    run_id = uuid4()
    number, mode, active_id = decision.revision, decision.mode, decision.active_run_id
    if decision.task_id is None:
        await execute(db, """INSERT INTO studio_agent_task(id,chat_id,intent,status,revision,parent_task_id)
            VALUES (:id,:chat,:intent,'WORKING',1,:parent)""",
                      id=task_id, chat=chat_id, intent=decision.intent, parent=decision.parent_task_id)

    await execute(db, """INSERT INTO studio_task_revision(task_id,number,message_id,instructions,
        base_knowledge_revision,mode,attachment_message_id,dependency_results)
        VALUES (:id,:n,:message,:instructions,:base,:mode,:attachment,:results)""",
                  id=task_id, n=number, message=original_message or message_id, instructions=decision.instructions,
                  base=base_revision, mode=mode, attachment=attachment_message_id, results=decision.dependency_results,
                  json_fields=("instructions", "results"))
    if mode == "DEFER":
        await execute(db, "UPDATE studio_agent_task SET deferred_revision=:n WHERE id=:id", n=number, id=task_id)
        run_id = active_id
    elif mode == "START":
        await queue(db, task_id, run_id, number)
    else:
        if active_id:
            active = await one(db, "SELECT * FROM studio_agent_run WHERE id=:id FOR UPDATE", id=active_id)
            await abandon_attempts(db, {**active, "chat_id": chat_id}, DOCUMENT_RETRY, terminal_error="SUPERSEDED")
        await execute(db, """UPDATE studio_agent_task SET status='WORKING',revision=:n,deferred_revision=NULL
                            WHERE id=:id""", n=number, id=task_id)
        await execute(db, "UPDATE studio_change_set SET status='SUPERSEDED' WHERE task_id=:id AND status='PENDING'",
                      id=task_id)
        if mode == "STEER":
            run_id = active_id
            await execute(db, """UPDATE studio_agent_run SET status='QUEUED',revision=:n,generation=generation+1,
                                 attempts=0,takeover_count=0,lease_owner=NULL,lease_until=NULL,
                                 refreshed_graph_revision=NULL,graph_refresh_count=0,
                                 request_message_id=NULL,available_at=clock_timestamp() WHERE id=:id""",
                          n=number, id=run_id)
        else:
            if active_id:
                await execute(db, """UPDATE studio_agent_run SET status='SUPERSEDED',generation=generation+1,
                                     lease_owner=NULL,lease_until=NULL WHERE id=:id""", id=active_id)
                await event(db, chat_id, "run_finished", task_id=str(task_id), run_id=str(active_id),
                            revision=active["revision"], generation=active["generation"], status="SUPERSEDED",
                            error_code="SUPERSEDED", message_id=str(message_id), action_id=action_id)
            await queue(db, task_id, run_id, number, request_message_id=message_id if original_message else None)

    reference = {"task_id": str(task_id), "run_id": str(run_id), "revision": number, "mode": mode}
    if decision.parent_task_id:
        reference["parent_task_id"] = str(decision.parent_task_id)
    await event(db, chat_id, "deferred" if mode == "DEFER" else "queued",
                message_id=str(message_id), action_id=action_id, **reference)
    return reference
