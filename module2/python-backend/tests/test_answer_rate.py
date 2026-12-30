import json
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest

from studio.answers import AnswerRateLimit
from studio.db import rows
from test_studio import scenario
from test_draft_outcomes import Script, reply


def test_long_cooldown_never_retries_early():
    err = AnswerRateLimit(httpx.Response(429,headers={"Retry-After":"620"}),True)
    assert err.retry_after == 620 and not err.retryable


def test_delay_selection():
    for message, headers, expected in (
        ("RPM limit reached", {}, 61),
        ("Too many requests", {}, 15),
        ("TPM limit reached", {"Retry-After":"42"}, 42),
        ("tokens per minute", {"Retry-After":"bad"}, 61),
    ):
        err = AnswerRateLimit(httpx.Response(429,json={"message":message},headers=headers),True)
        assert err.retry_after == expected


@scenario
async def test_recorded_question_limits_and_receipt(f):
    file = Path(__file__).resolve().parents[3]/"evaluation/private/answer-rate-limit.json"
    if not file.exists():
        pytest.skip("private replay not installed")
    records = json.loads(file.read_text(encoding="utf-8-sig"))
    assert len(records)==3 and all(r["status"]==429 for r in records)
    source = records[0]["input"]["messages"]
    question = json.loads(source[-1]["content"])["question"]
    body=dict(content=question,routing="new",operation="answer",request_id=records[0]["request_id"])
    calls=[]
    async def fake(client,url,**options):
        assert url=="https://fixture.invalid"
        calls.append(options["json"]["messages"])
        if len(calls)<=len(records):
            item=records[len(calls)-1]
            return httpx.Response(item["status"],json=item["output"],request=httpx.Request("POST",url))
        return httpx.Response(200,json={"choices":[{"message":{"content":"受控恢复成功"}}]},request=httpx.Request("POST",url))
    with patch.dict("os.environ",STUDIO_MODEL_URL="https://fixture.invalid",STUDIO_MODEL_NAME="fixture"), \
         patch.object(httpx.AsyncClient,"post",fake), patch("studio.answers.retrieve",side_effect=AssertionError), \
         patch("studio.topics.enrich",side_effect=AssertionError),patch("studio.network.proposals",side_effect=AssertionError):
        for i in range(5):
            res=await f.client.request("POST",f.url+"/messages",json=body,
                                       headers={"X-Studio-Answer-Retry":"1"} if i else {})
            if i<3:
                assert res.status_code==429 and res.headers["Retry-After"]=="61",res.text
                assert res.json()["retryable"] and res.json()["minute_limit"]
                async with f.sessions() as db:
                    assert not await rows(db,"SELECT id FROM studio_chat_message WHERE chat_id=:c",c=f.chat)
                    assert not await rows(db,"SELECT request_id FROM studio_message_planning_claim WHERE chat_id=:c AND lease_until>clock_timestamp()",c=f.chat)
            else:
                assert res.status_code==200 and res.json()["answer"]=="受控恢复成功",res.text
    state=await f.state()
    assert len(calls)==4 and len(state["messages"])==2 and not state["tasks"] and state["knowledge_revision"]==0
    assert all(json.loads(m[-1]["content"])=={"question":question} for m in calls)
    print("recorded 429 x3, controlled recovery, duplicate replay, prompt JSON chars",
          len(json.dumps(source,ensure_ascii=False)),len(json.dumps(calls[0],ensure_ascii=False)))


@scenario
async def test_retry_may_not_write(f):
    body=dict(content="脑暴：离散数学",routing="new",operation="brainstorm",request_id=str(uuid4()))
    res=await f.client.post(f.url+"/messages",json=body,headers={"X-Studio-Answer-Retry":"1"})
    assert res.status_code==409 and not (await f.state())["tasks"]


@scenario
async def test_selective_context(f):
    with Script(dict(content="第一条"),dict(content="第二条"),dict(content="第三条"),dict(content="第四条")) as calls:
        await f.submit("超导",routing="new",operation="answer")
        await f.submit("刚才讲的是什么意思？",routing="new",operation="answer")
        mid=(await f.state())["messages"][1]["id"]
        await f.submit("总结一下",routing="new",operation="answer",message_ids=[mid])
        await f.submit("图谱中有哪些节点？",routing="new",operation="answer")
    data=[json.loads(b["messages"][-1]["content"]) for b in calls.bodies]
    assert set(data[0])=={"question"}
    assert data[1]["history"] and "formal" not in data[1]
    assert data[2]["quoted"]==["第一条"] and "history" not in data[2]
    assert "formal" in data[3]


@scenario
async def test_compound_limit_no_auto_retry(f):
    async def send(client,url,**kwargs):
        if kwargs["json"].get("response_format"):
            plan=reply(actions=[dict(kind="QUESTION",content="解释堆栈",semantics=dict(strategy="general")),
              dict(kind="CREATE_TASK",content="构建图谱",semantics=dict(strategy="add"))])
            return httpx.Response(200,json={"choices":[{"message":plan}]},request=httpx.Request("POST",url))
        return httpx.Response(429,json={"message":"TPM limit reached"},request=httpx.Request("POST",url))
    with patch.dict("os.environ",STUDIO_MODEL_URL="https://fixture.invalid",STUDIO_MODEL_NAME="fixture"),patch.object(httpx.AsyncClient,"post",send):
        res=await f.client.request("POST",f.url+"/messages",json=dict(content="解释堆栈并构建图谱",routing="auto",request_id=str(uuid4())))
    assert res.status_code==429 and not res.json()["retryable"],res.text
    assert not (await f.state())["tasks"]
