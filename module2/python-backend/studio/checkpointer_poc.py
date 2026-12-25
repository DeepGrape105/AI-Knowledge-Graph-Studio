"""Explicitly enabled experiment. Its schema and driver are separate from Studio migrations."""

import argparse
import asyncio
import hashlib
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID

import psycopg
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from .db import database, fingerprint
from .step_executor import LeaseLost
from .worker import CheckpointUnavailable, run_once
from .workflow import builder, workflow

SCHEMA = "studio_checkpoint_poc"
WORKFLOW_VERSION = "studio-dag-poc-v1"
CONTROL = f"{SCHEMA}.run_epochs"


def conninfo(engine):
    return engine.url.set(drivername="postgresql").render_as_string(hide_password=False)


def new_pool(dsn):
    return AsyncConnectionPool(dsn, kwargs={"autocommit": True, "row_factory": dict_row,
                                           "options": f"-c search_path={SCHEMA},public"},
                               min_size=0, max_size=2, timeout=4, open=False)


async def setup(pool):
    async with pool.connection() as conn:
        await conn.execute("SELECT pg_advisory_lock(8240902)")
        try:
            await conn.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
            await AsyncPostgresSaver(conn).setup()
            await conn.execute(f"""CREATE TABLE IF NOT EXISTS {CONTROL} (
                run_id uuid PRIMARY KEY, revision integer NOT NULL, workflow_version text NOT NULL,
                checkpoint_epoch bigint NOT NULL CHECK (checkpoint_epoch > 0), input_profile text NOT NULL
            )""")
        finally:
            await conn.execute("SELECT pg_advisory_unlock(8240902)")


@dataclass(frozen=True)
class Lease:
    run_id: UUID
    chat_id: UUID
    revision: int
    generation: int
    owner: UUID

    @classmethod
    def from_run(cls, run):
        return cls(run["id"], run["chat_id"], run["revision"], run["generation"], run["lease_owner"])

    async def lock(self, conn):
        # Lock in the same order as Worker.guard. Check the clock after any lock wait.
        await conn.execute("SELECT id FROM public.studio_chat WHERE id=%s FOR UPDATE", (self.chat_id,))
        await conn.execute("SELECT id FROM public.studio_agent_run WHERE id=%s FOR UPDATE", (self.run_id,))
        result = await conn.execute("""SELECT r.id FROM public.studio_agent_run r
            JOIN public.studio_agent_task t ON t.id=r.task_id
            WHERE r.id=%s AND r.revision=%s AND r.generation=%s AND r.lease_owner=%s AND t.chat_id=%s
            AND r.status='RUNNING' AND r.lease_until>clock_timestamp() AND t.revision=r.revision
            AND t.status='WORKING'""", (self.run_id, self.revision, self.generation, self.owner, self.chat_id))
        if not await result.fetchone():
            raise LeaseLost


@dataclass(frozen=True)
class Thread:
    lease: Lease
    version: str
    epoch: int

    @property
    def id(self):
        return f"{self.lease.run_id}:{self.lease.revision}:{self.version}:{self.epoch}"


class FencedSaver(AsyncPostgresSaver):
    def __init__(self, pool, thread):
        serde = JsonPlusSerializer(allowed_msgpack_modules=[("asyncpg.pgproto.pgproto", "UUID"),
                                                             ("studio.chunk_runtime", "ChunkBatch"),
                                                             ("studio.step_executor", "StepInput")])
        super().__init__(pool, serde=serde)
        self.thread = thread

    def check_scope(self, config):
        scope = config["configurable"]
        if scope["thread_id"] != self.thread.id or scope.get("checkpoint_ns", "") != "":
            raise LeaseLost

    def checksum(self, checkpoint):
        # Checkpoint blobs preserve the order within each channel value. SQL read order
        # between channels is unspecified. Seal the decoded payload to catch missing blobs.
        channels = checkpoint["channel_values"]
        _, blob = self.serde.dumps_typed((checkpoint["id"], sorted(channels.items()),
                                        sorted(checkpoint["channel_versions"].items())))
        return hashlib.sha256(blob).hexdigest()

    @asynccontextmanager
    async def fenced(self, config):
        self.check_scope(config)
        lease = self.thread.lease
        async with self.conn.connection() as conn, conn.transaction():
            await lease.lock(conn)
            cursor = await conn.execute(f"""SELECT checkpoint_epoch FROM {CONTROL}
                WHERE run_id=%s AND revision=%s AND workflow_version=%s AND checkpoint_epoch=%s""",
                                        (lease.run_id, lease.revision, self.thread.version, self.thread.epoch))
            if not await cursor.fetchone():
                raise LeaseLost
            # The native saver borrows this exact connection, including its outer transaction.
            yield AsyncPostgresSaver(conn, serde=self.serde)

    async def aput(self, config, checkpoint, metadata, new_versions):
        metadata = {**metadata, "poc_checksum": self.checksum(checkpoint)}
        async with self.fenced(config) as saver:
            return await saver.aput(config, checkpoint, metadata, new_versions)

    async def aput_writes(self, config, writes, task_id, task_path=""):
        async with self.fenced(config) as saver:
            await saver.aput_writes(config, writes, task_id, task_path)

    async def aget_tuple(self, config):
        self.check_scope(config)
        return await super().aget_tuple(config)


