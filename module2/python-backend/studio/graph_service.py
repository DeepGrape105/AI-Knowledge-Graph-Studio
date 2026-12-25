import hashlib
import json
from html.parser import HTMLParser
from uuid import UUID, uuid4

from .db import Problem, execute, fingerprint, one, rows

DIVISIONS = {"KNOWLEDGE": "knowledge_revision", "ANNOTATION": "annotation_revision", "VIEW": "view_revision"}
GRAPH_COLUMNS = """id,title,box_state AS "boxState",knowledge_revision AS "knowledgeRevision",
                 annotation_revision AS "annotationRevision",view_revision AS "viewRevision" """


async def owned(db, graph_id, owner, *, lock="", archived=False):
    row = await one(db, f"""SELECT {GRAPH_COLUMNS} FROM v1_graph WHERE id=:id AND owner_user_id=:owner
        {" " if archived else "AND deleted_at IS NULL"} {lock}""", id=graph_id, owner=owner)
    if not row:
        raise Problem(404, "图谱不存在")
    return row


async def list_graphs(db, owner):
    return await rows(db, f"""SELECT {GRAPH_COLUMNS} FROM v1_graph WHERE owner_user_id=:owner
        AND deleted_at IS NULL ORDER BY updated_at DESC,id""", owner=owner)


async def snapshot(db, graph_id, owner):
    current = await owned(db, graph_id, owner, lock="FOR SHARE")
    concepts = await rows(db, """SELECT id,label,definition,disambiguation,entity_version AS "entityVersion"
        FROM v1_concept WHERE graph_id=:id AND deleted_at IS NULL ORDER BY created_at,id""", id=graph_id)
    relations = await rows(db, """SELECT r.id,r.source_concept_id AS "sourceConceptId",
        r.target_concept_id AS "targetConceptId",r.label,r.category,r.entity_version AS "entityVersion"
        FROM v1_relation r JOIN v1_concept s ON (s.graph_id,s.id)=(r.graph_id,r.source_concept_id)
        JOIN v1_concept t ON (t.graph_id,t.id)=(r.graph_id,r.target_concept_id)
        WHERE r.graph_id=:id AND r.deleted_at IS NULL AND s.deleted_at IS NULL AND t.deleted_at IS NULL
        ORDER BY r.created_at,r.id""", id=graph_id)
    view = await one(db, """SELECT id,layout_direction AS "layoutDirection",
        collapsed_concept_ids AS "collapsedConceptIds",filter_spec AS "filterSpec"
        FROM v1_graph_view WHERE graph_id=:id AND is_default""", id=graph_id)
    positions = await rows(db, """SELECT p.concept_id AS "conceptId",p.x,p.y,p.manually_positioned AS "manuallyPositioned"
        FROM v1_concept_position p JOIN v1_concept c ON (c.graph_id,c.id)=(p.graph_id,p.concept_id)
        WHERE p.graph_id=:graph AND p.view_id=:view AND c.deleted_at IS NULL ORDER BY p.concept_id""",
                           graph=graph_id, view=view["id"]) if view else []
    return {"graph": current, "concepts": concepts, "relations": relations, "view": view,
            "positions": positions, "defaultViewId": view["id"] if view else None}


async def lifecycle_event(db, graph_id, owner, action, digest, before, after, request_id=None):
    await execute(db, """INSERT INTO studio_graph_lifecycle_event
        (id,graph_id,owner_user_id,request_id,action,fingerprint,before_title,after_title)
        VALUES (:id,:graph,:owner,:request,:action,:hash,:before,:after)""", id=uuid4(), graph=graph_id,
        owner=owner, request=request_id, action=action, hash=digest, before=before, after=after)


