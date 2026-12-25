"""Project trusted observations into a per-request view. Never persist this as an observation."""
import json
import re

from .candidates import identity

GROUPS = ("concepts", "relations", "assertions")
UUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
CODE = re.compile(r"(?<![A-Za-z0-9])(?:[A-Za-z]+[-_]?\d+(?:[-_][A-Za-z0-9]+)*)(?![A-Za-z0-9])")
COUNTS = {"一": 1, "两": 2, "二": 2, "三": 3}


class Violation(ValueError):
    def __init__(self, field, code, basis, *, retry=True):
        self.detail = dict(field=field, error=code, basis=basis)
        self.retry = retry
        super().__init__(f"{field}: {code} ({basis})")


def contract(context, document):
    task = context.get("task") or {}
    instructions = context.get("instructions") or [""]
    latest = task.get("original_request") or instructions[-1]
    text = latest
    # Short follow-on feedback inherits the deliverable, never implicit edit authority.
    if not re.search("概念|断言|关系|脑暴|扩展|改为|改成", latest) and len(instructions) > 1:
        text = instructions[0] + "。" + latest
    edit = re.search(r"^(?:新任务[:：]\s*)?(?:请)?(?:帮我)?(?:仅|只)?\s*(更新|修改|删除|移除|update|delete)\s*(?:已有|现有|正式|该|这条)?\s*(?:断言|assertion)", latest, re.I)
    if document or re.search("禁止|不要|不得|无需|不能|不允许|示例|假设|是否|吗|？", latest):
        edit = None
    text = re.sub(r"(?:不要|无需|禁止|不得)(?:生成|创建|输出|增加|添加)?(?:关系|断言|概念)", "", text)
    exclusive = bool(re.search("仅|只|不扩写|必须复用|保留原定义", text))
    shared = exclusive and "共享资料" in text
    graph = exclusive and bool(re.search("图谱|图中|本图|已有正式|正式知识|原定义", text))
    kind = "open"
    action = "CREATE"
    if edit:
        kind = "process"
        action = "DELETE" if edit[1].lower() in ("删除", "移除", "delete") else "UPDATE"
    elif exclusive and not re.search("自由|脑暴|发散|不限|不仅", text):
        if "断言" in text and "关系" not in text:
            kind = "process"
        elif "关系" in text and "断言" not in text:
            kind = "edge"
        elif "概念" in text and "关系" not in text and "断言" not in text:
            kind = "node"
    source = "chunk" if document else "shared" if shared else "graph" if graph else "proposal"
    scope = dict(version="scope-1", kind=kind, source=source, action=action, counts={})
    if kind == "edge" and graph and re.search("原方向|复述|复用|已有关系", text):
        scope["copy_edges"] = True
    if kind != "open":
        for group, suffix in zip(GROUPS, ("概念", "(?:因果)?关系", "(?:PROCESS\\s*)?断言")):
            match = re.search(r"(?<![\d十])([一两二三1-9])(?:个|条)(?:名为“[^”]+”的)?\s*" + suffix, text)
            if match and not re.search("至少|至多|最多|不少于|不超过|以上|以下|每个|各自", text):
                scope["counts"][group] = int(COUNTS.get(match[1], match[1]))
        if action != "CREATE":
            scope["targets"] = [v.lower() for v in re.findall(UUID, latest)]
            scope["counts"]["assertions"] = len(scope["targets"]) or 1
        if kind == "node":
            if match := re.search("名为“([^”]+)”", text):
                scope["label"] = match[1]
            if "编号" in text:
                scope["codes"] = CODE.findall(text)
            scope["reuse"] = graph and bool(re.search("复用|已存在|正式名称|原定义|原有定义|正式概念", text))
            scope["copy_definition"] = scope["reuse"] and bool(re.search("原定义|原有定义|现有定义|已有定义", text))
            scope["phone"] = "电话" in text and "不要记录电话" not in text
        if kind == "edge" and "因果关系" in text:
            scope["category"] = "CAUSES"
    return scope


