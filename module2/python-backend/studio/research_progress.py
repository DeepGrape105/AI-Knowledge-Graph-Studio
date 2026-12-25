"""Shadow-only comparison of Prepare and hydrated Research observations, in call order."""
import json
from collections import Counter, defaultdict


def canonical(value):
    return json.dumps(value, sort_keys=True, default=str, ensure_ascii=False)


class Coverage:
    def __init__(self):
        self.facts = set()
        self.chunks = set()
        self.nodes = set()
        self.spans = defaultdict(list)
        self.delta = Counter()

    def add(self, kind, value):
        key = kind, canonical(value)
        if key not in self.facts:
            self.facts.add(key)
            self.delta[kind] += 1

    def window(self, item):
        self.chunks.add(str(item["id"]))
        key = tuple(str(item.get(k)) for k in ("scope","document_id","document_sha256","id","content_sha256"))
        start = item.get("offset",0)
        end = start + len(item.get("preview",""))
        if end == start:
            self.delta["unverified"] += 1
            return
        spans = self.spans[key]
        extra = end-start-sum(max(0,min(b,end)-max(a,start)) for a,b in spans)
        if extra:
            self.delta["characters"] += extra
            self.delta["windows"] += 1
            merged = []
            for a,b in sorted([*spans,(start,end)]):
                if merged and a <= merged[-1][1]:
                    merged[-1] = merged[-1][0],max(merged[-1][1],b)
                else:
                    merged.append((a,b))
            self.spans[key] = merged

    def graph(self, data):
        for group in ("concepts","relations","assertions","evidence"):
            for obj in data.get(group,[]):
                core = {k:v for k,v in obj.items() if k not in (
                    "channel","score","reason","ranks","rrf","matched","identity","disambiguation",
                    "participants","relations","evidence","assertion_ids")}
                if group=="concepts":
                    self.nodes.add(str(obj["id"]))
                    if obj.get("identity") in ("unique","ambiguous") or obj.get("disambiguation"):
                        self.add("identity",[obj["id"],obj.get("entity_version"),obj.get("identity"),
                                             obj.get("matched"),obj.get("disambiguation")])
                if group=="evidence":
                    for target in obj.get("assertion_ids") or []:
                        self.add("bindings",[obj["id"],target])
                self.add(group,core)
                if group=="assertions":
                    for name,kind in (("participants","roles"),("relations","edges"),("evidence","bindings")):
                        for member in obj.get(name,[]):
                            self.add(kind,[obj["id"],obj.get("entity_version"),member])
        for item in data.get("chunks",[]):
            self.window(item)

    def tool(self, fn, result):
        args = json.loads(fn["arguments"])
        name = fn["name"]
        self.delta.clear()
        warning = None
        if name=="read_task_context":
            if result.get("available",True):
                self.add("history",[args,result])
            else:
                warning = "RESOURCE_UNAVAILABLE"
        elif name=="graph_neighbors":
            if any(str(i) in self.chunks and str(i) not in self.nodes for i in args["concept_ids"]):
                warning = "EXPECTED_CONCEPT_GOT_CHUNK"
            self.graph({"relations":result})
        elif name=="read_document":
            if str(args["chunk_id"]) in self.nodes and str(args["chunk_id"]) not in self.chunks:
                warning = "EXPECTED_CHUNK_GOT_CONCEPT"
            elif not result:
                warning = "WINDOW_UNAVAILABLE"
            self.graph({"chunks":result})
        elif name=="search_graph":
            self.graph(result)
        else:
            warning = "UNKNOWN_TOOL"
        empty = not (any(result.values()) if isinstance(result,dict) else result)
        status = "EMPTY" if empty else "REPEAT"
        if self.delta:
            status = "NEW"
        if self.delta["unverified"]:
            status = "UNVERIFIED"
        return dict(tool=name, status=status, warning=warning, delta=dict(self.delta))


def analyze(context, transcript):
    coverage = Coverage()
    seed = context.get("subgraph") or {}
    coverage.graph(seed)
    scope = context.get("scope") or {}
    # A model's own query can add evidence of identity, never explicit user authority.
    nodes = seed.get("concepts",[])
    narrow = (scope.get("source")=="graph" and scope.get("kind")=="node"
              and scope.get("copy_definition") and scope.get("counts",{}).get("concepts")==1
              and len(nodes)==1 and nodes[0].get("identity")=="unique" and nodes[0].get("definition")
              and len(nodes[0]["definition"])<420 and not context.get("omitted")
              and not any(seed.get(k) for k in ("chunks","assertions","evidence")))
    rounds = []
    for message in transcript:
        if message["role"]=="assistant":
            calls = {c["id"]:c["function"] for c in message["tool_calls"]}
            rounds.append([])
        elif message["role"]=="tool":
            rounds[-1].append(coverage.tool(calls[message["tool_call_id"]], json.loads(message["content"])))
    def redundant(batch):
        return bool(batch) and all(t["status"]=="REPEAT" and not t["warning"]
                                   and t["tool"] in ("graph_neighbors","search_graph") for t in batch)
    return dict(tools=rounds[-1], shadow_stop=bool(narrow and len(rounds)==2 and all(map(redundant,rounds))))


def summarize(messages):
    try:
        return analyze(json.loads(messages[1]["content"]),messages[2:])
    except (ValueError, IndexError, KeyError, TypeError, AttributeError):
        # Unknown historic shapes must not block the workflow or leak raw input.
        return dict(tools=[], shadow_stop=False, warning="UNMEASURED")
