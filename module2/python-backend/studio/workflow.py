import json
import re
from functools import partial
from itertools import count
from typing import Annotated, TypedDict
from uuid import UUID, uuid5

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Send

from .task_context import build_context
from .db import fingerprint
from . import task_scope, live_draft, expansion, patches, relation_quality
from .agent import Agent, encoded
from .brainstorm import empty_topic
from .research_progress import summarize
from .assertions import resolve_targets
from .candidate_publisher import load_observations, observed_assertions
from .candidates import combine, resolve_existing
from .chunk_runtime import ChunkBatch, ChunkFailures, collect_chunks, extract_one, plan_chunks
from .documents import sha256
from .evidence import candidate_citations
from .retrieval import VERSION, embedding_inputs, expand_graph, require_current_graph, search_nodes
from .step_executor import StepFailed, StepInput, StepWaiting


RESEARCH_ROUNDS = 3
PUBLISH = "publish/candidate"
VALIDATE = "validate/candidate"
GENERATE = "generate/model"


def merge_branch_results(left: dict, right: dict) -> dict:
    if any(left[key] != right[key] for key in left.keys() & right.keys()):
        raise ValueError("Conflicting outcomes for the same workflow branch")
    return dict(sorted((left | right).items()))


class WorkflowState(TypedDict, total=False):
    baseline: list[dict]
    context: dict
    chunks: list[dict]
    query: str
    nodes: list[dict]
    vectors: list | None
    lexical_fallback: bool
    batch: ChunkBatch
    chunk_results: Annotated[dict[str, dict], merge_branch_results]
    messages: list[dict]
    tool_calls: list[dict]
    tool_results: Annotated[dict[str, dict], merge_branch_results]
    parts: list
    outcome: dict
    operations: list[dict]
    document_reads: dict[str, str]
    observation_ids: list[str]


class ChunkWork(TypedDict):
    context: dict
    chunk: dict
    identity: StepInput
    legacy: dict | None


class ToolWork(TypedDict):
    key: str
    call: dict


async def block_successors(agent, causes, successors):
    blocked = {}
    for step in successors:
        blocked[step] = causes
        causes = {step: "DEPENDENCY_FAILED"}
    await agent.steps.block(blocked)


def after_prepare(agent, chunks):
    if chunks:
        return ["document/fan-in", VALIDATE, PUBLISH]
    research = [f"research/{index}/model" for index in range(1, RESEARCH_ROUNDS + 1)] if agent.provider.url else []
    return [*research, GENERATE, VALIDATE, PUBLISH]


def offline_candidate(intent: str, instructions: list[str]) -> dict:
    topic = re.sub(r"^(?:新任务|脑暴|探索|文档抽取|提取文档|抽取|new task|extract document)\s*[:：]\s*",
                   "", instructions[0], flags=re.I).strip()
    if not topic:
        raise ValueError("缺少主题或文档正文")
    if intent == "DOCUMENT":
        paragraphs = re.split(r"\n+|(?<=[。！？])\s*", topic)
        excerpts = list(dict.fromkeys(line.strip() for line in paragraphs if line.strip()))[:8]
        concepts = [{"label": f"片段 {index}", "definition": line[:1000]}
                    for index, line in enumerate(excerpts, 1)]
        return {"concepts": concepts, "relations": []}

    concepts = [{"label": topic[:160], "definition": "脑暴主题"}]
    if len(instructions) == 1:
        concepts.extend([{"label": label, "definition": f"围绕「{topic[:120]}」的探索方向"}
                         for label in ("核心概念", "应用场景", "待验证问题")])
    else:
        additions = list(dict.fromkeys(instructions[1:]))[-12:]
        concepts.extend({"label": f"改进 {index} · {item[:150]}", "definition": item[:1000]}
                        for index, item in enumerate(additions, 1))
    assertions = []
    if "断言" in topic or "assertion" in topic.lower():
        assertions.append({"description": f"{topic[:120]}的探索流程",
                           "participants": [{"role": "ACTOR", "mention": concepts[0]["label"], "concept": 0},
                                            {"role": "TARGET", "mention": concepts[1]["label"], "concept": 1}],
                           "relations": [{"source": 0, "target": 1, "predicate": "PRECEDES"}]})
    return {"concepts": concepts, "assertions": assertions, "relations": [
        {"source": 0, "target": index, "label": "探索方向", "category": "RELATED_TO"}
        for index in range(1, len(concepts))
    ]}


