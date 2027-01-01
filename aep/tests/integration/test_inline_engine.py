"""The inline engine end to end (WP-4.2, 05 §6.3): plans run through the execution service, the task runner,
the invoker and the gateway on `aep_test`, with the testing pack's tools behind a spy.

Nothing produces a plan until WP-4.3, so each test opens a request as the request service would and starts a
plan validated by the real validator (`tests.support.runs`). A tool that must still be running when the test
acts is held by a gate of the spy, not a sleep; the one test that sleeps for real says why.
"""

import asyncio
from collections.abc import Mapping
from datetime import timedelta
from typing import Any

import pytest
from structlog.testing import capture_logs

from aep.common.budget import budget_scope
from aep.common.capabilities import PreflightNeedsApproval, PreflightResult
from aep.common.errors import PlatformError
from aep.common.plan import Condition, InputBinding, Plan, PollSpec
from aep.common.request_models import RequestOutput
from aep.common.routing_types import RoutingDecision
from aep.common.types import JsonValue, RequestContext
from aep.orchestration import core
from aep.orchestration import service as service_module
from aep.orchestration.state import (
    ApprovalCreated,
    ApprovalEscalated,
    PlanValidated,
    PreflightPassed,
    RetryDue,
    TaskSucceeded,
    WorkflowStarted,
)
from aep.orchestration.state import PreflightNeedsApproval as NeedsApprovalEvent
from aep.orchestration.tasks import RunFacts
from aep.orchestration.views import snapshot_of
from aep.registry.views import ToolView
from aep.runtime.ports import ExecutorResult
from aep.sdk.tools import ToolContext
from aep.storage.repositories.workflows import StaleWrite
from aep.tools.adapters.base import ToolAdapter
from tests.support.db import admin_conn
from tests.support.orchestration import spec
from tests.support.runs import (
    NullEngine,
    compound_routing,
    events_of,
    finished,
    open_request,
    parts,
    plan_of,
    request_of,
    rows,
    run_of,
    start,
    step,
    tasks_of,
    until,
    validated,
)
from tests.support.stack import Stack

pytestmark = pytest.mark.integration


def statuses(events: list[dict[str, Any]], task_id: str) -> list[str]:
    return [
        str(e["payload"]["data"]["status"])
        for e in events
        if e["event_type"] == "task.status_changed" and e["payload"]["data"]["task_id"] == task_id
    ]


class Timing:
    """Around the spy's adapter: when each tool call started and ended, on the event loop's clock."""

    def __init__(self, inner: ToolAdapter) -> None:
        self.inner = inner
        self.spans: dict[str, tuple[float, float]] = {}

    async def run(
        self, tool: ToolView, arguments: Mapping[str, JsonValue], tool_ctx: ToolContext
    ) -> dict[str, JsonValue]:
        loop = asyncio.get_running_loop()
        began = loop.time()
        try:
            return await self.inner.run(tool, arguments, tool_ctx)
        finally:
            self.spans[str(arguments.get("seconds", arguments.get("text")))] = (began, loop.time())


async def test_diamond_plan_runs_in_order(stack: Stack) -> None:
    # Real sleeps, 0.3 s each: overlapping intervals are only visible on a clock that moves (the platform's
    # clock is fixed in tests), and `testing.slow` is the tool the work package names for it.
    timing = Timing(stack.spy.inner)
    stack.spy.inner = timing
    plan = plan_of(
        step("a", "testing.slow.run", seconds=0.3),
        step("b", "testing.slow.run", seconds=0.31),
        step("join", "testing.echo.run", "a", "b", text="join"),
    )
    _, handle = await start(stack, plan)
    await finished(handle)
    a, b, join = timing.spans["0.3"], timing.spans["0.31"], timing.spans["join"]
    assert a[0] < b[1] and b[0] < a[1], "the two independent tasks overlap"
    assert join[0] >= max(a[1], b[1]), "the join starts after both finished"
    assert (await run_of(handle.workflow_id))["status"] == "completed"


async def test_binding_carries_output(stack: Stack) -> None:
    plan = plan_of(
        step("a", text="hello"), step("b", "testing.echo.run", "a", bindings={"text": ("a", "$.text")})
    )
    ctx, handle = await start(stack, plan)
    await finished(handle)
    assert [e.arguments["text"] for e in stack.spy.entries] == ["hello", "hello"]
    request = await request_of(ctx.request_id)
    assert request["status"] == "completed" and request["result"]["data"] == {"text": "hello"}
    assert request["workflow_id"] == handle.workflow_id


