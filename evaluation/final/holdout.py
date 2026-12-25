"""Run from repository root with backend venv and local model. No remote provider."""
from pathlib import Path
import hashlib, json, os, sys, time, logging
from datetime import datetime,timezone

out = Path(__file__).resolve().parent
root = out.parents[1]
os.chdir(root)
sys.path.insert(0,str(root/"evaluation/retrieval"))
import bench
sys.path.insert(0,str(root/"evaluation/retrieval"))
import ablation as a
from vector_db import isolated

model = Path(os.environ["STUDIO_LOCAL_BGE"])
config = dict(STUDIO_GENERATION_VARIANT="D",STUDIO_CONTEXT_TOKENS="64000",STUDIO_ADMISSION_ENABLED="0",
              STUDIO_EMBEDDING_URL="",STUDIO_MODEL_URL="",STUDIO_AGENT_MAX_OUTPUT_TOKENS="2500")
os.environ.update(config)
def hashfile(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

@bench.scenario
async def evaluate(f):
    run,names = await bench.seed(f)
    build = await a.build(f)
    cases=[]
    for key,q,kind,gold in json.loads(Path("evaluation/retrieval/holdout.json").read_text(encoding="utf8")):
        ms=[]
        for i in range(3):
            start=time.perf_counter()
            nodes=await a.R.search_nodes(f.sessions,run,q,semantic=False)
            result=await a.R.expand_graph(f.sessions,run,q,nodes,None,mode="D")
            ms.append(round(1000*(time.perf_counter()-start),3))
        assert "异图机密" not in str(result)
        rendered=bench.render(run,q,result)
        hits=bench.ranked(result,names)
        score=a.grade(hits[kind],bench.ranked(rendered,names)[kind],gold)
        if not gold:
            score["false_positive"]=int(any(result.values()))
        cases.append(dict(id=key,query=q,kind=kind,gold=gold,ms=ms,all_hits=hits,trace=result,**score))
    report=dict(build=build,cases=cases,metrics=a.summary(cases),freeze=hashfile(out/"freeze.json"))
    with (out/"retrieval.json").open("x",encoding="utf8") as file:
        json.dump(report,file,ensure_ascii=False,default=str,indent=2)
    print(report["metrics"])

if __name__=="__main__":
    logging.disable(logging.INFO)
    out = Path(sys.argv[1])
    out.mkdir(parents=True,exist_ok=False)
    (out/"freeze.json").write_text(json.dumps(dict(config=config,model=a.local_bge.MODEL,
        dataset=hashfile(Path("evaluation/retrieval/holdout.json")),grader=hashfile(Path(a.__file__)),
        weights={p:hashfile(model/p) for p in ("model_quantized.onnx","tokenizer.json")}),indent=2))
    with isolated() as url,bench.pytest.MonkeyPatch.context() as mp:
        mp.setenv("STUDIO_TEST_DATABASE_URL",url)
        evaluate(mp)
