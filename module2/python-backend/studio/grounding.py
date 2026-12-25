"""Conservative checks on delivered sources. UNKNOWN always needs review."""
import re
from decimal import Decimal

from .task_scope import CODE, Violation, observations

PHONE = re.compile(r"(?:电话|热线|号码|拨打|联系)\s*(?:为|是|[:：])?\s*(\+?\d[\d-]{2,}\d)")
NUMBER = re.compile(r"(?<![\d.])([+-]?\d+(?:\.\d+)?)\s*(毫升|升|千克|公斤|克|分钟|小时|千瓦|℃|%|mL|L|kg|g)")
UNITS = {"升": ("ml", 1000), "L": ("ml", 1000), "毫升": ("ml", 1), "mL": ("ml", 1),
         "千克": ("g", 1000), "公斤": ("g", 1000), "kg": ("g", 1000), "克": ("g", 1),
         "小时": ("min", 60), "分钟": ("min", 1)}
CONDITION = re.compile(r"晴天|雨天|阴天|雪天|夜间|白天|(?:当|如果|若|仅在)[^，,。；;]{1,24}时")
NEG = re.compile(r"没有|并未|不会|禁止|不得|不能|不可|未|不")
CLAUSE = re.compile(r"[。！？；;，,\n]")
CAUSE = r"(导致|引起|造成)"


def quantities(text):
    values = []
    for value, unit in NUMBER.findall(text):
        base, factor = UNITS.get(unit, (unit, 1))
        values.append((base, Decimal(value) * factor))
    return sorted(values)


def polarity(text):
    values = {}
    for clause in CLAUSE.split(text):
        if clause and len(NEG.findall(clause)) <= 1:
            values.setdefault(NEG.sub("", clause), set()).add(bool(NEG.search(clause)))
    return {k: next(iter(v)) for k, v in values.items() if len(v) == 1}


