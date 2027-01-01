"""The worker's jobs (WP-4.2): `janitor` (05 §14) and `outbox_relay` (ADR-008).

A process that dies mid-run leaves its rows as they were: the request `running`, the run and some tasks
non-terminal. The tests leave rows in exactly that state — the execution service writes them, an engine that
runs nothing stands for the dead process, and the repository saves a state part-way through — then move the
test clock and run the job once, as `aep jobs run` does.
"""

import asyncio
from datetime import timedelta
from typing import Any

import pytest

from aep.common.errors import PlatformError
from aep.common.plan import Plan
from aep.orchestration import core
from aep.orchestration.state import PlanValidated, PreflightPassed, TaskSucceeded, WorkflowStarted
from aep.orchestration.views import snapshot_of
from aep.storage.repositories.workflows import StaleWrite
from aep.storage.session import tenant_session
from aep.worker.jobs import JOBS, JobContext
from tests.support.orchestration import meta
from tests.support.runs import (
    NullEngine,
    events_of,
    open_request,
    parts,
    plan_of,
    request_of,
    rows,
    run_of,
    step,
    tasks_of,
    validated,
)
from tests.support.stack import Stack

pytestmark = pytest.mark.integration

MARGIN = timedelta(seconds=60)


async def janitor(stack: Stack) -> dict[str, int]:
    return await JOBS["janitor"].fn(JobContext.of(stack.container))


async def lost_run(stack: Stack) -> tuple[str, str]:
    """A run whose process died with task `a` running and `b` waiting for it."""
    second = parts(stack, engine=NullEngine())
    plan = plan_of(step("a", text="one"), step("b", "testing.echo.run", "a", text="two"))
    ctx = await open_request(stack, text="run the plan one two")
    normalised, report = await validated(stack, plan, ctx)
    handle = await second.execution.start(normalised, report, ctx, source="planner")
    assert isinstance(second.engine, NullEngine)
    [spec] = second.engine.runs
    now = stack.clock.now()
    state = core.initial_state(
        normalised,
        workflow_id=handle.workflow_id,
        budget=ctx.budget,
        deadline_at=spec.deadline_at,
        task_meta=spec.task_meta,
    )
    for event in (
        WorkflowStarted(),
        PlanValidated(ok=True),
        PreflightPassed(task_id="a", idempotency_key="k"),
    ):
        state, _ = core.apply(state, event, now)
    await stack.container.workflows.save(snapshot_of(state), tenant_id="acme")
    return ctx.request_id, handle.workflow_id


async def deadline_of(request_id: str) -> Any:
    return (await request_of(request_id))["run_deadline_at"]


async def test_stale_inline_run_marked_failed(stack: Stack) -> None:
    request_id, workflow_id = await lost_run(stack)
    assert {t: r["status"] for t, r in (await tasks_of(workflow_id)).items()} == {
        "a": "running",
        "b": "pending",
    }
    stack.clock.advance(seconds=(await deadline_of(request_id) - stack.clock.now()).total_seconds() + 61)
    assert await janitor(stack) == {
        "found": 1,
        "requests_failed": 1,
        "requests_finished": 0,
        "workflows_failed": 1,
    }
    run = await run_of(workflow_id)
    assert run["status"] == "failed" and run["error"]["code"] == "internal.error" and run["finished_at"]
    assert {t: r["status"] for t, r in (await tasks_of(workflow_id)).items()} == {
        "a": "cancelled",
        "b": "cancelled",
    }
    request = await request_of(request_id)
    assert request["status"] == "failed" and request["error"]["code"] == "internal.error"
    events = await events_of(request_id)
    assert events[-1]["event_type"] == "request.failed"
    cancelled = [
        e["payload"]["data"]["task_id"] for e in events if e["payload"]["data"].get("status") == "cancelled"
    ]
    assert sorted(cancelled) == ["a", "b"]
    trail = await rows(
        "select event_type, outcome from audit.audit_events where request_id = %s"
        " order by occurred_at, event_id",
        request_id,
    )
    assert ("workflow.completed", "failure") in [(r["event_type"], r["outcome"]) for r in trail]
    assert trail[-1]["event_type"] == "request.completed" and trail[-1]["outcome"] == "failure"
    assert await janitor(stack) == {
        "found": 0,
        "requests_failed": 0,
        "requests_finished": 0,
        "workflows_failed": 0,
    }  # once only


