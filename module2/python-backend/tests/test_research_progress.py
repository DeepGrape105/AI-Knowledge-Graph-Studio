import copy
import json

from studio.research_progress import Coverage, analyze, summarize
from studio.db import one
from studio.worker import run_once
from test_draft_outcomes import Script, READY
from test_materials import REQUEST,TEXT,ANSWER
from test_runtime_diagnostics import report
from test_step_execution import attach
from test_studio import scenario


def fn(name,**args):
    return dict(name=name, arguments=json.dumps(args))


def test_coverage():
    c = Coverage()
    obj = dict(id="a",entity_version=1,participants=[dict(id="p",role="ACTOR",conceptId="x")],
               relations=[dict(id="i",source="p",target="q")],evidence=[dict(id="e",relationType="SUPPORT")])
    data = dict(assertions=[obj],concepts=[dict(id="x",entity_version=1,identity="related")],
                relations=[dict(id="r",source_concept_id="x",target_concept_id="y")])
    c.graph(data)
    search = fn("search_graph",query="x")
    data["concepts"][0].update(score=5,channel="lexical")
    assert c.tool(search,data)["status"]=="REPEAT"
    obj["participants"][0]["role"]="TARGET"
    obj["relations"][0]["target"]="z"
    obj["evidence"][0]["relationType"]="CONTRADICTION"
    data["relations"][0]["target_concept_id"]="z"
    data["concepts"][0].update(identity="unique",matched="x")
    assert c.tool(search,data)["delta"]==dict(roles=1,edges=1,bindings=1,relations=1,identity=1)
    data["concepts"][0]["entity_version"]=2
    assert c.tool(search,data)["delta"]["concepts"]==1
    assert c.tool(search,{})["status"]=="EMPTY"
    assert c.tool(fn("read_task_context"),{"available":False})["warning"]=="RESOURCE_UNAVAILABLE"


def test_partial_windows_and_versions():
    c = Coverage()
    chunk = dict(id="chunk",document_id="d",document_sha256="v1",content_sha256="h",preview="abcdefgh")
    c.graph(dict(chunks=[chunk]))
    read = fn("read_document",chunk_id="chunk")
    assert c.tool(read,[chunk])["status"]=="REPEAT"
    assert c.tool(read,[dict(chunk,offset=5,preview="fghij")])["delta"]["characters"]==2
    assert c.tool(read,[dict(chunk,offset=1,preview="bcdefghi")])["status"]=="REPEAT"
    assert c.tool(read,[dict(chunk,document_sha256="v2")])["delta"]["characters"]==8
    assert c.tool(fn("graph_neighbors",concept_ids=["chunk"]),[])["warning"]=="EXPECTED_CONCEPT_GOT_CHUNK"


def test_shadow_only_and_replay():
    seed = dict(concepts=[dict(id="x",identity="unique",definition="test")])
    context = dict(scope=dict(kind="node",source="graph",copy_definition=True,counts=dict(concepts=1)),subgraph=seed)
    transcript = []
    for i in range(2):
        transcript.extend([dict(role="assistant",tool_calls=[dict(id=str(i),function=fn("search_graph",query=str(i)))]),
                           dict(role="tool",tool_call_id=str(i),content=json.dumps(seed))])
    before = copy.deepcopy(transcript)
    assert not analyze(context,transcript[:2])["shadow_stop"]
    result = analyze(context,transcript)
    assert result["shadow_stop"] and result==summarize([{},dict(content=json.dumps(context)),*transcript])
    assert transcript==before
    context["scope"]["source"]="shared"
    assert not analyze(context,transcript)["shadow_stop"]


@scenario
async def test_diagnostics_shadow_preserves_calls(f):
    source = await attach(f,TEXT)
    assert await run_once(f.sessions,f.worker)
    async with f.sessions() as db:
        row = await one(db,"""SELECT c.id FROM v1_document_chunk c JOIN studio_attachment a
            ON a.document_id=c.document_id WHERE a.message_id=:m""",m=source["message_id"])
    task = await f.submit(REQUEST,shared_attachment_ids=[source["message_id"]])
    chunk = str(row["id"])
    def call(i,function):
        return dict(tool_calls=[dict(id=str(i),type="function",function=function)])
    with Script(call(1,fn("graph_neighbors",concept_ids=[chunk])),
                call(2,fn("read_document",chunk_id=chunk,offset=0)),READY,ANSWER) as script:
        assert await run_once(f.sessions,f.worker)
    assert len(script.bodies)==4
    assert script.bodies[1]["messages"][-1]["content"]=="[]"
    assert TEXT in script.bodies[2]["messages"][-1]["content"]
    timeline = (await report(f,task))["timeline"]
    first, second = [e["research_delta"] for e in timeline if e.get("research_delta")]
    assert first["tools"][0]["warning"]=="EXPECTED_CONCEPT_GOT_CHUNK"
    assert second["tools"][0]["status"]=="REPEAT"
    assert any(e.get("research_stop")=="NO_NEW_CALLS" for e in timeline)
    assert TEXT not in str(timeline)
