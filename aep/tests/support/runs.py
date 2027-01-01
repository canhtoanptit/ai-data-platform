"""Starting a run in an integration test (WP-4.2).

Nothing produces a plan until the planner (WP-4.3), so a test does what the planned path will do: it opens a
request as the request service does — the row `running` with its deadline, `request.received` audited and
`request.accepted` on the outbox — validates and normalises a plan with the real `PlanValidator`, and hands
both to `ExecutionService.start`. A `planner` plan is validated with a grounding whose user text is the
request's own text, which carries every literal the plan writes (check 15). A `compound` plan is answered part
by part from the request's stored compound decision (WP-4.5): `compound_routing(plan)` is that decision, one
`run` part per task, stored with the request by `start(..., routing=...)`.
"""

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from aep.common.capabilities import CapabilityCall, CapabilityResult, PreflightResult
from aep.common.ids import IdPrefix, new_id
from aep.common.plan import (
    MODE_OF_SOURCE,
    InputBinding,
    Plan,
    PlanGrounding,
    PlanSource,
    PlanTask,
    PlanValidationReport,
)
from aep.common.ports import CapabilityCaller
from aep.common.request_models import WorkflowView
from aep.common.routing_types import PartRouting, RoutingDecision
from aep.common.types import ActingAgent, ExecutionBudget, JsonValue, RequestContext, Taint
from aep.observability.audit import AuditEvent
from aep.orchestration.inline import InlineEngine
from aep.orchestration.ports import ExecutionEngine, RunSpec, WorkflowHandle
from aep.orchestration.service import ExecutionService
from aep.orchestration.tasks import TaskRunner
from aep.planning.validator import PlanValidator
from aep.routing.thresholds import DECISION_TABLE_VERSION
from aep.storage.repositories.outputs import OutputStore
from aep.storage.repositories.requests import NewRequest, RequestRepository
from aep.storage.session import tenant_session
from tests.support.context import make_ctx
from tests.support.db import admin_conn
from tests.support.stack import FixedRandom, Stack

TENANT = "acme"


def step(
    task_id: str,
    capability_id: str = "testing.echo.run",
    *depends_on: str,
    bindings: Mapping[str, tuple[str, str]] | None = None,
    optional: bool = False,
    **arguments: JsonValue,
) -> PlanTask:
    """A plan task; `bindings` maps an argument to `(task_id, path)`."""
    return PlanTask(
        task_id=task_id,
        capability_id=capability_id,
        capability_version="1.0.0",
        input=dict(arguments) if arguments or bindings else _default_input(task_id, capability_id),
        input_bindings={
            name: InputBinding(task_id=producer, path=path)
            for name, (producer, path) in (bindings or {}).items()
        },
        depends_on=list(depends_on),
        optional=optional,
    )


def _default_input(task_id: str, capability_id: str) -> dict[str, JsonValue]:
    return {"text": task_id} if capability_id == "testing.echo.run" else {}


def plan_of(
    *tasks: PlanTask,
    source: PlanSource = "planner",
    output_bindings: Mapping[str, tuple[str, str]] | None = None,
) -> Plan:
    return Plan(
        plan_version="1",
        goal="a test plan",
        execution_mode=MODE_OF_SOURCE[source],
        tasks=list(tasks),
        output_bindings={
            name: InputBinding(task_id=producer, path=path)
            for name, (producer, path) in (output_bindings or {}).items()
        },
        plan_id=new_id(IdPrefix.PLAN),
    )


def compound_routing(plan: Plan) -> RoutingDecision:
    """The compound decision `plan` would have been compiled from (WP-4.5): part `n` runs task `part_<n>`,
    a read of its capability. The plan's task ids must be `part_1`, `part_2`, … in order."""

    def single(task: PlanTask) -> RoutingDecision:
        return RoutingDecision(
            execution_mode="direct_tool",
            intent=None,
            intent_confidence=0.95,
            entities={},
            capability=task.capability_id,
            capability_version=task.capability_version,
            candidates=[],
            planner_required=False,
            approval_required=False,
            reason_codes=["single_capability", "read_only"],
            decision_table_version=DECISION_TABLE_VERSION,
        )

    assert [t.task_id for t in plan.tasks] == [f"part_{i}" for i in range(1, len(plan.tasks) + 1)]
    return RoutingDecision(
        execution_mode="compound",
        intent=None,
        intent_confidence=0.0,
        entities={},
        capability=None,
        capability_version=None,
        candidates=[],
        planner_required=False,
        approval_required=False,
        reason_codes=["compound_request"],
        parts=[
            PartRouting(index=i, text=f"part {i}", status="run", decision=single(task))
            for i, task in enumerate(plan.tasks, start=1)
        ],
        decision_table_version=DECISION_TABLE_VERSION,
    )


def _strings(plan: Plan) -> list[str]:
    return [v for t in plan.tasks for v in t.input.values() if isinstance(v, str)]


def _literals(plan: Plan) -> Iterable[str]:
    for task in plan.tasks:
        for value in task.input.values():
            yield str(value)


