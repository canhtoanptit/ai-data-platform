"""`TaskRunner` and `InlineEngine` over fakes (WP-4.2): every way a task's preflight and execution can answer,
and the engine's loop — completion, retry, cancel, deadline, a `RequestApproval` (a defect for this engine),
a task's defect, a defect of the loop itself. The integration tests run the same code against the database
and the real invoker."""

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest
from structlog.testing import capture_logs

from aep.common.capabilities import (
    CapabilityCall,
    CapabilityResult,
)
from aep.common.capabilities import PreflightFailed as Refused
from aep.common.capabilities import PreflightNeedsApproval as NeedsApproval
from aep.common.capabilities import PreflightPassed as Passed
from aep.common.errors import ErrorInfo, PlatformError
from aep.common.plan import Condition, InputBinding, Plan, PollSpec
from aep.common.types import ExecutionBudget, JsonValue, RequestContext, Taint, UsageSummary
from aep.orchestration import core
from aep.orchestration import inline as inline_module
from aep.orchestration.inline import InlineEngine
from aep.orchestration.ports import RunSpec
from aep.orchestration.state import (
    CancelRequested,
    Event,
    ExecutionState,
    PlanValidated,
    PreflightFailed,
    PreflightNeedsApproval,
    PreflightPassed,
    PreflightSkipped,
    TaskCancelled,
    TaskFailed,
    TaskMeta,
    TaskSucceeded,
    WorkflowStarted,
)
from aep.orchestration.tasks import RunFacts, TaskRunner, build_task_meta, part_of, taint_for
from aep.storage.repositories.outputs import StoredOutput
from aep.storage.repositories.workflows import StaleWrite, StoredTask, StoredWorkflow, WorkflowSnapshot
from tests.support.context import make_ctx
from tests.support.determinism import FixedClock
from tests.support.intents import capability
from tests.support.orchestration import T0, WORKFLOW_ID, err, meta, plan, spec, task

pytestmark = pytest.mark.unit

FACTS = RunFacts(workflow_id=WORKFLOW_ID, tenant_id="acme", source="planner", message="hello")


# ===================================================================================================== fakes


class Caller:
    """A capability invoker that answers as told."""

    def __init__(self) -> None:
        self.preflight_answers: list[Any] = []
        self.invoke_answer: Any = None
        self.calls: list[tuple[str, CapabilityCall, RequestContext]] = []
        self.gate: asyncio.Event | None = None

    def passed(self, key: str = "key-1", **arguments: JsonValue) -> Passed:
        return Passed(
            capability_id="testing.echo.run",
            capability_version="1.0.0",
            arguments=dict(arguments) or {"text": "x"},
            idempotency_key=key,
            defaults_at=T0,
        )

    async def preflight(
        self, call: CapabilityCall, ctx: RequestContext, *, defaults_at: datetime | None = None
    ) -> Any:
        self.calls.append(("preflight", call, ctx))
        answer = self.preflight_answers.pop(0) if self.preflight_answers else self.passed()
        if isinstance(answer, BaseException):
            raise answer
        return answer

    async def invoke(self, call: CapabilityCall, ctx: RequestContext, **kwargs: Any) -> CapabilityResult:
        self.calls.append(("invoke", call, ctx))
        if self.gate is not None:
            await self.gate.wait()
        answer = self.invoke_answer
        if callable(answer):
            answer = answer(call)
        if isinstance(answer, BaseException):
            raise answer
        return answer or CapabilityResult(output={"text": "x"}, output_ref="out_1", tainted=False)


class Snapshot:
    def capability(self, capability_id: str, version: str | None = None) -> Any:
        return capability(capability_id, execution_type="tool").model_copy(
            update={"tool_ref": "testing.echo@1"}
        )

    def tool(self, tool_id: str, major: str) -> Any:
        return None


class Registry:
    async def current(self) -> Any:
        return Snapshot()


class Outputs:
    def __init__(self, stored: dict[str, dict[str, JsonValue]] | None = None) -> None:
        self.stored = stored or {}

    async def for_task(
        self, tenant_id: str, *, task_id: str, workflow_id: str | None = None
    ) -> StoredOutput | None:
        if task_id not in self.stored:
            return None
        return StoredOutput(
            output_ref="out_1",
            tenant_id=tenant_id,
            content=self.stored[task_id],
            classification="internal",
            tainted=False,
            contained=False,
            request_id=None,
            workflow_id=workflow_id,
            task_id=task_id,
            expires_at=T0,
        )


