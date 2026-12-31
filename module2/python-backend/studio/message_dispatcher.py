from uuid import UUID

from .db import Problem, one, rows
from .intent_policy import PolicyRejection, TaskDecision, task_decision
from .question_handler import answer_question
from .task_service import schedule


async def dispatch(db, graph_id, chat_id, message_id, knowledge, body, actions, routing, prepared):
    outcomes = {}
    scheduled_task = None
    for action in actions:
        results = [{"action_id": dep.action_id, "answer": outcomes[dep.action_id]["answer"]}
                   for dep in action.depends_on if dep.result == "ANSWER"]
        if routing and routing["messages"]:
            records = await rows(db, """SELECT id,content FROM studio_chat_message WHERE chat_id=:chat
                AND id=ANY(CAST(:ids AS uuid[])) ORDER BY created_at,id""",
                chat=chat_id, ids=[UUID(i) for i in routing["messages"]])
            results.extend({"action_id":"message/"+str(m["id"]),"answer":m["content"][:4000]} for m in records)
        if action.kind == "QUESTION":
            details = await answer_question(db, graph_id, chat_id, knowledge["title"], action.content,
                                            message_id, action.id, [result["answer"] for result in results],
                                            body.task_id if body.routing else None, body.base_revision, prepared.get(action.id))
            intent = "QUESTION"
        else:
            original_message = None
            if routing and routing.get("retry_revision"):
                # topics.recheck already locked this chat and exact task revision.
                previous = await one(db, """SELECT v.message_id,v.instructions,v.dependency_results,
                    coalesce(r.refreshed_graph_revision,v.base_knowledge_revision) AS base_knowledge_revision,
                    m.response->'context' AS context,
                    (SELECT max(number)+1 FROM studio_task_revision WHERE task_id=t.id) AS next_revision
                    FROM studio_task_revision v JOIN studio_agent_task t ON t.id=v.task_id
                    JOIN studio_chat_message m ON m.id=v.message_id AND m.chat_id=t.chat_id
                    JOIN studio_agent_run r ON r.task_id=t.id AND r.revision=v.number
                    WHERE t.id=:task AND t.chat_id=:chat AND t.status='FAILED' AND t.intent='BRAINSTORM'
                    AND t.revision=:rev AND v.number=t.revision AND r.status='FAILED'
                    ORDER BY r.created_at DESC LIMIT 1""",task=body.task_id,chat=chat_id,rev=routing["retry_revision"])
                if not previous:
                    raise Problem(409, "当前任务无法重试，请刷新后确认状态")
                context = previous["context"] or {}
                if (previous["base_knowledge_revision"] != knowledge["knowledge_revision"]
                        and (context.get("references") or context.get("strategy") in ("define","delete"))):
                    raise Problem(409, "图谱已更新，请重新选择引用后提交修改")
                original_message = previous["message_id"]
                decision = TaskDecision("IMPROVE", previous["instructions"], previous["dependency_results"],
                                        task_id=body.task_id, revision=previous["next_revision"], mode="RESTART")
            else:
                decision = await task_decision(db, chat_id, body, action, results, outcomes)
            if scheduled_task is not None and (decision.task_id is None or str(decision.task_id) != scheduled_task):
                raise PolicyRejection(422, "每条消息只能为一个任务生成图谱候选，请将独立任务拆成多条消息")
            details = await schedule(db, chat_id, message_id, knowledge["knowledge_revision"], decision,
                                     action_id=action.id, original_message=original_message,
                                     attachment_message_id=message_id if action.kind == "DOCUMENT" else None)
            scheduled_task = details["task_id"]
            intent = decision.intent
        outcomes[action.id] = {"action_id": action.id, "kind": action.kind, "intent": intent,
                               "depends_on": [dep.model_dump() for dep in action.depends_on], **details}
    return list(outcomes.values())
