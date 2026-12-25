"""Scoped vector retrieval, document windows and reciprocal rank fusion."""
from collections import defaultdict
import re
from uuid import UUID

from . import local_bge
from .db import one, rows
from .step_executor import StepFailed

MIN_COSINE = .55


async def documents(db, run):
    if not run.get("task_id"):
        return {}
    allowed = await rows(db, """WITH attachment AS (
        SELECT a.document_id,a.sha256,a.purged_at FROM studio_task_revision v
        JOIN studio_attachment a ON a.message_id=v.attachment_message_id
        WHERE v.task_id=:task AND v.number<=:revision ORDER BY v.number DESC LIMIT 1)
        SELECT d.id, CASE WHEN a.document_id IS NULL THEN 'shared' ELSE 'attachment' END AS scope
        FROM studio_agent_task t JOIN studio_chat c ON c.id=t.chat_id
        JOIN v1_document_import d ON d.graph_id=c.graph_id AND d.owner_user_id=c.owner_user_id
        LEFT JOIN attachment a ON a.document_id=d.id AND a.purged_at IS NULL AND a.sha256=d.content_sha256
        LEFT JOIN studio_document_grant g ON g.task_id=t.id AND g.document_id=d.id
          AND g.owner_user_id=c.owner_user_id AND g.document_sha256=d.content_sha256
          AND (g.source_message_id IS NULL OR EXISTS (
            SELECT 1 FROM studio_attachment s JOIN studio_chat_message m ON m.id=s.message_id
            JOIN studio_chat origin ON origin.id=m.chat_id
            WHERE s.message_id=g.source_message_id AND s.document_id=d.id AND s.sha256=d.content_sha256
              AND s.purged_at IS NULL AND origin.owner_user_id=c.owner_user_id AND origin.graph_id=c.graph_id))
        WHERE t.id=:task AND c.id=:chat AND c.owner_user_id=:owner AND c.graph_id=:graph
          AND d.payload_purged_at IS NULL AND d.status='CANDIDATES_READY'
          AND (a.document_id IS NOT NULL OR g.document_id IS NOT NULL)""",
        task=run["task_id"], revision=run["revision"], chat=run["chat_id"],
        owner=run["owner_user_id"], graph=run["graph_id"])
    return {r["id"]:r["scope"] for r in allowed}


async def dense(db, graph, vector, allowed):
    hits = defaultdict(dict)
    if vector is None or not (await one(db,"SELECT to_regtype('vector') IS NOT NULL AS ok"))["ok"]:
        return hits
    # Exact search over all live authorized objects; never rank a global top K before ACL.
    result = await rows(db, """WITH scores AS MATERIALIZED (
        SELECT i.kind,i.object_id,1-(CAST(i.embedding AS vector) <=> CAST(CAST(:q AS real[]) AS vector)) AS score
        FROM studio_semantic_index i JOIN studio_search_source s USING(graph_id,kind,object_id,version,digest)
        WHERE i.graph_id=:graph AND i.state='ready' AND i.model=:model
          AND (i.kind<>'chunk' OR s.document_id=ANY(CAST(:allowed AS uuid[]))))
        SELECT * FROM (SELECT *,row_number() OVER(PARTITION BY kind ORDER BY score DESC,object_id) AS rank
          FROM scores WHERE score>=:minimum) r WHERE rank<=12 ORDER BY kind,rank""",
        graph=graph, model=local_bge.MODEL, q=vector, allowed=list(allowed), minimum=MIN_COSINE)
    for r in result:
        hits[r["kind"]][r["object_id"]] = (r["rank"], round(r["score"],6))
    return hits


def fuse(lexical, extra, scores, cap, mode):
    """A lexical baseline, B dense, C RRF, D RRF with identity precedence."""
    if mode=="A":
        return lexical[:cap]
    merged = {}
    for rank, row in enumerate(lexical,1):
        if mode!="B":
            merged[str(row["id"])] = {**row, "ranks":{"lexical":[rank,row["score"]]}}
    for row in extra:
        key = str(row["id"])
        rank, cosine = scores[UUID(key)]
        hit = merged.setdefault(key,{**row,"score":cosine,"channel":"vector","ranks":{}})
        hit["ranks"]["vector"] = [rank,cosine]
    for hit in merged.values():
        hit["rrf"] = round(sum(1/(60+r) for r,_ in hit["ranks"].values()),8)
        protected = mode=="D" and hit.get("identity") in ("unique","ambiguous")
        hit["reason"] = "identity" if protected else "+".join(hit["ranks"])
    def order(h):
        protected = h["reason"]=="identity"
        return (protected, h["score"] if protected else 0, h["rrf"], "lexical" in h["ranks"])
    return sorted(merged.values(),key=order,reverse=True)[:cap]