class Workflows:
    """The repository as the runner and the engine use it, in memory."""

    def __init__(self) -> None:
        self.saved: list[WorkflowSnapshot] = []
        self.defaults: dict[str, datetime] = {}
        self.inputs: dict[str, dict[str, JsonValue]] = {}
        self.cancel = False
        self.closed: list[ErrorInfo] = []
        self.fail_save_at: int | None = None
        self.stored_seq: int | None = None  # another writer's count: a save not above it is stale

    async def defaults_at(self, tenant_id: str, workflow_id: str, task_id: str) -> datetime | None:
        return self.defaults.get(task_id)

    async def pin_defaults_at(
        self, tenant_id: str, workflow_id: str, task_id: str, instant: datetime
    ) -> datetime:
        return self.defaults.setdefault(task_id, instant)

    async def record_input(self, tenant_id: str, workflow_id: str, task_id: str, redacted: Any) -> None:
        self.inputs[task_id] = dict(redacted)

    async def save(self, snapshot: WorkflowSnapshot, *, tenant_id: str) -> None:
        if self.fail_save_at is not None and len(self.saved) == self.fail_save_at:
            raise RuntimeError("the database went away")
        if self.stored_seq is not None and snapshot.seq <= self.stored_seq:
            raise StaleWrite(snapshot.workflow_id, snapshot.seq, self.stored_seq)
        self.saved.append(snapshot)

    async def cancel_requested(self, tenant_id: str, workflow_id: str) -> bool:
        return self.cancel

    async def request_cancel(self, tenant_id: str, workflow_id: str, at: datetime) -> bool:
        self.cancel = True
        return True

    async def close_run(self, tenant_id: str, workflow_id: str, error: ErrorInfo) -> bool:
        self.closed.append(error)
        return True

    async def view(self, workflow_id: str, tenant_id: str) -> StoredWorkflow | None:
        last = self.saved[-1]
        return StoredWorkflow.model_validate(
            {
                "workflow_id": workflow_id,
                "tenant_id": tenant_id,
                "request_id": "req_1",
                "plan_id": "plan_1",
                "engine": "inline",
                "status": last.status,
                "principal_snapshot": {
                    "subject_id": "u1",
                    "subject_type": "user",
                    "tenant_id": tenant_id,
                    "roles": [],
                    "groups": [],
                    "attributes": {},
                    "permissions": [],
                    "captured_at": T0,
                },
                "budgets": ExecutionBudget().model_dump(),
                "counters": last.counters.model_dump(),
                "deadline_at": T0,
                "cancel_requested_at": None,
                "authz_expires_at": T0,
                "started_at": None,
                "finished_at": None,
                "error": None,
                "created_at": T0,
                "updated_at": T0,
                "tasks": [
                    StoredTask(
                        task_id=t.task_id,
                        capability_id="testing.echo.run",
                        capability_version="1.0.0",
                        status=t.status,
                        attempt=t.attempt,
                        depends_on=[],
                        input={},
                        defaults_at=None,
                        output_ref=t.output_ref,
                        error=t.error,
                        approval_id=None,
                        idempotency_key=t.idempotency_key,
                        reconcile_attempts=0,
                        started_at=None,
                        finished_at=None,
                    ).model_dump()
                    for t in last.tasks
                ],
            }
        )


class Finalizer:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def finalize(self, workflow_id: str, tenant_id: str) -> None:
        self.calls.append(workflow_id)


class Sleeper:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def sleep(self, milliseconds: float) -> None:
        self.delays.append(milliseconds)


def runner(
    caller: Caller, workflows: Workflows | None = None, outputs: Outputs | None = None, *, waits: bool = True
) -> TaskRunner:
    return TaskRunner(
        caller,  # type: ignore[arg-type]
        Registry(),  # type: ignore[arg-type]
        outputs or Outputs(),  # type: ignore[arg-type]
        workflows or Workflows(),  # type: ignore[arg-type]
        FixedClock(T0),
        waits_for_people=waits,
    )


