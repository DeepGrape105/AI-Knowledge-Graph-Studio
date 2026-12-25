"""Paired local retrieval experiment. Frozen E.2 first, then a separate challenge set."""
import hashlib
import json
import logging
import math
from pathlib import Path
import statistics
import sys
import time
from uuid import UUID,uuid4

import bench
from ann import timings
from vector_db import isolated
from studio import hybrid, local_bge, semantic_index as index, retrieval as R
from studio.db import execute, rows, one

HERE=Path(__file__).resolve().parent
FROZEN="05fda2d09a26ee0e68c6edecd40b2dea4d59b5ef1d88c667a177df75c7f6c759"


def bm25(corpus, query):
    # Same E.2 query vocabulary. Count literal occurrences, length in characters.
    score={key:0. for key in corpus}
    avg=statistics.mean(map(len,corpus.values()))
    for term in R.keywords(query):
        df=sum(term in text.lower() for text in corpus.values())
        idf=math.log(1+(len(corpus)-df+.5)/(df+.5))
        for key,text in corpus.items():
            tf=text.lower().count(term)
            score[key]+=idf*tf*2.2/(tf+1.2*(.25+.75*len(text)/avg))
    return [key for key in sorted(score,key=score.get,reverse=True) if score[key]>0][:5]


def grade(retrieved,context,gold):
    result={"hits":retrieved,"context":context,"noise":len(set(context)-set(gold))}
    if gold:
        matches=set(retrieved[:5])&set(gold)
        result.update(recall=len(matches)/len(gold),precision=len(matches)/5,
                      mrr=next((1/r for r,key in enumerate(retrieved,1) if key in gold),0),
                      delivered=len(set(context)&set(gold))/len(gold))
    else:
        result["false_positive"]=int(bool(retrieved))
    return result


def summary(records):
    out={}
    for key in ("recall","precision","mrr","delivered","noise","evidence","path","false_positive"):
        data=[x[key] for x in records if key in x]
        if data:
            out[key]=[round(statistics.mean(data),4),len(data)]
    latency=[ms for item in records for ms in item.get("ms",[])]
    return {**out,**(timings(latency) if latency else {})}


async def build(f):
    start=time.perf_counter()
    await index.reconcile(f.sessions,f.graph)
    count=0
    while n:=await index.index_once(f.sessions,f.graph):
        count+=n
    elapsed=time.perf_counter()-start
    async with f.sessions() as db:
        by_kind=await rows(db,"""SELECT kind,state,count(*) AS n,sum(pg_column_size(embedding)) AS bytes
            FROM studio_semantic_index WHERE graph_id=:graph GROUP BY kind,state""",graph=f.graph)
    assert count>0 and all(x["state"]=="ready" for x in by_kind)
    return dict(seconds=elapsed,encoded=count,storage=by_kind)


async def extend(f,run,names,spec):
    async with f.sessions.begin() as db:
        for key,(label,definition) in spec["nodes"].items():
            cid=uuid4()
            await execute(db,"INSERT INTO v1_concept(id,graph_id,label,definition) VALUES(:i,:g,:l,:d)",
                          i=cid,g=f.graph,l=label,d=definition)
            names[str(cid)]=key
    shared=[]
    for key,body in spec["docs"].items():
        doc=await bench.attach(f,body)
        assert await bench.run_once(f.sessions,f.worker)
        async with f.sessions() as db:
            item=await one(db,"""SELECT c.id FROM v1_document_chunk c JOIN studio_attachment a
                ON a.document_id=c.document_id WHERE a.message_id=:m""",m=doc["message_id"])
            names[str(item["id"])]=key
        if key!="private":
            shared.append(doc["message_id"])
    task=await f.submit("脑暴：设备资料",shared_attachment_ids=shared)
    return dict(run,task_id=UUID(task["task_id"]),chat_id=f.chat,revision=1)


