import json
import time

from studio.api import event_stream
from studio.repositories import event
from studio.worker import run_once
from test_studio import scenario


@scenario
async def test_public_activity(f):
    task = await f.submit("脑暴：潮汐")
    state = await f.state()
    assert state["messages"][0]["format"] == "text"
    async with f.sessions.begin() as db:
        await event(db, f.chat, "step", task_id=task["task_id"], run_id=task["run_id"], revision=1,
                    status="RETRY_WAIT", step_key="generate/model", error_code="HTTP_429",
                    next_attempt_at="2026-12-27T10:00:00Z", worker_id="private", tool_arguments="secret")
    stream = event_stream(f.sessions, f.chat, int(state["cursor"]), time.time()+4)
    try:
        frame = await anext(stream)
        item = json.loads(frame.split("data: ")[1])
        assert item["format"] == "activity" and item["stage"] == "waiting" and item["retry_at"]
        assert "private" not in frame and "secret" not in frame and "HTTP_429" not in frame
        assert (await f.state())["tasks"][0]["activity"] == [item]
    finally:
        await stream.aclose()
    assert await run_once(f.sessions, f.worker)
    stages = [a["stage"] for a in (await f.state())["tasks"][0]["activity"]]
    assert stages[-3:] == ["retrieving", "generating", "validating"]


@scenario
async def test_answer_format(f):
    await f.submit("问：当前图谱有多少个概念？")
    assert [m["format"] for m in (await f.state())["messages"]] == ["text", "markdown"]