async def test_every_transition_is_persisted_with_an_outbox_event(stack: Stack) -> None:
    plan = plan_of(step("a", text="one"), step("b", "testing.echo.run", "a", text="two"))
    ctx, handle = await start(stack, plan)
    await finished(handle)
    events = await events_of(ctx.request_id)
    assert statuses(events, "a") == ["ready", "running", "succeeded"]
    assert statuses(events, "b") == ["ready", "running", "succeeded"]
    assert events[0]["event_type"] == "request.accepted" and events[-1]["event_type"] == "request.completed"
    assert all(
        e["payload"]["workflow_id"] == handle.workflow_id
        for e in events
        if e["event_type"].startswith("task.")
    )
    tasks = await tasks_of(handle.workflow_id)
    assert {t: (r["status"], r["attempt"]) for t, r in tasks.items()} == {
        "a": ("succeeded", 1),
        "b": ("succeeded", 1),
    }
    assert all(r["output_ref"] and r["idempotency_key"] and r["finished_at"] for r in tasks.values())
    run = await run_of(handle.workflow_id)
    assert run["status"] == "completed" and run["started_at"] and run["finished_at"] and run["error"] is None
    assert run["counters"]["tool_calls"] == 2
    trail = await rows(
        "select event_type, outcome from audit.audit_events where workflow_id = %s"
        " order by occurred_at, event_id",
        handle.workflow_id,
    )
    kinds = [r["event_type"] for r in trail]
    assert (
        kinds[0] == "workflow.started" and "workflow.completed" in kinds and kinds.count("tool.executed") == 2
    )
    [plan_row] = await rows("select status, source from runtime.plans where plan_id = %s", run["plan_id"])
    assert plan_row == {"status": "executed", "source": "planner"}


async def test_execution_reauthorises(stack: Stack) -> None:
    """The permission is removed between the task's preflight and its execution: the execution's own
    preflight refuses it, and the tool is never entered."""
    second = parts(stack)
    original = second.runner.preflight

    async def then_revoke(*args: Any, **kwargs: Any) -> Any:
        event = await original(*args, **kwargs)
        async with admin_conn() as conn:
            await conn.execute(
                "update control.role_bindings set status = 'suppressed'"
                " where tenant_id = 'acme' and permission = 'testing.use'"
            )
        stack.container.permissions.invalidate("acme")
        return event

    second.runner.preflight = then_revoke  # type: ignore[method-assign]
    ctx, handle = await start(stack, plan_of(step("a", text="x")), execution=second.execution)
    await finished(handle)
    [task] = (await tasks_of(handle.workflow_id)).values()
    assert task["status"] == "failed" and task["error"]["code"] == "policy.denied"
    assert stack.spy.entries == []
    request = await request_of(ctx.request_id)
    assert request["status"] == "failed" and request["error"]["code"] == "policy.denied"


def needs_approval(_: PreflightResult) -> PreflightResult:
    """The answer of a preflight whose obligation turned on something the plan did not fix."""
    return PreflightNeedsApproval(spec=spec())


async def test_an_obligation_the_inline_engine_cannot_wait_for_fails_its_task(stack: Stack) -> None:
    """02 §10.6: an obligation the report could not predict (02 §9.3 check 5) appears at preflight. The inline
    engine cannot wait for a person: the preflight is refused `workflow.durable_engine_unavailable`, nothing
    unapproved runs, no approval is asked for, and — the task being required — the run and its request fail
    with that code by the ordinary rows."""
    second = parts(stack)
    second.caller.answers["b"] = needs_approval
    plan = plan_of(step("a", text="first"), step("b", "testing.echo.run", "a", text="second"))
    ctx, handle = await start(stack, plan, execution=second.execution)
    await finished(handle)
    run = await run_of(handle.workflow_id)
    assert run["status"] == "failed" and run["error"]["code"] == "workflow.durable_engine_unavailable"
    tasks = await tasks_of(handle.workflow_id)
    assert tasks["a"]["status"] == "succeeded" and tasks["b"]["status"] == "failed"
    assert tasks["b"]["error"]["details"]["needs"] == "approval" and tasks["b"]["approval_id"] is None
    assert [e.arguments["text"] for e in stack.spy.entries] == ["first"]  # `b` never ran
    request = await request_of(ctx.request_id)
    assert request["status"] == "failed" and request["error"]["code"] == "workflow.durable_engine_unavailable"
    assert statuses(await events_of(ctx.request_id), "b") == ["ready", "failed"]  # never waiting_approval
    ended = await rows(
        "select event_type, outcome from audit.audit_events where workflow_id = %s"
        " and event_type like 'workflow.%%'",
        handle.workflow_id,
    )
    assert {(e["event_type"], e["outcome"]) for e in ended} == {
        ("workflow.started", "success"),
        ("workflow.completed", "failure"),  # a failed run, not a cancelled one
    }