def running(
    the_plan: Plan, metas: dict[str, TaskMeta] | None = None, *, taint: Taint | None = None
) -> ExecutionState:
    state = core.initial_state(
        the_plan,
        workflow_id=WORKFLOW_ID,
        budget=ExecutionBudget(),
        deadline_at=T0 + timedelta(minutes=2),
        task_meta=metas or {t.task_id: meta() for t in the_plan.tasks},
        taint=taint,
    )
    state, _ = core.apply(state, WorkflowStarted(), T0)
    state, _ = core.apply(state, PlanValidated(ok=True), T0)
    return state


def when(value: JsonValue) -> Condition:
    return Condition(path=InputBinding(task_id="a", path="$.s"), op="equals", value=value)


# ============================================================================================== task runner


async def test_preflight_answers() -> None:
    ctx = make_ctx()
    the_plan = plan(task("a"))
    state = running(the_plan)
    caller = Caller()
    workflows = Workflows()
    run = runner(caller, workflows)
    event = await run.preflight(the_plan.tasks[0], state, ctx, run=FACTS)
    assert event == PreflightPassed(task_id="a", idempotency_key="key-1")
    assert workflows.defaults["a"] == T0 and workflows.inputs["a"] == {"text": "x"}
    _, call, _ = caller.calls[0]
    assert call.scope_id == WORKFLOW_ID and call.task_id == "a" and call.message == "hello"

    caller.preflight_answers = [NeedsApproval(spec=spec())]
    assert isinstance(await run.preflight(the_plan.tasks[0], state, ctx, run=FACTS), PreflightNeedsApproval)
    caller.preflight_answers = [Refused(error=err("policy.denied"))]
    refused = await run.preflight(the_plan.tasks[0], state, ctx, run=FACTS)
    assert isinstance(refused, PreflightFailed) and refused.error.code == "policy.denied"
    caller.preflight_answers = [PlatformError("capability.revoked")]
    revoked = await run.preflight(the_plan.tasks[0], state, ctx, run=FACTS)
    assert isinstance(revoked, PreflightFailed) and revoked.error.code == "capability.revoked"
    caller.preflight_answers = [RuntimeError("a defect")]
    defect = await run.preflight(the_plan.tasks[0], state, ctx, run=FACTS)
    assert isinstance(defect, PreflightFailed) and defect.error.code == "internal.error"


async def test_a_runner_that_cannot_wait_refuses_an_obligation() -> None:
    """02 §10.6: the inline engine's runner cannot wait for a person. The obligation is a failed preflight —
    `workflow.durable_engine_unavailable`, `details.needs` — and nothing asks for an approval record."""
    ctx = make_ctx()
    the_plan = plan(task("a"))
    state = running(the_plan)
    a = the_plan.tasks[0]
    caller = Caller()
    workflows = Workflows()
    inline = runner(caller, workflows, waits=False)
    caller.preflight_answers = [NeedsApproval(spec=spec())]
    refused = await inline.preflight(a, state, ctx, run=FACTS)
    assert isinstance(refused, PreflightFailed)
    assert refused.error.code == "workflow.durable_engine_unavailable"
    assert refused.error.details == {"needs": "approval"}
    assert workflows.inputs["a"] == {"text": "x"}  # the input is still shown on the task row
    confirm_only = spec().model_copy(
        update={"approver_principals": [], "min_approvals": 0, "confirmation_required": True}
    )
    caller.preflight_answers = [NeedsApproval(spec=confirm_only)]
    refused = await inline.preflight(a, state, ctx, run=FACTS)
    assert isinstance(refused, PreflightFailed) and refused.error.details == {"needs": "confirmation"}
    # The same refusal when the obligation appears only at the execution's re-check.
    caller.preflight_answers = [NeedsApproval(spec=spec())]
    at_execution = await inline.execute(a, in_flight(state, "a"), ctx, run=FACTS)
    assert isinstance(at_execution, TaskFailed) and at_execution.refused_before_call
    assert at_execution.error.code == "workflow.durable_engine_unavailable"
    assert not at_execution.settles_unknown


async def test_preflight_with_a_condition() -> None:
    ctx = make_ctx()
    conditional = task("b", "a").model_copy(update={"when": when("open")})
    the_plan = plan(task("a"), conditional)
    state = running(the_plan)
    caller = Caller()
    assert isinstance(
        await runner(caller, outputs=Outputs({"a": {"s": "shut"}})).preflight(
            conditional, state, ctx, run=FACTS
        ),
        PreflightSkipped,
    )
    assert isinstance(
        await runner(caller, outputs=Outputs({"a": {"s": "open"}})).preflight(
            conditional, state, ctx, run=FACTS
        ),
        PreflightPassed,
    )
    unresolved = await runner(caller).preflight(conditional, state, ctx, run=FACTS)
    assert (
        isinstance(unresolved, PreflightFailed)
        and unresolved.error.details["reason"] == "condition_unresolved"
    )