def observations(context, research):
    yield context.get("subgraph") or {}
    names = {}
    for msg in research:
        for call in msg.get("tool_calls") or []:
            names[call["id"]] = call["function"]["name"]
        if msg.get("role") != "tool":
            continue
        name = names.get(msg.get("tool_call_id"))
        if name not in ("search_graph", "graph_neighbors", "read_document"):
            continue
        result = json.loads(msg["content"])
        if name == "search_graph":
            yield result
        else:
            yield {"chunks" if name == "read_document" else "relations": result}


def project(context, research, document):
    scope = contract(context, document)
    context = dict(context, scope=scope)
    kind = scope["kind"]
    if kind == "open":
        return context, research
    # Keep all identity alternatives including lower-ranked semantic matches. Only
    # collapse duplicates of a particular version/window. Never promote draft history.
    groups = ["concepts"]
    if kind == "edge":
        groups.append("relations")
    if kind == "process":
        groups.append("assertions")
    if scope["source"] == "shared":
        groups = ["chunks"]
    elif scope["source"] == "graph" and re.search("证据|引文|原文", "".join(context["instructions"])):
        groups.append("evidence")
    elif not document and scope["source"] != "graph":
        groups += ["chunks", "evidence"]
    graph = {key: [] for key in groups}
    seen = set()
    for result in observations(context, research):
        for key in groups:
            for item in result.get(key, []):
                if key == "chunks" and scope["source"] == "shared" and item.get("scope") != "shared":
                    continue
                token = (key, item["id"], item.get("entity_version"), item.get("offset"),
                         len(item.get("preview", "")))
                if token in seen:
                    continue
                seen.add(token)
                entry = {k: v for k, v in item.items() if k not in
                         ("graph_id", "ranks", "rrf", "score", "reason", "channel")}
                if key == "assertions" and "evidence" not in groups:
                    # Formal description and typed participants suffice for restatement.
                    entry.pop("evidence", None)
                graph[key].append(entry)
    history = []
    ids = set()
    for message in research:
        if message.get("role") == "assistant":
            calls = [c for c in message.get("tool_calls") or [] if c["function"]["name"] == "read_task_context"]
            ids = {c["id"] for c in calls}
            if calls:
                history.append(dict(message, tool_calls=calls))
        elif message.get("tool_call_id") in ids:
            history.append(message)
    return dict(context, subgraph=graph), history


def bindings(graph):
    for c in graph.get("concepts", []):
        yield c["id"], c["label"]
    for a in graph.get("assertions", []):
        for p in a.get("participants", []):
            if p.get("identityState") == "BOUND" and not p.get("removed") and p.get("conceptId"):
                yield p["conceptId"], p["mentionText"]
    for r in graph.get("relations", []):
        for end in ("source", "target"):
            if r.get(end+"_label") and r.get(end+"_concept_id"):
                yield r[end+"_concept_id"], r[end+"_label"]


def normalize(data, view, references=True):
    scope = view["context"]["scope"]
    kind = scope["kind"]
    # Never discard an edit or turn mixed stop/items into a refusal.
    if data.get("stop") or data.get("outcome") not in (None, "CANDIDATES", "BRAINSTORM"):
        return
    for group in GROUPS:
        if group in data and (not isinstance(data[group], list) or
                              not all(isinstance(v, dict) for v in data[group])):
            raise Violation([group], "INVALID_GROUP", "array of objects required")
    for i, a in enumerate(data.get("assertions", [])):
        if a.get("action", "CREATE") != scope["action"] or (a.get("target_id") and scope["action"] == "CREATE"):
            raise Violation(["assertions", i, "action"], "UNAUTHORIZED_EDIT", scope["action"], retry=False)
    if kind in ("node", "process"):
        if any(r.get("target_id") or r.get("action", "CREATE") != "CREATE" for r in data.get("relations", [])):
            raise Violation(["relations"], "UNAUTHORIZED_EDIT", "no relation edits", retry=False)
        data.pop("relations", None)
    if kind in ("node", "edge"):
        data.pop("assertions", None)
    if not references:
        return
    visible = {pair for graph in observations(view["context"], view["tool_research"]) for pair in bindings(graph)}
    by_id = {}
    for c in data.get("concepts", []):
        ref, label = c.get("existing_id"), c.get("label")
        if isinstance(ref, str) and isinstance(label, str) and (ref, label) in visible:
            by_id.setdefault(ref, []).append(label)

    def resolve(item, field):
        ref = item.get(field)
        if isinstance(ref, str) and len(by_id.get(ref, [])) == 1:
            item[field] = by_id[ref][0]

    for edge in data.get("relations", []):
        resolve(edge, "source")
        resolve(edge, "target")
    for a in data.get("assertions", []):
        if isinstance(a.get("participants"), list):
            for p in a["participants"]:
                if isinstance(p, dict):
                    resolve(p, "concept")


