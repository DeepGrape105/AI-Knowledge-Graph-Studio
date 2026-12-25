import asyncio
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest

from studio import worker
from studio.admission import Policy, QuotaTooSmall, acquire, finish
from studio.db import execute, one
from test_studio import scenario
from test_workflow_replay import ModelStub, seed_concept


@scenario
async def test_response_lost_after_send_retains_reservation_and_expires(f):
    task = await f.submit("脑暴：回执丢失")
    stub = ModelStub()
    original = httpx.AsyncClient.post

    async def lose_first_response(client, *args, **kwargs):
        result = await original(client, *args, **kwargs)
        if sum(stub.calls.values()) == 1:
            raise httpx.ReadError("connection closed after request was served")
        return result

    async with stub.serve(embedding=False) as patch:
        patch.setenv("STUDIO_ADMISSION_ENABLED","1")
        patch.setenv("STUDIO_MODEL_ACCOUNT",str(uuid4()))
        patch.setenv("STUDIO_ADMISSION_CONCURRENCY","1")
        patch.setattr(httpx.AsyncClient,"post",lose_first_response)
        assert await worker.run_once(f.sessions,f.worker)
        async with f.sessions.begin() as db:
            pending = await one(db, """SELECT p.released_at,a.budget_state,a.reserved_tokens
                FROM studio_provider_permit p JOIN studio_agent_step_attempt a USING(step_id,attempt_no)
                WHERE p.run_id=CAST(:run AS uuid)""",run=task["run_id"])
            assert pending["released_at"] is None and pending["budget_state"]=="UNKNOWN"
            await execute(db,"""UPDATE studio_provider_permit SET expires_at=clock_timestamp()
                WHERE run_id=CAST(:run AS uuid)""",run=task["run_id"])
        await asyncio.sleep(1.05)
        assert await worker.run_once(f.sessions,uuid4())
        async with f.sessions() as db:
            saved = await one(db, """SELECT model_calls,charged_tokens,
                (SELECT count(*) FROM studio_change_set WHERE run_id=b.run_id) candidates,
                (SELECT count(*) FROM studio_provider_permit WHERE run_id=b.run_id AND expired) expired
                FROM studio_run_budget b WHERE run_id=CAST(:run AS uuid)""",run=task["run_id"])
        assert saved == dict(model_calls=3,charged_tokens=pending["reserved_tokens"]+34,candidates=1,expired=1)
        assert stub.calls=={"research/1":2,"generate":1}


def policy(**limits):
    return replace(Policy(str(uuid4()), 2, 60, 600, 10, 100, 5), **limits)


async def take(f, quota, cost=10):
    async with f.sessions.begin() as db:
        return await acquire(db, f.sessions, quota, cost, uuid4())


@scenario
async def test_contended_atomic_permits_and_late_settlement(f):
    quota = policy()
    results = await asyncio.gather(*(take(f, quota) for _ in range(12)))
    winners = [permit for permit, _, _ in results if permit]
    assert len(winners) == 2
    assert all(due > now for permit, due, now in results if not permit)
    response = httpx.Response(200, json={"usage":{"total_tokens":3}})
    first, lost = winners
    assert not await finish(replace(first, owner=uuid4()), response)
    assert await finish(first, response)
    assert not await finish(first, response)
    assert not await finish(lost, None)
    async with f.sessions.begin() as db:
        await execute(db, "UPDATE studio_provider_permit SET expires_at=now() WHERE id=:id", id=lost.id)
    new, _, _ = await take(f, quota)
    assert new and not await finish(lost, httpx.Response(429))
    async with f.sessions() as db:
        row = await one(db, """SELECT count(*) FILTER(WHERE expired) expired,
            count(*) FILTER(WHERE released_at IS NULL) active,sum(actual_tokens) known
            FROM studio_provider_permit WHERE scope=:scope""", scope=quota.scope)
        assert row == {"expired":1,"active":1,"known":3}


@scenario
async def test_both_buckets_and_rollback(f):
    for quota in (policy(requests=1, rpm=1), policy(tokens=10,tpm=10)):
        with pytest.raises(RuntimeError):
            async with f.sessions.begin() as db:
                await acquire(db, f.sessions, quota, 10, uuid4())
                raise RuntimeError("simulate failed budget reservation")
        first, _, _ = await take(f, quota)
        assert first and await finish(first, httpx.Response(200))
        denied, due, now = await take(f, quota)
        assert not denied and 50 < (due-now).total_seconds() <= 60
        with pytest.raises(QuotaTooSmall):
            await take(f,quota,quota.tokens+1)
        async with f.sessions.begin() as db:
            await execute(db, """UPDATE studio_provider_scope SET refreshed_at=now()-interval '61 seconds'
                WHERE scope=:scope""",scope=quota.scope)
        assert (await take(f,quota))[0]