def in_flight(state: ExecutionState, task_id: str, key: str = "key-1") -> ExecutionState:
    state, _ = core.apply(state, PreflightPassed(task_id=task_id, idempotency_key=key), T0)
    return state


async def test_execute_answers() -> None:
    ctx = make_ctx()
    the_plan = plan(task("a"))
    state = in_flight(running(the_plan), "a")
    a = the_plan.tasks[0]
    caller = Caller()
    run = runner(caller)
    succeeded = await run.execute(a, state, ctx, run=FACTS)
    assert (
        isinstance(succeeded, TaskSucceeded)
        and succeeded.output_ref == "out_1"
        and succeeded.poll_satisfied is None
    )

    def failed(event: Event) -> TaskFailed:
        assert isinstance(event, TaskFailed)
        return event

    caller.preflight_answers = [Refused(error=err("policy.denied", reason="subject.locked"))]
    assert failed(await run.execute(a, state, ctx, run=FACTS)).refused_before_call
    caller.preflight_answers = [NeedsApproval(spec=spec())]
    needs = failed(await run.execute(a, state, ctx, run=FACTS))
    assert needs.error.code == "approval.required" and needs.refused_before_call
    caller.preflight_answers = [caller.passed(key="another")]
    drift = failed(await run.execute(a, state, ctx, run=FACTS))
    assert drift.error.details["reason"] == "key_drift" and drift.refused_before_call
    caller.preflight_answers = [PlatformError("policy.unavailable")]
    assert failed(await run.execute(a, state, ctx, run=FACTS)).error.code == "policy.unavailable"
    caller.preflight_answers = [RuntimeError("a defect")]
    assert failed(await run.execute(a, state, ctx, run=FACTS)).error.details["reason"] == "recheck_exception"

    caller.invoke_answer = PlatformError("policy.denied", details={"stage": "pre_call"})
    pre_call = failed(await run.execute(a, state, ctx, run=FACTS))
    assert pre_call.refused_before_call and pre_call.usage.tool_calls == 0
    caller.invoke_answer = PlatformError("tool.timeout", details={"stage": "call"})
    called = failed(await run.execute(a, state, ctx, run=FACTS))
    assert not called.refused_before_call and called.usage.tool_calls == 1 and not called.settles_unknown
    # The system of record's answer about the action settles an earlier unanswered write; the same code
    # refused before the call does not (02 §10.2).
    for code in ("tool.business_rule", "tool.entity_not_found", "tool.input_invalid"):
        caller.invoke_answer = PlatformError(code, details={"stage": "call"})
        assert failed(await run.execute(a, state, ctx, run=FACTS)).settles_unknown
    caller.invoke_answer = PlatformError("tool.input_invalid", details={"stage": "pre_call"})
    assert not failed(await run.execute(a, state, ctx, run=FACTS)).settles_unknown
    caller.invoke_answer = RuntimeError("a defect")
    assert failed(await run.execute(a, state, ctx, run=FACTS)).error.code == "internal.error"
    writes = in_flight(running(the_plan, {"a": meta(side_effect=True, idempotent=False)}), "a")
    assert failed(await run.execute(a, writes, ctx, run=FACTS)).error.code == "tool.outcome_unknown"

    no_key = running(the_plan)
    assert (
        failed(await run.execute(a, no_key, ctx, run=FACTS)).error.details["reason"] == "no_idempotency_key"
    )


