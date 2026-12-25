import re
import unicodedata
from uuid import UUID, uuid4

from .assertion_candidates import append_assertions
from .db import rows
from .evidence import locate
from .schemas import CandidateGraph


def identity(value):
    return " ".join(unicodedata.normalize("NFKC", value).split()).lower()


def citations(quotes, source):
    if source is None:
        if quotes:
            raise ValueError("此工作流未读取可引用的文档")
        return []
    if not quotes:
        raise ValueError("文档候选需要可定位的原文引文")
    chunk, observation = source
    return [locate(chunk, quote, observation) for quote in dict.fromkeys(quotes)]


def extend_evidence(operation, evidence):
    for citation in evidence:
        if len(operation["evidence"]) < 8 and citation not in operation["evidence"]:
            operation["evidence"].append(citation)


def combine(parts, *, new_id=uuid4):
    concepts, links, assertions = {}, {}, {}
    for value, source in parts:
        graph = CandidateGraph.model_validate(value)
        local = []
        for node in graph.concepts:
            label = identity(node.label)
            local.append(label)
            concept = concepts.setdefault(label, {"id": str(new_id()), "kind": "CREATE_CONCEPT",
                                                   "label": node.label, "definition": node.definition, "evidence": []})
            if node.existing_id:
                selected = concept.setdefault("requested_entity_id", str(node.existing_id))
                if selected != str(node.existing_id):
                    raise ValueError("同一候选名称选择了不同的正式身份")
            extend_evidence(concept, citations(node.quotes, source))
        for relation in graph.relations:
            if max(relation.source, relation.target) >= len(local):
                raise ValueError("候选关系缺少端点")
            left, right = local[relation.source], local[relation.target]
            if left == right:
                # Normalizing equivalent mentions can collapse a document relation.
                if source is None:
                    raise ValueError("脑暴关系端点重复")
                continue
            key = (left, right, relation.category, identity(relation.label))
            link = links.setdefault(key, {"id": str(new_id()), "kind": "CREATE_RELATION",
                                          "source": concepts[left]["id"], "target": concepts[right]["id"],
                                          "label": relation.label, "category": relation.category, "evidence": []})
            extend_evidence(link, citations(relation.quotes, source))
        append_assertions(graph, source, local, concepts, assertions, identity, citations, extend_evidence, new_id)
    if len(concepts) + len(links) + len(assertions) > 600:
        raise ValueError("合并后的候选超出批次上限，请缩小抽取范围")
    return [*concepts.values(), *links.values(), *assertions.values()]


async def resolve_existing(db, graph_id, operations):
    labels = {identity(op["label"]) for op in operations if op["kind"] == "CREATE_CONCEPT"}
    if not labels:
        return
    matches = await rows(db, """SELECT DISTINCT c.id,c.label,c.entity_version,c.definition,key
        FROM v1_concept c CROSS JOIN LATERAL (
          SELECT lower(regexp_replace(btrim(normalize(c.label,NFKC)), '\\s+', ' ', 'g')) AS key
          UNION
          SELECT lower(regexp_replace(btrim(normalize(a.alias,NFKC)), '\\s+', ' ', 'g'))
          FROM v1_concept_alias a WHERE a.graph_id=c.graph_id AND a.concept_id=c.id AND a.confirmed
        ) aliases WHERE c.graph_id=:graph AND c.deleted_at IS NULL
        AND key=ANY(CAST(:labels AS text[])) ORDER BY c.id""", graph=graph_id, labels=sorted(labels))
    by_label = {}
    for match in matches:
        by_label.setdefault(match["key"], []).append(match)
    mapped = {}
    for op in operations:
        if op["kind"] == "CREATE_CONCEPT":
            found = by_label.get(identity(op["label"]), [])
            if op.get("requested_entity_id"):
                found = [item for item in found if str(item["id"]) == op["requested_entity_id"]]
                if not found:
                    raise ValueError("指定正式概念不在当前图谱或名称与确认别名不符")
            if len(found) > 1:
                raise ValueError("存在多个同名正式概念，先完成实体消歧")
            if len(found) == 1:
                formal = found[0]
                op.update(kind="BIND_CONCEPT", entity_id=str(formal["id"]), entity_version=formal["entity_version"],
                          existing_definition=formal["definition"])
                mapped[op["id"]] = formal["id"]
            continue
        if op["kind"] != "CREATE_RELATION":
            continue
        left, right = mapped.get(op["source"]), mapped.get(op["target"])
        if not (left and right):
            continue
        if left == right:
            raise ValueError("两个关系端点指向同一正式概念")
        found = await rows(db, """SELECT id,entity_version FROM v1_relation WHERE graph_id=:graph
            AND deleted_at IS NULL AND source_concept_id=:left AND target_concept_id=:right
            AND category=:category AND lower(regexp_replace(btrim(normalize(label,NFKC)), '\\s+', ' ', 'g'))
            = :label ORDER BY id LIMIT 2""", graph=graph_id, left=left, right=right, category=op["category"],
                           label=identity(op["label"]))
        if len(found) > 1:
            raise ValueError("存在多条同名正式关系，先完成实体消歧")
        if found:
            op.update(kind="BIND_RELATION", entity_id=str(found[0]["id"]), entity_version=found[0]["entity_version"])
        opposing = {"CONTRADICTS": "SUPPORTS", "SUPPORTS": "CONTRADICTS"}.get(op["category"])
        if opposing:
            conflicts = await rows(db, """SELECT id,label,category,entity_version FROM v1_relation
                WHERE graph_id=:graph AND source_concept_id=:left AND target_concept_id=:right
                AND category=:category AND deleted_at IS NULL ORDER BY id LIMIT 5""",
                                   graph=graph_id, left=left, right=right, category=opposing)
            if conflicts:
                op["conflicts"] = [{**item, "id": str(item["id"])} for item in conflicts]
    merge_resolved_aliases(operations)


