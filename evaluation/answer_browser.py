"""Offline replay against the isolated conversation browser. No provider network calls."""
import asyncio
import json
import os
from pathlib import Path
from unittest.mock import patch

import httpx


async def replay_answer(js, wait, fill, click):
    events=json.loads((Path(__file__).parent/"private/answer-rate-limit.json").read_text(encoding="utf-8-sig"))
    assert len(events)==3 and all(r["status"]==429 for r in events)
    question=json.loads(events[0]["input"]["messages"][-1]["content"])["question"]
    calls=[]
    async def mock_post(client,url,**kwargs):
        assert url=="https://fixture.invalid"
        calls.append(kwargs["json"])
        assert json.loads(calls[-1]["messages"][-1]["content"])=={"question":question}
        if len(calls)==4:
            return httpx.Response(200,json={"choices":[{"message":{"content":"受控问答已恢复"}}]},request=httpx.Request("POST",url))
        item=events[(len(calls)-1)%3]
        return httpx.Response(item["status"],json=item["output"],request=httpx.Request("POST",url))

    with patch.dict(os.environ,STUDIO_MODEL_URL="https://fixture.invalid",STUDIO_MODEL_NAME="fixture"),patch.object(httpx.AsyncClient,"post",mock_post):
        await fill("#v1-graph-title","问答限流回放")
        await click("创建空图谱")
        await wait("q('.kn-chat-toggle')")
        await js("q('.kn-chat-toggle').click()")
        await click("新建会话")
        await wait("has('实时连接')")
        async def ask():
            await fill(".studio-chat textarea",question)
            if not await js("!!btn('只回答问题')"):
                await js("q('.topic-bar button').click()")
            await click("只回答问题")
            await wait("q('.answer-wait')?.textContent.includes('1/3')")
            assert await js("q('.studio-chat textarea').disabled && q('.ai-send button[type=submit]').disabled")
        await ask()
        assert len(calls)==1
        assert await js("q('.answer-wait').textContent.includes('每分钟')")
        helpers=""
        for name in ["q","has","btn","fill","read"]:
            helpers+="window."+name+"="+await js(name+".toString()")+";"
        await js("location.reload()")
        await asyncio.sleep(.5)
        await wait("document.readyState==='complete' && performance.getEntriesByType('navigation')[0].type==='reload'")
        await js(helpers)
        await wait("q('.kn-chat-toggle') || q('.v1-graph-list button')")
        await js("if(!q('.kn-chat-toggle'))q('.v1-graph-list button').click()")
        await wait("q('.kn-chat-toggle')")
        await js("q('.kn-chat-toggle').click()")
        await wait("q('.answer-wait')?.textContent.includes('1/3')")
        assert await js("q('.studio-chat textarea').value")==question and len(calls)==1
        # Advance the browser clock only. Leave server retry policy and production code unchanged.
        await js("window.shiftMs=0;window.realNow=Date.now;Date.now=()=>realNow()+shiftMs")
        async def advance():
            await js("window.shiftMs+=62000")
        for i in [2,3]:
            await advance()
            await wait("q('.answer-wait')?.textContent.includes('"+str(i)+"/3')")
            assert len(calls)==i
        await advance()
        await wait("has('受控问答已恢复') && !q('.answer-wait') && !q('.studio-chat textarea').value")
        assert len(calls)==4
        await ask()
        await click("取消重试")
        await wait("has('自动重试已取消') && !q('.studio-chat textarea').disabled")
        await advance()
        assert len(calls)==5 and await js("q('.studio-chat textarea').value")==question
        await ask()
        for i in [2,3]:
            await advance()
            await wait("q('.answer-wait')?.textContent.includes('"+str(i)+"/3')")
        await advance()
        await wait("!q('.answer-wait') && q('.ai-compose [role=alert]')?.textContent.includes('额度')")
        assert len(calls)==9 and await js("q('.studio-chat textarea').value")==question
        await wait("read('/api/graph/v1').then(async g=>{const x=await read('/api/studio/graphs/'+g[0].id+'/chats/'+q('.ai-sessions select').value);return x.messages.length===2 && x.tasks.length===0 && x.knowledge_revision===0})")
        print("answer replay passed: 3 recorded 429s; timed recovery, reload, cancellation, retry cap, 1 saved Q&A, no graph edits")
