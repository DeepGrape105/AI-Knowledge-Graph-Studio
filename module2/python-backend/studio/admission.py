"""One PostgreSQL row per provider/account/model serializes short quota decisions."""
import asyncio
import logging
import math
import os
from contextvars import ContextVar
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from time import monotonic, perf_counter
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from .db import Problem, execute, fingerprint, one
from .retry_policy import DOCUMENT_RETRY, rate_limit_hint
from .runtime_telemetry import runtime_log

planning_scope = ContextVar("planning_scope", default=None)
logger = logging.getLogger(__name__)


def optimized():
    return os.getenv("STUDIO_ADMISSION_ENABLED") == "1" and os.getenv("STUDIO_ADMISSION_OPTIMIZED", "1") == "1"


@asynccontextmanager
async def registration(sessions, policy):
    start = perf_counter()
    async with sessions.begin() as db:
        yield db
    if policy:
        runtime_log(logger, logging.INFO, "admission_transaction", scope=policy.scope,
                    transaction_ms=round((perf_counter()-start)*1000,3))


@dataclass(frozen=True)
class Policy:
    scope: str
    concurrency: int
    rpm: float
    tpm: float
    requests: int
    tokens: int
    timeout: float

    @classmethod
    def configured(cls, endpoint, kind, model):
        if os.getenv("STUDIO_ADMISSION_ENABLED", "0") != "1":
            return None
        prefix = "STUDIO_EMBEDDING_" if kind == "embedding" else "STUDIO_MODEL_"
        provider = os.getenv(prefix + "PROVIDER") or urlsplit(endpoint).hostname
        account = os.getenv(prefix + "ACCOUNT") or "default"
        scope = fingerprint([provider, account, model])
        def setting(key, default):
            return os.getenv(prefix + key) or os.getenv("STUDIO_ADMISSION_" + key, default)
        policy = cls(scope, int(setting("CONCURRENCY", 3)), float(setting("RPM", 120)),
                     float(setting("TPM", 1200000)), int(setting("REQUEST_BURST", 10)),
                     int(setting("TOKEN_BURST", 180000)), float(os.getenv("STUDIO_MODEL_REQUEST_TIMEOUT", "60")))
        if not all(math.isfinite(n) and n > 0 for n in policy.limits + (policy.timeout,)):
            raise ValueError("Invalid admission policy")
        return policy

    @property
    def limits(self):
        return self.concurrency, self.rpm, self.tpm, self.requests, self.tokens


@dataclass(frozen=True)
class Permit:
    id: UUID
    scope: str
    owner: UUID
    sessions: object
    deadline: float


class QuotaTooSmall(Exception):
    pass


