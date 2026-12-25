from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Header, Query, Request, Response

from . import graph_history as history
from . import graph_service as service
from .assertions import load as load_assertion
from .auth import Owner
from .db import Problem, one
from .graph_restore import propose
from .graph_schemas import (ConceptEdit, Domain, DomainRestore, KnowledgeEdit, KnowledgeRestore, LayoutEdit,
                            NewGraph, NoteEdit, PositionEdit, RelationEdit, RenameGraph)

router = APIRouter(prefix="/api/graph/v1")
OperationId = Annotated[UUID | None, Header(alias="X-Operation-Id")]
HistoryKind = Literal["CONCEPT", "RELATION", "ASSERTION"]


@router.get("")
async def graphs(request: Request, owner: Owner):
    async with request.app.state.sessions() as db:
        return await service.list_graphs(db, owner)


@router.post("")
async def create(request: Request, owner: Owner, body: NewGraph):
    async with request.app.state.sessions.begin() as db:
        return await service.create_graph(db, owner, body.title, body.clientRequestId)


@router.get("/{graph_id}")
async def read(request: Request, graph_id: UUID, owner: Owner):
    async with request.app.state.sessions.begin() as db:
        return await service.snapshot(db, graph_id, owner)


@router.patch("/{graph_id}")
async def rename(request: Request, graph_id: UUID, owner: Owner, body: RenameGraph, op_id: OperationId = None):
    async with request.app.state.sessions.begin() as db:
        return await service.change_graph(db, graph_id, owner, op_id, title=body.title, expected_title=body.expectedTitle)


@router.delete("/{graph_id}", status_code=204)
async def recycle(request: Request, graph_id: UUID, owner: Owner, op_id: OperationId = None):
    async with request.app.state.sessions.begin() as db:
        await service.change_graph(db, graph_id, owner, op_id)
    return Response(status_code=204)


@router.get("/{graph_id}/operations/{operation_id}")
async def receipt(request: Request, graph_id: UUID, operation_id: UUID, owner: Owner):
    async with request.app.state.sessions() as db:
        value = await service.edit_receipt(db, graph_id, owner, operation_id)
    return value if value else Response(status_code=204)


async def knowledge_fields(request, graph_id, owner, body, op_id, method, entity_id=None):
    create_entity = entity_id is None
    if create_entity and op_id and not body.id:
        raise Problem(422, "带回执的创建需要实体 ID")
    entity_id = entity_id or body.id or uuid4()
    async with request.app.state.sessions.begin() as db:
        result = await service.edit(db, graph_id, owner, "KNOWLEDGE", body.expectedKnowledgeRevision,
            op_id, service.edit_fingerprint(request.method, request.url.path, body),
            lambda: method(db, graph_id, entity_id, body.model_dump(mode="json"), create=create_entity),
            replay={"id": entity_id} if create_entity else None)
    return result if create_entity else Response(status_code=204)


@router.post("/{graph_id}/concepts")
async def create_concept(request: Request, graph_id: UUID, owner: Owner, body: ConceptEdit, op_id: OperationId = None):
    return await knowledge_fields(request, graph_id, owner, body, op_id, service.concept_fields)


@router.put("/{graph_id}/concepts/{concept_id}", status_code=204)
async def update_concept(request: Request, graph_id: UUID, concept_id: UUID, owner: Owner, body: ConceptEdit,
                         op_id: OperationId = None):
    return await knowledge_fields(request, graph_id, owner, body, op_id, service.concept_fields, concept_id)


@router.post("/{graph_id}/relations")
async def create_relation(request: Request, graph_id: UUID, owner: Owner, body: RelationEdit, op_id: OperationId = None):
    return await knowledge_fields(request, graph_id, owner, body, op_id, service.relation_fields)


@router.put("/{graph_id}/relations/{relation_id}", status_code=204)
async def update_relation(request: Request, graph_id: UUID, relation_id: UUID, owner: Owner, body: RelationEdit,
                          op_id: OperationId = None):
    return await knowledge_fields(request, graph_id, owner, body, op_id, service.relation_fields, relation_id)


