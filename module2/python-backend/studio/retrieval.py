"""Graph-scoped formal knowledge. The database phase is usable inside a Chat transaction."""
import math
import os
import re
import unicodedata
from typing import NotRequired, TypedDict

from . import hybrid, local_bge
from uuid import UUID

from .assertions import load
from .db import one, rows
from .step_executor import StepFailed

VERSION = "hybrid-v3"


class RetrievalResult(TypedDict):
    """Ranked channels, merged only after graph scoping. Each hit carries source_type, id,
    channel, score and can_cite. Only the active document pipeline grants citation rights.
    """
    concepts: list[dict]
    relations: list[dict]
    assertions: list[dict]
    evidence: list[dict]
    chunks: NotRequired[list[dict]]


def normalize(query):
    return " ".join(unicodedata.normalize("NFKC", query[:1100]).lower().split())


def subject(query):
    text = normalize(query).strip(" ?!。")
    text = re.sub(r"^(?:请问|问:|请解释|解释|什么是|查询|what is )\s*", "", text)
    return re.sub(r"(?:是什么|的定义|的原文证据|的含义|是什么意思)$", "", text).strip()


def keywords(query):
    words = re.findall(r"[a-z0-9_-]{2,}|[\u3400-\u9fff]{2,}", normalize(query))
    terms = []
    for word in words[:18]:
        terms.append(word[:48])
        if re.match(r"[\u3400-\u9fff]", word) and len(word) >= 3:
            terms.extend(word[i:i+2] for i in range(min(len(word)-1, 16)))
    return list(dict.fromkeys(terms))[:40]


def params(graph_id, query):
    terms = keywords(query)
    return dict(graph=graph_id, q=normalize(query), focus=subject(query), terms=terms,
                patterns=["%"+t.replace("_", r"\_")+"%" for t in terms])


async def require_current_graph(db, run):
    graph = await one(db, """SELECT knowledge_revision FROM v1_graph WHERE id=:id AND owner_user_id=:owner
        AND deleted_at IS NULL FOR SHARE""", id=run["graph_id"], owner=run["owner_user_id"])
    if not graph or graph["knowledge_revision"] != run["base_knowledge_revision"]:
        raise StepFailed("STALE_GRAPH")


# Score each entity once. Count distinct identities BEFORE limiting the result set.
# Device identifiers use whole tokens so PV-101 cannot identify PV-1010.
CONCEPT_SQL = r"""
WITH names AS (
    SELECT id,lower(regexp_replace(btrim(normalize(label,NFKC)), '\s+', ' ', 'g')) AS key,'label' AS channel
    FROM v1_concept WHERE graph_id=:graph AND deleted_at IS NULL
    UNION ALL
    SELECT a.concept_id,lower(regexp_replace(btrim(normalize(a.alias,NFKC)), '\s+', ' ', 'g')),'alias'
    FROM v1_concept_alias a JOIN v1_concept c ON c.graph_id=a.graph_id AND c.id=a.concept_id
    WHERE a.graph_id=:graph AND a.confirmed AND c.deleted_at IS NULL
), hits AS (
    SELECT id,key,min(channel) AS channel FROM names
    WHERE key=:focus OR key=ANY(CAST(:terms AS text[])) OR
      (length(key)>1 AND key ~ '[一-鿿]' AND strpos(:q,key)>0)
    GROUP BY id,key
), best AS (
    SELECT DISTINCT ON (id) id,key,channel,count(*) OVER (PARTITION BY key) AS matches
    FROM hits ORDER BY id,(key=:focus) DESC,length(key) DESC,key
)
SELECT c.graph_id,c.id,c.label,left(c.definition,420) AS definition,left(c.disambiguation,160) AS disambiguation,
       c.entity_version,'concept' AS source_type,false AS can_cite,b.key AS matched,
       CASE WHEN b.matches>1 THEN 'ambiguous' WHEN b.id IS NOT NULL THEN 'unique' ELSE 'related' END AS identity,
       coalesce(b.channel,'lexical') AS channel,
       CASE WHEN b.key=:focus THEN 1000 WHEN b.id IS NOT NULL THEN 500+least(length(b.key),160)
            ELSE coalesce((SELECT sum(CASE WHEN strpos(lower(c.label),term)>0 THEN 5
                           WHEN strpos(lower(c.definition),term)>0 THEN 1 ELSE 0 END)
                           FROM unnest(CAST(:terms AS text[])) term),0) END AS score
FROM v1_concept c LEFT JOIN best b ON b.id=c.id
WHERE c.graph_id=:graph AND c.deleted_at IS NULL AND (b.id IS NOT NULL OR :recent
       OR lower(c.label) LIKE ANY(CAST(:patterns AS text[]))
       OR lower(c.definition) LIKE ANY(CAST(:patterns AS text[])))
ORDER BY score DESC,c.updated_at DESC,c.id LIMIT :cap
"""


