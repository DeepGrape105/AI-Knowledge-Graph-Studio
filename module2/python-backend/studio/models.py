from uuid import UUID

from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


# Partial mappings for the shared Flyway tables. The application never creates
# or mutates their schema through ORM metadata.
class Concept(Base):
    __tablename__ = "v1_concept"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    graph_id: Mapped[UUID]
    label: Mapped[str]
    definition: Mapped[str | None]


class Relation(Base):
    __tablename__ = "v1_relation"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    graph_id: Mapped[UUID]
    source_concept_id: Mapped[UUID]
    target_concept_id: Mapped[UUID]
    label: Mapped[str]
    category: Mapped[str]