def check_scope(graph, scope, *, partial=False):
    required = {"node": "concepts", "edge": "relations", "process": "assertions"}.get(scope["kind"])
    if required and not graph[required] and not partial:
        raise Violation([required], "MISSING_DELIVERABLE", required)
    for key, count in scope["counts"].items():
        if len(graph[key]) > count or (not partial and len(graph[key]) != count):
            raise Violation([key], "COUNT", f"expected {count}")
    for i, edge in enumerate(graph["relations"]):
        if scope.get("category") and edge["category"] != scope["category"]:
            raise Violation(["relations", i, "category"], "CATEGORY", scope["category"])
        if edge["source"] == edge["target"]:
            raise Violation(["relations", i], "SELF_LINK", "distinct endpoints required")
    if scope["kind"] == "process":
        used = {p["concept"] for a in graph["assertions"] for p in a["participants"]}
        for i, c in enumerate(graph["concepts"]):
            if i not in used:
                raise Violation(["concepts", i], "UNRELATED", "only declare referenced participants")
    if scope["kind"] == "edge" and "concepts" not in scope["counts"] and not partial:
        used = {r[k] for r in graph["relations"] for k in ("source", "target")}
        if len(used) != len(graph["concepts"]):
            raise Violation(["concepts"], "UNRELATED", "only declare endpoints")


def check_references(graph, view):
    scope = view["context"]["scope"]
    results = list(observations(view["context"], view["tool_research"]))
    visible = {(ref, identity(label)) for g in results for ref, label in bindings(g)}
    for i, c in enumerate(graph["concepts"]):
        label, ref = identity(c["label"]), c["existing_id"]
        if ref and (ref, label) not in visible:
            raise Violation(["concepts", i, "existing_id"], "UNKNOWN_REFERENCE",
                            "requires the visible concept id and matching name", retry=False)
        if scope.get("reuse"):
            matches = {x for x, name in visible if name == label}
            ambiguous = any(c.get("identity") == "ambiguous" and identity(c["label"]) == label
                            for g in results for c in g.get("concepts", []))
            if ambiguous or len(matches) != 1:
                raise Violation(["concepts", i, "label"], "AMBIGUOUS_OR_MISSING", "need one observed identity")
            c["existing_id"] = next(iter(matches))
        if scope.get("label") and label != identity(scope["label"]):
            raise Violation(["concepts", i, "label"], "TARGET", scope["label"])
    if scope.get("reuse") and len(graph["concepts"]) == 1:
        exact = {c["id"] for g in results for c in g.get("concepts", [])
                 if c.get("identity") == "unique" and c.get("matched")
                 and c["matched"] in " ".join(view["context"]["instructions"])}
        if len(exact) == 1 and graph["concepts"][0]["existing_id"] not in exact:
            raise Violation(["concepts", 0], "WRONG_IDENTITY", "use explicit unique match")
    if scope["action"] != "CREATE":
        observed = {a["id"] for g in results for a in g.get("assertions", [])}
        targets = set(scope["targets"])
        actual = {a["target_id"] for a in graph["assertions"]}
        if not actual <= observed or actual != (targets or observed):
            raise Violation(["assertions"], "EDIT_TARGET", "require explicit or unique observed target", retry=False)


def check_batch(operations, scope):
    # Cardinality is a task property, after cross-chunk merging and alias resolution.
    groups = dict(concepts="CONCEPT", relations="RELATION", assertions="ASSERTION")
    for key, n in scope["counts"].items():
        if sum(op["kind"].endswith(groups[key]) for op in operations) != n:
            raise Violation([key], "MERGED_COUNT", f"expected {n}")
    required = {"edge": "RELATION", "process": "ASSERTION"}.get(scope["kind"])
    if required and not any(op["kind"].endswith(required) for op in operations):
        raise Violation([required], "MISSING_DELIVERABLE", required)
