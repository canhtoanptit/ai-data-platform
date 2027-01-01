"""`ExecutionService.start`, `deadline_for` and `plan_result` (WP-4.2, 02 §9.2, §10.3, 03 §7)."""

from datetime import timedelta

import pytest

from aep.common.budget import budget_scope
from aep.common.errors import ERROR_CATALOGUE, PlatformError
from aep.common.hashing import canonical_json, sha256_hex
from aep.common.plan import Condition, InputBinding
from aep.common.types import ApprovalSettings
from aep.orchestration import core
from aep.orchestration.service import deadline_for
from aep.orchestration.state import PlanValidated, WorkflowStarted
from aep.orchestration.tasks import RunFacts
from tests.support.runs import (
    NullEngine,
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
    validated,
)
from tests.support.stack import Stack

pytestmark = pytest.mark.integration


async def test_snapshot_and_deadlines_stored(stack: Stack) -> None:
    second = parts(stack, engine=NullEngine())  # the rows as start leaves them, before anything runs
    plan = plan_of(step("a", text="one"), step("b", "testing.echo.run", "a", text="two"))
    ctx = await open_request(stack, text="run the plan one two")
    normalised, report = await validated(stack, plan, ctx)
    handle = await second.execution.start(normalised, report, ctx, source="planner")
    now = stack.clock.now()
    run = await run_of(handle.workflow_id)
    assert run["status"] == "created" and run["engine"] == "inline" and run["request_id"] == ctx.request_id
    snapshot = run["principal_snapshot"]
    assert snapshot["subject_id"] == ctx.principal.subject_id and snapshot["subject_type"] == "user"
    assert "testing.use" in snapshot["permissions"] and sorted(snapshot["roles"]) == sorted(
        ctx.principal.roles
    )
    assert run["budgets"] == ctx.budget.model_dump(mode="json")
    assert run["deadline_at"] == now + timedelta(seconds=ctx.budget.max_runtime_seconds)
    assert run["authz_expires_at"] == now + timedelta(seconds=604800)  # the default window, 7 days
    assert run["cancel_requested_at"] is None
    tasks = await tasks_of(handle.workflow_id)
    assert {t: (r["status"], r["attempt"], r["depends_on"]) for t, r in tasks.items()} == {
        "a": ("pending", 0, []),
        "b": ("pending", 0, ["a"]),
    }
    [plan_row] = await rows("select * from runtime.plans where plan_id = %s", normalised.plan_id)
    assert plan_row["status"] == "executed" and plan_row["source"] == "planner"
    assert plan_row["plan_hash"] == sha256_hex(canonical_json(normalised.model_dump(mode="json")))
    assert plan_row["validation"] == report.model_dump(mode="json")
    assert (await request_of(ctx.request_id))["workflow_id"] == handle.workflow_id
    [started] = await rows(
        "select outcome, details from audit.audit_events where event_type = 'workflow.started'"
        " and workflow_id = %s",
        handle.workflow_id,
    )
    assert started["outcome"] == "success" and started["details"]["engine"] == "inline"


async def test_deadline_follows_the_plan_source(stack: Stack) -> None:
    second = parts(stack, engine=NullEngine())
    now = stack.clock.now()
    for source in ("planner", "compound"):
        plan = plan_of(step("a", text="one"), source=source)
        ctx = await open_request(stack, text="run the plan one")
        normalised, report = await validated(stack, plan, ctx, source=source)
        handle = await second.execution.start(normalised, report, ctx, source=source)
        run = await run_of(handle.workflow_id)
        assert run["deadline_at"] == now + timedelta(seconds=ctx.budget.max_runtime_seconds), source

    # direct: the confirmation's time, the approval's lifetime and an hour.
    snapshot = await stack.container.registry.cache.current()
    write = snapshot.capability("testing.write.run")
    echo = snapshot.capability("testing.echo.run")
    assert write is not None and echo is not None
    ctx = await open_request(stack)
    ttl = stack.container.settings.confirmation_ttl_s
    lifetime = write.approval_expiry_seconds or ctx.tenant_settings.approvals.default_expiry_seconds
    direct = plan_of(step("a", "testing.write.run", text="x"), source="direct")
    got = deadline_for("direct", direct, ctx, {"testing.write.run": write}, now=now, confirmation_ttl_s=ttl)
    assert got == now + timedelta(seconds=ttl + lifetime) + timedelta(hours=1)
    # A capability whose approval mode is `none` can never be asked for one: no lifetime is added.
    never = echo.model_copy(update={"approval_mode": "none"})
    read = plan_of(step("a", text="x"), source="direct")
    got = deadline_for("direct", read, ctx, {"testing.echo.run": never}, now=now, confirmation_ttl_s=ttl)
    assert got == now + timedelta(seconds=ttl) + timedelta(hours=1)
    # workflow_manifest: the manifest's deadlineSeconds, which its caller passes (WP-5.3).
    manifest = plan_of(step("a", text="x"), source="workflow_manifest")
    got = deadline_for(
        "workflow_manifest",
        manifest,
        ctx,
        {"testing.echo.run": echo},
        now=now,
        confirmation_ttl_s=ttl,
        deadline_seconds=600,
    )
    assert got == now + timedelta(seconds=600)
    with pytest.raises(ValueError):
        deadline_for("workflow_manifest", manifest, ctx, {}, now=now, confirmation_ttl_s=ttl)

    # A tenant window of an hour sets the authorization window an hour out.
    ctx = await open_request(stack, text="run the plan one")
    hour = ctx.tenant_settings.model_copy(update={"approvals": ApprovalSettings(authz_window_seconds=3600)})
    ctx = ctx.model_copy(update={"tenant_settings": hour})
    normalised, report = await validated(stack, plan_of(step("a", text="one")), ctx)
    handle = await second.execution.start(normalised, report, ctx, source="planner")
    assert (await run_of(handle.workflow_id))["authz_expires_at"] == now + timedelta(hours=1)