async def create_graph(db, owner, title, request_id):
    graph_id = uuid4()
    inserted = await one(db, """INSERT INTO v1_graph(id,owner_user_id,creation_request_id,title,box_state)
        VALUES (:id,:owner,:request,:title,'DRAFT') ON CONFLICT(owner_user_id,creation_request_id)
        DO NOTHING RETURNING id""", id=graph_id, owner=owner, request=request_id, title=title)
    if inserted:
        await execute(db, """INSERT INTO v1_graph_view(id,graph_id,is_default) VALUES (:view,:graph,true)""",
                      view=uuid4(), graph=graph_id)
        await lifecycle_event(db, graph_id, owner, "CREATED", fingerprint(title), None, title)
    else:
        prior = await one(db, """SELECT g.id,coalesce(
            (SELECT after_title FROM studio_graph_lifecycle_event WHERE graph_id=g.id AND action='CREATED' LIMIT 1),
            (SELECT before_title FROM studio_graph_lifecycle_event WHERE graph_id=g.id AND action<>'CREATED'
             ORDER BY created_at,id LIMIT 1),g.title) AS original
            FROM v1_graph g WHERE g.owner_user_id=:owner AND g.creation_request_id=:request""",
                          owner=owner, request=request_id)
        if not prior or prior["original"] != title:
            raise Problem(409, "创建请求 ID 已用于其他图谱")
        graph_id = prior["id"]
    return await snapshot(db, graph_id, owner)


async def change_graph(db, graph_id, owner, request_id, *, title=None, expected_title=None):
    current = await owned(db, graph_id, owner, lock="FOR UPDATE", archived=True)
    action = "RECYCLED" if title is None else "RENAMED"
    digest = fingerprint([str(graph_id), action, title, expected_title])
    if request_id:
        await execute(db, "SELECT pg_advisory_xact_lock(hashtextextended(:key,29))", key=f"{owner}:{request_id}")
        previous = await one(db, """SELECT fingerprint FROM studio_graph_lifecycle_event
            WHERE owner_user_id=:owner AND request_id=:request""", owner=owner, request=request_id)
        if previous:
            if previous["fingerprint"] != digest:
                raise Problem(409, "请求 ID 已用于其他图谱操作")
            return current
    if current["boxState"] == "RECYCLED":
        raise Problem(404, "图谱已移入回收站")
    if expected_title is not None and current["title"] != expected_title:
        raise Problem(409, "图谱名称已变化")
    if title is None:
        await execute(db, """UPDATE v1_graph SET source_box_state=box_state,box_state='RECYCLED',
            deleted_at=now(),updated_at=now() WHERE id=:id""", id=graph_id)
    else:
        await execute(db, "UPDATE v1_graph SET title=:title,updated_at=now() WHERE id=:id", id=graph_id, title=title)
    await lifecycle_event(db, graph_id, owner, action, digest, current["title"], title or current["title"], request_id)
    return await owned(db, graph_id, owner, archived=True)