async def _seed(db, graph_id, query, semantic):
    seeds = await rows(db, CONCEPT_SQL, **params(graph_id,query), recent=semantic, cap=32 if semantic else 12)
    for seed in seeds:
        if not seed["score"]:
            seed["channel"] = "recent"
    return seeds


async def search_nodes(sessions, run, query, *, semantic):
    async with sessions() as db:
        await require_current_graph(db, run)
        return await _seed(db, run["graph_id"], query, semantic)


def embedding_inputs(query, nodes):
    return [query[:1000], *[f"{node['label']} {node['definition'] or ''}" for node in nodes]]


def cosine(left, right):
    norms = math.hypot(*left) * math.hypot(*right)
    return sum(a*b for a,b in zip(left,right)) / norms if norms else 0


def rank_concepts(nodes, vectors):
    """Fusion boundary. Never use an embedding to resolve a shared identity."""
    if vectors is None:
        return nodes[:8]
    ranked = []
    for node, vector in zip(nodes, vectors[1:], strict=True):
        similarity = cosine(vectors[0], vector)
        score = node["score"]
        if score == 0 and similarity <= 0:
            continue
        ranked.append({**node, "channel": "embedding" if not score else node["channel"],
                       "similarity": round(similarity,6),
                       "rank_score": score if score>=500 else similarity+min(score/30,.4)})
    return sorted(ranked, key=lambda n:n["rank_score"], reverse=True)[:8]


EDGE_FIELDS = """r.id,r.source_concept_id,r.target_concept_id,r.label,r.category,r.entity_version,
                 s.label AS source_label,t.label AS target_label,'relation' AS source_type,false AS can_cite"""
EDGES = """FROM v1_relation r JOIN v1_concept s ON s.graph_id=r.graph_id AND s.id=r.source_concept_id
           JOIN v1_concept t ON t.graph_id=r.graph_id AND t.id=r.target_concept_id
           WHERE r.graph_id=:graph AND r.deleted_at IS NULL AND s.deleted_at IS NULL AND t.deleted_at IS NULL"""


async def _neighbors(db, graph_id, concept_ids):
    if not concept_ids:
        return []
    return await rows(db, f"""SELECT DISTINCT n.* FROM unnest(CAST(:ids AS uuid[])) AS center(id)
        CROSS JOIN LATERAL (SELECT {EDGE_FIELDS},'neighbor' AS channel,1 AS score {EDGES}
          AND (r.source_concept_id=center.id OR r.target_concept_id=center.id)
          ORDER BY r.updated_at DESC,r.id LIMIT 6) n ORDER BY n.id LIMIT 24""",
                      graph=graph_id,ids=[UUID(str(x)) for x in concept_ids[:8]])


async def neighbors(db, run, concept_ids):
    await require_current_graph(db,run)
    return await _neighbors(db,run["graph_id"],concept_ids)


async def relations(db, p, ids):
    direct=await rows(db, f"""SELECT {EDGE_FIELDS},'relation_label' AS channel,
        CASE WHEN lower(r.label)=:focus THEN 100 WHEN strpos(:q,lower(r.label))>0 THEN 50 ELSE 5 END AS score
        {EDGES} AND r.label<>'' AND (lower(r.label)=:focus OR
           (length(r.label)>1 AND strpos(:q,lower(r.label))>0) OR lower(r.label) LIKE ANY(CAST(:patterns AS text[])))
        ORDER BY score DESC, (r.source_concept_id=ANY(CAST(:ids AS uuid[])) OR
          r.target_concept_id=ANY(CAST(:ids AS uuid[]))) DESC,r.updated_at DESC,r.id LIMIT 12""", **p,ids=ids)
    first=await _neighbors(db,p["graph"],ids)
    links={link["id"]:link for link in direct}
    for link in first:
        links.setdefault(link["id"],link)
    if re.search(r"两跳|二跳|2跳|路径|two[- ]hop|2[- ]hop",p["q"]):
        frontier=list(dict.fromkeys(edge[k] for edge in first for k in ("source_concept_id","target_concept_id")
                                    if edge[k] not in ids))
        for link in await _neighbors(db,p["graph"],frontier):
            links.setdefault(link["id"],{**link,"channel":"second_hop","score":0.5})
    return list(links.values())[:24]