async def prepare(_state: WorkflowState, runtime: Runtime[Agent]):
    agent = runtime.context
    await agent.check("retrieving")
    try:
        prior, chunks, parent = await agent.prepare()
    except ValueError as error:
        code = "INVALID_DOCUMENT"
        await block_successors(agent, {"prepare/attachment": code},
                               ["prepare/graph-seed", "prepare/subgraph", "document/fan-in", VALIDATE, PUBLISH])
        raise StepFailed(code) from error
    edit = agent.run.get("edit") or {}
    summary = patches.project(prior, edit.get("labels", []), agent.run.get("prior_revision", 1))
    result = build_context(agent.run, summary, chunks, parent)
    if edit:
        result["baseline"] = prior
        ctx = result["context"]
        ctx["task"]["constraints"] = [{"text": s, "revision": agent.run["revision"]}
                                      for s in edit.get("persistent", [])]
        if edit.get("labels"):
            result["query"] = (" ".join(edit["labels"]) + " " + result["query"])[:1000]
        if prior:
            ctx["incremental"] = True
            ctx["feedback"] = []
            ctx.pop("history_index",None)
    if agent.provider.url and agent.protocol == "D" and len(chunks) > 1:
        result["context"]["multi_chunk"] = True
    return result


async def graph_seed(state: WorkflowState, runtime: Runtime[Agent]):
    agent = runtime.context
    semantic = bool(agent.embedding_profile()[0])
    key = "prepare/graph-seed"
    identity = agent.identity(key, "graph-seed-v2", [VERSION, state["query"], semantic])

    async def read():
        # Keep field order stable for the existing document request fingerprint.
        nodes = await search_nodes(agent.sessions, agent.run, state["query"], semantic=semantic)
        return {"nodes_json": encoded(nodes)}

    try:
        saved = await agent.step(identity, read)
    except StepFailed as error:
        await block_successors(agent, {key: error.code}, ["prepare/subgraph", *after_prepare(agent, state["chunks"])])
        raise
    return {"nodes": json.loads(saved["result"]["nodes_json"])}


async def prepare_embedding(state: WorkflowState, runtime: Runtime[Agent]):
    agent = runtime.context
    if not state["nodes"] or not agent.embedding_profile()[0]:
        return {"vectors": None}
    try:
        vectors = await agent.embed("prepare/subgraph", embedding_inputs(state["query"], state["nodes"]))
    except StepFailed as error:
        if error.code in {"HTTP_408", "HTTP_429", "TIMEOUT", "NETWORK_ERROR"} or error.code.startswith("HTTP_5"):
            await agent.check("retrieving", embedding_fallback=error.code)
            return {"vectors": None, "lexical_fallback": True}
        await block_successors(agent, {"prepare/subgraph/embedding": error.code},
                               ["prepare/subgraph", *after_prepare(agent, state["chunks"])])
        raise
    return {"vectors": vectors}


async def retrieve_graph(state: WorkflowState, runtime: Runtime[Agent]):
    agent = runtime.context

    async def lookup():
        nodes = state["nodes"]
        if state.get("lexical_fallback"):
            nodes = await search_nodes(agent.sessions, agent.run, state["query"], semantic=False)
        return await expand_graph(agent.sessions, agent.run, state["query"], nodes, state["vectors"])

    try:
        result = await agent.observe("prepare/subgraph", "search_graph", {"query": state["query"]},
                                     document_query=bool(state["chunks"]), lookup=lookup,
                                     fallback=state.get("lexical_fallback", False))
    except StepFailed as error:
        await block_successors(agent, {"prepare/subgraph": error.code}, after_prepare(agent, state["chunks"]))
        raise
    agent.has_documents = "chunks" in result
    context = {**state["context"], "subgraph": result}
    anchor = None
    edit = agent.run.get("edit") or {}
    if not state["chunks"] and edit.get("network_neighbors"):
        contract = task_scope.contract(context,False)
        if contract["kind"]=="open" and contract["source"]=="proposal" and not contract["counts"]:
            context["network_neighbors"] = edit["network_neighbors"]
    if edit.get("strategy") == "expand" and not state["chunks"]:
        if edit.get("network_focus"):
            ref = edit["references"][0]
            if ref["kind"]=="formal":
                # Use the server-resolved identity even when lexical retrieval returned homonyms.
                result = dict(result, concepts=[dict(id=ref["id"],label=ref["label"],
                    definition=ref["definition"],identity="unique",can_cite=False),
                    *(n for n in result.get("concepts",[]) if n["label"]!=ref["label"])])
                context["subgraph"] = result
        if edit.get("network_focus") and edit["references"][0]["kind"]=="network":
            ref = edit["references"][0]
            anchor = dict(label=ref["label"], definition=ref["definition"], origin="candidate",
                          known_labels=[ref["label"]],links=[],additional=[])
        else:
            anchor = expansion.focus(context, state.get("baseline", []), task_scope.contract(context, False), edit)
        if anchor:
            anchor["known_labels"] = list(dict.fromkeys([*anchor["known_labels"],
                *(n["label"] for n in context.get("network_neighbors",[]))]))
            context["expand_node"] = anchor
            # The planner persisted only durable clauses, never infer constraints from old goals here.
            context["instructions"] = context["instructions"][-1:]
            context["prior_candidate"] = []
            context["feedback"] = []
            context.pop("history_index", None)
    if live_draft.enabled():
        await agent.check("retrieved", matches=len(result.get("concepts", [])),
                          sources=len(result.get("chunks", [])),
                          candidates=sum(o["kind"].endswith("CONCEPT") for o in
                                         state.get("baseline", state["context"].get("prior_candidate", []))),
                          focus_label=anchor["label"] if anchor else None,
                          focus_origin=anchor["origin"] if anchor else None)
    return {"context": context, "observation_ids": [str(id_) for id_ in agent.observations]}