async def test_an_optional_task_that_needs_a_person_fails_alone(stack: Stack) -> None:
    """The same refusal for an optional task — a part of a compound request — fails that task only; the run
    and the request complete with what the rest produced."""
    second = parts(stack)
    second.caller.answers["part_2"] = needs_approval
    # A compound plan: a planner's plan has no optional task (02 §9.3 check 12). It is answered part by part
    # from the request's compound decision (WP-4.5).
    plan = plan_of(
        step("part_1", text="first"),
        step("part_2", "testing.echo.run", text="second", optional=True),
        source="compound",
    )
    ctx, handle = await start(
        stack, plan, execution=second.execution, source="compound", routing=compound_routing(plan)
    )
    await finished(handle)
    tasks = await tasks_of(handle.workflow_id)
    assert tasks["part_1"]["status"] == "succeeded" and tasks["part_2"]["status"] == "failed"
    assert tasks["part_2"]["error"]["code"] == "workflow.durable_engine_unavailable"
    assert (await run_of(handle.workflow_id))["status"] == "completed"
    assert (await request_of(ctx.request_id))["status"] == "completed"


async def test_cancel_endpoint_stops_an_inline_run(stack: Stack) -> None:
    """The run is started by a second engine instance; the cancel call goes through the API, which knows no
    handle: the column carries the request to whichever engine runs it."""
    stack.spy.gates["testing.echo"] = asyncio.Event()  # never set: the task runs until it is cancelled
    second = parts(stack)
    plan = plan_of(step("a", text="held"), step("b", "testing.echo.run", "a", text="after"))
    ctx, handle = await start(stack, plan, execution=second.execution)
    await asyncio.wait_for(stack.spy.entered.wait(), 5)
    response = await stack.client.post(
        f"/v1/workflows/{handle.workflow_id}/cancel", json={"reason": "not needed"}, headers=stack.headers()
    )
    assert response.status_code == 202, response.text
    assert response.json()["workflow_id"] == handle.workflow_id
    assert await handle.wait(2.0), "cancelled within two seconds"
    tasks = await tasks_of(handle.workflow_id)
    assert {t: r["status"] for t, r in tasks.items()} == {"a": "cancelled", "b": "cancelled"}
    run = await run_of(handle.workflow_id)
    assert run["status"] == "cancelled" and run["error"]["code"] == "workflow.cancelled"
    assert run["cancel_requested_at"] is not None
    request = await request_of(ctx.request_id)
    assert request["status"] == "cancelled" and request["error"]["code"] == "workflow.cancelled"
    [execution] = await rows("select status from runtime.tool_executions")
    assert execution["status"] == "cancelled"  # a read cancelled in flight, never left `running`


class PlanExecutor:
    """What the planned path will do (WP-4.3), as a test double of the request service's executor: start a
    plan for the request being served, wait for its run, and answer with what `finalize_request` stored."""

    def __init__(self, stack: Stack, plan: Plan) -> None:
        self.stack = stack
        self.plan = plan
        self.workflow_id: str | None = None

    async def execute(
        self,
        ctx: RequestContext,
        decision: RoutingDecision,
        *,
        message: str | None,
        arguments: Mapping[str, JsonValue] | None = None,
    ) -> ExecutorResult:
        normalised, report = await validated(self.stack, self.plan, ctx, source="planner")
        handle = await self.stack.container.execution.start(normalised, report, ctx, source="planner")
        self.workflow_id = handle.workflow_id
        await handle.wait()
        stored = await request_of(ctx.request_id)
        return ExecutorResult(RequestOutput.model_validate(stored["result"]))


async def test_client_disconnect_does_not_cancel(stack: Stack) -> None:
    release = asyncio.Event()
    stack.spy.gates["testing.echo"] = release
    executor = PlanExecutor(stack, plan_of(step("a", text="x")))
    stack.container.requests._executor = executor  # the seam WP-4.3 fills
    call = asyncio.create_task(stack.invoke("testing.echo.run", {"text": "x"}))
    await asyncio.wait_for(stack.spy.entered.wait(), 5)
    call.cancel()  # the client goes away while the plan runs
    with pytest.raises(asyncio.CancelledError):
        await call
    assert executor.workflow_id is not None
    release.set()

    async def ended() -> bool:
        # The run is saved `completed` first, and its request is finished right after (`finalize_request`).
        return bool((await rows("select status from runtime.requests"))[0]["status"] != "running")

    await until(ended)
    assert (await run_of(executor.workflow_id))["status"] == "completed"
    [request] = await rows("select status from runtime.requests")
    assert request["status"] == "completed"