ASSERTIONS = """
SELECT a.id,left(a.description,450) AS description,a.entity_version,a.fact_type,
       'assertion' AS source_type,false AS can_cite,
       CASE WHEN strpos(:q,a.id::text)>0 THEN 'id' WHEN m.bound THEN 'participant' ELSE 'description' END AS channel,
       (CASE WHEN strpos(:q,a.id::text)>0 THEN 1000 ELSE 0 END +
        CASE WHEN m.bound THEN 20 ELSE 0 END +
        (SELECT count(*) FROM unnest(CAST(:terms AS text[])) term WHERE strpos(lower(a.description),term)>0)) AS score
FROM v1_canonical_assertion a
CROSS JOIN LATERAL (SELECT EXISTS (
    SELECT 1 FROM v1_assertion_version_participant v JOIN v1_assertion_participant p
      ON (v.graph_id,v.assertion_id,v.participant_id)=(p.graph_id,p.assertion_id,p.id)
    WHERE (v.graph_id,v.assertion_id,v.entity_version)=(a.graph_id,a.id,a.entity_version)
      AND p.concept_id=ANY(CAST(:ids AS uuid[]))) AS bound) m
WHERE a.graph_id=:graph AND a.deleted_at IS NULL AND
    (strpos(:q,a.id::text)>0 OR m.bound OR lower(a.description) LIKE ANY(CAST(:patterns AS text[])))
ORDER BY score DESC,a.updated_at DESC,a.id LIMIT 4
"""

# Only current formal targets. Historical bindings and unreviewed attachment payloads are not searchable.
EVIDENCE = """
SELECT e.id,e.source_id,e.chunk_id,e.start_offset,e.end_offset,e.page_number,e.section_path,e.locator,
       e.concept_id,e.relation_id,e.verification_status,e.support_type,e.evidence_scope,
       ARRAY(SELECT b.assertion_id FROM v1_assertion_evidence_binding b JOIN v1_canonical_assertion a
           ON (a.graph_id,a.id,a.entity_version)=(b.graph_id,b.assertion_id,b.entity_version)
           WHERE b.graph_id=e.graph_id AND b.evidence_id=e.id AND a.deleted_at IS NULL
           GROUP BY b.assertion_id ORDER BY b.assertion_id LIMIT 4) AS assertion_ids,
       e.evidence_key,d.content_sha256 AS document_sha256,src.source_kind,'evidence' AS source_type,
       'excerpt' AS channel,false AS can_cite,(e.locator IS NOT NULL) AS can_quote,
       substring(e.excerpt FROM greatest(1,match.pos-80) FOR 400) AS excerpt,
       CASE WHEN strpos(lower(e.excerpt),:focus)>0 AND :focus<>'' THEN 100 ELSE match.n END AS score
FROM v1_evidence e JOIN v1_source_document src ON src.graph_id=e.graph_id AND src.id=e.source_id
LEFT JOIN v1_document_import d ON d.graph_id=e.graph_id AND d.id=e.source_id
CROSS JOIN LATERAL (SELECT count(*) AS n,min(strpos(lower(e.excerpt),term)) AS pos
    FROM unnest(CAST(:terms AS text[])) term WHERE strpos(lower(e.excerpt),term)>0) match
WHERE e.graph_id=:graph AND (lower(e.excerpt) LIKE ANY(CAST(:patterns AS text[]))
    OR e.id=ANY(CAST(:extra AS uuid[])))
AND d.payload_purged_at IS NULL AND (
  EXISTS (SELECT 1 FROM v1_concept c WHERE c.graph_id=e.graph_id AND c.id=e.concept_id AND c.deleted_at IS NULL)
  OR EXISTS (SELECT 1 FROM v1_relation r JOIN v1_concept s ON s.id=r.source_concept_id AND s.deleted_at IS NULL
      JOIN v1_concept t ON t.id=r.target_concept_id AND t.deleted_at IS NULL
      WHERE r.graph_id=e.graph_id AND r.id=e.relation_id AND r.deleted_at IS NULL)
  OR EXISTS (SELECT 1 FROM v1_assertion_evidence_binding b JOIN v1_canonical_assertion a
     ON (a.graph_id,a.id,a.entity_version)=(b.graph_id,b.assertion_id,b.entity_version)
     WHERE b.graph_id=e.graph_id AND b.evidence_id=e.id AND a.deleted_at IS NULL))
ORDER BY score DESC,e.id LIMIT 12
"""


def visible_bindings(bindings, purged):
    hidden = {str(d) for d in purged}
    evidence = []
    for b in bindings:
        if not b["excerpt"] or str(b["sourceId"]) in hidden:
            continue
        evidence.append(dict(id=b["evidenceId"], source_id=b["sourceId"], excerpt=b["excerpt"][:200],
                             locator=b["locator"], relationType=b["relationType"], can_cite=False,
                             participant_relation_id=b["participantRelationId"], can_quote=bool(b["locator"])))
    priority = {"CONTRADICTION": 0, "DIRECT_SUPPORT": 1, "QUALIFICATION": 2}
    evidence.sort(key=lambda e: priority.get(e["relationType"], 3))
    return evidence[:3]