async def test_stale_direct_request_without_a_run_is_marked_failed(stack: Stack) -> None:
    ctx = await open_request(stack)
    stack.clock.advance(seconds=ctx.budget.max_runtime_seconds + 61)
    assert await janitor(stack) == {
        "found": 1,
        "requests_failed": 1,
        "requests_finished": 0,
        "workflows_failed": 0,
    }
    request = await request_of(ctx.request_id)
    assert request["status"] == "failed" and request["error"]["code"] == "internal.error"
    assert request["workflow_id"] is None and request["completed_at"] == stack.clock.now()


async def test_fresh_run_untouched(stack: Stack) -> None:
    request_id, workflow_id = await lost_run(stack)
    assert await janitor(stack) == {
        "found": 0,
        "requests_failed": 0,
        "requests_finished": 0,
        "workflows_failed": 0,
    }
    assert (await request_of(request_id))["status"] == "running"
    assert (await run_of(workflow_id))["status"] == "running"


async def test_run_past_max_runtime_but_within_the_margin_is_untouched(stack: Stack) -> None:
    request_id, workflow_id = await lost_run(stack)
    stack.clock.advance(seconds=(await deadline_of(request_id) - stack.clock.now()).total_seconds() + 30)
    assert await janitor(stack) == {
        "found": 0,
        "requests_failed": 0,
        "requests_finished": 0,
        "workflows_failed": 0,
    }
    assert (await request_of(request_id))["status"] == "running"
    assert (await run_of(workflow_id))["status"] == "running"
    stack.clock.advance(seconds=31)  # now more than 60 s past it
    assert (await janitor(stack))["requests_failed"] == 1


async def test_outbox_relay_marks_rows_published(stack: Stack) -> None:
    ctx = await open_request(stack)
    await open_request(stack, "bob")
    unpublished = "select count(*) as n from runtime.outbox where published_at is null"
    assert (await rows(unpublished))[0]["n"] == 2
    assert await JOBS["outbox_relay"].fn(JobContext.of(stack.container)) == {"published": 2}
    assert (await rows(unpublished))[0]["n"] == 0
    assert await JOBS["outbox_relay"].fn(JobContext.of(stack.container)) == {"published": 0}
    [row] = await rows(
        "select published_at from runtime.outbox where payload->>'request_id' = %s", ctx.request_id
    )
    assert row["published_at"] == stack.clock.now()


# ------------------------------------------------------------------------------------ the round-3 review


async def test_four_janitors_close_a_lost_run_once(stack: Stack) -> None:
    """The review's case: four janitors at once on one lost run. The run's row is locked and read again, so
    one closes it — one set of task events, one `workflow.completed` — and the other three write nothing."""
    request_id, workflow_id = await lost_run(stack)
    stack.clock.advance(seconds=(await deadline_of(request_id) - stack.clock.now()).total_seconds() + 61)
    answers = await asyncio.gather(*[janitor(stack) for _ in range(4)])
    assert sum(a["workflows_failed"] for a in answers) == 1
    assert sum(a["requests_failed"] for a in answers) == 1
    assert sum(a["requests_finished"] for a in answers) == 0
    events = await events_of(request_id)
    changes = [(e["payload"]["data"]["task_id"], e["payload"]["data"]["status"]) for e in events[1:-1]]
    assert changes.count(("a", "cancelled")) == 1 and changes.count(("b", "cancelled")) == 1
    assert [e["event_type"] for e in events].count("request.failed") == 1
    ended = await rows(
        "select event_type from audit.audit_events"
        " where workflow_id = %s and event_type = 'workflow.completed'",
        workflow_id,
    )
    assert len(ended) == 1
    run = await run_of(workflow_id)
    assert run["state_seq"] == 4  # three steps saved, one more for the close: an engine waking now is stale


