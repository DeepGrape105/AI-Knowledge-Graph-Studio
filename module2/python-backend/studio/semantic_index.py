"""Crash-recoverable background projection. No model calls inside transactions."""
import asyncio
import logging
from uuid import uuid4

from . import local_bge
from .db import execute, one, rows


async def reconcile(sessions, graph=None):
    async with sessions.begin() as db:
        if not (await one(db,"SELECT pg_try_advisory_xact_lock(8240839) AS ok"))["ok"]:
            return
        await execute(db, """DELETE FROM studio_semantic_index i
            WHERE (CAST(:graph AS uuid) IS NULL OR i.graph_id=:graph)
            AND NOT EXISTS (SELECT FROM studio_search_source s
                WHERE (s.graph_id,s.kind,s.object_id)=(i.graph_id,i.kind,i.object_id))""", graph=graph)
        await execute(db, """INSERT INTO studio_semantic_index AS i
            (graph_id,kind,object_id,version,digest,model,state)
            SELECT graph_id,kind,object_id,version,digest,:model,'pending'
            FROM studio_search_source WHERE CAST(:graph AS uuid) IS NULL OR graph_id=:graph
            ON CONFLICT(graph_id,kind,object_id,model) DO UPDATE
            SET version=excluded.version,digest=excluded.digest,state='pending',lease=NULL,
                retry_at=NULL,embedding=NULL,updated_at=now()
            WHERE (i.version,i.digest)<>(excluded.version,excluded.digest)""", model=local_bge.MODEL,graph=graph)


async def claim(sessions, graph=None):
    async with sessions.begin() as db:
        return await rows(db, """WITH work AS (
            SELECT i.graph_id,i.kind,i.object_id,s.body FROM studio_semantic_index i
            JOIN studio_search_source s USING(graph_id,kind,object_id,version,digest)
            WHERE i.model=:model AND (CAST(:graph AS uuid) IS NULL OR i.graph_id=:graph)
              AND (i.state='pending' OR i.retry_at<now())
            ORDER BY i.updated_at,i.kind,i.digest,i.object_id LIMIT 32 FOR UPDATE OF i SKIP LOCKED
        ) UPDATE studio_semantic_index i SET state='working',lease=:lease,
              updated_at=now(),retry_at=now()+interval '2 minutes'
          FROM work w WHERE (i.graph_id,i.kind,i.object_id)=(w.graph_id,w.kind,w.object_id)
          AND i.model=:model RETURNING i.object_id,i.graph_id,i.kind,i.lease,w.body""",
            model=local_bge.MODEL, graph=graph, lease=uuid4())


async def complete(sessions, work, vectors):
    async with sessions.begin() as db:
        if vectors is None:
            await execute(db, """UPDATE studio_semantic_index SET state='failed',lease=NULL,
                retry_at=now()+interval '1 minute' WHERE lease=:lease""",lease=work[0]["lease"])
            return 0
        values = [dict(id=str(w["object_id"]),kind=w["kind"],embedding=v)
                  for w,v in zip(work,vectors,strict=True)]
        result = await execute(db, """UPDATE studio_semantic_index i SET state='ready',
            embedding=v.embedding,lease=NULL,retry_at=NULL,updated_at=now()
            FROM jsonb_to_recordset(:batch) AS v(id uuid,kind text,embedding real[]),
                 studio_search_source s
            WHERE i.lease=:lease AND i.model=:model AND (i.kind,i.object_id)=(v.kind,v.id)
              AND (i.graph_id,i.kind,i.object_id,i.version,i.digest)=
                  (s.graph_id,s.kind,s.object_id,s.version,s.digest)""",
            batch=values,json_fields=("batch",),lease=work[0]["lease"],model=local_bge.MODEL)
        return result.rowcount


async def index_once(sessions, graph=None):
    work = await claim(sessions, graph)
    if not work:
        return 0
    try:
        vectors = await asyncio.to_thread(local_bge.encode,[w["body"] for w in work])
    except Exception:
        await complete(sessions, work, None)
        raise
    await complete(sessions, work, vectors)
    return len(work)


async def maintain(sessions):
    while True:
        try:
            await reconcile(sessions)
            while await index_once(sessions):
                await asyncio.sleep(.1)
        except Exception as exc:
            logging.getLogger(__name__).warning("Vector indexing deferred: %s",type(exc).__name__)
        await asyncio.sleep(30)
