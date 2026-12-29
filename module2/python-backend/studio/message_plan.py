from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from uuid import uuid4

from .planner_draft import (
    ActionKind, DependencyResult, DraftDocument, DraftFollowUp, DraftImprove, PlannerDraft, TaskTarget, Timing,
)
from .schemas import Input


class Dependency(Input):
    action_id: str
    result: DependencyResult


@dataclass(frozen=True)
class Action:
    id: str
    kind: ActionKind
    content: str
    depends_on: tuple[Dependency, ...]
    target: TaskTarget | None = None
    timing: Timing = "default"
    source_text: str | None = None
    task_from: str | None = None
    semantics: dict | None = None


@dataclass(frozen=True)
class MessagePlan:
    actions: tuple[Action, ...]
    decision: dict | None = None

    def ordered(self) -> list[Action]:
        dependencies = {action.id: [item.action_id for item in action.depends_on] for action in self.actions}
        sorter = TopologicalSorter(dependencies)
        sorter.prepare()
        ready = set(sorter.get_ready())
        ordered = []
        while ready:
            action = next(action for action in self.actions if action.id in ready)
            ready.remove(action.id)
            ordered.append(action)
            sorter.done(action.id)
            ready.update(sorter.get_ready())
        return ordered


def compile_plan(draft: PlannerDraft) -> MessagePlan:
    ids = [uuid4().hex for _ in draft.actions]
    actions = []
    for action_id, action in zip(ids, draft.actions):
        refs = [dep.action_index for dep in action.depends_on]
        if len(set(refs)) != len(refs) or any(ref > len(ids) for ref in refs):
            raise ValueError("依赖必须引用唯一且存在的操作")
        target = action.target if isinstance(action, (DraftImprove, DraftFollowUp)) else None
        dependencies = []
        task_from = None
        for dep in action.depends_on:
            upstream = ids[dep.action_index - 1]
            is_question = draft.actions[dep.action_index - 1].kind == "QUESTION"
            if (dep.result == "ANSWER" and not is_question) or (dep.result in {"CANDIDATE", "TASK"} and is_question):
                raise ValueError("依赖所需的结果与操作类型不一致")
            if dep.result == "TASK":
                if not isinstance(action, DraftImprove) or target.kind != "none" or task_from is not None:
                    raise ValueError("同消息的任务目标只能通过一个 TASK 依赖指定")
                task_from = upstream
            dependencies.append(Dependency(action_id=upstream, result=dep.result))
        actions.append(Action(
            id=action_id, kind=action.kind, content=action.content, depends_on=tuple(dependencies), target=target,
            timing=action.timing if isinstance(action, DraftImprove) else "default",
            source_text=action.source_text if isinstance(action, DraftDocument) else None, task_from=task_from,
            semantics=action.semantics.model_dump() if action.semantics else None,
        ))
    plan = MessagePlan(tuple(actions))
    try:
        plan.ordered()
    except CycleError as error:
        raise ValueError("操作依赖不能形成循环") from error
    return plan