async def test_a_close_does_not_overwrite_a_run_completed_in_its_window(stack: Stack) -> None:
    """The review's forced window: the live engine completes the run between the janitor's decision to look
    and its write. Closing locks the row and reads it again, so the engine's `completed` is kept and the
    close writes nothing."""
    second = parts(stack, engine=NullEngine())
    ctx = await open_request(stack, text="run the plan one")
    normalised, report = await validated(stack, plan_of(step("a", text="one")), ctx)
    handle = await second.execution.start(normalised, report, ctx, source="planner")
    assert isinstance(second.engine, NullEngine)
    [spec] = second.engine.runs
    now = stack.clock.now()
    state = core.initial_state(
        normalised,
        workflow_id=handle.workflow_id,
        budget=ctx.budget,
        deadline_at=spec.deadline_at,
        task_meta=spec.task_meta,
    )
    for event in (
        WorkflowStarted(),
        PlanValidated(ok=True),
        PreflightPassed(task_id="a", idempotency_key="k"),
    ):
        state, _ = core.apply(state, event, now)
    workflows = stack.container.workflows
    await workflows.save(snapshot_of(state), tenant_id="acme")
    done, _ = core.apply(state, TaskSucceeded(task_id="a", output_ref="out_a"), now)
    await workflows.save(snapshot_of(done), tenant_id="acme")  # the engine commits the run's completion
    error = PlatformError("internal.error", details={"reason": "run_lost"}).to_error_info()
    async with tenant_session(stack.container.engines, "acme") as conn:
        assert not await workflows.close_lost_run(conn, "acme", handle.workflow_id, error)
    run = await run_of(handle.workflow_id)
    assert run["status"] == "completed" and run["error"] is None
    assert (await tasks_of(handle.workflow_id))["a"]["status"] == "succeeded"
    ended = await rows(
        "select event_type, outcome from audit.audit_events where workflow_id = %s"
        " and event_type like 'workflow.c%%'",
        handle.workflow_id,
    )
    assert ended == [{"event_type": "workflow.completed", "outcome": "success"}]


async def test_a_close_waits_for_a_save_in_flight(stack: Stack) -> None:
    """The lock, as the engine and the janitor meet it: the engine's save holds the run's row; a close
    started meanwhile waits for it, then finds the run terminal and writes nothing."""
    second = parts(stack, engine=NullEngine())
    ctx = await open_request(stack, text="run the plan one")
    normalised, report = await validated(stack, plan_of(step("a", text="one")), ctx)
    handle = await second.execution.start(normalised, report, ctx, source="planner")
    assert isinstance(second.engine, NullEngine)
    [spec] = second.engine.runs
    now = stack.clock.now()
    state = core.initial_state(
        normalised,
        workflow_id=handle.workflow_id,
        budget=ctx.budget,
        deadline_at=spec.deadline_at,
        task_meta=spec.task_meta,
    )
    for event in (
        WorkflowStarted(),
        PlanValidated(ok=True),
        PreflightPassed(task_id="a", idempotency_key="k"),
    ):
        state, _ = core.apply(state, event, now)
    workflows = stack.container.workflows
    await workflows.save(snapshot_of(state), tenant_id="acme")
    done, _ = core.apply(state, TaskSucceeded(task_id="a", output_ref="out_a"), now)
    error = PlatformError("internal.error", details={"reason": "run_lost"}).to_error_info()
    outbox = stack.container.outbox
    real_emit = outbox.emit
    holding = asyncio.Event()
    go_on = asyncio.Event()

    async def slow_emit(*args: Any, **kwargs: Any) -> Any:
        holding.set()
        await go_on.wait()  # the save holds the run's row lock here
        return await real_emit(*args, **kwargs)

    outbox.emit = slow_emit  # type: ignore[method-assign]
    saving = asyncio.create_task(workflows.save(snapshot_of(done), tenant_id="acme"))
    await asyncio.wait_for(holding.wait(), 5)
    outbox.emit = real_emit  # type: ignore[method-assign]

    async def close() -> bool:
        async with tenant_session(stack.container.engines, "acme") as conn:
            return await workflows.close_lost_run(conn, "acme", handle.workflow_id, error)

    closing = asyncio.create_task(close())
    await asyncio.sleep(0.2)
    assert not closing.done()  # waiting on the row lock the save holds
    go_on.set()
    await saving
    assert await closing is False
    assert (await run_of(handle.workflow_id))["status"] == "completed"


async def completed_with_open_request(stack: Stack) -> tuple[str, str]:
    """A run that completed, and its request still `running`: the process died between the run's last save
    and the request's ending."""
    second = parts(stack, engine=NullEngine())
    ctx = await open_request(stack, text="run the plan one")
    normalised, report = await validated(stack, plan_of(step("a", text="one")), ctx)
    handle = await second.execution.start(normalised, report, ctx, source="planner")
    assert isinstance(second.engine, NullEngine)
    [spec] = second.engine.runs
    now = stack.clock.now()
    state = core.initial_state(
        normalised,
        workflow_id=handle.workflow_id,
        budget=ctx.budget,
        deadline_at=spec.deadline_at,
        task_meta=spec.task_meta,
    )
    for event in (
        WorkflowStarted(),
        PlanValidated(ok=True),
        PreflightPassed(task_id="a", idempotency_key="k"),
    ):
        state, _ = core.apply(state, event, now)
    # No output was stored under this reference: the request's result is the plan's, with what exists.
    state, _ = core.apply(state, TaskSucceeded(task_id="a", output_ref="out_a"), now)
    await stack.container.workflows.save(snapshot_of(state), tenant_id="acme")
    return ctx.request_id, handle.workflow_id