async def acquire(db, sessions, policy, cost, owner, *, run=None, step=None, attempt=None, request=None):
    if cost > policy.tokens:
        raise QuotaTooSmall()
    start = perf_counter()
    scope = policy.scope
    fast = optimized()
    lock_sql = "SELECT * FROM studio_provider_scope WHERE scope=:scope FOR UPDATE"
    bucket = await one(db, lock_sql, scope=scope) if fast else None
    if not bucket:
        await execute(db, """INSERT INTO studio_provider_scope
            (scope,concurrency_limit,rpm,tpm,request_capacity,token_capacity,requests_left,tokens_left)
            VALUES (:scope,:c,:rpm,:tpm,:rc,:tc,CAST(:rc AS integer),CAST(:tc AS bigint)) ON CONFLICT DO NOTHING""",
            scope=scope,c=policy.concurrency,rpm=policy.rpm,tpm=policy.tpm,rc=policy.requests,tc=policy.tokens)
        bucket = await one(db, lock_sql, scope=scope)
    lock_ms = (perf_counter()-start)*1000
    if tuple(bucket[k] for k in ("concurrency_limit","rpm","tpm","request_capacity","token_capacity")) != policy.limits:
        raise Problem(503,"模型额度配置不一致",code="PROVIDER_POLICY_MISMATCH")
    stamp = monotonic()
    if fast:
        # New statement after locking: observe prior holder's commit. Sibling
        # CTEs share a snapshot, so explicitly exclude the rows being reaped.
        active = await one(db, """WITH tick AS MATERIALIZED (SELECT clock_timestamp() AS ts),
            reap AS (UPDATE studio_provider_permit SET expired=true,released_at=tick.ts FROM tick
                WHERE scope=:scope AND released_at IS NULL AND expires_at<=tick.ts)
            SELECT ts,count(p.id) AS n,min(p.expires_at) AS earliest FROM tick
            LEFT JOIN studio_provider_permit p ON p.scope=:scope AND p.released_at IS NULL
                AND p.expires_at>ts GROUP BY ts""", scope=scope)
        now = active["ts"]
    else:
        now = (await one(db,"SELECT clock_timestamp() AS ts"))["ts"]
        await execute(db, """UPDATE studio_provider_permit SET expired=true,released_at=:now
            WHERE scope=:scope AND released_at IS NULL AND expires_at<=:now""", scope=scope,now=now)
        active = await one(db, """SELECT count(*) AS n,min(expires_at) AS earliest FROM studio_provider_permit
            WHERE scope=:scope AND released_at IS NULL""",scope=scope)
    elapsed = max(0,(now-bucket["refreshed_at"]).total_seconds())
    requests = min(policy.requests,bucket["requests_left"]+elapsed*policy.rpm/60)
    tokens = min(policy.tokens,bucket["tokens_left"]+elapsed*policy.tpm/60)
    delays = {"rpm":(1-requests)*60/policy.rpm,"tpm":(cost-tokens)*60/policy.tpm}
    if bucket["cooldown_until"]:
        delays["cooldown"] = (bucket["cooldown_until"]-now).total_seconds()
    if active["n"] >= policy.concurrency:
        delays["concurrency"] = min(1.0,(active["earliest"]-now).total_seconds())
    reason = max(delays,key=delays.get)
    due = None
    permit = None
    run_id = run["id"] if run else None
    if delays[reason] > 0:
        due = now + timedelta(seconds=max(.25,delays[reason]))
    else:
        reason = None
        requests -= 1
        tokens -= cost
        permit = Permit(uuid4(),scope,owner,sessions,stamp+policy.timeout)
        await execute(db, """INSERT INTO studio_provider_permit
            (id,scope,owner_id,run_id,generation,step_id,attempt_no,reserved_tokens,expires_at)
            VALUES (:id,:scope,:owner,:run,:generation,:step,:attempt,:cost,:expiry)""",
            id=permit.id,scope=scope,owner=owner,run=run_id,generation=run["generation"] if run else None,
            step=step,attempt=attempt,cost=cost,expiry=now+timedelta(seconds=policy.timeout+2))
    await execute(db, """UPDATE studio_provider_scope SET requests_left=:r,tokens_left=:t,
        refreshed_at=:now WHERE scope=:scope""",scope=scope,r=requests,t=tokens,now=now)
    await execute(db, """INSERT INTO studio_provider_decision
        (scope,run_id,step_id,request_id,reason,retry_at,lock_ms,admission_ms)
        VALUES (:scope,:run,:step,:request,:reason,:due,:lock,:elapsed)""",
        scope=scope,run=run_id,step=step,request=request,reason=reason,due=due,
        lock=lock_ms,elapsed=(perf_counter()-start)*1000)
    return permit, due, now


async def finish(permit, response):
    # A lost response keeps the permit occupied until expiry. Never refund the
    # rate buckets from reported usage: upstream limits can count max_tokens.
    if response is None:
        return False
    actual = None
    try:
        actual = response.json().get("usage",{}).get("total_tokens")
    except (ValueError,AttributeError):
        pass
    if type(actual) is not int or not 0 < actual < 2**31:
        actual = None
    async with permit.sessions.begin() as db:
        await one(db,"SELECT scope FROM studio_provider_scope WHERE scope=:scope FOR UPDATE",scope=permit.scope)
        released = await one(db, """UPDATE studio_provider_permit SET released_at=clock_timestamp(),
            actual_tokens=:actual,http_status=:status WHERE id=:id AND scope=:scope AND owner_id=:owner
            AND released_at IS NULL AND expires_at>clock_timestamp() RETURNING released_at""",
            actual=actual,status=response.status_code,id=permit.id,scope=permit.scope,owner=permit.owner)
        if not released:
            return False
        if response.status_code == 429:
            delay = DOCUMENT_RETRY.retry_after_seconds(response.headers.get("Retry-After") or rate_limit_hint(response) or "5",released["released_at"])
            await execute(db, """UPDATE studio_provider_scope SET cooldown_until=greatest(cooldown_until,:due)
                WHERE scope=:scope""",scope=permit.scope,due=released["released_at"]+timedelta(seconds=max(1,delay)))
        return True


async def planner_permit(policy,cost):
    sessions, owner, request, deadline = planning_scope.get()
    try:
        async with asyncio.timeout_at(deadline):
            while True:
                async with registration(sessions,policy) as db:
                    permit,due,now = await acquire(db,sessions,policy,cost,owner,request=request)
                if permit:
                    return permit
                await asyncio.sleep((due-now).total_seconds())
    except QuotaTooSmall as error:
        raise Problem(503,"单次模型请求超过令牌桶容量",code="PROVIDER_CAPACITY") from error
    except TimeoutError as error:
        raise Problem(503,"模型额度繁忙，请稍后使用原请求 ID 重试",code="PROVIDER_BUSY") from error

