"""Score immutable V37 traces and V38 trials without rewriting the frozen grader."""
import json
from copy import deepcopy

from grader import grade
from studio.candidate_draft import CandidateDraft, compile_draft
from studio.schemas import CandidateGraph


def transcript(t):
    """Collect paired exchanges that actually made it to a later model request."""
    seen = {}
    for call in t["calls"]:
        messages = call["body"]["messages"]
        if call["stage"] == "generate":
            messages = json.loads(messages[1]["content"]).get("tool_research", [])
        functions = {}
        for m in messages:
            if m["role"] == "assistant":
                functions = {a["id"]: a["function"] for a in m.get("tool_calls") or []}
            if m["role"] == "tool" and m["tool_call_id"] in functions:
                fn = functions[m["tool_call_id"]]
                seen[(m["tool_call_id"], fn["name"], fn["arguments"])] = dict(
                    tool=fn["name"], input=json.loads(fn["arguments"]), output=json.loads(m["content"]))
    return list(seen.values())


def candidate(c, text):
    draft = CandidateDraft.model_validate_json(text)
    source = None
    if c.source:
        source = dict(content=c.source, start_offset=0, document_id="fixture", id="one", original_filename="f.txt",
                      document_sha256="fixture", content_sha256="fixture", page_start=None, section_path=None)
    return compile_draft(draft, source)


def score(c, trace, aliases=None, judge=None):
    t = deepcopy(trace)
    if c.intent:
        return grade(c,t,aliases,judge)
    steps = t.get("ledger",[])
    observed = transcript(t)
    # Keep the frozen tool rule but give it only observations from actual messages.
    t["observations"] = observed
    generated = [x for x in t["calls"] if x["stage"] == "generate"]
    selected = [tc for x in t["calls"] for tc in x.get("reply",{}).get("tool_calls") or []]
    executions = [s for s in steps if "/tool/" in s["step_key"] and s["step_key"].split("/")[-1].isdigit()]
    repairs = [s for s in steps if "/repair" in s["step_key"] or s["step_key"].startswith("document.repair/")]
    outcome = t.get("outcome") or ("CANDIDATES" if t.get("operations") else None)
    graph = None
    if generated:
        try:
            text = generated[-1]["reply"]["content"]
            if "outcome" in t:
                result = candidate(c, text)
                if "outcome" not in result:
                    graph = result
                    generated[-1]["reply"]["content"] = json.dumps(graph,ensure_ascii=False)
            else:
                graph = CandidateGraph.model_validate_json(text).model_dump(mode="json")
        except (KeyError, TypeError, ValueError):
            pass
    result = grade(c,t,aliases,judge)
    # Distinguish schema validity from business validation, publication and semantic support.
    result["stages_v38"] = dict(
        tool_selected=len(selected), tool_executed=sum(s["status"]=="SUCCEEDED" for s in executions),
        tool_steps=len(executions), tool_delivered=len(observed),
        unavailable=sum(o["output"] == {"available":False} for o in observed),
        # Each publication persists one automatic Prepare search plus model-selected graph reads.
        tool_persisted=max(0, sum(o["tool"] != "read_document" for o in trace["observations"]) - 1),
        generated=bool(generated), nonempty=bool(graph and any(graph.values())),
        validated=any(s["step_key"]=="validate/candidate" and s["status"]=="SUCCEEDED" for s in steps),
        published=bool(t.get("operations")), outcome=outcome,
        repairs=len(repairs), repairs_succeeded=sum(s["status"]=="SUCCEEDED" for s in repairs),
        evidence_support="PENDING" if c.source else None)
    if outcome and outcome != "CANDIDATES":
        # A well-formed abstention is not proof it was warranted.
        result["checks"] = {k:v for k,v in result["checks"].items()
                            if k in ("completed","delivery","tools","stages","goal","constraint","isolation")}
        result["checks"]["disposition"] = bool(t.get("outcome_message"))
        result["failures"] = [k for k,v in result["checks"].items() if not v]
        result.update(pending=True, status="fail" if result["failures"] else "pending")
    return result
