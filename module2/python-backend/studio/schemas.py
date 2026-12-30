from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

RelationCategory = Literal["OTHER", "IS_A", "HAS_SUBTYPE", "PART_OF", "HAS_PART", "CAUSES", "DEPENDS_ON", "USES", "APPLIED_TO", "PRODUCES", "TRANSFORMS_INTO", "HAS_PROPERTY", "INFLUENCES", "RELATED_TO", "SUPPORTS", "CONTRADICTS"]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Content = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000)]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Quote = Annotated[str, StringConstraints(min_length=2, max_length=400)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateChat(Input):
    id: UUID
    title: Title


class ObjectRef(Input):
    kind: Literal["formal", "candidate", "history"]
    id: UUID
    version: int = Field(ge=0, le=2147483647)
    task_id: UUID | None = None


class Message(Input):
    references: list[ObjectRef] = Field(default_factory=list, max_length=12)
    message_ids: list[UUID] = Field(default_factory=list, max_length=12)
    expected_revision: int | None = Field(default=None, ge=1)
    expected_status: Literal["WORKING","REVIEW","FAILED","FINALIZED","RESPONDED"] | None = None
    operation: Literal["expand","explain","delete","define","brainstorm","answer","retry"] | None = None
    shared_attachment_ids: list[UUID] = Field(default_factory=list, max_length=8)
    request_id: UUID
    content: Content
    routing: Literal["auto", "reference", "new"] | None = None
    base_revision: int | None = Field(default=None, ge=1, le=2147483647)
    task_id: UUID | None = None
    mode: Literal["AUTO", "STEER", "RESTART", "DEFER"] = "AUTO"


class Finalize(Input):
    request_id: UUID
    snapshot_hash: Digest
    decisions: dict[UUID, Literal["APPROVED", "REJECTED"]] = Field(min_length=1, max_length=600)


class AssertionRestore(Input):
    request_id: UUID
    preview_hash: Digest
    binding_ids: set[UUID] = Field(max_length=600)


class CandidateConcept(Input):
    label: Title
    definition: Annotated[str, StringConstraints(max_length=1000)] = ""
    quotes: list[Quote] = Field(default_factory=list, max_length=4)
    existing_id: UUID | None = None


class CandidateRelation(Input):
    source: int = Field(ge=0)
    target: int = Field(ge=0)
    label: Title
    category: RelationCategory
    quotes: list[Quote] = Field(default_factory=list, max_length=4)


class AssertionParticipant(Input):
    role: Literal["ACTOR", "TARGET", "METHOD"]
    mention: Title
    concept: int | None = Field(default=None, ge=0)


class AssertionRelation(Input):
    source: int = Field(ge=0)
    target: int = Field(ge=0)
    predicate: Literal["COMPLEMENTS", "PRECEDES"]
    quotes: list[Quote] = Field(default_factory=list, max_length=4)


class CandidateAssertion(Input):
    fact_type: Literal["PROCESS"] = "PROCESS"
    action: Literal["CREATE", "UPDATE", "DELETE"] = "CREATE"
    target_id: UUID | None = None
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ""
    participants: list[AssertionParticipant] = Field(default_factory=list, max_length=20)
    relations: list[AssertionRelation] = Field(default_factory=list, max_length=30)
    quotes: list[Quote] = Field(default_factory=list, max_length=4)


class CandidateGraph(Input):
    concepts: list[CandidateConcept] = Field(max_length=30)
    relations: list[CandidateRelation] = Field(max_length=60)
    assertions: list[CandidateAssertion] = Field(default_factory=list, max_length=16)