async def open_request(
    stack: Stack,
    user: str = "alice",
    *,
    text: str = "run the plan",
    taint: Taint | None = None,
    budget: ExecutionBudget | None = None,
    trace_id: str | None = None,
    routing: RoutingDecision | None = None,
) -> RequestContext:
    """A request accepted and `running`, as `RequestService._accept` leaves it. `trace_id` stands for the one
    the correlation layer will take from a trace (WP-7.1); by default the context's. `routing`: the decision
    stored with it, as routing stores it."""
    container = stack.container
    settings = await container.tenants.get(TENANT)
    ctx = make_ctx(user, origin="text", tenant_settings=settings, factory=stack.tokens)
    now = stack.clock.now()
    ctx = ctx.model_copy(
        update={
            "request_id": new_id(IdPrefix.REQUEST),
            "received_at": now,
            "taint": taint or Taint(),
            "budget": budget or ctx.budget,
            "trace_id": trace_id or ctx.trace_id,
        }
    )
    repository = RequestRepository()
    async with tenant_session(container.engines, TENANT) as conn:
        inserted = await repository.insert(
            conn,
            NewRequest(
                request_id=ctx.request_id,
                tenant_id=TENANT,
                subject_id=ctx.principal.subject_id,
                conversation_id=None,
                channel=ctx.channel,
                origin="text",
                confirm_requested=False,
                initial_taint=ctx.taint,
                idempotency_key=None,
                input_text=text,
                input_meta={},
                locale=ctx.locale,
                timezone=ctx.timezone,
                registry_revision=ctx.registry_revision,
                policy_revision=ctx.policy_revision,
                trace_id=ctx.trace_id,
                created_at=now,
            ),
        )
        assert inserted
        await repository.mark_running(
            conn, TENANT, ctx.request_id, deadline=now + timedelta(seconds=ctx.budget.max_runtime_seconds)
        )
        if routing is not None:
            await repository.record_routing(
                conn, TENANT, ctx.request_id, routing, origin="text", initial_taint=ctx.taint
            )
        await container.audit.emit(
            conn,
            AuditEvent(
                tenant_id=TENANT,
                event_type="request.received",
                outcome="success",
                actor=ctx.actor_chain,
                subject_id=ctx.principal.subject_id,
                target={"type": "request", "id": ctx.request_id},
                request_id=ctx.request_id,
                trace_id=ctx.trace_id,
                details={"channel": ctx.channel, "origin": "text", "input": "text", "conversation_id": None},
            ),
        )
        await container.outbox.emit(
            conn,
            "request.accepted",
            tenant_id=TENANT,
            request_id=ctx.request_id,
            trace_id=ctx.trace_id,
            data={"status": "running"},
        )
    return ctx


async def validated(
    stack: Stack, plan: Plan, ctx: RequestContext, *, source: PlanSource = "planner"
) -> tuple[Plan, PlanValidationReport]:
    """The plan as `PlanValidator.normalise` returns it, with the report `validate` gave."""
    container = stack.container
    validator = PlanValidator(container.registry.cache, container.policy, container.settings)
    grounding = None
    if source == "planner":
        grounding = PlanGrounding(
            offered=frozenset(t.capability_id for t in plan.tasks),
            user_text=" ".join(["run the plan", *_literals(plan)]),
            # Strings are grounded by the request's entities, numbers by its text (02 §9.3 check 15).
            entities={f"value_{i}": value for i, value in enumerate(_strings(plan))},
        )
    report = await validator.validate(plan, ctx, source=source, grounding=grounding)
    assert report.valid, [issue.model_dump() for issue in report.issues]
    return validator.normalise(plan, report), report


async def start(
    stack: Stack,
    plan: Plan,
    *,
    user: str = "alice",
    source: PlanSource = "planner",
    taint: Taint | None = None,
    budget: ExecutionBudget | None = None,
    execution: ExecutionService | None = None,
    trace_id: str | None = None,
    routing: RoutingDecision | None = None,
    **options: Any,
) -> tuple[RequestContext, WorkflowHandle]:
    text = " ".join(["run the plan", *_literals(plan)])
    ctx = await open_request(
        stack, user, text=text, taint=taint, budget=budget, trace_id=trace_id, routing=routing
    )
    normalised, report = await validated(stack, plan, ctx, source=source)
    service = execution or stack.container.execution
    handle = await service.start(normalised, report, ctx, source=source, **options)
    return ctx, handle


# ============================================================================================ engine parts


