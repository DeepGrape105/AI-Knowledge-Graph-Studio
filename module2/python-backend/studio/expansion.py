"""Expand one explicitly named concept while keeping prior draft data out of formal retrieval."""
import re

from .candidates import identity

QUOTE = re.compile(r"\n引用节点「(.+)」$")


def target(text, labels):
    quote = QUOTE.search(text)
    if quote:
        return next((label for label in labels if identity(label) == identity(quote[1])), None)
    hits = [label for label in labels if identity(label) in identity(text)]
    hits = [label for label in hits if not any(identity(label) in identity(other)
                                               for other in hits if other != label)]
    return hits[0] if len(hits) == 1 else None


def focus(context, prior, scope, edit):
    if scope["kind"] != "open" or scope["source"] != "proposal" or scope["counts"]:
        return None
    formal = context["subgraph"].get("concepts", [])
    names = {o["id"]: o["label"] for o in prior if o["kind"].endswith("CONCEPT")}
    labels = list(dict.fromkeys([*names.values(), *[n["label"] for n in formal]]))
    selected = edit.get("labels") or [target(context["instructions"][-1], labels)]
    if not selected[0]:
        return None
    if not set(selected) <= set(labels):
        raise ValueError("指定的扩展目标不在当前快照中")
    anchors = [anchor_for(name, context, prior, formal, names, labels) for name in selected]
    if not all(anchors):
        raise ValueError("扩展目标存在同名歧义")
    return dict(anchors[0], additional=anchors[1:])


def anchor_for(name, context, prior, formal, names, labels):
    matches = [n for n in formal if n["label"] == name]
    if len(matches) > 1 or any(n.get("identity") == "ambiguous" for n in matches):
        return None
    adjacent = [[names.get(o.get("source")), o["label"], names.get(o.get("target"))]
                for o in prior if o["kind"].endswith("RELATION")]
    adjacent += [[e.get("source_label"), e["label"], e.get("target_label")]
                 for e in context["subgraph"].get("relations", [])]
    definition = (matches[0].get("definition") if matches else None) or next(
        (o.get("definition") for o in prior if names.get(o["id"]) == name), "")
    return {"label": name, "origin": "formal" if matches else "candidate",
            "definition": definition, "known_labels": labels,
            "links": [e for e in adjacent if all(e) and name in (e[0], e[2])][:12]}


def local_view(anchor):
    return {**anchor, "additional": [local_view(a) for a in anchor.get("additional",[])], "known_labels": list(dict.fromkeys(
        [anchor["label"], *(e[i] for e in anchor["links"] for i in (0, 2))]))}


def focused_task(task):
    # A previous request may combine a one-off goal and a persistent rule in one sentence.
    rules = []
    for item in task.get("constraints", []):
        for clause in re.split(r"[，,；;。]", item["text"]):
            if re.search(r"必须|禁止|仅限|不要|不得|务必|只允许|保留|范围|语言|数量|格式|风格|must|never|only|scope|language|format", clause, re.I):
                rules.append({**item, "text": clause.strip()})
    return {**task, "constraints": rules}


def supply_anchor(data, anchor):
    for other in anchor.get("additional",[]):
        supply_anchor(data, other)
    nodes = data.get("concepts")
    if data.get("stop") or not isinstance(nodes, list) or not all(isinstance(n, dict) for n in nodes):
        return
    if not any(n.get("label") == anchor["label"] for n in nodes):
        nodes.append({"label": anchor["label"], "definition": anchor.get("definition") or ""})


def check_delta(graph, anchor):
    labels = [identity(n["label"]) for n in graph["concepts"]]
    root = identity(anchor["label"])
    fresh = set(labels) - {identity(label) for label in anchor["known_labels"]}
    roots = {root, *[identity(a["label"]) for a in anchor.get("additional", [])]}
    connected = set(roots)
    for _ in labels:
        for link in graph["relations"]:
            pair = {labels[link["source"]], labels[link["target"]]}
            if pair & connected:
                connected.update(pair)
    direct = set()
    for link in graph["relations"]:
        pair = {labels[link["source"]], labels[link["target"]]}
        if pair & fresh:
            direct.update(pair & roots)
    if not fresh or not fresh <= connected or direct != roots:
        raise ValueError("每个指定节点都必须直接连接新概念，新增概念不能孤立。请重新生成增量。")
