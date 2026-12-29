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
    await fill("#v1-graph-title","Task11测试")
    await click("创建空图谱")
    await wait("q('.kn-chat-toggle')")
    await js("q('.kn-chat-toggle').click()")
    await click("新建会话")
    await wait("has('实时连接')")
    async def send(text):
        await fill(".studio-chat textarea",text)
        await click("发送")
    await send("脑暴：光伏发电")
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
    await wait("document.querySelectorAll('.topic-link').length>5 && q('.topic-bar').textContent.includes('计算机网络')")
    await wait("q('.ai-map .react-flow__node') && has('候选审核')")
    await send("继续完善光伏发电和计算机网络")
    await wait("q('.topic-options') && has('点选后直接发送')")
    await click("新建会话")
    await wait("document.querySelectorAll('.ai-sessions option').length===2 && q('.studio-chat textarea').value===''")
    await js("const s=q('.ai-sessions select');s.selectedIndex=0;s.dispatchEvent(new Event('change',{bubbles:true}))")
    await wait("q('.topic-options') && q('.studio-chat textarea').value.includes('光伏发电')")
    helpers=("window.q="+await js("q.toString()")+";window.has="+await js("has.toString()")+";window.read="+await js("read.toString()"))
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
    await wait("q('.topic-options') && q('.studio-chat textarea').value.includes('光伏发电')")
    await wait("q('.studio-chat input[type=file]').disabled && !q('.topic-options button').disabled")
    await js("const b=q('.topic-options button');b.click();b.click()")
    await wait("!q('.topic-options') && q('.studio-chat textarea').value==='' && has('待审核')")
    await wait("read('/api/graph/v1').then(async g=>{const c='/api/studio/graphs/'+g[0].id+'/chats/'+q('.ai-sessions select').value;const x=await read(c);return x.messages.filter(m=>m.content==='继续完善光伏发电和计算机网络').length===1 && x.tasks.every(t=>t.status==='REVIEW') && x.knowledge_revision===0})")
    print("browser checks passed: relation predicate, arrow, node, answer, history, clarification, session switch, reload, attachment guard, double send, DB")
''' + source[source.index("async def main(profile)"):source.index("with tempfile.TemporaryDirectory")]
source=source.replace("b.innerText===t","b.textContent.trim()===t").replace("http://127.0.0.1:13331/", "http://127.0.0.1:{PORT}/").replace('base="http','base=f"http').replace('"--headless=new"', '"--window-size=1360,900","--headless=new"')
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
