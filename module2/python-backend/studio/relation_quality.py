"""Check directed claims without generating or translating the model's predicates."""
import re
from typing import get_args
from unicodedata import normalize

from .schemas import RelationCategory

CODES = {name.replace("_","").casefold() for name in get_args(RelationCategory)}
INVERSE = {"HAS_SUBTYPE":"IS_A", "HAS_PART":"PART_OF"}
HIERARCHY = {"IS_A","HAS_SUBTYPE","PART_OF","HAS_PART"}
SUBTYPE = re.compile(r"^(?:是(?:一[种类个])?|属于|为|is a|is an|is a (?:sub)?type of|subtype of|是一种类型的)$", re.I)
STRUCTURE = re.compile(r"^(?:由.*|具有|拥有|包含|包括|构成|组成|分为|配有|含有|依赖|使用|has|contains|uses|consists of)$", re.I)
PROCESS = re.compile(r"储存|存储|保存|运输|输送|转移|接收|承载|容纳|释放|供电|转换|生成|产生|stores?|stored in|transport|produces?|transforms?", re.I)
CAUSE = re.compile(r"^(?:引发|导致|造成|触发|引起|causes?|triggers?|leads? to)$",re.I)
CLASS_PARENT = re.compile(r"分为|包括|包含|涵盖|细分为|has subtypes?|includes?",re.I)
PART_CHILD = re.compile(r"^(?:是.*(?:一部分|组成部分)|隶属于|part of|is part of)$",re.I)
PART_PARENT = re.compile(r"包含|包括|由.+组成|contains|consists of",re.I)

PROMPT = """ For concept relations, invent a precise natural-language verb phrase for label in the user's language.
Never copy an enum or identifier into label. Read source + label + target as a factual sentence.
Check both directions against definitions and quotes. The central topic need not be the source.
IS_A: every source is a kind of target. HAS_SUBTYPE: target is a kind of source.
PART_OF: component to whole. HAS_PART: whole to component. Do not confuse membership, type and composition.
DEPENDS_ON: dependent to prerequisite. USES: actor to instrument. APPLIED_TO: method to application.
HAS_PROPERTY: bearer to attribute. PRODUCES: process to output. TRANSFORMS_INTO: initial to final form.
INFLUENCES: factor to affected object. CAUSES requires cause to effect, never mere transfer or correlation.
Use assertions for multi-role events when available. Omit unsupported claims. """


def coded(label):
    text = normalize("NFKC",label).strip(" \x60'\"")
    if text.isalpha() and "_" not in text and not text.isupper() and text.casefold() in {"uses","causes","produces","influences","supports","contradicts","other"}:
        return False
    return bool(re.fullmatch(r"[a-zA-Z_-]+", text)) and re.sub("[_-]","",text).casefold() in CODES


def assess(edge):
    category, label = edge.get("category"), edge["label"].strip()
    if coded(label):
        return "invalid", "关系名称不能直接使用内部类别"
    if category=="IS_A":
        if STRUCTURE.search(label) or CLASS_PARENT.search(label) or CAUSE.fullmatch(label) or PART_CHILD.fullmatch(label):
            return "invalid", "分类应由子类指向上位类，不能表达组成、属性或因果"
        if not SUBTYPE.fullmatch(label):
            return "verify", "核对源概念是否为目标的子类"
    if category=="HAS_SUBTYPE" and SUBTYPE.fullmatch(label):
        return "invalid","包含子类应由上位类指向子类"
    if category=="PART_OF" and (PART_PARENT.search(label) or label.startswith("由") or SUBTYPE.fullmatch(label)):
        return "invalid","组成关系应由部分指向整体"
    if category=="HAS_PART" and (PART_CHILD.fullmatch(label) or SUBTYPE.fullmatch(label)):
        return "invalid","包含部件应由整体指向部分"
    if category=="CAUSES" and (PROCESS.search(label) or STRUCTURE.search(label) or
                               re.search(r"源于|由于|由.*引起|caused by|results? from",label,re.I)):
        return "verify","核对因果方向，区分作用、产出与因果"
    if category in ("USES","DEPENDS_ON","INFLUENCES","PRODUCES","HAS_PROPERTY","APPLIED_TO","TRANSFORMS_INTO"):
        if SUBTYPE.fullmatch(label) or CAUSE.fullmatch(label) or re.search(r"^被|^受.+影响|^由.+产生",label):
            return "verify","核对谓词方向和类别是否符合主体、对象的实际角色"
    if label in ("由","受","有","是由"):
        return "verify","谓语不完整，请核实方向和含义"
    return "consistent",""


def canonical(edge):
    a,b,c=edge["source"],edge["target"],edge["category"]
    return (b,a,INVERSE[c]) if c in INVERSE else (a,b,c)


def stated_as(child,parent,kind,quotes):
    """Only accept explicit, affirmative statements. Shared words do not imply a type."""
    c,p=(re.escape(node["label"].strip()) for node in (child,parent))
    end=r"(?=$|[，。；,.;！!])"
    if kind=="IS_A":
        suffix=r"(?:一种(?:类型|形式|方法)?|一类|子类(?:型)?|分支|一个分支|一种分支)"
        phrase=rf"(?:(?:是|属于)?(?:一种|一类)?{p}的{suffix}|(?:是(?:一种|一类|一个)?|属于|is (?:an?|a type of) ){p})"
        fragment=rf"(?:(?:一种|一类){p}|(?:a type of|an?) {p})"
    else:
        phrase=rf"(?:(?:是|属于)?{p}的(?:一部分|组成部分|组成部件|部件)|(?:is )?part of {p})"
        fragment=phrase
    definition=(child.get("existing_definition") or child.get("definition") or "").strip()
    if re.match(rf"^(?:{c}\s*)?(?:{phrase}|{fragment}){end}",definition,re.I):
        return True
    return any(re.search(rf"(?:^|[。！？;；])\s*{c}\s*{phrase}{end}",q,re.I) for q in quotes)


