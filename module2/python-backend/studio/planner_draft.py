from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from .schemas import Title, Content, Input

MAX_ACTIONS = 8
Timing = Literal["default", "redirect", "start_over", "after_current"]
DependencyResult = Literal["DISPATCHED", "ANSWER", "CANDIDATE", "TASK"]
ActionKind = Literal["QUESTION", "CREATE_TASK", "IMPROVE", "FOLLOW_UP", "DOCUMENT"]


class NamedTask(Input):
    kind: Literal["named_task"]
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)]


class TaskRef(Input):
    kind: Literal["task_ref"]
    ref: Annotated[str, StringConstraints(pattern=r"^T[1-9][0-9]{0,8}$")]


class SelectedTask(Input):
    kind: Literal["selected_task"]


class UnresolvedTarget(Input):
    kind: Literal["unresolved"]


class NoTarget(Input):
    kind: Literal["none"]


TaskTarget = Annotated[TaskRef | NamedTask | SelectedTask | UnresolvedTarget | NoTarget, Field(discriminator="kind")]


class DraftDependency(Input):
    action_index: int = Field(strict=True, ge=1, le=MAX_ACTIONS)
    result: DependencyResult = "DISPATCHED"


class Semantics(Input):
    strategy: Literal["add", "expand", "define", "delete", "lookup", "explain", "general"] = "add"
    nodes: list[Title] = Field(default_factory=list, max_length=12)
    # One-based indexes into the server-provided conversation, not arbitrary IDs.
    messages: list[int] = Field(default_factory=list, max_length=12)
    previous_version: bool = False
    research: Literal["auto", "required", "local"] = "auto"
    persistent: list[Title] = Field(default_factory=list, max_length=6)
    definition: Annotated[str, StringConstraints(max_length=1000)] | None = None


class DraftAction(Input):
    semantics: Semantics | None = None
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
