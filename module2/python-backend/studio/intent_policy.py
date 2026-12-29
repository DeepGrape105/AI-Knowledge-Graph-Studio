import re
from dataclasses import dataclass
from uuid import UUID

from .db import Problem, one, rows
from .documents import Upload, inspect
from .message_plan import MessagePlan
from .planner_draft import NamedTask, SelectedTask

MODE_BY_TIMING = {"default": "AUTO", "redirect": "STEER", "start_over": "RESTART", "after_current": "DEFER"}
SELECTION_REFERENCE = re.compile(
    r"当前\s*(?:选中\s*)?的?\s*任务|(?:选中|所选)的?任务|\b(?:current(?:ly selected)?|selected) task\b", re.I
)
SELECTION_AMBIGUITY = re.compile(
    r"不要|(?<!分)别|不(?:必|用|是|改|修改)|不确定(?:是|要|哪|改|选)|无需|没决定|还是|二选一"
    r"|(?:未|没|非)选中|非当前"
    r"|\b(?:don['’]t|do not|not|instead of|unsure|either|or)\b", re.I
)


def refers_to_selected_task(content: str) -> bool:
    clauses = [part for part in re.split(r"[，。；！？、,.;!?\n]", content) if SELECTION_REFERENCE.search(part)]
    return bool(clauses) and not any(SELECTION_AMBIGUITY.search(part) for part in clauses)


class PolicyRejection(Problem):
    def __init__(self, status, detail):
        super().__init__(status, detail, code="INTENT_POLICY_REJECTED")


@dataclass(frozen=True)
class TaskDecision:
    intent: str
    instructions: list[str]
    dependency_results: list[dict]
    task_id: UUID | None = None
    parent_task_id: UUID | None = None
    active_run_id: UUID | None = None
    revision: int = 1
    mode: str = "START"


def validate_plan(plan: MessagePlan, user_content: str, upload: Upload | None) -> Upload | None:
    by_id = {action.id: action for action in plan.actions}
    for action in plan.actions:
        for dep in action.depends_on:
            if dep.result == "CANDIDATE":
                first = by_id[dep.action_id]
                raise PolicyRejection(422, f"请先单独提交「{first.content[:120]}」并等待候选生成，再提交「{action.content[:120]}」")
    documents = [action for action in plan.actions if action.kind == "DOCUMENT"]
    if len(documents) > 1 or (upload and not documents):
        raise PolicyRejection(422, "一条消息只能指定一个文档抽取来源")
    if not documents:
        return None
    source = documents[0].source_text
    if upload and source is None:
        return upload
    if upload or not source or source not in user_content:
        raise PolicyRejection(422, "文档抽取需要附件或消息中可核实的原文")
    return inspect("聊天文本.txt", "text/plain", source.encode())


async def resolve_target(db, chat_id, body, action, outcomes):
    if action.task_from:
        return UUID(outcomes[action.task_from]["task_id"])
    if (isinstance(action.target, SelectedTask) and body.task_id
            and (body.routing or (refers_to_selected_task(body.content) and refers_to_selected_task(action.content)))):
        return body.task_id
    if isinstance(action.target, NamedTask):
        matches = await rows(db, """SELECT t.id FROM studio_agent_task t
            JOIN studio_task_revision v ON v.task_id=t.id AND v.number=1
            WHERE t.chat_id=:chat AND lower(btrim(left(v.instructions->>0,400)))=lower(:name)
            LIMIT 2""", chat=chat_id, name=action.target.name)
        if len(matches) == 1:
            return matches[0]["id"]
    raise Problem(422, "无法确定目标任务，请指明唯一的任务名称或明确使用当前选中的任务",
                  code="INTENT_CLARIFICATION_REQUIRED")


async def task_decision(db, chat_id, body, action, dependency_results, outcomes) -> TaskDecision:
    content = action.content
    if action.kind in {"CREATE_TASK", "DOCUMENT"}:
        # BRAINSTORM is the existing persisted worker intent for generic graph generation.
        intent = "BRAINSTORM" if action.kind == "CREATE_TASK" else "DOCUMENT"
        return TaskDecision(intent, [content], dependency_results)

    task_id = await resolve_target(db, chat_id, body, action, outcomes)
    task = await one(db, """SELECT id,intent,status,revision,deferred_revision
        FROM studio_agent_task WHERE id=:id AND chat_id=:chat FOR UPDATE""", id=task_id, chat=chat_id)
    if task is None:
        raise PolicyRejection(404, "会话中找不到目标任务")
    if action.kind == "FOLLOW_UP":
        if task["status"] != "FINALIZED":
            raise PolicyRejection(409, "该任务尚未终结，请在原任务上提交改进")
        return TaskDecision("BRAINSTORM", [content], dependency_results, parent_task_id=task_id)
    if task["status"] == "FINALIZED":
        raise PolicyRejection(409, "该任务已终结，请提交同话题续接请求以创建新任务")
    if task["intent"] == "RESTORE":
        raise PolicyRejection(409, "历史恢复任务无法继续修改")

    # Explicit UI controls only apply to the matching IMPROVE.
    explicit_mode = body.mode != "AUTO" and not action.task_from and (
        body.task_id is None or body.task_id == task_id
    )
    last = task["deferred_revision"] or task["revision"]
    if body.base_revision:
        from .topics import snapshot
        if not await snapshot(db, chat_id, task_id, body.base_revision):
            raise PolicyRejection(409, "该版本已不可用，请重新选择")
    prior = await one(db, """SELECT instructions,dependency_results FROM studio_task_revision
        WHERE task_id=:id AND number=:n""",
                      id=task_id, n=body.base_revision or last)
    instructions = [*prior["instructions"], content]
    highest = await one(db,"SELECT max(number) AS n FROM studio_task_revision WHERE task_id=:id",id=task_id)
    last = max(last,highest["n"])
    dependency_results = [item for item in prior["dependency_results"]
                          if item.get("action_id") != "previous_answer" and not item.get("action_id","").startswith("message/")] + dependency_results
    if sum(map(len, instructions)) + sum(len(item["answer"]) for item in dependency_results) > 64000:
        raise PolicyRejection(422, "任务累计输入超过长度限制，请开启新任务")
    active = await one(db, """SELECT id FROM studio_agent_run WHERE task_id=:id AND revision=:revision
        AND status IN ('QUEUED','RUNNING') FOR UPDATE""", id=task_id, revision=task["revision"])
    requested_mode = body.mode if explicit_mode else MODE_BY_TIMING[action.timing]
    if not active and explicit_mode and requested_mode in {"STEER", "DEFER"}:
        raise PolicyRejection(409, "运行已结束，请重新生成候选")
    mode = ("STEER" if requested_mode == "AUTO" else requested_mode) if active else "RESTART"
    return TaskDecision("IMPROVE", instructions, dependency_results, task_id=task_id,
                        active_run_id=active["id"] if active else None, revision=last + 1, mode=mode)