async def knowledge_tombstone(request, graph_id, entity_id, owner, body, op_id, kind):
    async with request.app.state.sessions.begin() as db:
        await service.edit(db, graph_id, owner, "KNOWLEDGE", body.expectedKnowledgeRevision,
            op_id, service.edit_fingerprint(request.method, request.url.path, body),
            lambda: service.toggle_deleted(db, graph_id, kind, entity_id, deleted=request.method == "DELETE"))
    return Response(status_code=204)


@router.delete("/{graph_id}/concepts/{concept_id}", status_code=204)
@router.post("/{graph_id}/concepts/{concept_id}/restore", status_code=204)
async def concept_tombstone(request: Request, graph_id: UUID, concept_id: UUID, owner: Owner,
                            body: KnowledgeEdit, op_id: OperationId = None):
    return await knowledge_tombstone(request, graph_id, concept_id, owner, body, op_id, "CONCEPT")


@router.delete("/{graph_id}/relations/{relation_id}", status_code=204)
@router.post("/{graph_id}/relations/{relation_id}/restore", status_code=204)
async def relation_tombstone(request: Request, graph_id: UUID, relation_id: UUID, owner: Owner,
                             body: KnowledgeEdit, op_id: OperationId = None):
    return await knowledge_tombstone(request, graph_id, relation_id, owner, body, op_id, "RELATION")


@router.put("/{graph_id}/positions/layout", status_code=204)
async def layout(request: Request, graph_id: UUID, owner: Owner, body: LayoutEdit, op_id: OperationId = None):
    if not (body.positions or body.removeIds):
        raise Problem(422, "请提供坐标改动")
    async with request.app.state.sessions.begin() as db:
        await service.edit(db, graph_id, owner, "VIEW", body.expectedViewRevision, op_id,
            service.edit_fingerprint("PUT", request.url.path, body), lambda: service.write_positions(
                db, graph_id, [item.model_dump(mode="json") for item in body.positions], body.removeIds))
    return Response(status_code=204)


@router.put("/{graph_id}/positions/{concept_id}", status_code=204)
async def position(request: Request, graph_id: UUID, concept_id: UUID, owner: Owner, body: PositionEdit,
                   op_id: OperationId = None):
    async with request.app.state.sessions.begin() as db:
        await service.edit(db, graph_id, owner, "VIEW", body.expectedViewRevision, op_id,
            service.edit_fingerprint("PUT", request.url.path, body), lambda: service.write_positions(db, graph_id,
                [{"conceptId": concept_id, "x": body.x, "y": body.y, "manuallyPositioned": True}]))
    return Response(status_code=204)


@router.get("/{graph_id}/annotations/{concept_id}")
async def annotation(request: Request, graph_id: UUID, concept_id: UUID, owner: Owner):
    async with request.app.state.sessions.begin() as db:
        await service.owned(db, graph_id, owner, lock="FOR SHARE")
        await service.active_concepts(db, graph_id, [concept_id])
        note = await one(db, """SELECT concept_id AS "conceptId",content,note_revision AS "noteRevision" FROM v1_annotation
            WHERE graph_id=:graph AND concept_id=:id AND owner_user_id=:owner AND deleted_at IS NULL""",
                         graph=graph_id, id=concept_id, owner=owner)
    return note if note else Response(status_code=204)


@router.put("/{graph_id}/annotations/{concept_id}", status_code=204)
async def save_note(request: Request, graph_id: UUID, concept_id: UUID, owner: Owner, body: NoteEdit,
                    op_id: OperationId = None):
    async with request.app.state.sessions.begin() as db:
        await service.edit(db, graph_id, owner, "ANNOTATION", body.expectedAnnotationRevision, op_id,
            service.edit_fingerprint("PUT", request.url.path, body),
            lambda: service.write_note(db, graph_id, owner, concept_id, body.content))
    return Response(status_code=204)