async def compare(f,run,names,cases,*,docs=None,baseline=None):
    results={m:[] for m in "ABCD"}
    if docs:
        results["BM25"]=[]
    for key,q,kind,gold,*_ in cases:
        if kind=="count":
            continue
        for mode in "ABCD":
            times=[]
            for _ in range(3):
                start=time.perf_counter()
                pool=mode=="A" and key=="pool"
                seeds=[] if mode=="B" else await R.search_nodes(f.sessions,run,q,semantic=pool)
                vectors=[[1,0]]+[[1,0] if n["label"]=="光伏发电" else [0,1] for n in seeds] if pool else None
                result=await R.expand_graph(f.sessions,run,q,seeds,vectors,mode=mode)
                times.append(round(1000*(time.perf_counter()-start),3))
            assert "蓝鲸" not in str(result) and "异图机密" not in str(result)
            rendered=bench.render(run,q,result)
            def targets(g):
                if kind=="chunks":
                    return [names[str(hit["id"])] for hit in g.get("chunks",[])]
                return bench.ranked(g,names)[kind]
            score=grade(targets(result),targets(rendered),gold)
            if baseline and mode=="A":
                old=baseline[key]
                assert set(old["hits"][kind])==set(score["hits"]),(key,old["hits"],score)
                assert old.get("recall5")==score.get("recall")
            if kind in ("assertions","evidence"):
                score["evidence"]=int(bool(bench.ranked(rendered,names)["evidence"]))
            if kind=="relations":
                edges={(names[str(e["source_concept_id"])],names[str(e["target_concept_id"])],e["label"])
                       for e in result["relations"]}
                score["path"]=int(all(bench.EDGES[k] in edges for k in gold))
            if not gold and not docs:
                score["false_positive"]=int(any(result.values()))
            results[mode].append(dict(id=key,query=q,gold=gold,kind=kind,ms=times,trace=result,**score))
        if docs:
            ranked=bm25({k:v for k,v in docs.items() if k!="private"},q)
            results["BM25"].append(dict(id=key,query=q,gold=gold,**grade(ranked,ranked,gold)))
    return {m:dict(metrics=summary(items),cases=items) for m,items in results.items()}


def main(path):
    assert not path.exists() and local_bge.profile()
    frozen=(HERE/"after.json").read_bytes()
    assert hashlib.sha256(frozen).hexdigest()==FROZEN
    data=json.loads((HERE/"dev.json").read_text(encoding="utf8"))
    baseline=json.loads(frozen)
    assert bench.runner.digest([data,bench.NODES,bench.EDGES,bench.ALIASES,bench.SOURCE])==baseline["data_hash"]
    spec=json.loads((HERE/"semantic-dev.json").read_text(encoding="utf8"))
    logging.disable(logging.INFO)

    @bench.scenario
    async def experiment(f):
        run,names=await bench.seed(f)
        async with f.sessions() as db:
            assert await one(db,"SELECT extversion FROM pg_extension WHERE extname='vector'")
        files=[Path(m.__file__) for m in (R,hybrid,local_bge,index)]+[Path(__file__),HERE/"semantic-dev.json"]
        report=dict(model=local_bge.MODEL,minimum=hybrid.MIN_COSINE,frozen=FROZEN,
                    hashes={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
                    build=await build(f))
        # Embed a real foreign sentinel as well; a missing vector cannot exercise the ACL.
        async with f.sessions() as db:
            sentinel=await one(db,"SELECT graph_id,id FROM v1_concept WHERE label='异图机密'")
        async with f.sessions.begin() as db:
            await execute(db,"""INSERT INTO studio_semantic_index(graph_id,kind,object_id,version,digest,model,state)
                SELECT graph_id,kind,object_id,version,digest,:model,'pending'
                FROM studio_search_source WHERE graph_id=:graph AND object_id=:id""",
                model=local_bge.MODEL,graph=sentinel["graph_id"],id=sentinel["id"])
        assert await index.index_once(f.sessions,sentinel["graph_id"])==1
        vector=await local_bge.query_vector("异图机密")
        async with f.sessions() as db:
            assert sentinel["id"] in (await hybrid.dense(db,sentinel["graph_id"],vector,{}))["concept"]
            assert sentinel["id"] not in (await hybrid.dense(db,f.graph,vector,{}))["concept"]
        report["foreign_vector_excluded"]=True
        report["original"]=await compare(f,run,names,data,baseline={x["id"]:x for x in baseline["cases"]})
        task=await extend(f,run,names,spec)
        report["incremental"]=await build(f)
        report["semantic"]=await compare(f,run,names,spec["queries"])
        report["documents"]=await compare(f,task,names,spec["docQueries"],docs=spec["docs"])
        for group in ["original","semantic","documents"]:
            assert report[group]["B"]["metrics"]["recall"][0]>0
            print(group,{m:v["metrics"]["recall"] for m,v in report[group].items()})
        with path.open("x",encoding="utf8") as out:
            json.dump(report,out,ensure_ascii=False,indent=2,default=str)

    with isolated() as url,bench.pytest.MonkeyPatch.context() as mp:
        for k,v in dict(STUDIO_TEST_DATABASE_URL=url,STUDIO_GENERATION_VARIANT="D",
                        STUDIO_ADMISSION_ENABLED="0",STUDIO_CONTEXT_TOKENS="64000").items():
            mp.setenv(k,v)
        experiment(mp)


if __name__=="__main__":
    main(Path(sys.argv[1]))
