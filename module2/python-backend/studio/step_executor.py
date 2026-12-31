import logging
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy.exc import SQLAlchemyError

from .admission import QuotaTooSmall, acquire, registration
from .db import execute, fingerprint, one, rows
from . import debug_calls
from .provider import BudgetExceeded, RunBudgetExceeded, StepModelCall, step_model_call
from .repositories import event
from .retry_policy import StepFailure
from .run_budget import reserve_model, reserve_tool, settle_model
from .runtime_telemetry import error_category, runtime_log

logger = logging.getLogger(__name__)


class LeaseLost(Exception):
    pass


class AdmissionDeferred(Exception):
    def __init__(self, state):
        self.state = state


class StepWaiting(Exception):
    def __init__(self, available_at):
        self.available_at = available_at


class StepFailed(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class StepInput:
    key: str
    input_hash: str
    document_id: UUID | None = None
    chunk_id: UUID | None = None


async def step_event(db, run, step, status, attempt_no=None, error=None, due=None):
    await event(db, run["chat_id"], "step", task_id=str(run["task_id"]), run_id=str(run["id"]),
                revision=run["revision"], generation=run["generation"], step_key=step["step_key"],
                step_id=str(step["id"]), status=status, attempt_no=attempt_no, error_code=error,
                next_attempt_at=due.isoformat() if due else None,
                **({"blocked_by": step["blocked_by"]} if status == "BLOCKED" else {}))


async def transition(db, run, step, status, *, attempt_no=None, result=None, error=None, due=None,
                     refund=False):
    state = await one(db, """UPDATE studio_agent_step SET status=:status,
        result=NULLIF(:result,'null'::jsonb),error_code=:error,next_attempt_at=:due,
        attempt_count=attempt_count-:refund,updated_at=clock_timestamp() WHERE id=:id
        RETURNING *""", id=step["id"], status=status, result=result, error=error, due=due,
                      refund=int(refund), json_fields=("result",))
    await step_event(db, run, step, status, attempt_no, error, due)
    return state


async def abandon_attempts(db, run, policy, *, terminal_error=None):
    """The caller holds the current run fence or the chat and run locks for supersession."""
    attempts = await rows(db, """UPDATE studio_agent_step_attempt a SET status='ABANDONED',
        budget_state=CASE WHEN a.budget_state='RESERVED' THEN 'UNKNOWN' ELSE a.budget_state END,
        error_code=:error,finished_at=clock_timestamp() FROM studio_agent_step s
        WHERE a.step_id=s.id AND a.run_id=:run AND a.status='RUNNING'
        AND a.generation<=:generation AND s.revision=:revision
        RETURNING s.id,s.step_key,s.attempt_count,a.attempt_no,a.finished_at""",
                          run=run["id"], generation=run["generation"], revision=run["revision"],
                          error=terminal_error or "WORKER_LOST")
    for step in attempts:
        failure = StepFailure(terminal_error or "WORKER_LOST", terminal_error is None)
        delay = policy.delay(failure, step["attempt_count"], step["finished_at"])
        due = step["finished_at"] + timedelta(seconds=delay) if delay is not None else None
        await transition(db, run, step, "RETRY_WAIT" if due else "FAILED", attempt_no=step["attempt_no"],
                         error=failure.code, due=due)


class StepExecutor:
    def __init__(self, sessions, run, lock, policy, *, durable_budget=False, before_dispatch=None):
        self.sessions = sessions
        self.run = run
        self.lock = lock
        self.policy = policy
        self.durable_budget = durable_budget
        self.before_dispatch = before_dispatch

    async def block(self, dependencies):
        """Persist downstream outcomes without issuing attempts or consuming budget."""
        run = self.run
        async with self.sessions.begin() as db:
            await self.lock(db)
            for key, causes in dependencies.items():
                digest = fingerprint(["required-dependency-v1", key, causes])
                step = await one(db, """INSERT INTO studio_agent_step(id,task_id,revision,step_key,input_hash,
                    status,error_code,blocked_by) VALUES (:id,:task,:revision,:key,:hash,'BLOCKED',
                    'DEPENDENCY_FAILED',:causes) ON CONFLICT (task_id,revision,step_key,input_hash)
                    DO NOTHING RETURNING id,step_key,blocked_by""", id=uuid4(), task=run["task_id"],
                                 revision=run["revision"], key=key, hash=digest, causes=causes, json_fields=("causes",))
                if step:
                    await step_event(db, run, step, "BLOCKED", error="DEPENDENCY_FAILED")

    async def reserve(self, identity, legacy):
        run = self.run
        async with self.sessions.begin() as db:
            await self.lock(db)
            step = await one(db, """SELECT *,clock_timestamp() AS db_now FROM studio_agent_step
                WHERE task_id=:task AND revision=:revision AND step_key=:key AND input_hash=:hash""",
                             task=run["task_id"], revision=run["revision"], key=identity.key, hash=identity.input_hash)
            if step is None:
                step = await self.initialize(db, identity, legacy)
            if step["status"] in {"SUCCEEDED", "FAILED", "RUNNING", "BLOCKED"}:
                return step, None
            if step["next_attempt_at"] and step["next_attempt_at"] > step["db_now"]:
                return step, None
            step = await one(db, """UPDATE studio_agent_step SET status='RUNNING',
                attempt_count=attempt_count+1,last_attempt_no=last_attempt_no+1,
                next_attempt_at=NULL,error_code=NULL,updated_at=clock_timestamp() WHERE id=:id RETURNING *""",
                             id=step["id"])
            number = step["last_attempt_no"]
            await execute(db, """INSERT INTO studio_agent_step_attempt(step_id,attempt_no,run_id,generation,
                lease_owner,status) VALUES (:step,:n,:run,:generation,:owner,'RUNNING')""",
                          step=step["id"], n=number, run=run["id"], generation=run["generation"], owner=run["lease_owner"])
            await step_event(db, run, step, "RUNNING", number)
            return step, number

    async def initialize(self, db, identity, legacy):
        result = legacy["result"] if legacy else None
        count = legacy["attempts"] if legacy else 0
        status = "SUCCEEDED" if result is not None else "FAILED" if count >= self.policy.max_attempts else "PENDING"
        error = legacy["error_code"] if legacy and status == "FAILED" else None
        step = await one(db, """INSERT INTO studio_agent_step(id,task_id,revision,step_key,input_hash,document_id,
            chunk_id,status,attempt_count,result,error_code) VALUES (:id,:task,:revision,:key,:hash,:document,:chunk,
            :status,:count,NULLIF(:result,'null'::jsonb),:error) RETURNING *,clock_timestamp() AS db_now""",
                         id=uuid4(), task=self.run["task_id"], revision=self.run["revision"], key=identity.key,
                         hash=identity.input_hash, document=identity.document_id, chunk=identity.chunk_id,
                         status=status, count=count, result=result, error=error, json_fields=("result",))
        if status != "PENDING":
            await step_event(db, self.run, step, status, error=error)
        return step

    async def register_request(self, step, number, estimated_tokens):
        meter = step_model_call.get()
        async with registration(self.sessions, meter.policy if meter else None) as db:
            await self.lock(db)
            if self.before_dispatch:
                await self.before_dispatch(db, self.run)
            if meter and meter.policy:
                meter.permit, due, _ = await acquire(
                    db, self.sessions, meter.policy, estimated_tokens, self.run["lease_owner"],
                    run=self.run, step=step["id"], attempt=number, request=self.run.get("request_id"))
                if due:
                    attempt = await one(db, """UPDATE studio_agent_step_attempt SET status='DEFERRED',
                        error_code='PROVIDER_WAIT',finished_at=clock_timestamp()
                        WHERE step_id=:step AND attempt_no=:n AND generation=:generation AND run_id=:run
                        AND status='RUNNING' AND model_requests=0 RETURNING attempt_no""",
                        step=step["id"], n=number, generation=self.run["generation"], run=self.run["id"])
                    if not attempt:
                        raise LeaseLost
                    return await transition(db, self.run, step, "RETRY_WAIT", attempt_no=number,
                                            error="PROVIDER_WAIT", due=due, refund=True)
            if self.durable_budget:
                await reserve_model(db, self.run["id"], estimated_tokens)
            update = await execute(db, """UPDATE studio_agent_step_attempt SET model_requests=1,total_tokens=:tokens,
                reserved_tokens=:reserved,budget_state=:budget_state,tokens_estimated=true,
                provider_started_at=clock_timestamp(),provider_kind=:kind,provider_model=:model
                WHERE step_id=:step AND attempt_no=:n AND status='RUNNING'
                AND generation=:generation AND run_id=:run AND model_requests=0""",
                                   step=step["id"], n=number, tokens=estimated_tokens,
                                   reserved=estimated_tokens if self.durable_budget else None,
                                   budget_state="RESERVED" if self.durable_budget else None,
                                   kind=meter.provider_kind if meter else None, model=meter.provider_model if meter else None,
                                   generation=self.run["generation"], run=self.run["id"])
            if update.rowcount != 1:
                raise RuntimeError("Step attempt cannot register a model request")

    async def execute(self, identity, operation, *, legacy=None, project=None, tool=False):
        step, number = await self.reserve(identity, legacy)
        if number is None:
            return step

        async def register(estimate):
            deferred_state = await self.register_request(step, number, estimate)
            if deferred_state:
                raise AdmissionDeferred(deferred_state)

        meter = StepModelCall(register, durable_budget=self.durable_budget)
        capture = debug_calls.scope.set((self.sessions, self.run.get("chat_id"), self.run.get("request_id"), self.run["id"], step["id"], number))
        token = step_model_call.set(meter)
        result = None
        failure = None
        deferred = False
        dependency_due = None
        try:
            if tool:
                async with self.sessions.begin() as db:
                    await self.lock(db)
                    await reserve_tool(db, self.run["id"], step["id"], number)
            result = await operation()
        except (LeaseLost, SQLAlchemyError):
            raise
        except AdmissionDeferred as waiting:
            return waiting.state
        except QuotaTooSmall:
            failure = StepFailure("PROVIDER_CAPACITY")
        except StepWaiting as waiting:
            deferred = True
            dependency_due = waiting.available_at
            failure = StepFailure("STEP_DEPENDENCY_WAIT")
        except StepFailed as error:
            failure = StepFailure(error.code)
        except RunBudgetExceeded as error:
            failure = StepFailure(str(error))
        except BudgetExceeded:
            deferred = not meter.dispatched
            failure = StepFailure("MODEL_BUDGET")
        except Exception as error:
            failure = self.policy.classify(error)
            if failure.code == "UNEXPECTED_ERROR":
                runtime_log(logger, logging.WARNING, "step_exception", request_id=self.run.get("request_id"),
                            run_id=self.run["id"], generation=self.run["generation"], worker_id=self.run["lease_owner"],
                            step_id=step["id"], attempt_no=number, error_code=failure.code,
                            error_category=error_category(failure.code), exception_type=type(error).__name__)
        finally:
            debug_calls.scope.reset(capture)
            step_model_call.reset(token)
        return await self.complete(step, number, meter, result, failure, deferred, project, dependency_due)

    async def complete(self, step, number, meter, result, failure, deferred, project, dependency_due=None):
        run = self.run
        async with self.sessions.begin() as db:
            await self.lock(db)
            attempt = await one(db, """UPDATE studio_agent_step_attempt SET status=:status,error_code=:error,
                total_tokens=coalesce(:tokens,total_tokens),tokens_estimated=coalesce(:estimated,tokens_estimated),
                provider_latency_ms=:latency,provider_http_status=:http_status,
                budget_state=CASE WHEN budget_state='RESERVED' THEN
                    CASE WHEN :estimated IS FALSE THEN 'SETTLED' ELSE 'UNKNOWN' END ELSE budget_state END,
                finished_at=clock_timestamp() WHERE step_id=:step AND attempt_no=:n AND status='RUNNING'
                AND run_id=:run AND generation=:generation RETURNING finished_at,reserved_tokens,budget_state""",
                                step=step["id"], n=number, run=run["id"], generation=run["generation"],
                                status="DEFERRED" if deferred else "FAILED" if failure else "SUCCEEDED",
                                error=failure.code if failure else None, tokens=meter.total_tokens,
                                estimated=meter.tokens_estimated, latency=meter.provider_latency_ms,
                                http_status=meter.provider_http_status)
            if attempt is None:
                return await one(db, "SELECT * FROM studio_agent_step WHERE id=:id", id=step["id"])
            if attempt["budget_state"] == "SETTLED" and not await settle_model(
                    db, run["id"], attempt["reserved_tokens"], meter.total_tokens):
                failure = StepFailure("RUN_TOKEN_OVERRUN")
                result = None
                await execute(db, """UPDATE studio_agent_step_attempt SET status='FAILED',error_code=:error
                    WHERE step_id=:step AND attempt_no=:n""", error=failure.code, step=step["id"], n=number)
            due = dependency_due
            status = "SUCCEEDED"
            if deferred:
                status = "RETRY_WAIT" if due else "PENDING"
            elif failure:
                delay = self.policy.delay(failure, step["attempt_count"], attempt["finished_at"])
                due = attempt["finished_at"] + timedelta(seconds=delay) if delay is not None else None
                status = "RETRY_WAIT" if due else "FAILED"
            state = await transition(db, run, step, status, attempt_no=number, result=result,
                                     error=failure.code if failure else None, due=due, refund=deferred)
            if project and not deferred:
                await project(db, state)
            return state
