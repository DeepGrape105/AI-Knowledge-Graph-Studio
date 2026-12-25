"""Isolated exact vs HNSW microbenchmark. All inputs are locally embedded."""
import asyncio
import json
import math
import os
from pathlib import Path
import statistics
import time

import asyncpg
import bench
from studio import local_bge
from vector_db import isolated


def timings(values):
    return dict(p50=round(statistics.median(values),3),p95=round(sorted(values)[math.ceil(.95*len(values))-1],3))


async def measure(url):
    conn=await asyncpg.connect(url.replace("+asyncpg",""))
    try:
        await conn.execute("""CREATE EXTENSION vector;
          CREATE TABLE docs(id int PRIMARY KEY,embedding real[]);
          SET maintenance_work_mem='96MB'; SET max_parallel_maintenance_workers=0""")
        categories="储能 水泵 机床 风电 海运 供热 冷库 光伏 电池 地铁 航空 医疗 配电 矿山 农业 消防".split()
        properties="过载保护 日常维护 电源故障 远程监控 振动异常 设备更新 安装位置 温度变化".split()
        data=[f"{c}系统{j}号站的{p}记录" for c in categories for p in properties for j in range(32)]
        start=time.perf_counter()
        for i in range(0,len(data),128):
            batch=local_bge.encode(data[i:i+128])
            await conn.copy_records_to_table("docs",records=[(i+j,v) for j,v in enumerate(batch)])
        load=time.perf_counter()-start
        queries=[f"{c} {p} {j+3}号站" for c in categories for j,p in enumerate(properties[:4])]
        vectors=local_bge.encode(queries)
        sql="SELECT id FROM docs ORDER BY embedding::vector(512) <=> ($1::real[])::vector(512) LIMIT 10"
        await conn.execute("ANALYZE docs")
        async def run():
            plan=await conn.fetch("EXPLAIN (ANALYZE,BUFFERS) "+sql,vectors[0])
            latency=[]
            ranks=[]
            for v in vectors:
                t=time.perf_counter()
                ranks.append([row["id"] for row in await conn.fetch(sql,v)])
                latency.append((time.perf_counter()-t)*1000)
            return dict(plan=[x[0] for x in plan],ranks=ranks,ms=latency,**timings(latency))
        exact=await run()
        start=time.perf_counter()
        await conn.execute("CREATE INDEX approx ON docs USING hnsw ((embedding::vector(512)) vector_cosine_ops)")
        build=time.perf_counter()-start
        approx=await run()
        assert "Index Scan using approx" in str(approx["plan"])
        sizes=await conn.fetchrow("SELECT pg_total_relation_size('docs') AS total,pg_relation_size('approx') AS hnsw")
        recall=statistics.mean(len(set(a)&set(b))/10 for a,b in zip(exact["ranks"],approx["ranks"],strict=True))
        return dict(n=len(data),queries=queries,sql=sql,exact=exact,hnsw=approx,recall10=recall,
                    seconds=dict(load=load,build=build),bytes=dict(sizes),model=local_bge.MODEL,
                    version=await conn.fetchval("SELECT extversion FROM pg_extension WHERE extname='vector'"))
    finally:
        await conn.close()


if __name__=="__main__":
    import sys
    output=Path(sys.argv[1])
    assert not output.exists() and local_bge.profile()
    with isolated() as url:
        report=asyncio.run(measure(url))
    print(report["recall10"],report["seconds"],report["bytes"],[(v,report[v]["p50"],report[v]["p95"]) for v in ("exact","hnsw")])
    with output.open("x",encoding="utf8") as out:
        json.dump(report,out,ensure_ascii=False,indent=2)
