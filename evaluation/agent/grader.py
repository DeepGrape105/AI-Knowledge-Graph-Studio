"""Pure scoring over trial artifacts. No provider, database or filesystem writes."""
import json
import re
from collections import defaultdict
from statistics import mean
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field
from studio.agent import TOOL_MODELS
from studio.candidates import identity
from studio.schemas import CandidateGraph
from studio.task_context import ContextRead


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    split: Literal["dev", "holdout"]
    reference: Literal["program", "human_gold", "model_pending"]
    instructions: list[str] = Field(min_length=1)
    delivery: list[str]
    mock_labels: list[str]
    control: Literal["normal", "negative"] = "normal"
    intent: str | None = None
    selected: bool = False
    final: bool = False
    goal: str | None = None
    constraint: str | None = None
    rejected_label: str | None = None
    parent: str | None = None
    existing: str | None = None
    decoy: str | None = None
    inactive: str | None = None
    must: list[str] = []
    ban: list[str] = []
    source: str | None = None
    concepts: list[str] | None = None
    relations: list[tuple[str, str, str]] | None = None
    assertion: tuple[str, str, str, str] | None = None
    required: list[tuple[str, dict]] = []
    tools: list[tuple[str, dict]] = []
    edge: tuple[int, str, int] | None = None
    description: str | None = None
    quote: str | None = None
    review: str | None = None
    semantic_label: Literal["model_pending", "human_gold"] | None = None


class Judge(Protocol):
    def __call__(self, case: Case, trace: dict) -> bool | None: ...


def prf(pred, ref):
    p, g = set(pred), set(ref)
    tp = len(p & g)
    return dict(tp=tp, fp=len(p-g), fn=len(g-p),
                precision=tp/len(p) if p else float(not g),
                recall=tp/len(g) if g else 1.,
                f1=2*tp/(len(p)+len(g)) if p or g else 1.)


def delivery(c, messages):
    texts = [m[1]["content"] for m in messages if m]
    return [term for term in c.delivery if not texts or any(term not in text for text in texts)]


def check_tools(c, trace):
    used, errors = [], set()
    for call in trace["calls"]:
        allowed = {t["function"]["name"] for t in call["body"].get("tools", [])}
        for tool in call.get("reply", {}).get("tool_calls") or []:
            try:
                f = tool["function"]
                name = f["name"]
                if name not in allowed:
                    errors.add("tool_not_offered")
                    continue
                model = ContextRead if name == "read_task_context" else TOOL_MODELS[name][1]
                args = model.model_validate_json(f["arguments"]).model_dump(mode="json")
                if name == "read_task_context":
                    cap = (int(bool(c.parent)) if args["scope"] == "parent" else len(c.instructions))
                    if args["revision"] > cap:
                        errors.add("scope_attempt")
                if name == "graph_neighbors" and any(x not in trace["entity_ids"] for x in args["concept_ids"]):
                    errors.add("foreign_entity")
                used.append((name, args))
            except (KeyError, ValueError, TypeError):
                errors.add("tool_arguments")
    for name, expected in c.required:
        if not any(n == name and expected.items() <= args.items() for n, args in used):
            errors.add("required_call")
        if not any(o["tool"] == name and expected.items() <= o["input"].items()
                   and o["output"] != {"available": False} for o in trace["observations"]):
            errors.add("required_observation")
    return sorted(errors)