class RecordingCaller:
    """The invoker behind a recorder: every preflight's call, context and answer, every invoke's call. A test
    may also make one task's `invoke` raise what it likes (`raises`), as a defect would."""

    def __init__(self, inner: CapabilityCaller) -> None:
        self.inner = inner
        self.preflights: list[tuple[CapabilityCall, RequestContext, PreflightResult]] = []
        self.invokes: list[CapabilityCall] = []
        self.raises: dict[str, BaseException] = {}
        self.taints: set[str] = set()  # tasks whose output is reported as untrusted content
        self.answers: dict[str, Callable[[PreflightResult], PreflightResult]] = {}

    async def preflight(
        self, call: CapabilityCall, ctx: RequestContext, *, defaults_at: datetime | None = None
    ) -> PreflightResult:
        result = await self.inner.preflight(call, ctx, defaults_at=defaults_at)
        change = self.answers.get(call.task_id or "")
        if change is not None:
            result = change(result)
        self.preflights.append((call, ctx, result))
        return result

    async def invoke(
        self,
        call: CapabilityCall,
        ctx: RequestContext,
        *,
        idempotency_key: str,
        approval_id: str | None = None,
        defaults_at: datetime | None = None,
    ) -> CapabilityResult:
        self.invokes.append(call)
        failure = self.raises.get(call.task_id or "")
        if failure is not None:
            raise failure
        result = await self.inner.invoke(
            call, ctx, idempotency_key=idempotency_key, approval_id=approval_id, defaults_at=defaults_at
        )
        return result.model_copy(update={"tainted": True}) if call.task_id in self.taints else result

    async def may_invoke(
        self, capability_ids: Sequence[str], ctx: RequestContext, *, acting_agent: ActingAgent
    ) -> frozenset[str]:
        return await self.inner.may_invoke(capability_ids, ctx, acting_agent=acting_agent)

    def contexts(self, task_id: str) -> list[RequestContext]:
        return [ctx for call, ctx, _ in self.preflights if call.task_id == task_id]


@dataclass
class NullEngine:
    """An engine that runs nothing: `ExecutionService.start` writes the rows, and the test drives the task
    runner itself."""

    name: Literal["inline"] = "inline"
    runs: list[RunSpec] = field(default_factory=list)

    async def start(self, plan: Plan, ctx: RequestContext, *, run: RunSpec) -> WorkflowHandle:
        self.runs.append(run)
        return WorkflowHandle(workflow_id=run.workflow_id, engine="inline")

    async def cancel(self, workflow_id: str, reason: str, *, tenant_id: str) -> None:
        return None

    async def signal_approval(self, workflow_id: str, task_id: str, decision: str, *, tenant_id: str) -> None:
        return None

    async def describe(self, workflow_id: str, *, tenant_id: str) -> WorkflowView | None:
        return None


@dataclass
class Parts:
    caller: RecordingCaller
    runner: TaskRunner
    engine: ExecutionEngine
    execution: ExecutionService


def parts(stack: Stack, *, engine: ExecutionEngine | None = None, cancel_poll_seconds: float = 1.0) -> Parts:
    """A second task runner, engine and execution service over the container's own invoker, repositories and
    task group — what another replica of the API would have — with the invoker behind a recorder."""
    c = stack.container
    caller = RecordingCaller(c.invoker)
    outputs = OutputStore(c.engines, c.settings.object_store_url)
    runner = TaskRunner(
        caller, c.registry.cache, outputs, c.workflows, c.clock, waits_for_people=False, rng=FixedRandom()
    )
    built = engine or InlineEngine(
        runner,
        c.workflows,
        c.registry.cache,
        c.clock,
        c.background,
        finalizer=c.finalizer,
        sleeper=stack.sleeper,
        rng=FixedRandom(),
        cancel_poll_seconds=cancel_poll_seconds,
    )
    execution = ExecutionService(
        c.engines, c.clock, c.audit, c.registry.cache, c.workflows, c.permissions, c.settings, inline=built
    )
    return Parts(caller, runner, built, execution)


async def until(check: Callable[[], Awaitable[bool]], seconds: float = 10.0) -> None:
    """Poll a database condition (no event to wait on exists across the database)."""
    async with asyncio.timeout(seconds):
        while not await check():  # noqa: ASYNC110 - polling rows another task writes
            await asyncio.sleep(0.02)


async def finished(handle: WorkflowHandle, seconds: float = 10.0) -> None:
    assert await handle.wait(seconds), "the run did not end"


async def rows(sql: str, *params: object) -> list[dict[str, Any]]:
    async with admin_conn() as conn:
        cursor = await conn.execute(sql, list(params))
        names = [column.name for column in cursor.description or []]
        return [dict(zip(names, row, strict=True)) for row in await cursor.fetchall()]


async def tasks_of(workflow_id: str) -> dict[str, dict[str, Any]]:
    found = await rows("select * from runtime.task_runs where workflow_id = %s", workflow_id)
    return {str(row["task_id"]): row for row in found}


async def run_of(workflow_id: str) -> dict[str, Any]:
    [row] = await rows("select * from runtime.workflow_runs where workflow_id = %s", workflow_id)
    return row


async def request_of(request_id: str) -> dict[str, Any]:
    [row] = await rows("select * from runtime.requests where request_id = %s", request_id)
    return row


async def events_of(request_id: str) -> list[dict[str, Any]]:
    return await rows(
        "select event_type, payload from runtime.outbox where payload->>'request_id' = %s"
        " order by created_at, event_id",
        request_id,
    )
