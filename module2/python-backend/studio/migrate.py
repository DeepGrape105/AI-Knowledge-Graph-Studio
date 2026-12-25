import asyncio
import hashlib
import zlib
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text

from .db import database


@dataclass(frozen=True)
class Migration:
    number: int
    name: str
    sql: str
    sha256: str

    def flyway_checksum(self) -> int:
        # Flyway computes signed CRC32 over the UTF-8 lines without their terminators.
        content = self.sql.removeprefix("\ufeff").replace("\n", "").replace("\r", "")
        checksum = zlib.crc32(content.encode("utf-8"))
        return checksum if checksum < 2**31 else checksum - 2**32


def migrations():
    directory = Path(__file__).resolve().with_name("migrations")
    scripts = []
    for path in directory.glob("V*__*.sql"):
        sql = path.read_bytes().decode("utf-8").replace("\r\n", "\n")
        scripts.append(Migration(int(path.name.split("__", 1)[0][1:]), path.name, sql,
                                 hashlib.sha256(sql.encode("utf-8")).hexdigest()))
    scripts.sort(key=lambda script: script.number)
    if len(scripts) < 31 or [script.number for script in scripts] != list(range(1, len(scripts) + 1)):
        raise RuntimeError("Studio migration files are missing or out of order")
    return scripts


async def require_baseline(conn):
    if not await conn.scalar(text("SELECT to_regprocedure('v1_assertion_applied_producer_lock_v23()') IS NOT NULL")):
        raise RuntimeError("The V23 database baseline is missing")


async def applied_migrations(conn):
    return dict((await conn.execute(text("SELECT version, sha256 FROM studio_python_migration"))).all())


async def flyway_migrations(conn, scripts):
    if not await conn.scalar(text("SELECT to_regclass('flyway_schema_history') IS NOT NULL")):
        return []
    records = (await conn.execute(text("""SELECT version, type, script, checksum, success
        FROM flyway_schema_history ORDER BY installed_rank"""))).mappings()
    baseline = []
    for record in records:
        if not record["success"]:
            raise RuntimeError("The legacy Flyway ledger contains a failed migration")
        if (record["type"], record["version"]) in {("SCHEMA", None), ("BASELINE", "0")}:
            if baseline:
                raise RuntimeError("Unexpected marker in the legacy Flyway migration order")
            continue
        index = len(baseline)
        if index >= 23:
            raise RuntimeError("The legacy Flyway ledger has migrations beyond V23")
        script = scripts[index]
        if (record["type"], record["version"], record["script"], record["checksum"]) != (
                "SQL", str(script.number), script.name, script.flyway_checksum()):
            raise RuntimeError(f"The legacy Flyway ledger does not match {script.name}")
        baseline.append(script)
    return baseline


async def require_schema(engine):
    async with engine.connect() as conn:
        await require_baseline(conn)
        expected = {script.name: script.sha256 for script in migrations()}
        if await applied_migrations(conn) != expected:
            raise RuntimeError("Python database migration versions or checksums do not match this image")


async def migrate(engine):
    scripts = migrations()
    async with engine.begin() as conn:
        await conn.execute(text("SELECT pg_advisory_xact_lock(8240824)"))
        await conn.execute(text("""
            CREATE TABLE IF NOT EXISTS studio_python_migration (
                version text PRIMARY KEY, sha256 text NOT NULL, applied_at timestamptz DEFAULT now()
            )
        """))
        applied = await applied_migrations(conn)
        adopted = {script.name: script.sha256 for script in await flyway_migrations(conn, scripts)}
        recorded = adopted | applied
        prefix = {script.name: script.sha256 for script in scripts[:len(recorded)]}
        if recorded != prefix:
            raise RuntimeError("Migration versions or checksums do not match the ordered migrations in this image")
        if len(recorded) >= 23:
            await require_baseline(conn)
        driver = (await conn.get_raw_connection()).driver_connection
        for script in scripts:
            if script.name in applied:
                continue
            if script.name not in adopted:
                await driver.execute(script.sql)
            await conn.execute(text("INSERT INTO studio_python_migration(version, sha256) VALUES (:v, :sha)"),
                               {"v": script.name, "sha": script.sha256})
        await require_baseline(conn)


async def main():
    engine, _ = database()
    try:
        await migrate(engine)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