def merge_resolved_aliases(operations):
    canonical, remap, merged = {}, {}, []
    for op in operations:
        if op["kind"] == "BIND_CONCEPT" and op["entity_id"] in canonical:
            kept = canonical[op["entity_id"]]
            remap[op["id"]] = kept["id"]
            extend_evidence(kept, op["evidence"])
            continue
        if op["kind"] == "BIND_CONCEPT":
            canonical[op["entity_id"]] = op
        merged.append(op)
    relations = {}
    operations.clear()
    for op in merged:
        if op["kind"] in {"CREATE_RELATION", "BIND_RELATION"}:
            for key in ("source", "target"):
                op[key] = remap.get(op[key], op[key])
            key = (op["source"], op["target"], op["category"], identity(op["label"]))
            if key in relations:
                extend_evidence(relations[key], op["evidence"])
                continue
            relations[key] = op
        for item in op.get("participants", []):
            key = item["concept_operation"]
            item["concept_operation"] = remap.get(key, key)
        operations.append(op)


def offline_document(text, *, wants_assertions=False):
    concepts, relations, assertions = [], [], []
    for line in re.split(r"(?<=[。！？])|\n+", text):
        quote = line.strip()
        if not quote or quote.startswith("#") or len(quote) < 2:
            continue
        quote = quote[:400]
        match = re.fullmatch(r"(.{1,70}?)\s*(用于|导致|支持|连接|uses|supports|causes)\s*(.{1,70}?)[。.!！]?",
                             quote, re.I)
        index = len(concepts)
        if match and index <= 6 and identity(match[1]) != identity(match[3]):
            concepts.extend({"label": name.strip(), "definition": quote, "quotes": [quote]}
                            for name in (match[1], match[3]))
            relations.append({"source": index, "target": index + 1, "label": match[2],
                              "category": "RELATED_TO", "quotes": [quote]})
            if wants_assertions:
                assertions.append({"description": quote, "quotes": [quote],
                                   "participants": [{"role": "ACTOR", "mention": match[1].strip(), "concept": index},
                                                    {"role": "TARGET", "mention": match[3].strip(), "concept": index + 1}],
                                   "relations": [{"source": 0, "target": 1, "predicate": "COMPLEMENTS",
                                                  "quotes": [quote]}]})
        else:
            concepts.append({"label": quote[:100], "definition": quote, "quotes": [quote]})
        if len(concepts) >= 8:
            break
    if not concepts:
        quote = text.strip()[:160]
        if len(quote) >= 2:
            concepts = [{"label": quote, "definition": quote, "quotes": [quote]}]
    return {"concepts": concepts, "relations": relations, "assertions": assertions}
