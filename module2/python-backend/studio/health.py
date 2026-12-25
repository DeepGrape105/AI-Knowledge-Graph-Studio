import asyncio

from .db import database
from .migrate import require_schema


async def main():
    engine, _ = database()
    try:
        await require_schema(engine)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