@scenario
async def test_denial_refunds_step_and_preserves_run_budget(f):
    task = await f.submit("脑暴：合成数据")
    stub = ModelStub()
    async with stub.serve(embedding=False) as patch:
        patch.setenv("STUDIO_ADMISSION_ENABLED","1")
        patch.setenv("STUDIO_MODEL_ACCOUNT",str(uuid4()))
        patch.setenv("STUDIO_ADMISSION_CONCURRENCY","1")
        quota = Policy.configured("http://127.0.0.1/chat","chat","replay-fixture")
        first, _, _ = await take(f,quota)
        assert await worker.run_once(f.sessions,f.worker)
        async with f.sessions() as db:
            row=await one(db, """SELECT s.attempt_count,a.status,a.model_requests,b.model_calls,b.charged_tokens,
                r.available_at=s.next_attempt_at AS scheduled FROM studio_agent_step_attempt a
                JOIN studio_agent_step s ON s.id=a.step_id JOIN studio_run_budget b ON b.run_id=a.run_id
                JOIN studio_agent_run r ON r.id=b.run_id WHERE a.run_id=CAST(:id AS uuid)
                AND a.error_code='PROVIDER_WAIT'""", id=task["run_id"])
            assert row == dict(attempt_count=0,status="DEFERRED",model_requests=0,model_calls=0,
                               charged_tokens=0,scheduled=True)
        assert not stub.calls
        assert await finish(first,httpx.Response(200))
        await asyncio.sleep(1.05)
        assert await worker.run_once(f.sessions,uuid4())
        assert stub.calls == {"research/1":1,"generate":1}
        metrics=(await f.client.get(f.url+"/runtime-metrics")).json()
        assert metrics["retries"] == 0 and metrics["reported_tokens"] == 34


@scenario
async def test_planning_deadline_and_cross_process_cooldown(f):
    stub=ModelStub(candidate={"actions":[{"kind":"CREATE_TASK","content":"脑暴：电池"}]})
    async with stub.serve(embedding=False) as patch:
        patch.setenv("STUDIO_ADMISSION_ENABLED","1")
        patch.setenv("STUDIO_MODEL_ACCOUNT",str(uuid4()))
        patch.setenv("STUDIO_ADMISSION_PLANNER_SECONDS","0.35")
        quota=Policy.configured("http://127.0.0.1/chat","chat","replay-fixture")
        permit,_,_=await take(f,quota)
        assert await finish(permit,httpx.Response(429,headers={"Retry-After":"12"}))
        body=dict(request_id=str(uuid4()),content="脑暴：电池")
        response=await f.client.post(f.url+"/messages",json=body)
        assert response.status_code == 503 and response.json()["code"]=="PROVIDER_BUSY"
        assert not stub.calls
        async with f.sessions.begin() as db:
            claim = await one(db, """SELECT lease_until<=clock_timestamp() AS released
                FROM studio_message_planning_claim WHERE chat_id=:id""",id=f.chat)
            assert claim["released"]
            await execute(db,"UPDATE studio_provider_scope SET cooldown_until=now() WHERE scope=:scope",scope=quota.scope)
        patch.setenv("STUDIO_ADMISSION_PLANNER_SECONDS","5")
        assert (await f.client.post(f.url+"/messages",json=body)).status_code == 200
        assert (await f.client.post(f.url+"/messages",json=body)).status_code == 200
        assert sum(stub.calls.values()) == 1
        assert await worker.run_once(f.sessions,f.worker)


@scenario
async def test_embedding_and_model_scope_separation(f):
    await seed_concept(f)
    task=await f.submit("脑暴：海洋数据")
    stub=ModelStub()
    async with stub.serve() as patch:
        patch.setenv("STUDIO_ADMISSION_ENABLED","1")
        patch.setenv("STUDIO_MODEL_ACCOUNT",str(uuid4()))
        patch.setenv("STUDIO_EMBEDDING_ACCOUNT",str(uuid4()))
        assert await worker.run_once(f.sessions,f.worker)
        assert stub.calls["embed/prepare"] == 1
        async with f.sessions() as db:
            row=await one(db,"""SELECT count(DISTINCT scope) scopes,count(*) requests
                FROM studio_provider_permit WHERE run_id=CAST(:id AS uuid)""",id=task["run_id"])
            assert row==dict(scopes=2,requests=3)

