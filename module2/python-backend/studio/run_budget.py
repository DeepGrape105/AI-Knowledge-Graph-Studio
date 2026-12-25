import os

from .db import execute, one
from .documents import MAX_CHUNKS
from .provider import RunBudgetExceeded
from .retry_policy import DOCUMENT_RETRY


async def initialize_budget(db, run, settings):
    # Preserve the multi-slice document capacity while giving each run a finite ceiling.
    document_slices = (MAX_CHUNKS + 7) // 8 * DOCUMENT_RETRY.max_attempts
    multiplier = document_slices if run["intent"] == "DOCUMENT" else 1
    calls = int(os.getenv("STUDIO_AGENT_RUN_MAX_MODEL_CALLS", str(settings.max_calls * multiplier)))
    tokens = int(os.getenv("STUDIO_AGENT_RUN_MAX_TOKENS", str(settings.max_tokens * multiplier)))
    await execute(db, """INSERT INTO studio_run_budget
        (run_id,max_model_calls,max_tool_calls,max_tokens,model_calls,charged_tokens)
        SELECT :run,:calls,:tools,:tokens,coalesce(sum(model_requests),0),coalesce(sum(total_tokens),0)
        FROM studio_agent_step_attempt WHERE run_id=:run ON CONFLICT (run_id) DO NOTHING""",
                  run=run["id"], calls=calls, tools=settings.max_tools, tokens=tokens)


async def reserve_model(db, run_id, tokens):
    if not await one(db, """UPDATE studio_run_budget SET model_calls=model_calls+1,
        charged_tokens=charged_tokens+:tokens WHERE run_id=:run AND model_calls<max_model_calls
        AND :tokens<=max_tokens-charged_tokens RETURNING run_id""", run=run_id, tokens=tokens):
        raise RunBudgetExceeded("RUN_MODEL_BUDGET")


async def reserve_tool(db, run_id, step_id, number):
    if await one(db, """SELECT attempt_no FROM studio_agent_step_attempt
        WHERE run_id=:run AND step_id=:step AND tool_requests=1""", run=run_id, step=step_id):
        return
    if not await one(db, """UPDATE studio_run_budget SET tool_calls=tool_calls+1
        WHERE run_id=:run AND tool_calls<max_tool_calls RETURNING run_id""", run=run_id):
        raise RunBudgetExceeded("RUN_TOOL_BUDGET")
    await execute(db, """UPDATE studio_agent_step_attempt SET tool_requests=1
        WHERE step_id=:step AND attempt_no=:n""", step=step_id, n=number)


async def settle_model(db, run_id, reserved, actual):
    row = await one(db, """UPDATE studio_run_budget SET charged_tokens=charged_tokens+:delta
        WHERE run_id=:run RETURNING charged_tokens<=max_tokens AS within_limit""",
                    run=run_id, delta=actual - reserved)
    return row["within_limit"]
