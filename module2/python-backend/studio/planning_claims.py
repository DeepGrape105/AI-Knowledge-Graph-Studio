import asyncio

from .db import Problem, execute, one
from .repositories import chat

LEASE_SECONDS = 30
POLL_SECONDS = 0.2
WAIT_SECONDS = 32


async def replay(db, chat_id, request_id, digest):
    prior = await one(db, """SELECT fingerprint,response FROM studio_chat_message
        WHERE chat_id=:chat AND request_id=:request""", chat=chat_id, request=request_id)
    if prior and prior["fingerprint"] != digest:
        raise Problem(409, "请求 ID 已用于另一条消息")
    return prior["response"] if prior else None


async def wait_for_claim(sessions, graph_id, chat_id, owner, request_id, digest, token):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + WAIT_SECONDS
    while True:
        async with sessions.begin() as db:
            # The receipt and lease are checked under the same lock used for dispatch.
            await chat(db, graph_id, chat_id, owner, lock=True)
            previous = await replay(db, chat_id, request_id, digest)
            if previous is not None:
                return previous
            current = await one(db, """SELECT fingerprint FROM studio_message_planning_claim
                WHERE chat_id=:chat AND request_id=:request""", chat=chat_id, request=request_id)
            if current and current["fingerprint"] != digest:
                raise Problem(409, "请求 ID 已用于另一条消息")
            claimed = await one(db, """INSERT INTO studio_message_planning_claim
                (chat_id,request_id,fingerprint,lease_token,lease_until)
                VALUES (:chat,:request,:digest,:token,clock_timestamp() + :seconds * interval '1 second')
                ON CONFLICT (chat_id,request_id) DO UPDATE SET
                    lease_token=excluded.lease_token,
                    lease_until=clock_timestamp() + :seconds * interval '1 second'
                WHERE studio_message_planning_claim.lease_until <= clock_timestamp()
                RETURNING lease_token""", chat=chat_id, request=request_id, digest=digest, token=token,
                                seconds=LEASE_SECONDS)
            if claimed:
                return None
        if loop.time() >= deadline:
            raise Problem(503, "该请求仍在规划，请使用同一请求 ID 重试")
        await asyncio.sleep(POLL_SECONDS)


async def require_claim(db, chat_id, request_id, token):
    lease = await one(db, """SELECT lease_token FROM studio_message_planning_claim
        WHERE chat_id=:chat AND request_id=:request AND lease_token=:token
        AND lease_until > clock_timestamp()""", chat=chat_id, request=request_id, token=token)
    if lease is None:
        raise Problem(503, "规划租约已过期，请使用同一请求 ID 重试")


async def complete_claim(db, chat_id, request_id, token):
    await execute(db, """DELETE FROM studio_message_planning_claim
        WHERE chat_id=:chat AND request_id=:request AND lease_token=:token""",
                  chat=chat_id, request=request_id, token=token)


async def release_claim(db, chat_id, request_id, token):
    # Keep the fingerprint bound to this request ID while making a retry eligible.
    await execute(db, """UPDATE studio_message_planning_claim SET lease_until=clock_timestamp()
        WHERE chat_id=:chat AND request_id=:request AND lease_token=:token""",
                  chat=chat_id, request=request_id, token=token)
