from .intent_policy import PolicyRejection, task_decision
from .question_handler import answer_question
from .task_service import schedule


async def dispatch(db, graph_id, chat_id, message_id, knowledge, body, actions):
    outcomes = {}
    scheduled_task = None
    for action in actions:
        results = [{"action_id": dep.action_id, "answer": outcomes[dep.action_id]["answer"]}
                   for dep in action.depends_on if dep.result == "ANSWER"]
        if action.kind == "QUESTION":
            details = await answer_question(db, graph_id, chat_id, knowledge["title"], action.content,
                                            message_id, action.id, [result["answer"] for result in results])
            intent = "QUESTION"
        else:
            decision = await task_decision(db, chat_id, body, action, results, outcomes)
            if scheduled_task is not None and (decision.task_id is None or str(decision.task_id) != scheduled_task):
                raise PolicyRejection(422, "每条消息只能为一个任务生成图谱候选，请将独立任务拆成多条消息")
            details = await schedule(db, chat_id, message_id, knowledge["knowledge_revision"], decision,
                                     action_id=action.id,
                                     attachment_message_id=message_id if action.kind == "DOCUMENT" else None)
            scheduled_task = details["task_id"]
            intent = decision.intent
        outcomes[action.id] = {"action_id": action.id, "kind": action.kind, "intent": intent,
                               "depends_on": [dep.model_dump() for dep in action.depends_on], **details}
    return list(outcomes.values())