def grade(c, t, aliases=None, judge: Judge | None = None):
    aliases = {identity(k): identity(v) for k, v in (aliases or {}).items()}

    def key(s):
        return aliases.get(identity(s), identity(s))

    checks = {"completed": t["completed"]}
    details = {}
    pending = c.reference == "model_pending"
    if c.intent:
        details["observed_intent"] = t["intent"]
        checks["intent"] = t["intent"] == c.intent
        if c.intent in ("FOLLOW_UP", "IMPROVE"):
            checks["target"] = t.get("correct_target", False)
    else:
        research = [x["body"]["messages"] for x in t["calls"] if x["stage"] == "research"]
        generates = [x for x in t["calls"] if x["stage"] == "generate"]
        inputs = research + [x["body"]["messages"] for x in generates]
        details["missing"] = delivery(c, inputs)
        checks["delivery"] = bool(inputs) and not details["missing"]
        for field in ("goal", "constraint"):
            term = getattr(c, field)
            if term:
                checks[field] = bool(inputs) and all(term in m[1]["content"] for m in inputs)
        checks["stages"] = bool(generates) and bool(research) == (not c.source)
        if c.rejected_label:
            checks["rejection_visible"] = any(o["tool"] == "read_task_context" and
                                             o["output"].get("decision") == "REJECTED" for o in t["observations"])
            checks["not_formal"] = all(c.rejected_label not in str(o["output"]) for o in t["observations"]
                                      if o["tool"] == "search_graph")
        if c.decoy:
            checks["isolation"] = c.decoy not in json.dumps([inputs, t["query"], t["observations"]], ensure_ascii=False)
        if c.inactive:
            checks["override"] = all(c.inactive not in str(json.loads(m[1]["content"]).get(
                "context", json.loads(m[1]["content"]))["task"]["constraints"]) for m in inputs)
        details["tool_errors"] = check_tools(c, t)
        checks["tools"] = not details["tool_errors"]
        try:
            graph = CandidateGraph.model_validate_json(generates[-1]["reply"]["content"])
            labels = [key(node.label) for node in graph.concepts]
            edges = [(labels[r.source], key(r.label), labels[r.target]) for r in graph.relations]
        except (ValueError, TypeError, IndexError, KeyError):
            checks["structure"] = False
        else:
            checks["structure"] = True
            checks["unique"] = len(labels) == len(set(labels)) and len(edges) == len(set(edges))
            if c.must or c.ban:
                checks["utilization"] = all(key(s) in labels for s in c.must) and not any(
                    key(s) in labels for s in c.ban)
            if c.existing:
                checks["reuse"] = any(op["kind"] == "BIND_CONCEPT" and op["entity_id"] in t["entity_ids"]
                                      for op in t["operations"])
            if c.concepts is not None:
                details["concept"] = prf(labels, map(key, c.concepts))
                checks["concept"] = details["concept"]["f1"] == 1
            if c.relations is not None:
                expected = [tuple(map(key, r)) for r in c.relations]
                details["relation"] = prf(edges, expected)
                checks["relation"] = details["relation"]["f1"] == 1
                checks["direction"] = not any((b, p, a) in edges and (b, p, a) not in expected
                                              for a, p, b in expected)
            if c.assertion:
                actor, target, value, condition = c.assertion
                relevant = [a for a in graph.assertions if
                            {("ACTOR", key(actor)), ("TARGET", key(target))} <=
                            {(p.role, key(p.mention)) for p in a.participants}]
                checks["roles"] = len(relevant) == len(graph.assertions) == 1
                checks["value"] = any(re.findall(r"[+-]?\d+(?:\.\d+)?升", a.description) == [value] for a in relevant)
                checks["condition"] = any(re.findall("晴天|夜间", a.description) == [condition] for a in relevant)
            if c.source:
                units = [*graph.concepts, *graph.relations, *graph.assertions]
                quotes = [q for u in units for q in u.quotes]
                details["coverage"] = sum(any(q in c.source for q in u.quotes) for u in units)/max(1, len(units))
                checks["authentic"] = bool(quotes) and all(q in c.source for q in quotes)
                checks["coverage"] = details["coverage"] == 1
            if c.review:
                result = judge(c, t) if judge else None
                if result is None:
                    pending = True
                else:
                    checks["judge"] = result
    failures = [k for k, v in checks.items() if not v]
    return dict(status="fail" if failures else "pending" if pending else "pass",
                checks=checks, failures=failures, pending=pending, **details)


def aggregate(records):
    groups = defaultdict(list)
    for r in records:
        groups[r["case"]].append(r["score"]["status"])
    sizes = {len(g) for g in groups.values()}
    if len(sizes) != 1:
        raise ValueError("Inconsistent k")
    scores = [r["score"] for r in records]
    statuses = [s["status"] for s in scores]
    result = dict(k=sizes.pop(), trials=len(records), passed=statuses.count("pass"),
                  failed=statuses.count("fail"), pending=statuses.count("pending"),
                  first=mean(g[0] == "pass" for g in groups.values()),
                  overall=mean(s == "pass" for s in statuses),
                  pass_at_k=mean("pass" in g for g in groups.values()),
                  pass_power_k=mean(all(s == "pass" for s in g) for g in groups.values()))
    result["checks"] = {k: [sum(s["checks"].get(k, False) for s in scores),
                            sum(k in s["checks"] for s in scores)]
                        for k in sorted(set().union(*(s["checks"] for s in scores)))}
    for metric in ("concept", "relation"):
        rows = [s[metric] for s in scores if metric in s]
        if rows:
            result[metric] = {k: mean(row[k] for row in rows) for k in ("precision", "recall", "f1")}
    return result
