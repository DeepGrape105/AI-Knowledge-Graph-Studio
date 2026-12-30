import asyncio
from pathlib import Path
from uuid import uuid4
from studio.api import app

ROOT = Path(__file__).resolve().parents[1]

async def replay_review(js, wait, fill, click):
    import json
    from uuid import UUID
    from studio.db import execute, one
    from studio.snapshots import review_snapshot_v2
    records=json.loads((ROOT/"evaluation/private/review-continuity.json").read_text(encoding="utf-8-sig"))
    active=next(r for r in records if r["decisions"])
    await fill("#v1-graph-title","保存连续性")
    await click("创建空图谱")
    await wait("q('.kn-chat-toggle') && q('.v1-save-status')?.textContent==='已保存'")
    graph=UUID(await js("read('/api/graph/v1').then(a=>a[0].id)"))
    chat=uuid4()
    async with app.state.sessions.begin() as db:
        await execute(db,"""INSERT INTO studio_chat(id,graph_id,owner_user_id,title)
            SELECT :c,id,owner_user_id,'回放' FROM v1_graph WHERE id=:g""",c=chat,g=graph)
        for record in records:
            t,m,c=uuid4(),uuid4(),uuid4()
            n,ops,base=record["revision"],record["operations"],record["base"]
            if record is active:
                candidate=c
            await execute(db,"""INSERT INTO studio_agent_task(id,chat_id,intent,status,revision,created_at)
                VALUES(:t,:c,'BRAINSTORM','REVIEW',:n,clock_timestamp())""",t=t,c=chat,n=n)
            await execute(db,"""INSERT INTO studio_chat_message(id,chat_id,role,content,intent,response,created_at)
                VALUES(:m,:c,'user',:label,'BRAINSTORM',:r,clock_timestamp())""",m=m,c=chat,label=ops[0]["label"],
                r={"task_id":str(t),"revision":n},json_fields=("r",))
            for i in sorted({1,n}):
                await execute(db,"""INSERT INTO studio_task_revision(task_id,number,message_id,instructions,base_knowledge_revision,mode)
                    VALUES(:t,:i,:m,:a,:b,'START')""",t=t,i=i,m=m,a=[ops[0]["label"]],b=base,json_fields=("a",))
            await execute(db,"""INSERT INTO studio_change_set(id,task_id,revision,base_knowledge_revision,operations,
                snapshot_hash,status,snapshot_version) VALUES(:c,:t,:n,:b,:o,:h,'PENDING',2)""",c=c,t=t,n=n,b=base,
                o=ops,h=review_snapshot_v2(graph,t,n,base,ops),json_fields=("o",))
    await js("q('.kn-chat-toggle').click()")
    coords="Object.fromEntries([...document.querySelectorAll('.ai-map .react-flow__node')].map(n=>[n.dataset.id,n.style.transform]))"
    counts="[...document.querySelectorAll('.ai-map .react-flow__edge-path')].length"
    await wait("document.querySelectorAll('.ai-map .react-flow__node').length===12 && "+counts+"===16")
    geometry = '''(()=>({
      viewport:q('.ai-map .react-flow__viewport').style.transform,
      edges:[...document.querySelectorAll('.ai-map .react-flow__edge')].map(e=>[e.dataset.testid,e.querySelector('path.react-flow__edge-path')?.getAttribute('d'),e.textContent]).sort(),
      sizes:[...document.querySelectorAll('.ai-map .react-flow__node')].map(n=>[n.dataset.id,n.offsetWidth,n.offsetHeight]).sort()
    }))()'''
    def compare(reference, result):
        import re
        for key in ('viewport','sizes'):
            assert reference[key]==result[key],(key,reference[key],result[key])
        max_delta=0
        for (rid, d, name),(new_id, path, label) in zip(reference['edges'],result['edges'],strict=True):
            assert (rid,name)==(new_id,label)
            coords_pattern=r'-?[0-9]+(?:[.][0-9]+)?(?:e[+-]?[0-9]+)?'
            assert re.sub(coords_pattern,'',d)==re.sub(coords_pattern,'',path)
            delta=max(abs(float(a)-float(b)) for a,b in zip(re.findall(coords_pattern,d),re.findall(coords_pattern,path),strict=True))
            max_delta=max(max_delta,delta)
            assert delta<.001,(name,d,path)
        print('max SVG deviation',max_delta,flush=True)
    async def settled():
        await js("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true)))))")
        return await js(geometry)
    before=await js(coords)
    original=await settled()
    if await js("q('.ai-review-link')?.offsetWidth>0"):
        await click("查看候选审核")
    await click("全部批准")
    await wait("q('.review-summary')?.textContent.includes('将应用 23 项') && "+counts+"===14")
    assert await js(coords)==before
    await js("window.samples=[]; window.observeMap=()=>{samples.push("+coords+");window.nextSample=requestAnimationFrame(observeMap)};observeMap()")
    await click("应用审核结果")
    await wait("has('旧版候选') && !q('.studio-review') && document.querySelectorAll('.ai-map .studio-candidate').length===2 && "+counts+"===16")
    async with app.state.sessions.begin() as db:
        receipt=await one(db,'SELECT decisions,result_knowledge_revision FROM studio_finalize_receipt WHERE change_set_id=:c',c=candidate)
        assert receipt["decisions"]==active["decisions"] and receipt["result_knowledge_revision"]==1
    path='/api/graph/v1/'+str(graph)
    g=await js("read('"+path+"')")
    assert {o["id"] for o in g["concepts"]+g["relations"]}=={k for k,v in active["decisions"].items() if v=='APPROVED'}
    await settled()
    samples=await js("cancelAnimationFrame(nextSample);samples")
    print("frames",len(samples),"changed",[(i,len(s)) for i,s in enumerate(samples) if s!=before],flush=True)
    after=await js(coords)
    saved=await settled()
    print("viewport and dimensions", saved["viewport"], len(saved["sizes"]),flush=True)
    compare(original,saved)
    await js("q('.ai-graph header').querySelector('button').click()")
    await wait(counts+"===14")
    await js("q('.ai-graph header').querySelector('button').click()")
    await wait(counts+"===16")
    assert before==after,(before,after)
    helpers=await js("'window.q='+q.toString()+';window.has='+has.toString()")
    await js("Object.keys(sessionStorage).filter(k=>k.includes('review-viewport-')).forEach(k=>sessionStorage.removeItem(k));Object.keys(localStorage).filter(k=>k.includes('v1-preview-layout-')).forEach(k=>localStorage.removeItem(k));location.reload()")
    await asyncio.sleep(.5)
    await wait("document.readyState==='complete' && performance.getEntriesByType('navigation')[0].type==='reload'")
    await js(helpers)
    await wait("q('.kn-chat-toggle') || q('.v1-graph-list button')")
    await js("if(!q('.kn-chat-toggle'))q('.v1-graph-list button').click()")
    await wait("q('.kn-chat-toggle') && document.querySelectorAll('.react-flow__node').length===12")
    await js("q('.kn-chat-toggle').click()")
    await wait("document.querySelectorAll('.ai-map .react-flow__node').length===12 && "+counts+"===16")
    await wait("has('旧版候选') && document.querySelectorAll('.ai-map .react-flow__node').length===12 && "+counts+"===16")
    reloaded=await js(coords)
    assert before==reloaded,(before,reloaded)
    restored=await settled()
    compare(original,restored)
    await js("q('.topic-link').click()")
    await wait("q('.review-panel[data-stale=true]') && q('.review-panel .ai-apply')?.textContent.includes('重新生成候选') && "+counts+"===16")
    assert await js(coords)==before
    assert all(s==before for s in samples), [len(s) for s in samples]
    (ROOT/"evaluation/private/review-coordinates.json").write_text(json.dumps(dict(before=before,after=after,reloaded=reloaded,geometry=original,saved=saved,restored=restored),indent=2))
    print("offline receipt matched 23/25, nodes unchanged 12/12 after save and reload, edges 16 -> 16 -> 16, viewport, sizes and full SVG paths matched without cache, 2 nodes still pending")
