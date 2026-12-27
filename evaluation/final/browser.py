import asyncio
import time
from contextlib import AsyncExitStack
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

import httpx
import pytest
import uvicorn
import websockets

def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        return s.getsockname()[1]


async def exercise(f, ws):
    index = 0

    async def cdp(method, **params):
        nonlocal index
        index += 1
        await ws.send(json.dumps(dict(method=method,id=index,params=params)))
        while True:
            message = json.loads(await asyncio.wait_for(ws.recv(),8))
            if message.get("id")==index:
                return message["result"]

    async def js(expression):
        data = await cdp("Runtime.evaluate",expression=expression,awaitPromise=True,returnByValue=True)
        if "exceptionDetails" in data:
            raise RuntimeError(str(data["exceptionDetails"])[:430])
        return data["result"].get("value")

    async def wait(expression):
        for _ in range(90):
            if await js("Boolean("+expression+")"):
                return
            await asyncio.sleep(.1)
        raise AssertionError((expression,await js("[q('.v1-history-panel')?.innerText,q('.studio-chat')?.innerText.slice(0,300),q('.v1-canvas-summary')?.innerText,document.body.innerText.slice(-230)]")))

    async def click(text):
        expr = "btn("+json.dumps(text)+")"
        await wait(expr+" && !"+expr+".disabled")
        await js(expr+".click()")

    await wait("document.readyState==='complete' && location.protocol==='http:'")
    await js("""window.q=s=>document.querySelector(s);
      window.has=t=>document.body.innerText.includes(t);
      window.btn=t=>[...document.querySelectorAll('button')].find(b=>(b.textContent.trim()===t || b.getAttribute("aria-label")===t));
      window.fill=(s,v)=>{const input=q(s);Object.getOwnPropertyDescriptor(Object.getPrototypeOf(input),'value').set.call(input,v);
        input.dispatchEvent(new Event('input',{bubbles:true}))};
      window.read=async path=>{const r=await fetch(path,{headers:{Authorization:'Bearer '+sessionStorage.getItem('knote_auth_token')}});
        if(!r.ok)throw Error(r.status);return r.json()};
      window.confirm=()=>true;""")
    async def fill(selector,value):
        await wait("q("+json.dumps(selector)+")")
        await js("fill("+json.dumps(selector)+","+json.dumps(value)+")")
    await fill("form input","demo")
    await fill("input[type=password]",os.environ["STUDIO_DEMO_PASSWORD"])
    await click("登录")
    title="验收"+str(time.time_ns())
    await fill("#v1-graph-title",title)
    await click("创建空图谱")
    await click("新增概念")
    await wait("q('#v1-concept-label')?.value==='新概念 1' && has('已保存')")
    await fill("#v1-concept-label","逆变器")
    await click("保存概念")
    await wait("has('已保存') && has('逆变器')")
    graph=await js("read('/api/graph/v1').then(a=>a.find(x=>x.title==="+json.dumps(title)+").id)")
    path="/api/graph/v1/"+graph
    await wait("read('"+path+"').then(g=>g.concepts.some(c=>c.label==='逆变器'))")
    print("login + manual OK",flush=True)
    await click("AI 聊天")
    await click("新建会话")
    await wait("has('实时连接')")
    async def send(content,revision):
        await fill(".studio-chat textarea",content)
        await click("发送")
        await wait("!q('.studio-chat textarea').value || !!q('.studio-chat [role=alert]')")
        await wait("q('.review-panel h2')?.textContent.includes('第 "+str(revision)+" 版')")
    async def approve():
        if await js("!!btn('全部批准')"):
            await click("全部批准")
        else:
            await click("批准")
        await click("应用审核结果")
        await wait("!q('.studio-review') && has('已终结')")
    await send("脑暴：光伏发电",1)
    await send("补充当前任务的配电网",2)
    await send("补充当前任务的储能",3)
    await approve()
    await wait("read('"+path+"').then(g=>g.concepts.some(c=>c.label.includes('储能')))")
    print("revision 3 OK",flush=True)
    await js("""const dt=new DataTransfer();dt.items.add(new File(['应急操作卡。停电时自动启动备用柴油发电机。'],'card.md',{type:'text/markdown'}));
      q('.studio-chat input[type=file]').files=dt.files;q('.studio-chat input[type=file]').dispatchEvent(new Event('change',{bubbles:true}))""")
    await click("发送")
    await wait("has('来源引文')")
    await approve()
    await click("新建会话")
    await wait("!has('已终结') && has('实时连接')")
    await click("共享资料 (0/8)")
    await wait("has('card.md') && has('已就绪')")
    await js("q('.studio-catalog input').click()")
    await wait("btn('共享资料 (1/8)')")
    await send("脑暴：应急操作卡",1)
    await click("更多审核工具")
    await click("原文对照与待核实字段")
    await wait("has('共享参考') && has('自动启动备用柴油发电机')")
    await approve()
    print("shared OK",flush=True)
    await click("返回图谱")
    await asyncio.sleep(1)
    await click("知识历史")
    await wait("q('#v1-history-revision')?.options.length>=3")
    await js("""const sel=q('#v1-history-revision');sel.value='1';sel.dispatchEvent(new Event('change',{bubbles:true}))""")
    await wait("q('#v1-history-revision').value==='1' && !!q('.v1-history-restore input') && has('知识 V1')")
    await js("""[...document.querySelectorAll('.v1-history-restore input')].find(i=>i.parentNode.textContent.includes('新概念')||i.parentNode.textContent.includes('逆变器')).click()""")
    await click("生成联合恢复候选")
    await wait("has('候选审核')")
    await approve()
    await wait("read('"+path+"').then(g=>g.concepts.some(c=>c.label==='新概念 1'))")
    print("history OK",graph)


async def main(profile):
    base="http://127.0.0.1:13331/"
    debug=port()
    processes=[]
    try:
        async with httpx.AsyncClient(trust_env=False,timeout=3) as client:
            async def ready(target):
                for _ in range(60):
                    try:
                        return (await client.get(target)).raise_for_status()
                    except httpx.ConnectError:
                        await asyncio.sleep(.15)
                raise TimeoutError(target)
            await ready(base+"/")
            processes.append(subprocess.Popen([r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                "--headless=new","--disable-background-networking","--no-first-run","--disable-sync",
                "--user-data-dir="+profile,"--remote-debugging-port="+str(debug),base],
                stderr=subprocess.DEVNULL))
            pages = (await ready(f"http://127.0.0.1:{debug}/json/list")).json()
            target = next(p["webSocketDebuggerUrl"] for p in pages if p["type"]=="page")
            async with websockets.connect(target) as ws:
                await exercise(None,ws)
    finally:
        for process in reversed(processes):
            process.terminate()
            process.wait(timeout=6)

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
    asyncio.run(main(profile))