def audit(graph, view):
    context = view["context"]
    scope = context["scope"]
    doc = scope["source"] == "chunk"
    formal = scope["source"] == "graph"
    shared = scope["source"] == "shared"
    if not (doc or formal or shared):
        return []
    results = list(observations(context, view["tool_research"]))
    chunks = [r["preview"] for g in results for r in g.get("chunks", []) if r.get("scope") == "shared"]
    records = [a for g in results for a in g.get("assertions", [])]
    findings = []

    def record(path, status, reason):
        findings.append(dict(field=path, status=status, basis=reason))

    def compare(path, valid, reason):
        record(path, "SUPPORTED" if valid else "CONTRADICTED", reason)

    def literals(path, claim, source, *, preserve=False, phone=False):
        # A number elsewhere (e.g. a locker code) cannot support a phone number.
        numbers = set(PHONE.findall(source))
        stated = set(PHONE.findall(claim))
        if phone and not stated:
            # Compact forms may omit the word 电话. Use whole digit boundaries.
            stated = set(re.findall(r"(?<!\d)\d[\d-]{2,}\d(?!\d)", claim))
        if phone and not stated:
            record(path + ["phone"], "MISSING", "include requested source phone or stop")
        elif numbers and stated:
            compare(path + ["phone"], stated <= numbers, "exact source phone required")
        elif phone or stated:
            record(path + ["phone"], "UNKNOWN", "no explicit phone match")
        codes = set(CODE.findall(source))
        if codes and CODE.findall(claim):
            compare(path + ["code"], set(CODE.findall(claim)) <= codes, "exact source identifier")
        original = quantities(source)
        actual = quantities(claim)
        if actual and not original:
            record(path + ["quantity"], "UNKNOWN", "no quantity in source")
        if original and (actual or preserve):
            if preserve or len(original) == 1:
                compare(path + ["quantity"], actual == original, "quantity and unit in source")
            else:
                compare(path + ["quantity"], all(x in original for x in actual), "value in source")
            # Same literal actor/predicate/object frame, unique quantity per clause.
            frames = {}
            for clause in CLAUSE.split(source):
                if len(quantities(clause)) == 1:
                    frames.setdefault(NUMBER.sub("#", clause.strip()), set()).update(quantities(clause))
            for clause in CLAUSE.split(claim):
                key = NUMBER.sub("#", clause.strip())
                if key in frames and len(frames[key]) == 1:
                    compare(path + ["owner"], set(quantities(clause)) == frames[key], "same clause and quantity")
                elif len(original) > 1 and quantities(clause):
                    record(path + ["owner"], "UNKNOWN", "quantity attribution needs review")
        if preserve and CONDITION.findall(source):
            before = set(CONDITION.findall(source))
            after = set(CONDITION.findall(claim))
            field = path + ["conditions"]
            families = ({"晴天", "雨天", "阴天", "雪天"}, {"白天", "夜间"})
            if before == after:
                record(field, "SUPPORTED", "same literal condition")
            elif any(before & family and after & family and not before & after & family for family in families):
                record(field, "CONTRADICTED", "conflicting explicit source condition")
            elif not after and CONDITION.sub("", source).strip("，, ") == claim.strip("，, "):
                record(field, "MISSING", "source condition omitted from otherwise identical statement")
            else:
                record(field, "UNKNOWN", "check condition paraphrase and completeness")
        flags = polarity(source)
        for clause, flag in polarity(claim).items():
            if clause in flags and (flag or flags[clause]):
                compare(path + ["negation"], flag == flags[clause], "same clause polarity")

    if shared and not chunks:
        raise Violation(["concepts"], "MISSING_SOURCE", "need shared text or insufficient evidence", retry=False)
    labels = [c["label"] for c in graph["concepts"]]
    for i, c in enumerate(graph["concepts"]):
        path = ["concepts", i]
        if scope.get("codes"):
            stated = set(CODE.findall(c["label"]) or CODE.findall(c["definition"]))
            if stated:
                compare(path + ["label"], bool(stated & set(scope["codes"])), "exact requested identifier")
            else:
                record(path + ["label"], "UNKNOWN", "identifier not literal, check confirmed alias")
        if scope.get("copy_definition"):
            matches = [x for g in results for x in g.get("concepts", []) if x["id"] == c["existing_id"]]
            if not matches:
                raise Violation(path, "MISSING_ENTITY", "formal concept required")
            original = matches[0].get("definition") or ""
            if len(original) >= 420:  # retrieval.py projects left(definition, 420)
                record(path + ["definition"], "UNKNOWN", "formal definition may be a prefix")
            else:
                compare(path + ["definition"], c["definition"].strip() == original.strip(),
                        "copy original definition exactly")
        elif shared or doc:
            text = "\n".join(c["quotes"] if doc else chunks)
            literals(path + ["definition"], c["definition"], text, phone=scope.get("phone"))
            if doc:
                literals(path + ["label"], c["label"], text)
            if c["definition"]:
                record(path + ["definition"], "UNKNOWN", "definition semantics need review")
        else:
            record(path, "UNKNOWN", "identity alone does not verify claims")

    for i, edge in enumerate(graph["relations"]):
        path = ["relations", i]
        left, right = labels[edge["source"]], labels[edge["target"]]
        if formal:
            pairs = [(r.get("source_label"), r.get("target_label"), r.get("category"))
                     for g in results for r in g.get("relations", []) if r.get("label") == edge["label"]]
            if (left, right, edge["category"]) in pairs:
                record(path, "SUPPORTED", "observed directed edge")
                continue
            if any({x, y} == {left, right} for x, y, _ in pairs):
                compare(path, False, "copy observed direction and category")
                continue
            if scope.get("copy_edges"):
                record(path, "MISSING", "need observed directed edge with original name")
                continue
        verified = False
        for q in edge["quotes"]:
            # Require a complete affirmative clause, not a substring after a negation.
            for sentence in CLAUSE.split(q):
                for a, b in ((left, right), (right, left)):
                    match = re.fullmatch(re.escape(a) + r"(并未|未|不|不会)?" + CAUSE + re.escape(b), sentence)
                    if match:
                        if match[1]:
                            if edge["category"] == "CAUSES":
                                compare(path, False, "source negates causation")
                            continue
                        if sentence not in CLAUSE.split(view["document_chunk"]):
                            continue
                        if NEG.search(edge["label"]):
                            record(path + ["label"], "UNKNOWN", "check polarity of relation label")
                        compare(path + ["source"], a == left, "literal causal direction")
                        compare(path + ["category"], edge["category"] == "CAUSES", "literal causal predicate")
                        verified = True
        if not verified or not re.fullmatch(CAUSE, edge["label"]):
            record(path, "UNKNOWN", "relation semantics need review")

    for i, a in enumerate(graph["assertions"]):
        if a["action"] != "CREATE":
            continue
        path = ["assertions", i]
        roles = {(p["role"], p["mention"]) for p in a["participants"]}
        text = a["description"]
        source = "\n".join(a["quotes"])
        if formal:
            relevant = {r["id"]: r for r in records if r["description"] == text or
                        any(p.get("mentionText") in text for p in r.get("participants", []) if p.get("mentionText"))}
            exact = {k: r for k, r in relevant.items() if r["description"] == text}
            selected = exact or relevant
            if len(selected) == 1:
                row = next(iter(selected.values()))
                source = row["description"]
                expected = {(p["role"], p["mentionText"]) for p in row["participants"] if not p.get("removed")}
                compare(path + ["participants"], roles == expected, "preserve observed roles and mentions")
                for j, p in enumerate(a["participants"]):
                    ids = {q.get("conceptId") for q in row["participants"]
                           if (q["role"], q["mentionText"]) == (p["role"], p["mention"])
                           and not q.get("removed") and q.get("identityState") == "BOUND"}
                    if len(ids) == 1 and p["concept"] is not None:
                        c = graph["concepts"][p["concept"]]
                        if c["existing_id"]:
                            compare(path + ["participants", j, "concept"], c["existing_id"] in ids,
                                    "observed participant id")
                        elif c["label"] != p["mention"]:
                            record(path + ["participants", j, "concept"], "UNKNOWN", "check participant alias")
            elif scope["kind"] == "process" and not selected:
                raise Violation(path, "MISSING_SOURCE", "need a matching formal process")
        if doc:
            for j, p in enumerate(a["participants"]):
                if p["mention"] not in source:
                    record(path + ["participants", j], "UNKNOWN", "participant not literal in citation")
                elif p["role"] in ("ACTOR", "TARGET"):
                    record(path + ["participants", j, "role"], "UNKNOWN", "mention alone does not prove role")
        if source:
            literals(path + ["description"], text, source, preserve=True)
            for j, p in enumerate(a["participants"]):
                if p["concept"] is not None and p["mention"] in labels:
                    compare(path + ["participants", j, "concept"], labels[p["concept"]] == p["mention"],
                            "declared participant identity")
        record(path + ["description"], "SUPPORTED" if source and text == source else "UNKNOWN",
               "literal description" if source and text == source else "process needs semantic review")
    return findings


def enforce(findings):
    for item in findings:
        if item["status"] in ("CONTRADICTED", "MISSING"):
            raise Violation(item["field"], item["status"], item["basis"])