async def test_compound_taint_is_per_part(stack: Stack) -> None:
    """A `part_<n>` task is handed its own part's taint only, whichever part finished first (02 §10.4)."""
    second = parts(stack, engine=NullEngine())
    plan = plan_of(
        step("part_1", text="one"),
        step("part_1_next", "testing.echo.run", "part_1", text="one more"),
        step("part_2", text="two"),
        step("part_2_next", "testing.echo.run", "part_2", text="two more"),
        source="compound",
    )
    ctx = await open_request(stack, text="run the plan one two")
    normalised, report = await validated(stack, plan, ctx, source="compound")
    handle = await second.execution.start(normalised, report, ctx, source="compound")
    assert isinstance(second.engine, NullEngine)
    [spec_] = second.engine.runs
    facts = RunFacts(workflow_id=handle.workflow_id, tenant_id="acme", source="compound", message="m")
    tasks = {t.task_id: t for t in normalised.tasks}
    state = core.initial_state(
        normalised,
        workflow_id=handle.workflow_id,
        budget=ctx.budget,
        deadline_at=spec_.deadline_at,
        task_meta=spec_.task_meta,
    )
    now = stack.clock.now()
    state, _ = core.apply(state, WorkflowStarted(), now)
    state, _ = core.apply(state, PlanValidated(ok=True), now)

    def finish(s: Any, task_id: str, tainted: bool) -> Any:
        s, _ = core.apply(s, PreflightPassed(task_id=task_id, idempotency_key=f"k-{task_id}"), now)
        s, _ = core.apply(
            s,
            TaskSucceeded(
                task_id=task_id, output_ref="out_x", tainted=tainted, taint_sources=(f"output:{task_id}",)
            ),
            now,
        )
        return s

    # Part 1 finishes first, with untrusted content; part 2's tasks are preflighted after it.
    first = finish(state, "part_1", tainted=True)
    await second.runner.preflight(tasks["part_2"], first, ctx, run=facts)
    after_both = finish(first, "part_2", tainted=False)
    await second.runner.preflight(tasks["part_2_next"], after_both, ctx, run=facts)
    await second.runner.preflight(tasks["part_1_next"], after_both, ctx, run=facts)
    # Part 2 finishes first this time; part 1's taint arrives before part 2's next task.
    other = finish(finish(state, "part_2", tainted=False), "part_1", tainted=True)
    await second.runner.preflight(tasks["part_2_next"], other, ctx, run=facts)

    assert [c.taint.untrusted_content for c in second.caller.contexts("part_2")] == [False]
    assert [c.taint.untrusted_content for c in second.caller.contexts("part_2_next")] == [False, False]
    [part_1_next] = second.caller.contexts("part_1_next")
    assert part_1_next.taint.untrusted_content and part_1_next.taint.sources == ["output:part_1"]


async def test_defaults_are_pinned_across_preflights(stack: Stack) -> None:
    """`$ctx.today` is read once per task: a preflight on day 2 — as after an approval or before a retry or a
    look-up — resolves day 1 with the same key; the stored input shows the declared field redacted while the
    call carried the real value. Driven through the task runner, which both engines share: an inline run
    cannot last a day (its request's time limit ends every call first)."""
    second = parts(stack, engine=NullEngine())
    plan = plan_of(step("a", "testing.dated.run", note="the real note", memo="a private memo"))
    ctx = await open_request(stack, text="run the plan the real note a private memo")
    normalised, report = await validated(stack, plan, ctx)
    handle = await second.execution.start(normalised, report, ctx, source="planner")
    assert isinstance(second.engine, NullEngine)
    [run] = second.engine.runs
    facts = RunFacts(workflow_id=handle.workflow_id, tenant_id="acme", source="planner", message="m")
    state = core.initial_state(
        normalised,
        workflow_id=handle.workflow_id,
        budget=ctx.budget,
        deadline_at=run.deadline_at,
        task_meta=run.task_meta,
    )
    day_1 = stack.clock.now()
    state, _ = core.apply(state, WorkflowStarted(), day_1)
    state, _ = core.apply(state, PlanValidated(ok=True), day_1)
    task = normalised.tasks[0]
    async with budget_scope(ctx.budget):  # what the engine enters around a run
        first = await second.runner.preflight(task, state, ctx, run=facts)
        running, _ = core.apply(state, first, day_1)
        succeeded = await second.runner.execute(task, running, ctx, run=facts)  # re-authorised: preflight 2
        stack.clock.advance(days=1)
        again = await second.runner.preflight(task, state, ctx, run=facts)  # day 2
    assert succeeded.kind == "task_succeeded", succeeded
    assert again.kind == "preflight_passed"
    passed = [r for _, _, r in second.caller.preflights]
    assert len(passed) == 3
    assert len({r.idempotency_key for r in passed}) == 1  # type: ignore[union-attr]
    assert {r.arguments["day"] for r in passed} == {day_1.date().isoformat()}  # type: ignore[union-attr]
    [entry] = stack.spy.entries
    assert entry.arguments == {
        "day": day_1.date().isoformat(),
        "note": "the real note",
        "memo": "a private memo",
    }
    [row] = await rows(
        "select defaults_at, input from runtime.task_runs where workflow_id = %s", handle.workflow_id
    )
    assert row["defaults_at"] == day_1
    # `note` is the tool's redaction field, `memo` the capability's: the stored input honours both lists.
    assert row["input"]["note"].startswith("[REDACTED") and row["input"]["memo"].startswith("[REDACTED")
    assert row["input"]["day"] == day_1.date().isoformat()


