from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints

Revision = Annotated[int, Field(ge=0, le=9223372036854775807)]
Name = Annotated[str, StringConstraints(min_length=1, max_length=1000, pattern=r"\S")]
Domain = Literal["knowledge", "annotation", "view"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="ignore")


class NewGraph(Contract):
    title: Name
    clientRequestId: UUID


class RenameGraph(Contract):
    title: Name
    expectedTitle: str | None = None


class KnowledgeEdit(Contract):
    expectedKnowledgeRevision: Revision


class ConceptEdit(KnowledgeEdit):
    id: UUID | None = None
    label: Name
    definition: str | None = None
    disambiguation: str | None = None


class RelationEdit(KnowledgeEdit):
    id: UUID | None = None
    sourceConceptId: UUID
    targetConceptId: UUID
    label: str | None = None
    category: Literal["OTHER", "IS_A", "PART_OF", "CAUSES", "RELATED_TO", "SUPPORTS", "CONTRADICTS"]


class PositionEdit(Contract):
    expectedViewRevision: Revision
    x: FiniteFloat
    y: FiniteFloat


class Position(Contract):
    conceptId: UUID
    x: FiniteFloat
    y: FiniteFloat
    manuallyPositioned: bool


class LayoutEdit(Contract):
    expectedViewRevision: Revision
    positions: list[Position] = Field(max_length=10000)
    removeIds: list[UUID] = Field(max_length=10000)


class NoteEdit(Contract):
    expectedAnnotationRevision: Revision
    content: str | None = None


class DomainRestore(Contract):
    expectedRevision: Revision
    clientRequestId: UUID


class RestoreObject(Contract):
    entityKind: Literal["CONCEPT", "RELATION", "ASSERTION"]
    entityId: UUID
    # Missing selection means the complete historical assertion binding set.
    bindingIds: list[UUID] | None = Field(default=None, max_length=600)


class KnowledgeRestore(Contract):
    expectedKnowledgeRevision: Revision
    clientRequestId: UUID
    objects: list[RestoreObject] | None = Field(default=None, min_length=1, max_length=100)
    entityKind: Literal["CONCEPT", "RELATION", "ASSERTION"] | None = None
    entityId: UUID | None = None