async def test_ctx_default_is_resolved_once_per_task(stack: Stack) -> None:
    """`$ctx.today`, with the clock moved by a day between the first and the second preflight: the stored
    input and the idempotency key are unchanged, and `defaults_at` was written once."""
    second = parts(stack, engine=NullEngine())
    ctx = await open_request(stack, text="run the plan")
    normalised, report = await validated(stack, plan_of(step("a", "testing.dated.run")), ctx)
    handle = await second.execution.start(normalised, report, ctx, source="planner")
    assert isinstance(second.engine, NullEngine)
    [run] = second.engine.runs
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
    facts = RunFacts(workflow_id=handle.workflow_id, tenant_id="acme", source="planner", message="m")
    task = normalised.tasks[0]

    async def stored() -> tuple[object, object]:
        [row] = await rows(
            "select input, defaults_at from runtime.task_runs where workflow_id = %s", handle.workflow_id
        )
        return row["input"], row["defaults_at"]

    async with budget_scope(ctx.budget):
        first = await second.runner.preflight(task, state, ctx, run=facts)
        before = await stored()
        stack.clock.advance(days=1)
        again = await second.runner.preflight(task, state, ctx, run=facts)
    assert first.kind == again.kind == "preflight_passed"
    assert first.idempotency_key == again.idempotency_key  # type: ignore[union-attr]
    assert await stored() == before == ({"day": day_1.date().isoformat()}, day_1)


async def test_durable_needed_but_unconfigured_is_503_and_nothing_runs(stack: Stack) -> None:
    assert stack.container.settings.durable_engine == "none"
    # A read asked for asynchronously, and a write: both need the durable engine (05 §6.5).
    cases = [
        (plan_of(step("a", text="x")), "planner", {"requested_mode": "async"}),
        (
            plan_of(step("a", "testing.write.run", text="x"), source="workflow_manifest"),
            "workflow_manifest",
            {"deadline_seconds": 600},
        ),
    ]
    for plan, source, options in cases:
        ctx = await open_request(stack, text="run the plan x")
        normalised, report = await validated(stack, plan, ctx, source=source)  # type: ignore[arg-type]
        with pytest.raises(PlatformError) as refused:
            await stack.container.execution.start(normalised, report, ctx, source=source, **options)  # type: ignore[arg-type]
        assert refused.value.code == "workflow.durable_engine_unavailable"
        assert ERROR_CATALOGUE[refused.value.code].http_status == 503
        [plan_row] = await rows("select status from runtime.plans where plan_id = %s", normalised.plan_id)
        assert plan_row["status"] == "validated"  # stored, never run
    assert await rows("select * from runtime.workflow_runs") == []
    assert await rows("select * from runtime.task_runs") == []
    assert stack.spy.entries == []


async def test_plan_result_single_leaf(stack: Stack) -> None:
    plan = plan_of(step("a", text="first"), step("b", "testing.echo.run", "a", text="last"))
    ctx, handle = await start(stack, plan)
    await finished(handle)
    assert (await request_of(ctx.request_id))["result"]["data"] == {"text": "last"}


async def test_plan_result_several_leaves(stack: Stack) -> None:
    """`{task_id: output}` over the leaves; a skipped leaf and a failed optional one are left out."""
    skipped = step("c", text="never")
    skipped = skipped.model_copy(
        update={
            "when": Condition(
                path=InputBinding(task_id="a", path="$.text"), op="equals", value="something else"
            ),
            "depends_on": ["a"],
        }
    )
    failing = step("d", "testing.flaky.run", fail_code="tool.business_rule", fail_times=1, optional=True)
    plan = plan_of(
        step("a", text="one"),
        step("b", text="two"),
        skipped,
        failing,
        step("e", text="three"),
        source="workflow_manifest",
    )
    ctx, handle = await start(stack, plan, source="workflow_manifest", deadline_seconds=600)
    await finished(handle)
    tasks = await tasks_of(handle.workflow_id)
    assert {t: r["status"] for t, r in tasks.items()} == {
        "a": "succeeded",
        "b": "succeeded",
        "c": "skipped",
        "d": "failed",
        "e": "succeeded",
    }
    request = await request_of(ctx.request_id)
    assert request["status"] == "completed"
    # `a` is not a leaf (`c` depends on it); `c` was skipped and `d` is an optional task that failed.
    assert request["result"]["data"] == {"b": {"text": "two"}, "e": {"text": "three"}}


async def test_plan_result_output_bindings(stack: Stack) -> None:
    plan = plan_of(
        step("a", text="one"),
        step("b", text="two"),
        source="workflow_manifest",
        output_bindings={"first": ("a", "$.text"), "second": ("b", "$.text")},
    )
    ctx, handle = await start(stack, plan, source="workflow_manifest", deadline_seconds=600)
    await finished(handle)
    assert (await request_of(ctx.request_id))["result"]["data"] == {"first": "one", "second": "two"}