async def test_a_polls_outputs_are_its_tasks(stack: Stack) -> None:
    """`#<n>` is only the idempotency key's task component: two polls of `a` are two fresh reads under two
    keys, but both executions and both outputs name `a`, and a binding to `a` reads the newest. Driven through
    the task runner: no inline run polls (05 §6.5), and no planner plan may (02 §9.3 check 12)."""
    second = parts(stack, engine=NullEngine())
    plan = plan_of(
        step("a", text="pending"),
        step("b", "testing.echo.run", "a", bindings={"text": ("a", "$.text")}),
    )
    ctx = await open_request(stack, text="run the plan pending done")
    normalised, report = await validated(stack, plan, ctx)
    handle = await second.execution.start(normalised, report, ctx, source="planner")
    assert isinstance(second.engine, NullEngine)
    [run] = second.engine.runs
    until_done = PollSpec(
        until=Condition(path=InputBinding(task_id="a", path="$.text"), op="equals", value="done"),
        interval_seconds=10,
        timeout_seconds=60,
    )
    a, b = normalised.tasks
    a = a.model_copy(update={"poll": until_done})
    polled = normalised.model_copy(update={"tasks": [a, b]})
    facts = RunFacts(workflow_id=handle.workflow_id, tenant_id="acme", source="planner", message="m")
    state = core.initial_state(
        polled,
        workflow_id=handle.workflow_id,
        budget=ctx.budget,
        deadline_at=run.deadline_at,
        task_meta=run.task_meta,
    )
    now = stack.clock.now()
    state, _ = core.apply(state, WorkflowStarted(), now)
    state, _ = core.apply(state, PlanValidated(ok=True), now)
    # The system of record answers `done` on the second poll: here, the second poll's input says so.
    answers = [a, a.model_copy(update={"input": {"text": "done"}})]
    outputs = []
    async with budget_scope(ctx.budget):
        for poll, task in enumerate(answers):
            assert state.tasks["a"].poll_iteration == poll
            passed = await second.runner.preflight(task, state, ctx, run=facts)
            state, _ = core.apply(state, passed, now)
            succeeded = await second.runner.execute(task, state, ctx, run=facts)
            assert isinstance(succeeded, TaskSucceeded), succeeded
            outputs.append(succeeded.output_ref)
            state, _ = core.apply(state, succeeded, now)
            if state.tasks["a"].status == "retry_scheduled":
                stack.clock.advance(seconds=10)
                now = stack.clock.now()
                state, _ = core.apply(state, RetryDue(task_id="a"), now)
        assert state.tasks["a"].status == "succeeded" and state.tasks["b"].status == "ready"
        bound = await second.runner.preflight(b, state, ctx, run=facts)
    assert bound.kind == "preflight_passed", bound
    keys = [entry.idempotency_key for entry in stack.spy.entries]
    assert len(keys) == 2 and keys[0] != keys[1]  # each poll a fresh read
    executions = await rows(
        "select task_id from runtime.tool_executions where workflow_id = %s", handle.workflow_id
    )
    assert [e["task_id"] for e in executions] == ["a", "a"]
    stored = await rows(
        "select output_ref, task_id from runtime.task_outputs where workflow_id = %s order by created_at",
        handle.workflow_id,
    )
    assert [(o["output_ref"], o["task_id"]) for o in stored] == [(outputs[0], "a"), (outputs[1], "a")]
    [*_, b_preflight] = second.caller.preflights
    assert b_preflight[2].arguments == {"text": "done"}  # type: ignore[union-attr]  # the second output


