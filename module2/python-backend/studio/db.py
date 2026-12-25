import hashlib
import json
import os
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine


class Problem(Exception):
    def __init__(self, status: int, detail: str, *, code: str | None = None):
        self.status = status
        self.detail = detail
        self.code = code


def database():
    url = os.getenv("STUDIO_DATABASE_URL") or URL.create(
        "postgresql+asyncpg", host=os.environ["STUDIO_DB_HOST"], port=int(os.getenv("STUDIO_DB_PORT", "5432")),
        database=os.environ["STUDIO_DB_NAME"], username=os.environ["STUDIO_DB_USER"],
        password=os.environ["STUDIO_DB_PASSWORD"],
    )
    engine = create_async_engine(url, pool_pre_ping=True, hide_parameters=True)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def execute(db: AsyncSession, sql: str, *, json_fields=(), **params):
    query = text(sql)
    if json_fields:
        query = query.bindparams(*(bindparam(name, type_=JSONB) for name in json_fields))
    return await db.execute(query, params)


async def rows(db: AsyncSession, sql: str, **params):
    return [dict(row) for row in (await execute(db, sql, **params)).mappings()]


async def one(db: AsyncSession, sql: str, **params):
    row = (await execute(db, sql, **params)).mappings().one_or_none()
    return dict(row) if row is not None else None


def fingerprint(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()