async def test_execute_a_polling_task_and_a_tainted_output() -> None:
    ctx = make_ctx()
    poll = PollSpec(until=Condition(path=InputBinding(task_id="a", path="$.s"), op="equals", value="done"))
    the_plan = plan(task("a", poll=poll))
    state = in_flight(running(the_plan), "a")
    a = the_plan.tasks[0]
    caller = Caller()
    caller.invoke_answer = CapabilityResult(output={"s": "pending"}, output_ref="out_1", tainted=True)
    event = await runner(caller).execute(a, state, ctx, run=FACTS)
    assert isinstance(event, TaskSucceeded) and event.poll_satisfied is False
    assert event.tainted and event.taint_sources == ("output:a",)
    # The poll's iteration is its key's task component (each poll a fresh read); the call names the task.
    assert all(call.task_id == "a" and call.poll_iteration == 0 for _, call, _ in caller.calls)
    caller.invoke_answer = CapabilityResult(output={"s": "done"}, output_ref="out_2", tainted=False)
    done = await runner(caller).execute(a, state, ctx, run=FACTS)
    assert isinstance(done, TaskSucceeded) and done.poll_satisfied is True
    other = PollSpec(until=Condition(path=InputBinding(task_id="elsewhere", path="$.s"), op="exists"))
    unresolved = await runner(caller).execute(a.model_copy(update={"poll": other}), state, ctx, run=FACTS)
    assert isinstance(unresolved, TaskFailed) and unresolved.error.details["reason"] == "condition_unresolved"
    assert not unresolved.settles_unknown  # the runner's own error says nothing about the action


def test_taint_for_and_part_of() -> None:
    assert (
        part_of("part_2") == "part_2"
        and part_of("part_2_next") == "part_2"
        and part_of("part_23") == "part_23"
    )
    assert part_of("lookup") == "lookup"
    the_plan = plan(task("part_1"), task("part_2"))
    state = running(the_plan)
    state = in_flight(state, "part_1")
    state, _ = core.apply(
        state,
        TaskSucceeded(task_id="part_1", output_ref="o", tainted=True, taint_sources=("output:part_1",)),
        T0,
    )
    start = Taint()
    assert taint_for("part_2", state, start, "compound") == start
    assert taint_for("part_1", state, start, "compound").sources == ["output:part_1"]
    assert taint_for("part_2", state, start, "planner").untrusted_content
    assert taint_for("part_2", running(the_plan), start, "planner") == start


def test_task_meta_from_the_capability() -> None:
    read = capability("x.read", execution_type="tool")
    facts = build_task_meta(read, None)
    assert facts.retry.max_attempts == 3 and not facts.side_effect and facts.reconcile_delays_ms == ()
    reconcilable = read.model_copy(update={"reconcile_capability": "x.lookup", "retry_policy": "unknown"})
    facts = build_task_meta(reconcilable, None, reconcile_delays_s=[5, 30])
    assert facts.reconcile_delays_ms == (5000, 30000) and facts.retry.max_attempts == 1


# ============================================================================================ inline engine


class Runner:
    """A task runner that answers as a test scripts it."""

    def __init__(self) -> None:
        self.preflight_answer: Callable[[str], Event] = lambda t: PreflightPassed(
            task_id=t, idempotency_key=f"k-{t}"
        )
        self.execute_answer: Callable[[str], Event] = lambda t: TaskSucceeded(
            task_id=t, output_ref=f"out_{t}"
        )
        self.gate: asyncio.Event | None = None
        self.entered = asyncio.Event()
        self.executed: list[str] = []
        self.calls = True  # whether an execution reaches the invoker before it waits

    async def preflight(
        self, task: Any, state: ExecutionState, ctx: RequestContext, *, run: RunFacts
    ) -> Event:
        return self.preflight_answer(task.task_id)

    async def execute(
        self,
        task: Any,
        state: ExecutionState,
        ctx: RequestContext,
        *,
        run: RunFacts,
        on_call: Callable[[], None] | None = None,
    ) -> Event:
        self.executed.append(task.task_id)
        if on_call is not None and self.calls:
            on_call()  # the invoker is entered: a cancel from here on may leave a write behind
        self.entered.set()
        if self.gate is not None:
            await self.gate.wait()
        return self.execute_answer(task.task_id)


def run_spec(
    the_plan: Plan, metas: dict[str, TaskMeta] | None = None, deadline: datetime | None = None
) -> RunSpec:
    return RunSpec(
        workflow_id=WORKFLOW_ID,
        tenant_id="acme",
        request_id="req_1",
        source="planner",
        budget=ExecutionBudget(),
        deadline_at=deadline or T0 + timedelta(minutes=2),
        task_meta=metas or {t.task_id: meta() for t in the_plan.tasks},
    )