def direction(edge,nodes):
    a,b,kind=canonical(edge)
    if kind not in ("IS_A","PART_OF"):
        return None
    child,parent=nodes[a],nodes[b]
    quotes=edge.get("quotes") or [e.get("quote","") for e in edge.get("evidence",[])]
    if stated_as(parent,child,kind,quotes):
        return "invalid","定义或证据显示关系方向相反，请核对两端"
    if not stated_as(child,parent,kind,quotes):
        return "verify",("缺少直接分类依据，请核对哪一端是子类" if kind=="IS_A"
                         else "请核对哪一端是部件，哪一端是整体")
    return None


class RelationError(ValueError):
    def __init__(self, issues):
        self.issues=issues
        super().__init__("Invalid directed relation")


def ancestry(nodes):
    # Use only affirmative definitions. Never bootstrap a correction from other proposed edges.
    parents = {a: {b for b in nodes if a != b and stated_as(nodes[a], nodes[b], "IS_A", [])}
               for a in nodes}
    for via in parents:
        for start in parents:
            if via in parents[start]:
                parents[start].update(parents[via])
    return parents


def relation_issues(data):
    nodes = {n["label"]: n for n in data.get("concepts", []) if isinstance(n, dict) and "label" in n}
    parents = None
    issues = {}
    for i, e in enumerate(data.get("relations", [])):
        if not isinstance(e, dict) or not all(isinstance(e.get(k), str) for k in ("source","target","label","category")):
            continue
        reasons = []
        label, category = e["label"].strip(), e["category"]
        if coded(label):
            reasons.append("名称使用了内部类别，请按用户语言写出自然谓语")
        if ((category == "IS_A" and CLASS_PARENT.search(label)) or
            (category == "HAS_SUBTYPE" and SUBTYPE.fullmatch(label)) or
            (category == "PART_OF" and PART_PARENT.search(label)) or
            (category == "HAS_PART" and PART_CHILD.fullmatch(label))):
            reasons.append("谓语与类别所要求的方向相反")
        a, b, kind = canonical(e)
        if category in HIERARCHY and a in nodes and b in nodes:
            conflict = direction(e, nodes)
            if kind == "IS_A" and parents is None:
                parents = ancestry(nodes)
            if (conflict and conflict[0] == "invalid") or (kind == "IS_A" and a in parents[b]):
                reasons.append(f"方向与定义、上位链或证据冲突。核对 {b} → {a} ({kind})")
        if reasons:
            issues[i] = reasons
    return issues


def check_model(data):
    issues = relation_issues(data)
    if issues:
        raise RelationError(issues)


def annotate(delta):
    nodes={op["id"]:op for op in delta if op["kind"].endswith("CONCEPT")}
    for edge in delta:
        if edge["kind"]!="CREATE_RELATION":
            continue
        status,reason=assess(edge)
        if status=="consistent":
            status,reason=direction(edge,nodes) or (status,reason)
        if status!="consistent":
            edge["semantic_review"]={"status":status,"reason":reason,"proposed":edge["category"]}
            if status=="invalid" or edge["category"]=="CAUSES":
                edge["category"]="RELATED_TO"


def validate_hierarchy(ops, prior=()):
    """Reject cycles introduced by a delta, including paths through the retained snapshot."""
    old={o["id"] for o in prior}
    links={}
    for edge in ops:
        if not edge["kind"].endswith("RELATION") or edge.get("category") not in HIERARCHY:
            continue
        a,b,kind=canonical(edge)
        links.setdefault((a,kind),set()).add(b)
    for edge in ops:
        if edge["id"] in old or edge["kind"]!="CREATE_RELATION" or edge["category"] not in HIERARCHY:
            continue
        a,b,kind=canonical(edge)
        pending,seen=[b],set()
        while pending:
            node=pending.pop()
            if node==a:
                raise ValueError("分类或组成关系存在循环，请核对方向")
            if node not in seen:
                seen.add(node)
                pending.extend(links.get((node,kind),()))

async def check_formal_paths(db,graph_id,ops):
    """Before applying an approved batch, include existing paths between bound concepts."""
    from .db import rows, Problem
    bindings={op["id"]:op["entity_id"] for op in ops if op["kind"]=="BIND_CONCEPT"}
    additions=[dict(op,source=bindings.get(op["source"],op["source"]),
                    target=bindings.get(op["target"],op["target"])) for op in ops
               if op["kind"]=="CREATE_RELATION" and op["category"] in HIERARCHY]
    if not additions:
        return
    existing=[]
    if len(bindings)>1:
        existing=await rows(db,"""SELECT id::text AS id, 'BIND_RELATION' AS kind,
            source_concept_id::text AS source, target_concept_id::text AS target, category
            FROM v1_relation WHERE graph_id=:g AND deleted_at IS NULL
            AND category IN ('IS_A','HAS_SUBTYPE','PART_OF','HAS_PART')""",g=graph_id)
    try:
        validate_hierarchy([*existing,*additions],existing)
    except ValueError as error:
        raise Problem(422,str(error)) from error