@router.get("/{graph_id}/history/{domain}")
async def history_list(request: Request, graph_id: UUID, domain: Domain, owner: Owner,
                       before: Annotated[int, Query(ge=0, le=9223372036854775807)] = 9223372036854775807):
    async with request.app.state.sessions() as db:
        return await history.history_list(db, graph_id, owner, domain.upper(), before)


@router.get("/{graph_id}/history/{domain}/{revision}")
async def checkpoint(request: Request, graph_id: UUID, domain: Domain, revision: int, owner: Owner):
    async with request.app.state.sessions.begin() as db:
        await service.owned(db, graph_id, owner, lock="FOR SHARE")
        return await history.state_at(db, graph_id, domain.upper(), revision)


@router.get("/{graph_id}/history/knowledge/{revision}/preview")
async def preview(request: Request, graph_id: UUID, revision: int, owner: Owner):
    async with request.app.state.sessions.begin() as db:
        return await history.preview(db, graph_id, owner, revision)


@router.get("/{graph_id}/history/knowledge/{revision}/diff")
async def diff(request: Request, graph_id: UUID, revision: int, owner: Owner,
               against: Annotated[int | None, Query(ge=0, le=9223372036854775807)] = None):
    async with request.app.state.sessions.begin() as db:
        return await history.diff(db, graph_id, owner, revision, against)


@router.get("/{graph_id}/history/knowledge/{revision}/objects/{kind}/{entity_id}")
async def compare_object(request: Request, graph_id: UUID, revision: int, kind: HistoryKind, entity_id: UUID, owner: Owner,
                         against: Annotated[int | None, Query(ge=0, le=9223372036854775807)] = None):
    async with request.app.state.sessions.begin() as db:
        graph = await service.owned(db, graph_id, owner, lock="FOR SHARE")
        past = await history.state_at(db, graph_id, "KNOWLEDGE", revision)
        comparison = (await history.current_knowledge(db, graph_id) if against is None
                      else await history.state_at(db, graph_id, "KNOWLEDGE", against))
        field = {"CONCEPT": "concepts", "RELATION": "relations", "ASSERTION": "assertions"}[kind]
        old = history.index(past, field).get(str(entity_id))
        now = history.index(comparison, field).get(str(entity_id))
        if not old and not now:
            raise Problem(404, "所选对象不存在于该图谱历史")
        if kind == "ASSERTION":
            old = await load_assertion(db, graph_id, entity_id, old["entityVersion"]) if old else None
            now = await load_assertion(db, graph_id, entity_id, now["entityVersion"] if against is not None else None) if now else None
        return {"historical": old, "current": now, "historicalRevision": revision,
                "currentRevision": graph["knowledgeRevision"] if against is None else against,
                "changedFields": sorted(key for key in (set(old or {}) | set(now or {}))
                                        if (old or {}).get(key) != (now or {}).get(key))}


@router.post("/{graph_id}/history/knowledge/{revision}/restore-candidate")
async def restore_knowledge(request: Request, graph_id: UUID, revision: int, owner: Owner, body: KnowledgeRestore):
    async with request.app.state.sessions.begin() as db:
        return await propose(db, graph_id, owner, revision, body)


@router.post("/{graph_id}/history/annotation/{revision}/restore/{concept_id}")
async def restore_note(request: Request, graph_id: UUID, revision: int, concept_id: UUID, owner: Owner,
                       body: DomainRestore):
    async with request.app.state.sessions.begin() as db:
        value = await history.restore_domain(db, graph_id, owner, "ANNOTATION", revision, body, concept_id)
    return {"annotationRevision": value}


@router.post("/{graph_id}/history/view/{revision}/restore")
async def restore_view(request: Request, graph_id: UUID, revision: int, owner: Owner, body: DomainRestore):
    async with request.app.state.sessions.begin() as db:
        value = await history.restore_domain(db, graph_id, owner, "VIEW", revision, body)
    return {"viewRevision": value}