async def test_an_approvals_lifetime_moves_the_stored_deadline(stack: Stack) -> None:
    """02 §10.3: the core moves `deadline_at` to an hour after an approval's `expires_at` when that is later,
    and `save` writes it on the run's row — what the engine's timer and the janitor read."""
    second = parts(stack, engine=NullEngine())
    ctx = await open_request(stack, text="run the plan one")
    normalised, report = await validated(stack, plan_of(step("a", text="one")), ctx)
    handle = await second.execution.start(normalised, report, ctx, source="planner")
    assert isinstance(second.engine, NullEngine)
    [run] = second.engine.runs
    now = stack.clock.now()
    state = core.initial_state(
        normalised,
        workflow_id=handle.workflow_id,
        budget=ctx.budget,
        deadline_at=run.deadline_at,
        task_meta=run.task_meta,
    )
    state, _ = core.apply(state, WorkflowStarted(), now)
    state, _ = core.apply(state, PlanValidated(ok=True), now)
    state, _ = core.apply(state, NeedsApprovalEvent(task_id="a", approval_spec=spec()), now)
    expires_at = now + timedelta(days=2)
    state, effects = core.apply(
        state,
        ApprovalCreated(task_id="a", approval_id="apr_01JE7T2K9Q4M8XW3V5C6B7N8P9", expires_at=expires_at),
        now,
    )
    assert state.deadline_at == expires_at + timedelta(hours=1) and effects[0].kind == "persist_state"
    await stack.container.workflows.save(snapshot_of(state), tenant_id="acme")
    assert (await run_of(handle.workflow_id))["deadline_at"] == expires_at + timedelta(hours=1)
    escalated = expires_at + timedelta(days=1)
    state, _ = core.apply(state, ApprovalEscalated(task_id="a", expires_at=escalated), now)
    await stack.container.workflows.save(snapshot_of(state), tenant_id="acme")
    row = await run_of(handle.workflow_id)
    assert row["deadline_at"] == escalated + timedelta(hours=1) and row["status"] == "waiting_approval"


async def test_deadline_expires_workflow(stack: Stack) -> None:
    stack.spy.gates["testing.echo"] = asyncio.Event()
    ctx, handle = await start(stack, plan_of(step("a", text="held")))
    await asyncio.wait_for(stack.spy.entered.wait(), 5)
    stack.clock.advance(seconds=ctx.budget.max_runtime_seconds + 1)
    assert await handle.wait(3.0)
    run = await run_of(handle.workflow_id)
    assert run["status"] == "expired" and run["error"]["code"] == "workflow.deadline_exceeded"
    [task] = (await tasks_of(handle.workflow_id)).values()
    assert task["status"] == "cancelled"
    request = await request_of(ctx.request_id)
    assert request["status"] == "failed" and request["error"]["code"] == "workflow.deadline_exceeded"
    assert [e["event_type"] for e in await events_of(ctx.request_id)][-1] == "request.failed"


async def test_tainted_output_taints_later_preflight(stack: Stack) -> None:
    """A task whose output is untrusted taints the run; every later preflight is made with that taint."""
    second = parts(stack)
    second.caller.taints.add("a")
    plan = plan_of(step("a", text="read"), step("b", "testing.echo.run", "a", text="later"))
    _, handle = await start(stack, plan, execution=second.execution)
    await finished(handle)
    # Each task is preflighted twice: when released, and again at its execution (re-authorisation).
    a_contexts, b_contexts = second.caller.contexts("a"), second.caller.contexts("b")
    assert len(a_contexts) == len(b_contexts) == 2
    assert not any(c.taint.untrusted_content for c in a_contexts)
    assert all(c.taint.untrusted_content and "output:a" in c.taint.sources for c in b_contexts)


async def test_one_tasks_defect_fails_that_task_only(stack: Stack) -> None:
    """An exception the task runner does not expect — a defect — ends that task, not the run's other tasks:
    an optional task's defect leaves the run `completed`, a required one's fails it once the others end."""
    second = parts(stack)
    second.caller.raises["a"] = RuntimeError("a defect")
    # A compound plan: a planner's plan has no optional task (02 §9.3 check 12).
    plan = plan_of(step("a", text="one", optional=True), step("b", text="two"), source="compound")
    _, handle = await start(stack, plan, execution=second.execution, source="compound")
    await finished(handle)
    tasks = await tasks_of(handle.workflow_id)
    assert tasks["a"]["status"] == "failed" and tasks["a"]["error"]["code"] == "internal.error"
    assert tasks["b"]["status"] == "succeeded"
    assert (await run_of(handle.workflow_id))["status"] == "completed"

    second.caller.raises["c"] = RuntimeError("a defect")
    plan = plan_of(step("c", text="three"), step("d", text="four"))
    ctx, handle = await start(stack, plan, execution=second.execution)
    await finished(handle)
    tasks = await tasks_of(handle.workflow_id)
    assert tasks["c"]["status"] == "failed" and tasks["d"]["status"] == "succeeded"
    run = await run_of(handle.workflow_id)
    assert run["status"] == "failed" and run["error"]["details"]["task_id"] == "c"
    assert (await request_of(ctx.request_id))["status"] == "failed"