class CheckpointerPOC:
    def __init__(self, pool):
        self.pool = pool
        self.last_mode = None
        self.callbacks = []
        self.ledger_reads = 0

    async def rotate(self, conn, lease, previous, profile):
        epoch = previous + 1
        await conn.execute(f"""INSERT INTO {CONTROL}(run_id,revision,workflow_version,checkpoint_epoch,input_profile)
            VALUES (%s,%s,%s,%s,%s) ON CONFLICT (run_id) DO UPDATE SET revision=excluded.revision,
            workflow_version=excluded.workflow_version,checkpoint_epoch=excluded.checkpoint_epoch,
            input_profile=excluded.input_profile""", (lease.run_id, lease.revision, WORKFLOW_VERSION, epoch, profile))
        return Thread(lease, WORKFLOW_VERSION, epoch)

    async def target(self, agent):
        run = agent.run
        lease = Lease.from_run(run)
        profile = fingerprint([run["base_knowledge_revision"], run["instructions"], run["dependency_results"],
                               agent.model_profile(), agent.embedding_profile()])
        async with self.pool.connection() as conn, conn.transaction():
            await lease.lock(conn)
            cursor = await conn.execute(f"SELECT * FROM {CONTROL} WHERE run_id=%s", (lease.run_id,))
            previous = await cursor.fetchone()
            epoch = previous["checkpoint_epoch"] if previous else 0
            if not run["reclaimed"]:
                # Planned slices and deferred retries must recalculate readiness from the ledger.
                return await self.rotate(conn, lease, epoch, profile), "new", profile
            compatible = (previous and previous["revision"] == lease.revision
                          and previous["workflow_version"] == WORKFLOW_VERSION and previous["input_profile"] == profile)
            if compatible:
                self.ledger_reads += 1
                waits = await conn.execute("""SELECT 1 FROM public.studio_agent_step WHERE task_id=%s AND revision=%s
                    AND status='RETRY_WAIT' AND error_code IS DISTINCT FROM 'WORKER_LOST' LIMIT 1""",
                                           (run["task_id"], lease.revision))
                if not await waits.fetchone():
                    return Thread(lease, WORKFLOW_VERSION, epoch), "resume", profile
            return await self.rotate(conn, lease, epoch, profile), "fallback", profile

    async def invoke(self, agent, concurrency):
        config = {"max_concurrency": concurrency, "callbacks": self.callbacks}
        try:
            thread, mode, profile = await self.target(agent)
            if mode == "fallback":
                self.last_mode = mode
                return await workflow.ainvoke({}, config=config, context=agent)
            saver = FencedSaver(self.pool, thread)
            config["configurable"] = {"thread_id": thread.id, "checkpoint_ns": ""}
            if mode == "resume":
                try:
                    saved = await saver.aget_tuple(config)
                    valid = saved and saved.metadata.get("poc_checksum") == saver.checksum(saved.checkpoint)
                except (KeyError, ValueError, TypeError):
                    valid = False
                if not valid:
                    async with self.pool.connection() as conn, conn.transaction():
                        await thread.lease.lock(conn)
                        await self.rotate(conn, thread.lease, thread.epoch, profile)
                    self.last_mode = "fallback"
                    config.pop("configurable")
                    return await workflow.ainvoke({}, config=config, context=agent)
            self.last_mode = mode
            # LangGraph's max_concurrency also gates saver jobs. Limit only business
            # branches so an active sibling cannot starve a completed branch's write.
            agent.branch_limit = asyncio.Semaphore(concurrency)
            config.pop("max_concurrency")
            return await builder.compile(checkpointer=saver).ainvoke(None if mode == "resume" else {},
                       config=config, context=agent, durability="sync")
        except (psycopg.Error, PoolTimeout) as error:
            raise CheckpointUnavailable("Checkpoint storage requires lease recovery") from error


async def entrypoint(command):
    from uuid import uuid4

    engine, sessions = database()
    try:
        async with new_pool(conninfo(engine)) as pool:
            if command == "setup":
                await setup(pool)
            else:
                await run_once(sessions, uuid4(), checkpoint_poc=CheckpointerPOC(pool))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("setup", "run-once"))
    asyncio.run(entrypoint(parser.parse_args().command))