async def drive(
    the_plan: Plan,
    fake: Runner,
    workflows: Workflows,
    *,
    metas: dict[str, TaskMeta] | None = None,
    clock: FixedClock | None = None,
    act: Callable[[], Any] | None = None,
) -> Finalizer:
    finalizer = Finalizer()
    async with asyncio.TaskGroup() as background:
        engine = InlineEngine(
            fake,  # type: ignore[arg-type]
            workflows,  # type: ignore[arg-type]
            Registry(),  # type: ignore[arg-type]
            clock or FixedClock(T0),
            background,
            finalizer=finalizer,
            sleeper=Sleeper(),
            cancel_poll_seconds=0.01,
        )
        handle = await engine.start(the_plan, make_ctx(), run=run_spec(the_plan, metas))
        if act is not None:
            await act()
        assert await handle.wait(5.0)
    return finalizer


async def test_engine_runs_a_plan_to_completion() -> None:
    workflows = Workflows()
    fake = Runner()
    finalizer = await drive(plan(task("a"), task("b", "a")), fake, workflows)
    assert fake.executed == ["a", "b"]
    assert workflows.saved[-1].status == "completed" and finalizer.calls == [WORKFLOW_ID]
    assert [t.status for t in workflows.saved[-1].tasks] == ["succeeded", "succeeded"]


async def test_engine_retries_through_its_sleeper() -> None:
    workflows = Workflows()
    fake = Runner()
    answers = [TaskFailed(task_id="a", error=err("tool.timeout"), jitter_u=0.5)]
    fake.execute_answer = lambda t: answers.pop(0) if answers else TaskSucceeded(task_id=t, output_ref="o")
    await drive(plan(task("a")), fake, workflows, metas={"a": meta(retry="transient-only")})
    assert fake.executed == ["a", "a"] and workflows.saved[-1].status == "completed"
    assert workflows.saved[-1].tasks[0].attempt == 2


async def test_engine_stops_on_the_cancel_column() -> None:
    workflows = Workflows()
    fake = Runner()
    fake.gate = asyncio.Event()  # never set: the execution runs until it is cancelled

    async def cancel() -> None:
        await fake.entered.wait()
        workflows.cancel = True

    finalizer = await drive(plan(task("a"), task("b", "a")), fake, workflows, act=cancel)
    last = workflows.saved[-1]
    assert last.status == "cancelled" and last.error is not None and last.error.code == "workflow.cancelled"
    assert [t.status for t in last.tasks] == ["cancelled", "cancelled"] and finalizer.calls == [WORKFLOW_ID]


async def test_engine_expires_at_the_deadline() -> None:
    workflows = Workflows()
    fake = Runner()
    fake.gate = asyncio.Event()
    clock = FixedClock(T0)

    async def late() -> None:
        await fake.entered.wait()
        clock.advance(minutes=3)

    await drive(plan(task("a")), fake, workflows, clock=clock, act=late)
    last = workflows.saved[-1]
    assert (
        last.status == "expired"
        and last.error is not None
        and last.error.code == "workflow.deadline_exceeded"
    )


async def test_request_approval_is_a_defect_of_the_inline_engine() -> None:
    """Its runner refuses every obligation, so the core never asks this engine for an approval; if it does,
    the run is closed as any defect of the loop is — `failed`, `internal.error` — and its request finished,
    and the task that needed the approval never runs."""
    workflows = Workflows()
    fake = Runner()
    fake.preflight_answer = lambda t: (
        PreflightNeedsApproval(task_id=t, approval_spec=spec())
        if t == "b"
        else PreflightPassed(task_id=t, idempotency_key="k")
    )
    finalizer = await drive(plan(task("a"), task("b")), fake, workflows)
    [closed] = workflows.closed
    assert closed.code == "internal.error" and closed.details["reason"] == "engine_failed"
    assert "b" not in fake.executed and finalizer.calls == [WORKFLOW_ID]


async def test_a_tasks_defect_is_that_tasks_failure() -> None:
    workflows = Workflows()
    fake = Runner()

    def boom(task_id: str) -> Event:
        raise RuntimeError("a defect")

    fake.execute_answer = boom
    await drive(plan(task("a")), fake, workflows)
    [a] = workflows.saved[-1].tasks
    assert a.status == "failed" and a.error is not None and a.error.code == "internal.error"
    workflows = Workflows()
    await drive(plan(task("a")), fake, workflows, metas={"a": meta(side_effect=True, idempotent=False)})
    [a] = workflows.saved[-1].tasks
    assert a.error is not None and a.error.code == "tool.outcome_unknown"

    fake = Runner()
    fake.preflight_answer = boom
    workflows = Workflows()
    await drive(plan(task("a")), fake, workflows)
    [a] = workflows.saved[-1].tasks
    assert a.status == "failed" and a.error is not None and a.error.details["reason"] == "preflight_defect"


