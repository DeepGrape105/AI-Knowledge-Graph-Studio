"""Run built UI on a throw-away localhost origin; isolated PostgreSQL and no API keys."""
import asyncio
import os
import sys
import secrets
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"evaluation/retrieval"), str(ROOT/"module2/python-backend")]
from vector_db import isolated
from fastapi.staticfiles import StaticFiles
from studio.api import app
from studio.migrate import migrate
from studio.db import database
from studio.worker import run_once
import uvicorn
import tempfile

# Reuse the project's Chromium transport, bounded waits and login helper.
source = (ROOT/"evaluation/final/browser.py").read_text(encoding="utf8")
source = source[:source.index('    title="验收"')]+'''
    if "--answer" in sys.argv:
        from answer_browser import replay_answer
        return await replay_answer(js, wait, fill, click)
    if "--continuity" in sys.argv:
        from review_continuity import replay_review
        return await replay_review(js, wait, fill, click)
    await fill("#v1-graph-title","Task11测试")
    await click("创建空图谱")
    await wait("q('.kn-chat-toggle')")
    await js("q('.kn-chat-toggle').click()")
    await click("新建会话")
    await wait("has('实时连接')")
    async def send(text):
        await fill(".studio-chat textarea",text)
        await click("发送")
    await fill(".studio-chat textarea","光伏发电")
    await js("q('.topic-bar button').click()")
    await wait("has('只回答问题') && !has('点选后直接发送')")
    await click("按主题生成候选")
    await wait("q('.ai-map .react-flow__node') && has('候选审核')")
    await wait("q('.studio-review')?.textContent.includes('光伏发电 → 探索方向 → 核心概念')")
    await wait("q('.ai-map .react-flow__edge-path[marker-end]') && q('.ai-map').textContent.includes('探索方向')")
    await js("q('.ai-map .react-flow__node').dispatchEvent(new MouseEvent('click',{bubbles:true}))")
    await wait("q('.topic-bar').textContent.includes('节点 · ')")
    await click("解释节点")
    await wait("q('.kn-assistant')")
    await click("引用回答")
    await wait("q('.topic-bar').textContent.includes('引用 · ')")
    await send("继续完善")
    await wait("has('第 2 版') && q('.topic-past')")
    await js("q('.topic-past summary').click()")
    await js("q('.topic-past button').click()")
    await wait("q('.topic-version')")
    await click("引用节点")
    await wait("q('.topic-bar').textContent.includes('第 1 版')")
    await click("取消引用")
    await send("脑暴：计算机网络")
    await wait("document.querySelectorAll('.topic-link').length>5 && q('.ai-map').textContent.includes('计算机网络') && q('.ai-map').textContent.includes('光伏发电')")
    await wait("q('.ai-map .react-flow__node') && has('候选审核')")
    await send("继续完善不明确的内容")
    await wait("q('.topic-options') && !has('选择要引用的话题')")
    await click("新建会话")
    await wait("document.querySelectorAll('.ai-sessions option').length===2 && q('.studio-chat textarea').value===''")
    await js("const s=q('.ai-sessions select');s.selectedIndex=0;s.dispatchEvent(new Event('change',{bubbles:true}))")
    await wait("q('.topic-options') && q('.studio-chat textarea').value.includes('不明确')")
    helpers=("window.q="+await js("q.toString()")+";window.has="+await js("has.toString()")+";window.fill="+await js("fill.toString()")+";window.btn="+await js("btn.toString()")+";window.read="+await js("read.toString()"))
    await js("location.reload()")
    await asyncio.sleep(.45)
    await wait("document.readyState===\'complete\' && performance.getEntriesByType(\'navigation\')[0].type===\'reload\'")
    await js(helpers)
    await wait("q('.kn-chat-toggle') || q('.v1-graph-list button')")
    await js("if(!q('.kn-chat-toggle'))[...document.querySelectorAll('.v1-graph-list button')].find(b=>b.textContent.includes('Task11测试')).click()")
    await wait("q('.kn-chat-toggle')")
    await js("q('.kn-chat-toggle').click()")
    await wait("document.querySelectorAll('.ai-sessions option').length===2")
    await js("const s2=q('.ai-sessions select');s2.value=[...s2.options].find(o=>o.textContent.includes('1')).value;s2.dispatchEvent(new Event('change',{bubbles:true}))")
    await wait("q('.topic-options') && q('.studio-chat textarea').value.includes('不明确')")
    await wait("q('.studio-chat input[type=file]').disabled && !q('.topic-options button').disabled")
    await fill(".studio-chat textarea","光伏发电")
    await js("const b=q('.ai-send button[type=submit]');b.click();b.click()")
    await wait("!q('.topic-options') && q('.studio-chat textarea').value==='' && has('待审核')")
    await wait("read('/api/graph/v1').then(async g=>{const c='/api/studio/graphs/'+g[0].id+'/chats/'+q('.ai-sessions select').value;const x=await read(c);return x.messages.filter(m=>m.content==='光伏发电').length===2 && x.tasks.length===2 && x.tasks.every(t=>t.status==='REVIEW') && x.knowledge_revision===0})")
    trace = ROOT/"evaluation/private/0df1301e-8e93-4888-9845-2e926c51587e/calls.json"
    if trace.exists():
        import json as trace_json
        from unittest.mock import patch
        from studio.provider import Provider
        replies = [r["output"] for r in trace_json.loads(trace.read_text(encoding="utf-8-sig"))
                   if r["status"] == 200 and r["step"] in ("planner","generate/model","generate/repair")]
        async def replay(*args, **kwargs):
            return httpx.Response(200,json=replies.pop(0))
        await click("新建会话")
        await wait("has('今天想探索什么') && q('.ai-map')?.textContent.includes('光伏发电')")
        with patch.object(Provider,"post",replay), patch.dict(os.environ,STUDIO_MODEL_URL="https://fixture.invalid",
                STUDIO_MODEL_NAME="fixture", STUDIO_STREAM_DRAFTS="1"):
            failed = {"choices":[{"message":{"content":"{}"}}],"usage":{"total_tokens":12}}
            replies[1:1] = [failed, failed]
            await send("人工智能")
            await wait("has('重试上次请求') && has('执行失败')")
            await click("重试上次请求")
            await wait("has('第 2 版')")
            await wait("q('.ai-partial-notice')?.textContent.includes('4 条关系') && has('候选审核')")
            await wait("q('.ai-map')?.textContent.includes('机器学习') && q('.ai-map').textContent.includes('计算机网络')")
            if replies:
                raise RuntimeError("Unused recorded model responses")
        await send("只解释机器学习，不要修改图谱")
        await wait("q('.kn-assistant') && !q('.node-actions') && has('第 2 版')")
        edges = [dict(source="机器学习",target="异常检测",category="APPLIED_TO",label="用于"),
                 dict(source="异常检测",target="计算机网络",category="APPLIED_TO",label="应用于")]
        replies.append({"choices":[{"message":{"content":trace_json.dumps(dict(
            concepts=[dict(label="异常检测",definition="识别偏离正常行为的观测。")],relations=edges))}}],
            "usage":{"total_tokens":20}})
        with patch.object(Provider,"post",replay), patch.dict(os.environ,STUDIO_MODEL_URL="https://fixture.invalid",
                STUDIO_MODEL_NAME="fixture",STUDIO_STREAM_DRAFTS="1"):
            await send("机器学习")
            await wait("!q('.node-actions') && has('第 3 版') && has('待审核') && q('.ai-map').textContent.includes('异常检测')")
            await wait("q('.ai-map').textContent.includes('应用于') && [...document.querySelectorAll('.ai-map .react-flow__node')].filter(n=>n.textContent.includes('计算机网络')).length===1")
            if replies:
                raise RuntimeError("Expansion did not consume recorded fixture")
        print("network passed: two chats, merged preview, automatic expansion, cross-topic edge, one endpoint")
        print("browser replay passed: failed task retry, 3 concepts, 4 isolated relations, partial review notice")
    await click("返回图谱")
    await wait("!q('.studio-chat')?.open")
    await wait("q('.v1-save-status')?.textContent==='已保存'")
    await js("q('[aria-label=修改当前图谱名称]').click()")
    await wait("q('#graph-new-title')?.value==='Task11测试'")
    await fill("#graph-new-title","    ")
    await wait("q('.kn-graph-dialog button[type=submit]').disabled")
    await fill("#graph-new-title","  新名称  ")
    await click("保存名称")
    await wait("!q('.kn-graph-dialog') && q('.v1-toolbar-title')?.textContent==='新名称'")
    await wait("read('/api/graph/v1').then(gs=>gs.length===1 && gs[0].title==='新名称')")
    await fill("#v1-graph-title","临时副图")
    await click("创建空图谱")
    await wait("q('.v1-toolbar-title')?.textContent==='临时副图' && q('.v1-save-status')?.textContent==='已保存'")
    await js("[...document.querySelectorAll('.kn-graph-tool')].find(b=>b.ariaLabel==='重命名图谱 新名称').click()")
    await fill("#graph-new-title","保留图")
    await click("保存名称")
    await wait("!q('.kn-graph-dialog') && q('.v1-graph-list').textContent.includes('保留图') && q('.v1-toolbar-title').textContent==='临时副图'")
    await js("q('.v1-graph-list button.active').parentElement.querySelector('.kn-graph-delete').click()")
    await wait("q('.kn-graph-dialog strong')?.textContent==='临时副图'")
    await js("q('.kn-graph-dialog button[type=button]').click()")
    await wait("!q('.kn-graph-dialog') && document.querySelectorAll('.v1-graph-list li').length===2")
    await js("q('.v1-graph-list button.active').parentElement.querySelector('.kn-graph-delete').click()")
    await click("确认删除")
    await wait("q('.v1-toolbar-title')?.textContent==='保留图' && q('.v1-save-status')?.textContent==='已保存'")
    await wait("read('/api/graph/v1').then(gs=>gs.length===1 && gs[0].title==='保留图')")
    await js("q('.kn-graph-delete').click()")
    await click("确认删除")
    await wait("!q('.kn-graph-dialog') && !q('.v1-graph-list li') && q('.v1-toolbar-title').textContent==='知识图谱工作台'")
    await wait("read('/api/graph/v1').then(gs=>gs.length===0)")
    print("graph checks passed: rename current/inactive, whitespace, cancel, delete, switch, empty, persistence")
    await fill("#v1-graph-title","部分审核")
    await click("创建空图谱")
    await wait("q('.kn-chat-toggle') && q('.v1-save-status')?.textContent==='已保存'")
    graph=await js("read('/api/graph/v1').then(a=>a[0].id)")
    path="/api/graph/v1/"+graph
    await js("read('/api/auth/me').then(u=>localStorage.setItem('knote_user_'+u.id+'_v1-pending-"+graph+"', JSON.stringify([{operationId:crypto.randomUUID(),expectedRevision:0,command:{kind:'createRelation',relation:{id:crypto.randomUUID(),sourceConceptId:crypto.randomUUID(),targetConceptId:crypto.randomUUID(),category:'OTHER',label:'',entityVersion:0}}}])))")
    await js("location.reload()")
    await asyncio.sleep(.45)
    await wait("document.readyState==='complete' && performance.getEntriesByType('navigation')[0].type==='reload'")
    await js(helpers+";window.confirm=()=>true")
    await wait("q('.kn-chat-toggle') || q('.v1-graph-list button')")
    await js("if(!q('.kn-chat-toggle'))q('.v1-graph-list button').click()")
    await wait("q('.v1-save-status')?.textContent==='保存失败'")
    await js("q('.kn-chat-toggle').click()")
    await click("新建会话")
    await wait("has('实时连接')")
    await send("脑暴：音乐")
    await wait("q('.studio-review .ai-apply') && q('.studio-review').textContent.includes('放弃失效连线')")
    await click("全部批准")
    assert await js("q('.studio-review .ai-apply').disabled")
    await js("q('.studio-review [role=alert] button:last-child').click()")
    await wait("q('.studio-review .ai-apply')?.disabled===false && q('.v1-save-status')?.textContent==='已保存'")
    await click("清空选择")
    await js("q('.studio-review li input[type=checkbox]').click()")
    await wait("q('.studio-review .ai-apply')?.disabled===false && q('.review-summary').textContent.includes('将应用 1 项')")
    await click("应用审核结果")
    await wait("read('"+path+"').then(g=>g.concepts.length===1 && !g.relations.length && g.graph.knowledgeRevision===1)")
    print("review passed: invalid draft recovery, all checked, one selected, persisted only one concept")
    print("browser checks passed: relation predicate, arrow, node, answer, history, clarification, session switch, reload, attachment guard, double send, DB")
''' + source[source.index("async def main(profile)"):source.index("with tempfile.TemporaryDirectory")]
source=source.replace("b.innerText===t","b.textContent.trim()===t").replace("http://127.0.0.1:13331/", "http://127.0.0.1:{PORT}/").replace('base="http','base=f"http').replace('"--headless=new"', '"--window-size=1360,900","--headless=new"')
source=source.replace('if await js("Boolean("+expression+")"):', 'if await js("Promise.resolve("+expression+").then(Boolean)"):')
if "--narrow" in sys.argv:
    source=source.replace("--window-size=1360,900","--window-size=926,1135")
exec(source)


async def check():
    engine,sessions = database()
    await migrate(engine)
    app.mount("/",StaticFiles(directory=ROOT/"module2/frontend/dist",html=True))
    server=uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=PORT,log_level="warning",access_log=False))
    async def work():
        worker=uuid4()
        while True:
            if not await run_once(sessions,worker):
                await asyncio.sleep(.15)
    serving=asyncio.create_task(server.serve())
    worker=asyncio.create_task(work())
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
            await main(profile)
    finally:
        server.should_exit=True
        worker.cancel()
        await asyncio.gather(worker,return_exceptions=True)
        await serving
        await engine.dispose()


if __name__ == "__main__":
    for key in list(os.environ):
        if key.startswith(("STUDIO_","SILICONFLOW_")):
            os.environ.pop(key)
    PORT=port()
    with isolated() as db:
        os.environ.update(STUDIO_DATABASE_URL=db,JWT_SECRET=secrets.token_hex(32),
                          STUDIO_DEMO_PASSWORD=secrets.token_hex(12))
        asyncio.run(check())