async def chunk_plan(state: WorkflowState, runtime: Runtime[Agent]):
    agent = runtime.context
    await agent.check("generating")
    batch = await plan_chunks(agent, state["context"], state["chunks"])
    await agent.check("extracting", chunk=sum(item.get("status") == "SUCCEEDED" for item in batch.saved.values()),
                      total=len(batch.entries))
    return {"batch": batch}


def dispatch_chunks(state: WorkflowState):
    batch = state["batch"]
    return [Send("document_chunk", {"context": state["context"], "chunk": chunk, "identity": identity,
                                     "legacy": batch.legacy.get(chunk["id"])})
            for chunk, identity in batch.pending] or "chunk_join"


async def document_chunk(work: ChunkWork, runtime: Runtime[Agent]):
    agent = runtime.context
    identity = work["identity"]
    async with agent.branch_limit:
        result = await extract_one(agent.steps, agent, work["context"], work["chunk"], identity, work["legacy"])
    return {"chunk_results": {identity.key: result}}


async def chunk_join(state: WorkflowState, runtime: Runtime[Agent]):
    agent = runtime.context
    try:
        parts = await collect_chunks(agent, state["batch"], state.get("chunk_results", {}))
    except ChunkFailures as error:
        await block_successors(agent, error.causes, ["document/fan-in", VALIDATE, PUBLISH])
        raise StepFailed("DOCUMENT_CHUNKS_FAILED") from error
    # A clarification affects the whole extraction. Irrelevant chunks can coexist with valid ones.
    outcomes = [item for item, _ in parts if "outcome" in item]
    candidates = [(item, source) for item, source in parts if "outcome" not in item
                  and (item["concepts"] or item.get("assertions"))]
    clarification = next((x for x in outcomes if x["outcome"] == "NEED_CLARIFICATION"), None)
    if clarification or (outcomes and not candidates):
        result = clarification or next((x for x in outcomes if x["outcome"] == "INSUFFICIENT_EVIDENCE"), outcomes[0])
        return {"parts": [], "outcome": result}
    return {"parts": candidates}


async def start_research(state: WorkflowState, runtime: Runtime[Agent]):
    agent = runtime.context
    edit = agent.run.get("edit") or {}
    if edit.get("strategy") in ("define","delete") or edit.get("research")=="local":
        return {"messages": []}
    if edit.get("research") == "required" and agent.provider.url:
        return {"messages": await agent.research(state["context"])}
    if state["context"].get("expand_node") and not agent.has_documents:
        return {"messages": []}
    if agent.provider.url and empty_topic(agent.run, state["context"], agent.has_documents):
        return {"messages": []}
    return {"messages": await agent.research(state["context"]) if agent.provider.url else []}


def after_research(round_no):
    return [*[f"research/{index}/model" for index in range(round_no + 1, RESEARCH_ROUNDS + 1)],
            GENERATE, VALIDATE, PUBLISH]