async def test_a_defect_of_the_loop_closes_the_run_as_the_janitor_would() -> None:
    workflows = Workflows()
    workflows.fail_save_at = 2
    finalizer = await drive(plan(task("a")), Runner(), workflows)
    [closed] = workflows.closed
    assert closed.code == "internal.error" and closed.details["reason"] == "engine_failed"
    assert finalizer.calls == [WORKFLOW_ID]


async def test_engine_port_calls() -> None:
    workflows = Workflows()
    async with asyncio.TaskGroup() as background:
        engine = InlineEngine(
            Runner(),  # type: ignore[arg-type]
            workflows,  # type: ignore[arg-type]
            Registry(),  # type: ignore[arg-type]
            FixedClock(T0),
            background,
        )
        handle = await engine.start(plan(task("a")), make_ctx(), run=run_spec(plan(task("a"))))
        assert await handle.wait(5.0)
        view = await engine.describe(WORKFLOW_ID, tenant_id="acme")
        assert view is not None and view.status == "completed" and view.tasks[0].title == "testing.echo.run"
        await engine.cancel(WORKFLOW_ID, "workflow.cancelled", tenant_id="acme")
        assert workflows.cancel
        with pytest.raises(PlatformError):
            await engine.signal_approval(WORKFLOW_ID, "a", "approved", tenant_id="acme")
    assert UsageSummary().tool_calls == 0


# =========================================================================================== round 3 review


async def test_a_cancellation_nobody_asked_for_is_a_failed_attempt() -> None:
    """A tool that raises `CancelledError` by itself (a library's leaked cancellation): the execution is a
    failed attempt — `internal.error` for a read, `tool.outcome_unknown` for a write — and the run ends, where
    it used to wait for ever."""
    fake = Runner()

    def leaked(task_id: str) -> Event:
        raise asyncio.CancelledError

    fake.execute_answer = leaked
    workflows = Workflows()
    finalizer = await drive(plan(task("a"), task("b")), fake, workflows)
    last = workflows.saved[-1]
    assert last.status == "failed" and finalizer.calls == [WORKFLOW_ID]
    a = last.tasks[0]
    assert a.status == "failed" and a.error is not None and a.error.code == "internal.error"
    assert a.error.details["reason"] == "spurious_cancel"
    workflows = Workflows()
    await drive(plan(task("a")), fake, workflows, metas={"a": meta(side_effect=True, idempotent=False)})
    [a] = workflows.saved[-1].tasks
    assert a.error is not None and a.error.code == "tool.outcome_unknown"
    assert workflows.saved[-1].error is not None
    assert workflows.saved[-1].error.details["outcome_unknown_tasks"] == ["a"]


async def test_a_preflight_cancelled_by_nobody_is_a_failed_preflight() -> None:
    fake = Runner()

    def leaked(task_id: str) -> Event:
        raise asyncio.CancelledError

    fake.preflight_answer = leaked
    workflows = Workflows()
    await drive(plan(task("a")), fake, workflows)
    [a] = workflows.saved[-1].tasks
    assert a.status == "failed" and a.error is not None and a.error.details["reason"] == "spurious_cancel"


async def test_a_write_cancelled_before_its_call_started_is_a_plain_cancel() -> None:
    """`TaskCancelled.call_started` is False only when the engine cancelled the execution before the invoker
    was entered; then a cancelled write carries no unknown outcome."""
    for calls, expected in ((False, None), (True, "tool.outcome_unknown")):
        workflows = Workflows()
        fake = Runner()
        fake.calls = calls
        fake.gate = asyncio.Event()

        async def cancel(fake: Runner = fake, workflows: Workflows = workflows) -> None:
            await fake.entered.wait()
            workflows.cancel = True

        metas = {"a": meta(side_effect=True, idempotent=False)}
        await drive(plan(task("a")), fake, workflows, metas=metas, act=cancel)
        [a] = workflows.saved[-1].tasks
        assert a.status == "cancelled" and (a.error.code if a.error else None) == expected


