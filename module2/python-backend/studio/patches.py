"""Compile review-only changes against the complete previous snapshot."""
from copy import deepcopy

from .candidates import identity
from .db import Problem
from .evidence import candidate_citations


def dependencies(op):
    result = set(op.get("depends_on", []))
    if op["kind"].endswith("RELATION"):
        result.update((op["source"], op["target"]))
    result.update(p["concept_operation"] for p in op.get("participants", []) if p.get("concept_operation"))
    return result


def edit_snapshot(ops, change):
    target = change["operation"]
    old = next((o for o in ops if o["id"] == target), None)
    if not old or old["kind"] not in ("CREATE_CONCEPT", "CREATE_RELATION", "CREATE_ASSERTION"):
        raise Problem(422, "只能编辑本版中尚未应用的新增项")
    if change["strategy"] == "delete":
        if any(target in dependencies(o) for o in ops):
            raise Problem(422, "仍有关系或断言引用此项，请先移除相关引用")
        if len(ops) == 1:
            raise Problem(422, "仅剩一项，请在审核时拒绝该项")
        return deepcopy([o for o in ops if o["id"] != target])
    if old["kind"] != "CREATE_CONCEPT" or old.get("evidence") or not change.get("definition"):
        raise Problem(422, "仅可修改无原文证据的候选概念定义")
    return [dict(deepcopy(o), definition=change["definition"]) if o is old else deepcopy(o) for o in ops]


def merge(ops, delta):
    # Preserve every field and every identity of the baseline. References in the
    # generated delta are local names, never authority to update an old record.
    result = deepcopy(ops)
    labels, remap, edges = {}, {}, set()
    for old in ops:
        if old["kind"].endswith("CONCEPT"):
            labels.setdefault(identity(old["label"]), []).append(old)
        elif old["kind"].endswith("RELATION"):
            edges.add((old["source"], old["target"], identity(old["label"])))
    for op in delta:
        if op["kind"] not in ("CREATE_CONCEPT", "BIND_CONCEPT"):
            continue
        matches = labels.get(identity(op["label"]), [])
        if not matches:
            result.append(deepcopy(op))
            continue
        if len(matches) != 1 or matches[0].get("entity_id") != op.get("entity_id"):
            raise ValueError("候选与正式实体身份冲突，请明确引用对象")
        remap[op["id"]] = matches[0]["id"]
    for item in delta:
        op = deepcopy(item)
        if op["kind"].endswith("CONCEPT"):
            continue
        if op["kind"].endswith("RELATION"):
            for side in ("source", "target"):
                op[side] = remap.get(op[side], op[side])
            key = (op["source"], op["target"], identity(op["label"]))
            if key in edges:
                continue
            edges.add(key)
        elif op["kind"] == "CREATE_ASSERTION":
            for p in op["participants"]:
                ref = p.get("concept_operation")
                if ref in remap:
                    p["concept_operation"] = remap[ref]
            if any(old["kind"].endswith("ASSERTION") and old.get("label") == op.get("label")
                   and old.get("participants") == op["participants"] for old in ops):
                continue
        else:
            raise ValueError("追加操作不能更改已有断言或删除知识")
        if "depends_on" in op:
            op["depends_on"] = [remap.get(k,k) for k in op["depends_on"]]
        result.append(op)
    ids = {op["id"] for op in result}
    if len(result) > 600:
        raise ValueError("合并后超过 600 项，请先审核或分话题处理")
    if len(ids) != len(result) or any(dependencies(o) - ids for o in result):
        raise ValueError("增量含重复标识或无效引用")
    return result


def document_reads(ops):
    return {c["chunk_id"]: c["chunk_sha256"] for c in candidate_citations(ops)}

def project(operations, labels, revision, budget=4800):
    """Rank a small local view independently of the immutable full operation list."""
    relevant = {o["id"] for o in operations if o.get("label") in labels}
    neighbors = {o["id"] for o in operations if relevant & dependencies(o)}
    result = []
    for index, op in sorted(enumerate(operations, 1), key=lambda pair:
                            0 if pair[1]["id"] in relevant else 1 if pair[1]["id"] in neighbors else 2):
        item = {k:op[k] for k in ("id","label","source","target","category","kind") if k in op}
        if op.get("definition"):
            item["definition_preview"] = op["definition"][:220]
        if op.get("evidence"):
            item["quote_preview"] = op["evidence"][0]["quote"][:140]
        item.update(revision=revision,decision="DRAFT",operation=index)
        budget -= len(str(item))
        if budget<0:
            break
        result.append(item)
    return result

def reference_existing(data, view):
    """Fill only omitted declarations for exact, unambiguous draft endpoints."""
    items, edges = data.get("concepts"), data.get("relations")
    if not isinstance(items,list) or not isinstance(edges,list) or data.get("stop"):
        return
    if not all(isinstance(o,dict) for o in items+edges):
        return
    declared = [n.get("label") for n in items]
    sources = [n for n in view.get("prior_candidate",[]) if n.get("kind","").endswith("CONCEPT")]
    for edge in edges:
        for k in ("source","target"):
            label = edge.get(k)
            if not isinstance(label,str) or label in declared:
                continue
            matches = [n for n in sources if n.get("label")==label]
            if len(matches)==1:
                items.append({"label":label,"definition":matches[0].get("definition_preview","")})
                declared.append(label)
