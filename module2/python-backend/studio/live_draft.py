"""Transient user-facing previews, separate from the replayable event journal."""
import asyncio
import json
import logging
import os
from contextvars import ContextVar
from time import monotonic

import httpx
from pydantic_core import from_json

from .db import execute
from .relation_quality import coded

CHANNEL = "studio_draft_preview"
preview = ContextVar("preview", default=None)
log = logging.getLogger(__name__)


def enabled():
    return os.getenv("STUDIO_STREAM_DRAFTS") == "1"


def public_text(value, limit=160):
    if not isinstance(value, str) or any(ch in value for ch in "<>{}"):
        return ""
    return " ".join(value.split())[:limit]


def project(text):
    """Read only public proposal fields. Never stream the raw JSON or reasoning deltas."""
    try:
        data = from_json(text, allow_partial="trailing-strings")
    except ValueError:
        return {}
    if not isinstance(data, dict) or data.get("stop"):
        return {}
    result = {}
    if intro := public_text(data.get("overview")):
        result["overview"] = intro
    for group, fields in (("concepts", ("label", "definition")),
                          ("relations", ("source", "label", "target")),
                          ("assertions", ("description",))):
        values = data.get(group)
        if not isinstance(values, list):
            continue
        clean = []
        for item in values:
            if not isinstance(item, dict):
                continue
            row = [public_text(item.get(k), 240 if k in ("definition","description") else 80) for k in fields]
            if group == "relations" and (not row[2] or not row[1] or coded(row[1])):
                continue
            if row[0]:
                clean.append(row)
        if clean:
            result[group] = clean[-2:]
            result[group+"_count"] = len(clean)
    return result


async def publish(agent, snapshot):
    run = agent.run
    payload = json.dumps(dict(chat_id=str(run["chat_id"]), task_id=str(run["task_id"]),
                         run_id=str(run["id"]), revision=run["revision"], format="draft", **snapshot),
                         ensure_ascii=False)
    if len(payload.encode()) >= 7900:
        return
    try:
        async with asyncio.timeout(0.4), agent.sessions.begin() as db:
            await execute(db, """SELECT pg_notify(:channel,:data) FROM studio_agent_run
                WHERE id=:id AND generation=:generation AND status='RUNNING'
                  AND lease_owner=:owner AND lease_until>clock_timestamp()""",
                channel=CHANNEL, data=payload, id=run["id"], generation=run["generation"], owner=run["lease_owner"])
    except Exception as error:
        log.warning("Preview skipped (%s)", type(error).__name__)


async def stream_response(client, endpoint, headers, body):
    async with client.stream("POST", endpoint, headers=headers, json=body) as response:
        if not response.is_success or "text/event-stream" not in response.headers.get("content-type",""):
            await response.aread()
            return response
        parts = []
        result = {}
        reason = None
        last = None
        since = 0
        async for line in response.aiter_lines():
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if raw == "[DONE]":
                break
            if not raw:
                continue
            packet = json.loads(raw)
            if packet.get("error"):
                raise ValueError("模型流返回错误")
            for key in ("model", "usage", "id", "created"):
                if packet.get(key) is not None:
                    result[key] = packet[key]
            for choice in packet.get("choices") or []:
                if choice.get("index", 0) != 0:
                    continue
                reason = choice.get("finish_reason") or reason
                fragment = (choice.get("delta") or {}).get("content")
                if isinstance(fragment,str) and fragment:
                    parts.append(fragment)
                    # Coalesce fast bursts, without waiting for a complete concept or response.
                    if monotonic()-since >= 0.07:
                        since = monotonic()
                        snapshot = project("".join(parts))
                        if snapshot and snapshot != last:
                            await preview.get()(snapshot)
                            last = snapshot
        if not reason:
            raise httpx.RemoteProtocolError("模型流提前中断")
        content = "".join(parts)
        final = project(content)
        if final and final != last and reason == "stop":
            await preview.get()(final)
        result["choices"] = [{"message":{"role":"assistant","content":content},"finish_reason":reason}]
        return httpx.Response(response.status_code, request=response.request, json=result,
                              headers={k:v for k,v in response.headers.items() if k.startswith("x-ratelimit")})


class Hub:
    """One PostgreSQL listener per API process, with per-chat bounded queues."""
    def __init__(self):
        self.clients = {}

    def receive(self, conn, pid, channel, data):
        chat = json.loads(data)["chat_id"]
        for queue in self.clients.get(chat, ()):
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(data)

    async def listen(self, engine):
        while True:
            try:
                async with engine.connect() as connection:
                    driver = (await connection.get_raw_connection()).driver_connection
                    await driver.add_listener(CHANNEL, self.receive)
                    try:
                        while not driver.is_closed():
                            await asyncio.sleep(1)
                    finally:
                        if not driver.is_closed():
                            await driver.remove_listener(CHANNEL, self.receive)
            except Exception as error:
                log.warning("Preview listener reconnecting (%s)", type(error).__name__)
                await asyncio.sleep(2)

    async def merge(self, chat_id, source):
        key = str(chat_id)
        queue = asyncio.Queue(6)
        self.clients.setdefault(key, set()).add(queue)
        durable = asyncio.create_task(anext(source))
        transient = asyncio.create_task(queue.get())
        try:
            while True:
                done, _ = await asyncio.wait((durable, transient), return_when=asyncio.FIRST_COMPLETED)
                if durable in done:
                    try:
                        frame = durable.result()
                    except StopAsyncIteration:
                        return
                    durable = asyncio.create_task(anext(source))
                    yield frame
                if transient in done:
                    data = transient.result()
                    transient = asyncio.create_task(queue.get())
                    yield f"event: draft\ndata: {data}\n\n"
        finally:
            self.clients[key].remove(queue)
            if not self.clients[key]:
                del self.clients[key]
            durable.cancel()
            transient.cancel()
            await asyncio.gather(durable, transient, return_exceptions=True)
            await source.aclose()