async def test_the_janitor_finishes_a_request_from_its_completed_run(stack: Stack) -> None:
    """02 §10.6: the janitor ends such a request from the run — `completed`, with the run's usage — and counts
    it `requests_finished`; it does not fail it. The engine's own ending arriving after writes nothing."""
    request_id, workflow_id = await completed_with_open_request(stack)
    stack.clock.advance(seconds=(await deadline_of(request_id) - stack.clock.now()).total_seconds() + 61)
    assert await janitor(stack) == {
        "found": 1,
        "requests_failed": 0,
        "requests_finished": 1,
        "workflows_failed": 0,
    }
    request = await request_of(request_id)
    assert request["status"] == "completed" and request["error"] is None
    assert (await run_of(workflow_id))["status"] == "completed"
    assert not await stack.container.finalizer.finalize(workflow_id, "acme")  # the engine, late
    events = [e["event_type"] for e in await events_of(request_id)]
    assert events.count("request.completed") == 1 and "request.failed" not in events
    assert await janitor(stack) == {
        "found": 0,
        "requests_failed": 0,
        "requests_finished": 0,
        "workflows_failed": 0,
    }


async def test_the_engines_ending_first_leaves_the_janitor_nothing(stack: Stack) -> None:
    request_id, workflow_id = await completed_with_open_request(stack)
    assert await stack.container.finalizer.finalize(workflow_id, "acme")  # the engine ends it
    stack.clock.advance(seconds=(await deadline_of(request_id) - stack.clock.now()).total_seconds() + 61)
    assert await janitor(stack) == {
        "found": 0,
        "requests_failed": 0,
        "requests_finished": 0,
        "workflows_failed": 0,
    }
    assert (await request_of(request_id))["status"] == "completed"


async def test_a_save_that_waits_for_a_close_is_stale(stack: Stack) -> None:
    """The review's window the other way round: the close holds the run's row when the engine's completion
    arrives. The save waits for the lock, then finds a count past its own and writes nothing (`StaleWrite`):
    the closed run stays `failed`, with one terminal event."""
    _, workflow_id = await lost_run(stack)
    error = PlatformError("internal.error", details={"reason": "run_lost"}).to_error_info()
    workflows = stack.container.workflows
    assert (await tasks_of(workflow_id))["a"]["status"] == "running"
    closing_holds = asyncio.Event()
    let_go = asyncio.Event()

    async def close() -> bool:
        async with tenant_session(stack.container.engines, "acme") as conn:
            closed = await workflows.close_lost_run(conn, "acme", workflow_id, error)
            closing_holds.set()
            await let_go.wait()  # the transaction, and the row lock with it, is still open
            return closed

    closing = asyncio.create_task(close())
    await asyncio.wait_for(closing_holds.wait(), 5)
    state = await engine_state_after_three_steps(stack, workflow_id)
    done, _ = core.apply(state, TaskSucceeded(task_id="a", output_ref="out_a"), stack.clock.now())
    saving = asyncio.create_task(workflows.save(snapshot_of(done), tenant_id="acme"))
    await asyncio.sleep(0.2)
    assert not saving.done()  # waiting on the row lock the close holds
    let_go.set()
    assert await closing
    with pytest.raises(StaleWrite):
        await saving
    assert (await run_of(workflow_id))["status"] == "failed"
    assert (await tasks_of(workflow_id))["a"]["status"] == "cancelled"
    ended = await rows(
        "select event_type from audit.audit_events where workflow_id = %s and event_type like 'workflow.c%%'",
        workflow_id,
    )
    assert len(ended) == 1


async def engine_state_after_three_steps(stack: Stack, workflow_id: str) -> Any:
    """The state `lost_run`'s engine held in memory: started, validated, `a` running (three steps)."""
    run = await stack.container.workflows.view(workflow_id, "acme")
    assert run is not None
    [stored] = await rows("select plan from runtime.plans where plan_id = %s", run.plan_id)
    plan = Plan.model_validate(stored["plan"])
    metas = {t.task_id: meta() for t in plan.tasks}
    state = core.initial_state(
        plan, workflow_id=workflow_id, budget=run.budgets, deadline_at=run.deadline_at, task_meta=metas
    )
    now = stack.clock.now()
    for event in (
        WorkflowStarted(),
        PlanValidated(ok=True),
        PreflightPassed(task_id="a", idempotency_key="k"),
    ):
        state, _ = core.apply(state, event, now)
    return state