async def retrieve(db, run, query, *, seeds=None, vectors=None, vector=None, mode="A") -> RetrievalResult:
    """Use the caller's transaction. No Provider or external I/O in this phase."""
    await require_current_graph(db,run)
    p=params(run["graph_id"],query)
    if seeds is None:
        seeds=await _seed(db,p["graph"],query,False)
    if any(str(s["graph_id"]) != str(p["graph"]) for s in seeds):
        raise StepFailed("STALE_GRAPH")
    allowed=await hybrid.documents(db,run)
    dense=await hybrid.dense(db,p["graph"],vector if mode!="A" else None,allowed)
    lexical=rank_concepts(seeds,vectors)
    candidates=dense["concept"]
    extra=await rows(db, """SELECT graph_id,id,label,left(definition,420) AS definition,
        left(disambiguation,160) AS disambiguation,entity_version,'concept' AS source_type,
        false AS can_cite,'related' AS identity,NULL AS matched FROM v1_concept
        WHERE graph_id=:graph AND deleted_at IS NULL AND id=ANY(CAST(:ids AS uuid[]))""",
        graph=p["graph"],ids=list(candidates)) if candidates else []
    nodes=hybrid.fuse(lexical,extra,candidates,8,mode)
    exact=[n for n in nodes if n.get("matched")==p["focus"] and p["focus"]]
    # A complete equipment identifier refers to the matching identities, not similar numbers.
    if mode=="D" and exact and hybrid.identifier(p["focus"]):
        nodes=exact
    centers=exact if mode=="D" and exact else nodes
    ids=[UUID(str(n["id"])) for n in centers]
    # C has direct lexical relations only. B does not expand a vector hit into a graph.
    links=[] if mode=="B" else await relations(db,p,ids if mode!="C" else [])
    lexical=[] if mode=="B" else await rows(db,ASSERTIONS,**p,ids=ids if mode!="C" else [])
    candidates=dense["assertion"]
    extra=await rows(db, """SELECT id,left(description,450) AS description,entity_version,fact_type,
        'assertion' AS source_type,false AS can_cite FROM v1_canonical_assertion
        WHERE graph_id=:graph AND deleted_at IS NULL AND id=ANY(CAST(:ids AS uuid[]))""",
        graph=p["graph"],ids=list(candidates)) if candidates else []
    assertions=hybrid.fuse(lexical,extra,candidates,4,mode)
    for item in assertions:
        aggregate=await load(db,p["graph"],item["id"])
        sources = [UUID(str(b["sourceId"])) for b in aggregate["evidenceBindings"]]
        purged = await rows(db, """SELECT id FROM v1_document_import
            WHERE graph_id=:graph AND id=ANY(CAST(:sources AS uuid[])) AND payload_purged_at IS NOT NULL""",
            graph=p["graph"], sources=sources) if sources else []
        item.update(participants=aggregate["participants"][:20],relations=aggregate["relations"][:30],
                    evidence=visible_bindings(aggregate["evidenceBindings"], {d["id"] for d in purged}))
    lexical=[] if mode=="B" else await rows(db,EVIDENCE,**p,extra=[])
    candidates=dense["evidence"]
    extra=await rows(db,EVIDENCE,graph=p["graph"],focus="",terms=[],patterns=[],
                     extra=list(candidates)) if candidates else []
    evidence=hybrid.fuse(lexical,extra,candidates,8,mode)
    for item in evidence:
        # Evidence spans have no entity_version. Their identity is tied to immutable source content.
        item["knowledge_revision"]=run["base_knowledge_revision"]
    result=dict(concepts=nodes,relations=links,assertions=assertions,evidence=evidence)
    if allowed:
        result["chunks"]=await hybrid.chunks(db,allowed,p["terms"],dense["chunk"],mode,p["focus"])
    return result


async def expand_graph(sessions, run, query, nodes, vectors, *, mode=None):
    mode=mode or ("D" if local_bge.profile() else "A")
    vector=await local_bge.query_vector(query) if mode!="A" else None
    async with sessions() as db:
        return await retrieve(db,run,query,seeds=nodes,vectors=vectors,vector=vector,mode=mode)


async def subgraph(sessions, run, query, embed):
    semantic = not local_bge.profile() and bool(os.getenv("STUDIO_EMBEDDING_URL"))
    nodes = await search_nodes(sessions, run, query, semantic=semantic)
    vectors = await embed(embedding_inputs(query, nodes)) if semantic and nodes else None
    return await expand_graph(sessions, run, query, nodes, vectors)
