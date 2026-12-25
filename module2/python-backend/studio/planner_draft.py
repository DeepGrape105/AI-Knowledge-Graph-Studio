from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from .schemas import Content, Input

MAX_ACTIONS = 8
Timing = Literal["default", "redirect", "start_over", "after_current"]
DependencyResult = Literal["DISPATCHED", "ANSWER", "CANDIDATE", "TASK"]
ActionKind = Literal["QUESTION", "CREATE_TASK", "IMPROVE", "FOLLOW_UP", "DOCUMENT"]


class NamedTask(Input):
    kind: Literal["named_task"]
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)]


class SelectedTask(Input):
    kind: Literal["selected_task"]


class UnresolvedTarget(Input):
    kind: Literal["unresolved"]


class NoTarget(Input):
    kind: Literal["none"]


TaskTarget = Annotated[NamedTask | SelectedTask | UnresolvedTarget | NoTarget, Field(discriminator="kind")]


class DraftDependency(Input):
    action_index: int = Field(strict=True, ge=1, le=MAX_ACTIONS)
    result: DependencyResult = "DISPATCHED"


class DraftAction(Input):
    content: Content
    depends_on: list[DraftDependency] = Field(default_factory=list, max_length=MAX_ACTIONS - 1)


class DraftQuestion(DraftAction):
    kind: Literal["QUESTION"]


class DraftCreateTask(DraftAction):
    kind: Literal["CREATE_TASK"]


class DraftImprove(DraftAction):
    kind: Literal["IMPROVE"]
    target: TaskTarget
    timing: Timing = "default"


class DraftFollowUp(DraftAction):
    kind: Literal["FOLLOW_UP"]
    target: TaskTarget


class DraftDocument(DraftAction):
    kind: Literal["DOCUMENT"]
    source_text: Content | None = None


DraftOperation = Annotated[
    DraftQuestion | DraftCreateTask | DraftImprove | DraftFollowUp | DraftDocument,
    Field(discriminator="kind"),
]


class PlannerDraft(Input):
    actions: list[DraftOperation] = Field(min_length=1, max_length=MAX_ACTIONS)
