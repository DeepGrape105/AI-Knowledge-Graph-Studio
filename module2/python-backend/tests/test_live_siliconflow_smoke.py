import asyncio
import json
import os
import time

import pytest

from studio.db import one, rows
from studio.worker import run_once
from test_studio import scenario


@pytest.mark.skipif(os.getenv("STUDIO_TEST_SILICONFLOW_SMOKE") != "1" or not os.getenv("SILICONFLOW_API_KEY"),
                    reason="bounded SiliconFlow smoke opt-in and API key required")
@scenario
async def test_bounded_siliconflow_workflow_and_finalize(f):
    task = await f.submit("脑暴：合成验收主题。为水循环提出两个简短概念和一条关系，使用明确术语。")
    started = time.monotonic()
    model = "Qwen/Qwen3-8B"
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("STUDIO_MODEL_URL", "https://api.siliconflow.cn/v1/chat/completions")
        patch.setenv("STUDIO_MODEL_NAME", model)
        patch.setenv("STUDIO_MODEL_KEY", os.environ["SILICONFLOW_API_KEY"])
        patch.setenv("STUDIO_MODEL_NO_THINKING", "1")
        patch.setenv("STUDIO_MODEL_JSON_SCHEMA", "0")
        patch.setenv("STUDIO_MODEL_REQUEST_TIMEOUT", "18")
        patch.setenv("STUDIO_AGENT_RUN_MAX_MODEL_CALLS", "5")
        patch.setenv("STUDIO_AGENT_RUN_MAX_TOKENS", "24000")
        patch.setenv("STUDIO_AGENT_MAX_OUTPUT_TOKENS", "1400")
        async with asyncio.timeout(65):
            assert await run_once(f.sessions, f.worker)
    state = (await f.state())["tasks"][0]
    async with f.sessions() as db:
        budget = await one(db, """SELECT model_calls,charged_tokens FROM studio_run_budget
            WHERE run_id=CAST(:run AS uuid)""", run=task["run_id"])
        attempts = await rows(db, """SELECT s.step_key,a.status,a.error_code,a.total_tokens,a.budget_state
            FROM studio_agent_step_attempt a JOIN studio_agent_step s ON s.id=a.step_id
            WHERE a.run_id=CAST(:run AS uuid) AND a.model_requests=1 ORDER BY a.started_at""", run=task["run_id"])
    print(json.dumps({"provider": "SiliconFlow", "model": model, "elapsed_seconds": round(time.monotonic()-started, 2),
                      "task_status": state["status"], "budget": budget, "attempts": attempts}))
    assert state["status"] == "REVIEW"
    assert 2 <= budget["model_calls"] <= 5
    assert any(a["budget_state"] == "SETTLED" and a["total_tokens"] for a in attempts)
    url, body = f.finalize(state)
    response = await f.client.post(url, json=body)
    assert response.status_code == 200 and response.json()["knowledge_revision"] == 1