CHUNKS = """
 SELECT c.id,d.id AS document_id,d.content_sha256 AS document_sha256,d.original_filename,
        c.content_sha256,c.start_offset,c.end_offset,c.section_path,c.page_start,
        'chunk' AS source_type,false AS can_cite,
        substring(c.content FROM pos.start_at FOR CAST(:size AS int)) AS preview,
        pos.start_at-1 AS "offset",
        (SELECT count(*) FROM unnest(CAST(:terms AS text[])) t WHERE strpos(lower(c.content),t)>0) AS score,
        'lexical' AS channel
 FROM v1_document_chunk c JOIN v1_document_import d ON d.id=c.document_id
 CROSS JOIN LATERAL (SELECT coalesce(CAST(:begin AS int),
     greatest(1,(SELECT strpos(lower(c.content),term)-60 FROM unnest(CAST(:terms AS text[])) term
       WHERE strpos(lower(c.content),term)>0 ORDER BY length(term) DESC,strpos(lower(c.content),term) LIMIT 1))) AS start_at) pos
 WHERE d.id=ANY(CAST(:docs AS uuid[])) AND d.payload_purged_at IS NULL
 AND c.owner_user_id=d.owner_user_id AND c.status='EXTRACTED'
 AND c.content_sha256=encode(sha256(convert_to(c.content,'UTF8')),'hex')
"""


def identifier(text):
    return bool(re.fullmatch(r"(?=.*[0-9])[a-z0-9_-]{1,48}",text))


async def chunks(db, allowed, terms, scores, mode, focus):
    if not allowed:
        return []
    args = dict(docs=list(allowed),terms=terms,begin=None,size=180)
    lexical = [] if mode=="B" else await rows(db,CHUNKS+"""
        AND EXISTS (SELECT FROM unnest(CAST(:terms AS text[])) t WHERE strpos(lower(c.content),t)>0)
        ORDER BY score DESC,c.content_sha256,c.id LIMIT 12""",**args)
    extra = await rows(db,CHUNKS+" AND c.id=ANY(CAST(:ids AS uuid[]))",ids=list(scores),**args) if scores else []
    # A complete code must match a whole token, even if a prefix was closer in vector space.
    if mode=="D" and identifier(focus):
        token = "(^|[^a-z0-9_-])"+focus+"($|[^a-z0-9_-])"
        lexical = await rows(db,CHUNKS+"""
            AND lower(c.content) ~ :token ORDER BY c.content_sha256,c.id LIMIT 12""",**args,token=token)
        ids = {hit["id"] for hit in lexical}
        extra = [hit for hit in extra if hit["id"] in ids]
    result = fuse(lexical,extra,scores,5,mode)
    if mode=="D" and identifier(focus):
        for hit in result:
            hit["reason"]="exact_token"
    for hit in result:
        hit["scope"] = allowed[hit["document_id"]]
    return result


async def window(db, run, chunk_id, offset=0):
    allowed = await documents(db,run)
    if not allowed or not 0<=offset<2800:
        return []
    item = await one(db,CHUNKS+" AND c.id=:id",docs=list(allowed),terms=[],begin=offset+1,
                     size=640,id=UUID(str(chunk_id)))
    if not item or not item["preview"]:
        return []
    item.update(scope=allowed[item["document_id"]],channel="window",offset=offset)
    return [item]


async def verify(db, run, result, *, hydrate=False):
    """Recheck stored task-scoped retrieval observations on replay and publication."""
    data = result.get("chunks",[]) if isinstance(result,dict) else result
    if not data:
        return
    allowed = await documents(db,run)
    for hit in data:
        doc = UUID(str(hit["document_id"]))
        if allowed.get(doc)!=hit["scope"]:
            raise StepFailed("SOURCE_CHANGED")
        valid = await one(db, """SELECT c.content FROM v1_document_import d JOIN v1_document_chunk c ON c.document_id=d.id
            WHERE d.id=:doc AND d.content_sha256=:version AND c.id=:chunk AND c.content_sha256=:digest
            AND c.status='EXTRACTED' AND d.payload_purged_at IS NULL
            AND c.content_sha256=encode(sha256(convert_to(c.content,'UTF8')),'hex') FOR SHARE OF d,c""",
            doc=doc, version=hit["document_sha256"],chunk=UUID(str(hit["id"])),digest=hit["content_sha256"])
        if not valid:
            raise StepFailed("SOURCE_CHANGED")
        if hydrate:
            offset = hit.get("offset",0)
            size = 640 if hit["channel"]=="window" else 180
            hit["preview"] = valid["content"][offset:offset+size]