async def test_a_cancel_for_a_task_with_no_execution_is_answered_at_once() -> None:
    """The core asks to cancel a running task whose execution the engine no longer holds (it ended, and its
    answer is lost or already queued): the engine answers `TaskCancelled` itself, so a stop never waits for an
    acknowledgement nobody will send. Driven one step, on the engine's own loop body."""
    the_plan = plan(task("a"))
    async with asyncio.TaskGroup() as background:
        engine = InlineEngine(
            Runner(),  # type: ignore[arg-type]
            Workflows(),  # type: ignore[arg-type]
            Registry(),  # type: ignore[arg-type]
            FixedClock(T0),
            background,
        )
        run = inline_module._Run(the_plan, run_spec(the_plan), make_ctx())
        state = in_flight(running(the_plan), "a")
        async with asyncio.TaskGroup() as group:
            state = await engine._step(group, run, state, CancelRequested())
        answer = run.queue.get_nowait()
        assert answer == TaskCancelled(task_id="a")
        state, _ = core.apply(state, answer, T0)
    assert state.status == "cancelled"


async def test_a_loop_with_nothing_in_flight_is_closed_as_lost() -> None:
    """The invariant, reached another way than the review's: a retry's timer that dies of a cancellation
    nobody asked for leaves the run with nothing queued and nothing in flight. It is closed as lost at once
    (`internal.error`, reason `stalled`) and its request finished — not held until its deadline."""

    class DyingSleeper(Sleeper):
        async def sleep(self, milliseconds: float) -> None:
            raise asyncio.CancelledError

    workflows = Workflows()
    fake = Runner()
    fake.execute_answer = lambda t: TaskFailed(task_id=t, error=err("tool.timeout"), jitter_u=0.5)
    finalizer = Finalizer()
    async with asyncio.TaskGroup() as background:
        engine = InlineEngine(
            fake,  # type: ignore[arg-type]
            workflows,  # type: ignore[arg-type]
            Registry(),  # type: ignore[arg-type]
            FixedClock(T0),
            background,
            finalizer=finalizer,
            sleeper=DyingSleeper(),
            cancel_poll_seconds=0.01,
        )
        the_plan = plan(task("a"))
        handle = await engine.start(
            the_plan, make_ctx(), run=run_spec(the_plan, {"a": meta(retry="transient-only")})
        )
        assert await handle.wait(5.0)
    [closed] = workflows.closed
    assert closed.code == "internal.error" and closed.details["reason"] == "stalled"
    assert finalizer.calls == [WORKFLOW_ID]


async def test_a_stale_save_stops_the_engine_quietly() -> None:
    """02 §10.6: a save refused as stale means another writer owns the run. The engine stops — no close, no
    finalize, nothing more written — and says so in one log line with the two counts."""
    workflows = Workflows()
    workflows.stored_seq = 5  # another engine has written five steps of this run
    fake = Runner()
    with capture_logs() as logs:
        finalizer = await drive(plan(task("a")), fake, workflows)
    assert workflows.saved == [] and workflows.closed == [] and finalizer.calls == []
    assert fake.executed == []
    [stale] = [line for line in logs if line["event"] == "workflow.stale_writer"]
    assert stale["seq"] == 1 and stale["stored_seq"] == 5


async def test_a_defect_is_logged_by_its_own_name() -> None:
    workflows = Workflows()
    workflows.fail_save_at = 2
    with capture_logs() as logs:
        await drive(plan(task("a")), Runner(), workflows)
    [failed] = [line for line in logs if line["event"] == "workflow.engine_failed"]
    assert failed["error"] == "RuntimeError"  # not the task group's ExceptionGroup


async def test_the_reviews_case_without_the_first_fix_is_closed_as_stalled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The review's case, with the first fix taken away (every `CancelledError` taken for a real cancel): the
    execution ends with no answer and the run would wait for ever. The loop's invariant catches it — nothing
    queued, nothing in flight — and closes the run as lost at once."""
    monkeypatch.setattr(inline_module, "_asked_to_stop", lambda: True)
    fake = Runner()

    def leaked(task_id: str) -> Event:
        raise asyncio.CancelledError

    fake.execute_answer = leaked
    workflows = Workflows()
    finalizer = await drive(plan(task("a")), fake, workflows)
    [closed] = workflows.closed
    assert closed.code == "internal.error" and closed.details["reason"] == "stalled"
    assert finalizer.calls == [WORKFLOW_ID]