async def research_plan(state: WorkflowState, runtime: Runtime[Agent], *, round_no):
    agent = runtime.context
    await agent.check("researching", research_round=round_no)
    try:
        calls = await agent.plan_research(round_no, state["messages"])
    except StepFailed as error:
        await agent.check("researching", research_round=round_no, research_stop=error.code)
        await block_successors(agent, {f"research/{round_no}/model": error.code}, after_research(round_no))
        raise
    if not calls:
        await agent.check("researching", research_round=round_no, research_stop="NO_NEW_CALLS")
    return {"tool_calls": [{"id": call["id"], "type": "function", "function": call["function"]} for call in calls]}


def tool_key(round_no, index):
    return f"research/{round_no}/tool/{index}"


def dispatch_tools(state: WorkflowState, *, round_no):
    return [Send(f"research_tool_{round_no}", {"key": tool_key(round_no, index), "call": call})
            for index, call in enumerate(state["tool_calls"], 1)] or "generate"


async def research_tool(work: ToolWork, runtime: Runtime[Agent]):
    key = work["key"]
    try:
        async with runtime.context.branch_limit:
            outcome = {"observation": await runtime.context.research_tool(key, work["call"])}
    except StepWaiting as waiting:
        outcome = {"waiting_until": waiting.available_at}
    except StepFailed as error:
        outcome = {"error": error.code}
    return {"tool_results": {key: outcome}}


async def join_tools(state: WorkflowState, runtime: Runtime[Agent], *, round_no):
    agent = runtime.context
    calls = state["tool_calls"]
    tools = [(tool_key(round_no, index), call) for index, call in enumerate(calls, 1)]
    outcomes = {key: state["tool_results"][key] for key, _ in tools}
    progress = dict(research_round=round_no, tools_total=len(tools),
                    tools_done=sum("observation" in outcome for outcome in outcomes.values()))
    if any(outcome.get("error") == "STALE_GRAPH" for outcome in outcomes.values()):
        raise StepFailed("STALE_GRAPH")
    waiting = [outcome["waiting_until"] for outcome in outcomes.values() if "waiting_until" in outcome]
    if waiting:
        await agent.check("researching", **progress)
        raise StepWaiting(min(waiting) if all(waiting) else None)
    failures = {key: outcome["error"] for key, outcome in outcomes.items() if "error" in outcome}
    if failures:
        await agent.check("researching", **progress,
                          research_stop="SOURCE_CHANGED" if "SOURCE_CHANGED" in failures.values() else "TOOL_FAILED")
        await block_successors(agent, failures, after_research(round_no))
        raise StepFailed("RESEARCH_REQUIRED_TOOL_FAILED")
    agent.observations = [UUID(id_) for id_ in state["observation_ids"]]
    messages = [*state["messages"], {"role": "assistant", "content": None, "tool_calls": calls}]
    for key, call in tools:
        result = agent.accept_observation(outcomes[key]["observation"])
        messages.append({"role": "tool", "tool_call_id": call["id"], "content": encoded(result)})
    delta = summarize(messages)
    if agent.research_trimmed:
        delta.update(shadow_stop=False, warning="PROMPT_TRIMMED")
    await agent.check("researching", **progress, research_delta=delta,
                      research_stop="ROUND_LIMIT" if round_no == RESEARCH_ROUNDS else None)
    return {"messages": messages, "observation_ids": [str(id_) for id_ in agent.observations]}


async def generate(state: WorkflowState, runtime: Runtime[Agent]):
    agent = runtime.context
    await agent.check("generating")
    try:
        if (agent.run.get("edit") or {}).get("strategy") in ("define","delete"):
            return {"parts": []}
        result = await agent.generate_candidate(state["context"], state["messages"][2:])
        return {"parts": [], "outcome": result} if "outcome" in result else {"parts": [(result, None)]}
    except StepFailed as error:
        await block_successors(agent, {GENERATE: error.code}, [VALIDATE, PUBLISH])
        raise


