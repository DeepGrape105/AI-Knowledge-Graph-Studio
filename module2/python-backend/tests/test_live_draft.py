import asyncio
import json
import httpx
import pytest
from studio import live_draft as live
from studio.provider import Provider, Budget


def test_preview_allowlist():
    assert live.project('{"reasoning_content":"SECRET","overview":"正在整理') == {"overview":"正在整理"}
    assert live.project('{"overview":"<think>秘密"}') == {}
    view = live.project('{"concepts":[{"label":"光伏","definition":"把光能","quotes":["private"]}]}')
    assert view == {"concepts":[["光伏","把光能"]],"concepts_count":1}
    assert not live.project('not json')


def test_stream(monkeypatch):
    monkeypatch.setenv("STUDIO_MODEL_URL","https://example.invalid")
    monkeypatch.setenv("STUDIO_MODEL_NAME","test")
    async def check():
        seen=[]
        async def update(data):
            seen.append(data)
        async def handler(request):
            assert json.loads(request.content)["stream"]
            packets=[{"choices":[{"delta":{"reasoning_content":"private"}}]},
                     {"choices":[{"delta":{"content":'{"overview":"介绍'}}]},
                     {"choices":[{"delta":{"content":'能源","concepts":[]}'},"finish_reason":"stop"}]},
                     {"choices":[],"usage":{"total_tokens":30}}]
            text="".join("data: "+json.dumps(p)+"\n\n" for p in packets)+"data: [DONE]\n\n"
            return httpx.Response(200,text=text,headers={"content-type":"text/event-stream"})
        t=live.preview.set(update)
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                provider=Provider(client,Budget())
                message=await provider.call([])
                assert json.loads(message["content"])["overview"]=="介绍能源"
                assert provider.budget.tokens==30
                assert seen==[{"overview":"介绍"},{"overview":"介绍能源"}]
        finally:
            live.preview.reset(t)
    asyncio.run(check())


def test_interrupted_stream():
    async def check():
        def handler(request):
            return httpx.Response(200,text='data: {"choices":[]}\n\n',headers={"content-type":"text/event-stream"})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(httpx.RemoteProtocolError):
                await live.stream_response(client,"https://example.invalid",{}, {})
    asyncio.run(check())


def test_private_channels():
    async def check():
        hub=live.Hub()
        async def idle():
            await asyncio.sleep(5)
            yield "timeout"
        stream=hub.merge("A",idle())
        pending=asyncio.create_task(anext(stream))
        await asyncio.sleep(0)
        for chat in ("B","A"):
            hub.receive(None,None,None,json.dumps({"chat_id":chat}))
        frame=await asyncio.wait_for(pending,1)
        assert '"A"' in frame and '"B"' not in frame and "id: " not in frame
        await stream.aclose()
        assert not hub.clients
    asyncio.run(check())
