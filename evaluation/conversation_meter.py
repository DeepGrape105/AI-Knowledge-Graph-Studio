"""Meter HTTP at transport entry, before sending bytes. Local SQLite survives process death."""
import json
import sqlite3
import time
from contextlib import contextmanager
from unittest.mock import patch

import httpx


class LimitReached(httpx.RequestError):
    pass


def parse(text):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def decode(text):
    payload = parse(text)
    chunks = [payload] if payload else [parse(s[5:]) for s in text.splitlines() if s.startswith("data:")]
    usage, parts = None, []
    for part in chunks:
        if not isinstance(part,dict):
            continue
        usage = part.get("usage") or usage
        for c in part.get("choices") or []:
            message = c.get("message") or c.get("delta") or {}
            parts.append(message.get("content") or "")
    count = usage.get("total_tokens") if isinstance(usage,dict) else None
    return (count if type(count) is int and count>0 else None), parse("".join(parts))


class Meter:
    def __init__(self, path, phase, endpoint):
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("""CREATE TABLE IF NOT EXISTS attempts(
            id INTEGER PRIMARY KEY,phase INTEGER,turn TEXT,source TEXT,request TEXT,
            reserved INTEGER,debit INTEGER,state TEXT,status INTEGER,response TEXT,ms INTEGER)""")
        self.phase, self.endpoint = phase, httpx.URL(endpoint)
        self.turn, self.blocked = None, False

    def totals(self):
        return self.db.execute("""SELECT count(*),coalesce(sum(debit),0),
            coalesce(sum(CASE WHEN phase=1 THEN debit ELSE 0 END),0) FROM attempts""").fetchone()

    def reserve(self, body):
        cost = len(json.dumps(body,ensure_ascii=False).encode()) + body["max_tokens"] + 512
        system = body["messages"][0]["content"]
        source = ("llm_planner" if "PlannerDraft" in system else "research" if body.get("tools")
                  else "answer" if "Markdown" in system and "只用" in system else "candidate")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            calls, total, first = self.totals()
            if (self.blocked or not self.turn or calls>=50 or total+cost>250000
                    or (self.phase==1 and first+cost>80000)):
                self.blocked=True
                raise LimitReached("experiment budget exhausted")
            row = self.db.execute("""INSERT INTO attempts(phase,turn,source,request,reserved,debit,state)
                     VALUES(?,?,?,?,?,?,'UNKNOWN')""",
                     (self.phase,self.turn,source,json.dumps(body,ensure_ascii=False),cost,cost))
            self.db.commit()
            return row.lastrowid
        except BaseException:
            self.db.rollback()
            raise

    def finish(self, seq, status, text, start, complete):
        used,_ = decode(text) if complete else (None,None)
        self.db.execute("""UPDATE attempts SET state=?,status=?,response=?,ms=?,debit=coalesce(?,reserved)
              WHERE id=?""",("KNOWN" if used else "UNKNOWN",status,text,int(1000*(time.monotonic()-start)),used,seq))
        _,total,first=self.totals()
        if total>250000 or first>80000:
            self.blocked=True

    def calls(self):
        rows=self.db.execute("SELECT * FROM attempts WHERE turn=? ORDER BY id",(self.turn,))
        result=[]
        for r in rows:
            d=dict(zip([c[0] for c in rows.description],r))
            d["request"]=json.loads(d["request"])
            d["parsed"]=decode(d["response"] or "")[1]
            result.append(d)
        return result

    @contextmanager
    def intercept(self):
        original=httpx.AsyncHTTPTransport.handle_async_request
        meter=self

        async def guarded(transport, request):
            body=json.loads(request.content)
            if (request.url!=meter.endpoint or request.method!="POST" or request.url.scheme!="https"
                    or body.get("model")!="Qwen/Qwen3-8B" or type(body.get("max_tokens")) is not int
                    or not 0<body["max_tokens"]<=16000):
                raise LimitReached("unexpected upstream request")
            request.headers["accept-encoding"]="identity"
            start=time.monotonic()
            seq=meter.reserve(body)
            try:
                response=await original(transport,request)
            except BaseException as exc:
                meter.finish(seq,None,type(exc).__name__,start,False)
                raise
            stream=response.stream

            class Capture(httpx.AsyncByteStream):
                async def __aiter__(self):
                    chunks=bytearray()
                    complete=False
                    try:
                        async for chunk in stream:
                            chunks.extend(chunk)
                            yield chunk
                        complete=True
                    finally:
                        meter.finish(seq,response.status_code,chunks.decode("utf8","replace"),start,complete)

                async def aclose(self):
                    await stream.aclose()

            response.stream=Capture()
            return response

        with patch.object(httpx.AsyncHTTPTransport,"handle_async_request",guarded):
            yield