def edit_fingerprint(method, path, body):
    # Preserve the Spring record serialization order to reuse existing Outbox receipts.
    payload = json.dumps(body.model_dump(mode="json", by_alias=True), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(f"{method}:{path}:{payload}".encode()).hexdigest()


async def edit_receipt(db, graph_id, owner, op_id):
    await owned(db, graph_id, owner, archived=True)
    return await one(db, """SELECT operation_id AS "operationId",domain,result_revision AS "resultRevision"
        FROM v1_edit_receipt WHERE graph_id=:graph AND owner_user_id=:owner AND operation_id=:op
        AND result_revision>=0""", graph=graph_id, owner=owner, op=op_id)


async def edit(db, graph_id, owner, domain, expected, op_id, digest, action, replay=None, *, source="MANUAL"):
    current = await owned(db, graph_id, owner, lock="FOR UPDATE", archived=True)
    if op_id:
        inserted = await one(db, """INSERT INTO v1_edit_receipt(graph_id,owner_user_id,operation_id,fingerprint,domain)
            VALUES (:graph,:owner,:op,:hash,:domain) ON CONFLICT(owner_user_id,operation_id) DO NOTHING
            RETURNING operation_id""", graph=graph_id, owner=owner, op=op_id, hash=digest, domain=domain)
        if not inserted:
            prior = await one(db, """SELECT graph_id,fingerprint,domain,result_revision FROM v1_edit_receipt
                WHERE owner_user_id=:owner AND operation_id=:op""", owner=owner, op=op_id)
            if (prior["graph_id"], prior["fingerprint"], prior["domain"]) != (graph_id, digest, domain):
                raise Problem(409, "编辑请求 ID 已用于其他内容")
            return replay if replay is not None else prior["result_revision"]
    if current["boxState"] == "RECYCLED":
        raise Problem(409, "图谱已移入回收站")
    key = f"{domain.lower()}Revision"
    if current[key] != expected:
        raise Problem(409, "修订已变化，请刷新工作台")
    result = await action()
    revision = expected + 1
    column = DIVISIONS[domain]
    await execute(db, f"UPDATE v1_graph SET {column}=:revision,updated_at=now() WHERE id=:id",
                  revision=revision, id=graph_id)
    if op_id:
        await execute(db, """UPDATE v1_edit_receipt SET result_revision=:revision
            WHERE owner_user_id=:owner AND operation_id=:op""", owner=owner, op=op_id, revision=revision)
    if op_id or source != "MANUAL":
        await execute(db, """UPDATE v1_revision_journal SET operation_id=:op,source_kind=:source
            WHERE graph_id=:graph AND domain=:domain AND revision=:revision""",
            op=op_id, source=source, graph=graph_id, domain=domain, revision=revision)
    return result if result is not None else revision


async def active_concepts(db, graph_id, ids):
    if ids:
        found = await rows(db, """SELECT id FROM v1_concept WHERE graph_id=:graph AND deleted_at IS NULL
            AND id=ANY(CAST(:ids AS uuid[]))""", graph=graph_id, ids=list(set(ids)))
        if {row["id"] for row in found} != set(ids):
            raise Problem(404, "概念不存在或已删除")


async def prevent_active_assertion_loss(db, graph_id, concept_id):
    target = await one(db, """SELECT a.id FROM v1_canonical_assertion a JOIN v1_assertion_version_participant m
        ON (m.graph_id,m.assertion_id,m.entity_version)=(a.graph_id,a.id,a.entity_version)
        JOIN v1_assertion_participant p ON (p.graph_id,p.assertion_id,p.id)=(m.graph_id,m.assertion_id,m.participant_id)
        WHERE a.graph_id=:graph AND a.deleted_at IS NULL AND p.concept_id=:id LIMIT 1""",
                       graph=graph_id, id=concept_id)
    if target:
        raise Problem(409, "概念仍被生效断言引用，请先审核断言修改")


async def concept_fields(db, graph_id, entity_id, fields, *, create=False, revive=False):
    params = {"graph": graph_id, "id": entity_id, "label": fields["label"],
              "definition": fields["definition"], "disambiguation": fields["disambiguation"]}
    if create:
        added = await one(db, """INSERT INTO v1_concept(id,graph_id,label,definition,disambiguation)
            VALUES (:id,:graph,:label,:definition,:disambiguation) ON CONFLICT(id) DO NOTHING RETURNING id""", **params)
        if not added:
            raise Problem(409, "概念 ID 已存在")
        return added
    state = "" if revive else "AND deleted_at IS NULL"
    modified = await execute(db, f"""UPDATE v1_concept SET label=:label,definition=:definition,
        disambiguation=:disambiguation,deleted_at=NULL,entity_version=entity_version+1,updated_at=now()
        WHERE graph_id=:graph AND id=:id {state}""", **params)
    if modified.rowcount != 1:
        raise Problem(404, "概念不存在")


async def relation_fields(db, graph_id, entity_id, fields, *, create=False, revive=False):
    source, target = (UUID(str(fields[key])) for key in ("sourceConceptId", "targetConceptId"))
    await active_concepts(db, graph_id, [source, target])
    params = {"graph": graph_id, "id": entity_id, "source": source, "target": target,
              "label": fields.get("label") or "", "category": fields["category"]}
    if create:
        added = await one(db, """INSERT INTO v1_relation(id,graph_id,source_concept_id,target_concept_id,label,category)
            VALUES (:id,:graph,:source,:target,:label,:category) ON CONFLICT(id) DO NOTHING RETURNING id""", **params)
        if not added:
            raise Problem(409, "关系 ID 已存在")
        return added
    state = "" if revive else "AND deleted_at IS NULL"
    modified = await execute(db, f"""UPDATE v1_relation SET source_concept_id=:source,target_concept_id=:target,
        label=:label,category=:category,deleted_at=NULL,entity_version=entity_version+1,updated_at=now()
        WHERE graph_id=:graph AND id=:id {state}""", **params)
    if modified.rowcount != 1:
        raise Problem(404, "关系不存在")


async def toggle_deleted(db, graph_id, kind, entity_id, *, deleted):
    table = "v1_concept" if kind == "CONCEPT" else "v1_relation"
    if kind == "CONCEPT" and deleted:
        await prevent_active_assertion_loss(db, graph_id, entity_id)
    if kind == "RELATION" and not deleted:
        relation = await one(db, "SELECT source_concept_id,target_concept_id FROM v1_relation WHERE id=:id AND graph_id=:graph",
                             id=entity_id, graph=graph_id)
        if not relation:
            raise Problem(404, "关系不存在")
        await active_concepts(db, graph_id, list(relation.values()))
    condition = "deleted_at IS NULL" if deleted else "deleted_at IS NOT NULL"
    result = await execute(db, f"""UPDATE {table} SET deleted_at=CASE WHEN :deleted THEN now() ELSE NULL END,
        entity_version=entity_version+1,updated_at=now()
        WHERE graph_id=:graph AND id=:id AND {condition}""", graph=graph_id, id=entity_id, deleted=deleted)
    if result.rowcount != 1:
        raise Problem(404, "实体不存在或状态已变化")


async def write_positions(db, graph_id, positions, removed=(), *, replace=False):
    ids = [UUID(str(position["conceptId"])) for position in positions] + list(removed)
    if len(ids) != len(set(ids)):
        raise Problem(422, "坐标目标重复")
    await active_concepts(db, graph_id, ids)
    view = await one(db, "SELECT id FROM v1_graph_view WHERE graph_id=:graph AND is_default", graph=graph_id)
    if not view:
        raise Problem(409, "默认视图不存在")
    key = {"graph": graph_id, "view": view["id"]}
    if replace:
        await execute(db, "DELETE FROM v1_concept_position WHERE graph_id=:graph AND view_id=:view", **key)
    elif removed:
        await execute(db, """DELETE FROM v1_concept_position WHERE graph_id=:graph AND view_id=:view
            AND concept_id=ANY(CAST(:ids AS uuid[]))""", **key, ids=list(removed))
    for position in positions:
        await execute(db, """INSERT INTO v1_concept_position(graph_id,view_id,concept_id,x,y,manually_positioned)
            VALUES (:graph,:view,:id,:x,:y,:manual) ON CONFLICT(graph_id,view_id,concept_id)
            DO UPDATE SET x=excluded.x,y=excluded.y,manually_positioned=excluded.manually_positioned""",
            **key, id=UUID(str(position["conceptId"])), x=position["x"], y=position["y"], manual=position["manuallyPositioned"])


class NoteContent(HTMLParser):
    def __init__(self):
        super().__init__()
        self.present = False

    def handle_data(self, data):
        self.present |= bool(data.replace("\u200b", "").strip())

    def handle_starttag(self, tag, attrs):
        self.present |= tag in {"img", "video", "audio", "iframe", "object", "embed", "svg", "math"}


async def write_note(db, graph_id, owner, concept_id, content):
    await active_concepts(db, graph_id, [concept_id])
    text = content or ""
    note = NoteContent()
    note.feed(text)
    note.close()
    await execute(db, """INSERT INTO v1_annotation(id,graph_id,concept_id,owner_user_id,content,deleted_at)
        VALUES (:id,:graph,:concept,:owner,:text,CASE WHEN :empty THEN now() ELSE NULL END)
        ON CONFLICT(graph_id,concept_id,owner_user_id) DO UPDATE SET content=excluded.content,
        deleted_at=excluded.deleted_at,note_revision=v1_annotation.note_revision+1,updated_at=now()""",
        id=uuid4(), graph=graph_id, concept=concept_id, owner=owner, text=text, empty=not note.present)
