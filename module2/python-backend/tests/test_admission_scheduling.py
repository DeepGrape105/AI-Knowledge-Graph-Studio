from uuid import uuid4

import pytest

from studio import worker
from studio.db import execute
from test_step_execution import attach
from test_studio import scenario


async def check_order(f, *, age, optimized, first):
    doc = await attach(f, "# A\n电池用于储能。")
    chat = uuid4()
    response = await f.client.post(f.base, json={"id": str(chat), "title": "Second"})
    assert response.status_code == 200
    f.url = f"{f.base}/{chat}"
    short = await f.submit("脑暴：风能")
    async with f.sessions.begin() as db:
        await execute(db, """UPDATE studio_agent_run SET available_at=statement_timestamp() -
            CASE WHEN id=CAST(:doc AS uuid) THEN :age * interval '1 second' ELSE interval '0 seconds' END
            WHERE id IN (CAST(:doc AS uuid),CAST(:short AS uuid))""",
            doc=doc["run_id"], short=short["run_id"], age=age)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("STUDIO_ADMISSION_ENABLED", "1")
        patch.setenv("STUDIO_ADMISSION_OPTIMIZED", str(int(optimized)))
        patch.setenv("STUDIO_MODEL_CONCURRENCY", "2")
        a = await worker.claim(f.sessions, uuid4())
        assert str(a["id"]) == (doc if first=="doc" else short)["run_id"]
        b = await worker.claim(f.sessions, uuid4())
        assert {str(a["id"]), str(b["id"])} == {doc["run_id"],short["run_id"]}
        document, peer = (a, b) if first=="doc" else (b, a)
        assert document["intent"] == "DOCUMENT"
        assert await worker.document_width(f.sessions, document, 6) == 1
        await worker.produce(f.sessions, peer)
        assert await worker.document_width(f.sessions, document, 6) == 2
        assert await worker.document_width(f.sessions, document, 1) == 1
        await worker.produce(f.sessions, document)


@scenario
async def test_short_head_start_and_idle_borrowing(f):
    await check_order(f, age=1, optimized=True, first="short")


@scenario
async def test_old_document_outranks_new_short_work(f):
    await check_order(f, age=3, optimized=True, first="doc")


@scenario
async def test_v36_switch_keeps_original_order(f):
    await check_order(f, age=1, optimized=False, first="doc")

