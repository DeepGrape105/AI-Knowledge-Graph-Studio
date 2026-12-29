"""No internet. Replace HTTP transport below the campaign meter."""
import asyncio
import json
import time
from unittest.mock import patch

import httpx
import pytest

from conversation_cases import manifest
from conversation_meter import LimitReached, Meter
from conversation_judge import judge

URL="https://fixture.invalid/"
BODY=dict(model="Qwen/Qwen3-8B",max_tokens=6000,messages=[dict(content="PlannerDraft")])


def test_budget_transport(tmp_path):
    path=tmp_path/"calls.db"
    meter=Meter(path,1,URL)
    meter.turn="1.2"
    responses=[None,b"{}",b'{"usage":{"total_tokens":80}}',
               b'data: {"choices":[{"delta":{"content":"{}"}}]}\n\ndata: {"usage":{"total_tokens":20}}\n\n']
    async def mock(self,request):
        data=responses.pop(0)
        if data is None:
            raise httpx.ReadTimeout("retry")
        return httpx.Response(200,stream=httpx.ByteStream(data))

    async def run():
        with patch.object(httpx.AsyncHTTPTransport,"handle_async_request",mock),meter.intercept():
            async with httpx.AsyncClient(trust_env=False) as c:
                with pytest.raises(httpx.ReadTimeout):
                    await c.post(URL,json=BODY)
                await c.post(URL,json=BODY)
                await c.post(URL,json=BODY)
                async with c.stream("POST",URL,json=BODY) as s:
                    await s.aread()
                with pytest.raises(LimitReached):
                    await c.post(URL+"unknown",json=BODY)
    asyncio.run(run())
    calls=meter.calls()
    assert [c["state"] for c in calls]==["UNKNOWN","UNKNOWN","KNOWN","KNOWN"]
    assert calls[-1]["parsed"]=={} and meter.totals()[1]==2*calls[0]["reserved"]+100
    # Simulated process exit after dispatch with no response callback.
    meter.reserve(BODY)
    meter.db.close()
    meter=Meter(path,1,URL)
    meter.turn="1.2"
    assert len(meter.calls())==5 and meter.calls()[-1]["state"]=="UNKNOWN"
    with pytest.raises(LimitReached):
        for _ in range(20):
            meter.reserve(BODY)
    assert 73000<meter.totals()[2]<=80000
    meter.db.close()
    meter=Meter(path,2,URL)
    meter.turn="3.1"
    with pytest.raises(LimitReached):
        for _ in range(45):
            meter.reserve(BODY)
    assert 243000<meter.totals()[1]<=250000 and meter.totals()[0]<50
    meter.db.close()


def test_attempt_ceiling(tmp_path):
    meter=Meter(tmp_path/"attempts",1,URL)
    meter.turn="1.1"
    for _ in range(50):
        meter.finish(meter.reserve(BODY),200,'{"usage":{"total_tokens":42}}',time.monotonic(),True)
    with pytest.raises(LimitReached):
        meter.reserve(BODY)
    assert meter.totals()==(50,2100,2100)
    meter.db.close()


def test_joint_misroute():
    d=dict(expected_target="A",expected_intent="IMPROVE",planned_target="B",scheduled_target="B",
           actually_modified=["B"])
    assert judge(d)["wrong_target_writes"]==["B"] and not judge(d)["outside_plan"]
    d.update(planned_target="A")
    assert judge(d)["outside_plan"]==["B"]
    d.update(scheduled_target="A")
    assert judge(d)["outside_schedule"]==["B"]
    d.update(expected_intent="QUESTION",scheduled_target=None,actually_modified=["A"])
    assert judge(d)["wrong_target_writes"]==["A"]
    assert sum(t["phase"]==1 for t in manifest())==10