async def test_a_platform_error_raised_by_the_invoker_is_the_tasks_error(stack: Stack) -> None:
    second = parts(stack)
    second.caller.raises["a"] = PlatformError("tool.upstream_unavailable")
    _, handle = await start(stack, plan_of(step("a", text="x")), execution=second.execution)
    await finished(handle)
    [task] = (await tasks_of(handle.workflow_id)).values()
    # `transient-only`: retried with the same key until the policy is spent.
    assert task["status"] == "failed" and task["error"]["code"] == "tool.upstream_unavailable"
    assert task["attempt"] == 3 and len(stack.sleeper.delays) == 2


# ------------------------------------------------------------------------------------ the round-3 review


class LeaksCancelled:
    """A tool adapter whose library leaks a `CancelledError` for one input: nobody cancelled anything."""

    def __init__(self, inner: ToolAdapter) -> None:
        self.inner = inner

    async def run(
        self, tool: ToolView, arguments: Mapping[str, JsonValue], tool_ctx: ToolContext
    ) -> dict[str, JsonValue]:
        if arguments.get("text") == "boom":
            raise asyncio.CancelledError
        return await self.inner.run(tool, arguments, tool_ctx)


async def test_a_tool_that_raises_cancelled_by_itself_fails_its_task(stack: Stack) -> None:
    """The review's case: the run used to wait for ever (past its deadline, past the janitor). A cancellation
    nobody asked for is a failed attempt: `a` fails, `b` runs, and the run and its request end at once."""
    stack.spy.inner = LeaksCancelled(stack.spy.inner)
    second = parts(stack, cancel_poll_seconds=0.1)
    ctx, handle = await start(
        stack, plan_of(step("a", text="boom"), step("b", text="fine")), execution=second.execution
    )
    await finished(handle, 5)
    tasks = await tasks_of(handle.workflow_id)
    assert tasks["a"]["status"] == "failed" and tasks["a"]["error"]["code"] == "internal.error"
    assert tasks["b"]["status"] == "succeeded"
    run = await run_of(handle.workflow_id)
    assert run["status"] == "failed" and run["error"]["details"]["task_id"] == "a"
    request = await request_of(ctx.request_id)
    assert request["status"] == "failed" and request["error"]["code"] == "internal.error"


async def test_a_second_engine_on_the_same_run_stops_quietly(stack: Stack) -> None:
    """The review's case: two engines are handed the same run. The fence gives it to the first writer; the
    second's first save is stale and it stops — no task moves twice, no event twice, no second close — and
    the first completes the run and answers the request."""
    null = parts(stack, engine=NullEngine())
    plan = plan_of(step("a", text="one"), step("b", "testing.echo.run", "a", text="two"))
    ctx = await open_request(stack, text="run the plan one two")
    normalised, report = await validated(stack, plan, ctx)
    await null.execution.start(normalised, report, ctx, source="planner")
    assert isinstance(null.engine, NullEngine)
    [spec] = null.engine.runs
    first, late = parts(stack).engine, parts(stack).engine
    with capture_logs() as logs:
        one = await first.start(normalised, ctx, run=spec)
        two = await late.start(normalised, ctx, run=spec)
        await finished(one)
        await finished(two)
    [stale] = [line for line in logs if line["event"] == "workflow.stale_writer"]
    assert stale["seq"] == 1 and stale["stored_seq"] >= 1  # refused at its first save
    assert not [line for line in logs if line["event"] == "workflow.engine_failed"]
    assert (await run_of(spec.workflow_id))["status"] == "completed"
    request = await request_of(ctx.request_id)
    assert request["status"] == "completed"
    events = await events_of(ctx.request_id)
    assert statuses(events, "a") == ["ready", "running", "succeeded"]
    assert statuses(events, "b") == ["ready", "running", "succeeded"]
    assert [e["event_type"] for e in events].count("request.completed") == 1
    assert [e.arguments["text"] for e in stack.spy.entries] == ["one", "two"]  # each task ran once
    ended = await rows(
        "select event_type, outcome from audit.audit_events where workflow_id = %s"
        " and event_type like 'workflow.c%%'",
        spec.workflow_id,
    )
    assert ended == [{"event_type": "workflow.completed", "outcome": "success"}]


