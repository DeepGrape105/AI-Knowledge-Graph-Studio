from collections import Counter
from graphlib import CycleError, TopologicalSorter


def validate_members(members, relations):
    roles = Counter(member["role"] for member in members)
    if not roles["ACTOR"] or not roles["TARGET"]:
        raise ValueError("PROCESS 需要 ACTOR 与 TARGET")
    pairs = set()
    ordering = TopologicalSorter()
    for relation in relations:
        source, target, predicate = relation["source"], relation["target"], relation["predicate"]
        if source == target or max(source, target) >= len(members):
            raise ValueError("断言内部关系端点无效")
        pair = (source, target) if predicate == "PRECEDES" else tuple(sorted((source, target)))
        key = (predicate, *pair)
        if key in pairs:
            raise ValueError("断言内部关系重复")
        pairs.add(key)
        if predicate == "PRECEDES":
            ordering.add(target, source)
    try:
        ordering.prepare()
    except CycleError as error:
        raise ValueError("断言 PRECEDES 关系形成环") from error


def append_assertions(value, source, local, concepts, target, identity, citations, extend_evidence, new_id):
    for assertion in value.assertions:
        if (assertion.action == "CREATE") != (assertion.target_id is None):
            raise ValueError("断言操作与目标不匹配")
        if source is not None and assertion.action != "CREATE":
            raise ValueError("文档抽取只能提议新断言")
        if assertion.action == "DELETE":
            if assertion.participants or assertion.relations or assertion.quotes:
                raise ValueError("删除断言不能携带新成员或证据")
        elif not assertion.description or any(p.concept is not None and p.concept >= len(local)
                                              for p in assertion.participants):
            raise ValueError("断言说明或参与概念缺失")
        members = [{
            "id": str(new_id()), "role": p.role, "mention": p.mention,
            "concept_operation": concepts[local[p.concept]]["id"] if p.concept is not None else None,
        } for p in assertion.participants]
        relations = [{"id": str(new_id()), "source": r.source, "target": r.target, "predicate": r.predicate,
                      "evidence": citations(r.quotes, source) if r.quotes else []} for r in assertion.relations]
        if assertion.action != "DELETE":
            validate_members(members, relations)
        member_keys = [(p.role, local[p.concept] if p.concept is not None else identity(p.mention))
                       for p in assertion.participants]
        if len(member_keys) != len(set(member_keys)):
            raise ValueError("断言参与角色与实体重复")

        def relation_key(relation, keys):
            pair = (keys[relation["source"]], keys[relation["target"]])
            if relation["predicate"] == "COMPLEMENTS":
                pair = tuple(sorted(pair))
            return (relation["predicate"], *pair)

        keys = [relation_key(relation, member_keys) for relation in relations]
        key = (assertion.action, assertion.target_id, identity(assertion.description),
               tuple(sorted(member_keys)), tuple(sorted(keys)))
        operation = target.setdefault(key, {
            "id": str(new_id()), "kind": f"{assertion.action}_ASSERTION", "label": assertion.description or "删除断言",
            "description": assertion.description, "fact_type": assertion.fact_type,
            "target_id": str(assertion.target_id) if assertion.target_id else None,
            "participants": members, "relations": relations, "evidence": [],
        })
        extend_evidence(operation, citations(assertion.quotes, source))
        if operation["relations"] is not relations:
            other_keys = dict(zip(keys, relations))
            stored_keys = dict(zip(key_for_stored(operation, concepts, identity), operation["relations"]))
            for signature, stored in stored_keys.items():
                extend_evidence(stored, other_keys[signature]["evidence"])


def key_for_stored(operation, concepts, identity):
    labels = {op["id"]: key for key, op in concepts.items()}
    member_keys = [(p["role"], labels.get(p["concept_operation"], identity(p["mention"])))
                   for p in operation["participants"]]
    for relation in operation["relations"]:
        pair = (member_keys[relation["source"]], member_keys[relation["target"]])
        if relation["predicate"] == "COMPLEMENTS":
            pair = tuple(sorted(pair))
        yield (relation["predicate"], *pair)