async def validate(state: WorkflowState, runtime: Runtime[Agent]):
    agent = runtime.context
    agent.observations = [UUID(id_) for id_ in state["observation_ids"]]
    run = agent.run
    await agent.check("validating")
    parts = [[result, validation_source(source[0]) if source else None] for result, source in state["parts"]]
    edit = run.get("edit") or {}
    baseline = state.get("baseline", []) if not state.get("outcome") else []
    if baseline:
        parts.append({"baseline_hash": fingerprint(baseline), "edit": edit})
    identity = agent.identity(VALIDATE, "candidate-validation-v4",
                              [run["revision"], agent.observations, state.get("outcome"), parts])

    async def build():
        sequence = count()
        # Diagnostic fields remain in the step ledger, never in the formal graph.
        graphs = [({k: v for k, v in value.items() if k not in ("_checks", "_quarantined")}, source)
                  for value, source in state["parts"]]
        operations = combine(graphs, new_id=lambda: uuid5(run["task_id"], f"{identity.input_hash}/{next(sequence)}"))
        async with agent.sessions() as db:
            await require_current_graph(db, run)
            observations = await load_observations(db, run, agent.observations)
            if edit.get("network_focus") and edit["references"][0]["kind"]=="formal":
                ref = edit["references"][0]
                for op in operations:
                    if op["kind"]=="CREATE_CONCEPT" and op["label"]==ref["label"]:
                        op["requested_entity_id"] = ref["id"]
            await resolve_existing(db, run["graph_id"], operations)
            relation_quality.annotate(operations)
            if operations and agent.provider.url and agent.protocol == "D":
                task_scope.check_batch(operations, task_scope.contract(state["context"], bool(state["chunks"])))
            await resolve_targets(db, run["graph_id"], operations, observed_assertions(observations))
        if baseline:
            if edit.get("strategy") in ("define","delete"):
                operations = patches.edit_snapshot(baseline, edit)
            else:
                try:
                    operations = patches.merge(baseline, operations)
                except ValueError as error:
                    raise StepFailed("INVALID_DRAFT") from error
        try:
            relation_quality.validate_hierarchy(operations,baseline)
        except ValueError as error:
            raise StepFailed("INVALID_DRAFT") from error
        for citation in candidate_citations(operations):
            # Evidence is rebound to a freshly verified observation for this revision.
            citation["observation_id"] = None
            citation["quote_sha256"] = sha256(citation.pop("quote").encode())
        return {"operations": operations,
                "document_reads": {str(source[0]["id"]): source[0]["content_sha256"]
                                   for _, source in state["parts"] if source} | patches.document_reads(operations)}

    try:
        return (await agent.step(identity, build))["result"]
    except StepFailed as error:
        await block_successors(agent, {VALIDATE: error.code}, [PUBLISH])
        raise


def validation_source(chunk):
    return {**{key: value for key, value in chunk.items() if key != "content"},
            "content_sha256": sha256(chunk["content"].encode())}


builder = StateGraph(WorkflowState, context_schema=Agent)
builder.add_node("prepare", prepare)
builder.add_node("graph_seed", graph_seed)
builder.add_node("prepare_embedding", prepare_embedding)
builder.add_node("retrieve_graph", retrieve_graph)
builder.add_node("chunk_plan", chunk_plan)
builder.add_node("document_chunk", document_chunk)
builder.add_node("chunk_join", chunk_join)
builder.add_node("start_research", start_research)
builder.add_node("generate", generate)
builder.add_node("validate", validate)
builder.add_edge(START, "prepare")
builder.add_edge("prepare", "graph_seed")
builder.add_edge("graph_seed", "prepare_embedding")
builder.add_edge("prepare_embedding", "retrieve_graph")
builder.add_conditional_edges("retrieve_graph", lambda state: "chunk_plan" if state["chunks"] else "start_research",
                              ["chunk_plan", "start_research"])
builder.add_conditional_edges("chunk_plan", dispatch_chunks, ["document_chunk", "chunk_join"])
builder.add_edge("document_chunk", "chunk_join")
builder.add_edge("chunk_join", "validate")
builder.add_conditional_edges("start_research", lambda state: "research_plan_1" if state["messages"] else "generate",
                              ["research_plan_1", "generate"])
for round_no in range(1, RESEARCH_ROUNDS + 1):
    plan_name, tool_name, join_name = (f"research_{stage}_{round_no}" for stage in ("plan", "tool", "join"))
    builder.add_node(plan_name, partial(research_plan, round_no=round_no))
    builder.add_node(tool_name, research_tool)
    builder.add_node(join_name, partial(join_tools, round_no=round_no))
    builder.add_conditional_edges(plan_name, partial(dispatch_tools, round_no=round_no), [tool_name, "generate"])
    builder.add_edge(tool_name, join_name)
    builder.add_edge(join_name, f"research_plan_{round_no + 1}" if round_no < RESEARCH_ROUNDS else "generate")
builder.add_edge("generate", "validate")
builder.add_edge("validate", END)
workflow = builder.compile()