async def test_an_older_snapshot_writes_nothing(stack: Stack) -> None:
    """The review's case: a newer state is saved, then an older one. The older is refused (`StaleWrite`) and
    writes nothing — no task moves backwards, no event, no audit."""
    second = parts(stack, engine=NullEngine())
    ctx = await open_request(stack, text="run the plan one two")
    normalised, report = await validated(stack, plan_of(step("a", text="one"), step("b", text="two")), ctx)
    handle = await second.execution.start(normalised, report, ctx, source="planner")
    assert isinstance(second.engine, NullEngine)
    [spec] = second.engine.runs
    now = stack.clock.now()
    older = core.initial_state(
        normalised,
        workflow_id=handle.workflow_id,
        budget=ctx.budget,
        deadline_at=spec.deadline_at,
        task_meta=spec.task_meta,
    )
    for event in (WorkflowStarted(), PlanValidated(ok=True)):
        older, _ = core.apply(older, event, now)
    newer, _ = core.apply(older, PreflightPassed(task_id="a", idempotency_key="k"), now)
    newer, _ = core.apply(newer, TaskSucceeded(task_id="a", output_ref="o"), now)
    workflows = stack.container.workflows
    await workflows.save(snapshot_of(newer), tenant_id="acme")
    before = (
        await run_of(handle.workflow_id),
        await tasks_of(handle.workflow_id),
        await events_of(ctx.request_id),
    )
    with pytest.raises(StaleWrite) as refused:
        await workflows.save(snapshot_of(older), tenant_id="acme")
    assert (refused.value.offered, refused.value.stored) == (older.seq, newer.seq)
    with pytest.raises(StaleWrite):
        await workflows.save(snapshot_of(newer), tenant_id="acme")  # the same state again: not newer either
    after = (
        await run_of(handle.workflow_id),
        await tasks_of(handle.workflow_id),
        await events_of(ctx.request_id),
    )
    assert after == before
    assert after[1]["a"]["status"] == "succeeded" and after[0]["state_seq"] == newer.seq


def write_plan() -> Plan:
    return plan_of(step("w", "testing.write.unconfirmed", text="x"), source="workflow_manifest")


async def test_a_write_cancelled_in_mid_call_may_have_happened(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review's case: a write cancelled while its call is in flight used to end a plain `cancelled`. It
    ends with `tool.outcome_unknown` (`reason = cancelled`); the run and the request keep
    `workflow.cancelled` and list the task in `details.outcome_unknown_tasks`. The inline engine is chosen by
    force: only it exists until WP-5.2, and the core and the task runner are the ones the durable engine
    drives."""
    monkeypatch.setattr(service_module, "select_engine", lambda *args, **kwargs: "inline")
    stack.spy.gates["testing.write"] = asyncio.Event()  # never set: the call is in flight until cancelled
    second = parts(stack, cancel_poll_seconds=0.05)
    ctx, handle = await start(
        stack, write_plan(), source="workflow_manifest", deadline_seconds=60, execution=second.execution
    )
    await asyncio.wait_for(stack.spy.entered.wait(), 5)
    assert await second.execution.cancel(handle.workflow_id, tenant_id="acme")
    await finished(handle)
    w = (await tasks_of(handle.workflow_id))["w"]
    assert w["status"] == "cancelled" and w["error"]["code"] == "tool.outcome_unknown"
    assert w["error"]["details"]["reason"] == "cancelled"
    run = await run_of(handle.workflow_id)
    assert run["status"] == "cancelled" and run["error"]["code"] == "workflow.cancelled"
    assert run["error"]["details"]["outcome_unknown_tasks"] == ["w"]
    request = await request_of(ctx.request_id)
    assert request["status"] == "cancelled" and request["error"]["code"] == "workflow.cancelled"
    assert request["error"]["details"]["outcome_unknown_tasks"] == ["w"]


async def test_an_unanswered_write_cancelled_while_it_waits_keeps_its_error(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review's second case: the write's call ended `tool.outcome_unknown` and it waits to repeat it when
    the cancel lands. It keeps that error, and the run lists it."""
    monkeypatch.setattr(service_module, "select_engine", lambda *args, **kwargs: "inline")

    class Waits:
        async def sleep(self, milliseconds: float) -> None:
            await asyncio.Event().wait()  # the retry's wait: ends only when the engine cancels it

    second = parts(stack, cancel_poll_seconds=0.05)
    second.engine._sleeper = Waits()  # type: ignore[attr-defined]
    plan = plan_of(step("w", "testing.write.unconfirmed", text="x", explode=True), source="workflow_manifest")
    ctx, handle = await start(
        stack, plan, source="workflow_manifest", deadline_seconds=60, execution=second.execution
    )
    await until(lambda: _status(handle.workflow_id, "w", "retry_scheduled"))
    assert await second.execution.cancel(handle.workflow_id, tenant_id="acme")
    await finished(handle)
    w = (await tasks_of(handle.workflow_id))["w"]
    assert w["status"] == "cancelled" and w["error"]["code"] == "tool.outcome_unknown"
    run = await run_of(handle.workflow_id)
    assert run["error"]["details"]["outcome_unknown_tasks"] == ["w"]
    assert (await request_of(ctx.request_id))["error"]["details"]["outcome_unknown_tasks"] == ["w"]


async def _status(workflow_id: str, task_id: str, status: str) -> bool:
    tasks = await tasks_of(workflow_id)
    return bool(tasks) and tasks[task_id]["status"] == status
