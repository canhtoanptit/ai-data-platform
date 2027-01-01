"""Every row of the transition tables of 02 §10.2 (tasks) and §10.3 (workflows), one case each; every other
(status, event) pair raises `IllegalTransition`; a late event for a terminal task or workflow changes nothing.

Rows a run reaches only through a stop (a dependency `cancelled`) are set up by building the state directly:
the core is a function of its state, so the row is exercised exactly as written.
"""

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest

from aep.common.plan import Condition, InputBinding, PollSpec
from aep.common.retry import delay_ms
from aep.orchestration import core
from aep.orchestration.state import (
    TERMINAL_TASK,
    ApprovalCreated,
    ApprovalDecided,
    ApprovalEscalated,
    ApprovalExpired,
    CancelRequested,
    CancelTask,
    CompleteWorkflow,
    DeadlineReached,
    Event,
    ExecuteTask,
    ExecutionState,
    IllegalTransition,
    PersistState,
    PlanValidated,
    PreflightFailed,
    PreflightNeedsApproval,
    PreflightPassed,
    PreflightSkipped,
    RequestApproval,
    RetryDue,
    ScheduleRetry,
    TaskCancelled,
    TaskFailed,
    TaskSucceeded,
    WorkflowStarted,
)
from tests.support.orchestration import (
    DEADLINE,
    T0,
    err,
    meta,
    plan,
    released,
    spec,
    started,
    state_of,
    step,
    task,
    with_task,
)

pytestmark = pytest.mark.unit

POLL = PollSpec(
    until=Condition(path=InputBinding(task_id="a", path="$.text"), op="equals", value="done"),
    interval_seconds=10,
    timeout_seconds=30,
)


def running_a(**metas: Any) -> ExecutionState:
    """A one-task run whose task `a` is running (attempt 1)."""
    s, _ = started(plan(task("a")), {"a": meta(**metas)})
    s, _ = step(s, PreflightPassed(task_id="a", idempotency_key="key-a"))
    assert s.tasks["a"].status == "running"
    return s


def unknown_then_ready(**metas: Any) -> ExecutionState:
    """Task `a` of a write whose first attempt ended `tool.outcome_unknown`, retried: `ready`, preflight
    asked."""
    s = running_a(retry="transient-only", side_effect=True, idempotent=True, **metas)
    s, effects = step(s, TaskFailed(task_id="a", error=err("tool.outcome_unknown"), jitter_u=0.5))
    assert s.tasks["a"].status == "retry_scheduled" and s.tasks["a"].error is not None
    s, effects = step(s, RetryDue(task_id="a"))
    assert released(effects) == ["a"] and s.tasks["a"].error.code == "tool.outcome_unknown"  # type: ignore[union-attr]
    return s


def waiting_a() -> ExecutionState:
    s, _ = started(plan(task("a")))
    s, _ = step(s, PreflightNeedsApproval(task_id="a", approval_spec=spec()))
    assert s.tasks["a"].status == "waiting_approval"
    return s


# ---------------------------------------------------------------------------------------- 02 §10.2: tasks


def t_pending_dependencies_succeeded() -> None:
    s, _ = started(plan(task("a"), task("b", "a")))
    assert s.tasks["b"].status == "pending"
    s, _ = step(s, PreflightPassed(task_id="a", idempotency_key="k"))
    s, effects = step(s, TaskSucceeded(task_id="a", output_ref="out_a"))
    assert s.tasks["b"].status == "ready" and released(effects) == ["b"]


def t_pending_optional_dependency_ended(how: str) -> Callable[[], None]:
    def case() -> None:
        s, _ = started(plan(task("a", optional=True), task("b", "a")))
        if how == "failed":
            s, _ = step(s, PreflightFailed(task_id="a", error=err("policy.denied")))
        elif how == "skipped":
            s, _ = step(s, PreflightSkipped(task_id="a"))
        else:
            s, _ = step(s, PreflightPassed(task_id="a", idempotency_key="k"))
            s, _ = step(s, TaskSucceeded(task_id="a", output_ref="out_a"))
        assert (
            s.tasks["a"].status == how
            and s.tasks["b"].status == "ready"
            and s.tasks["b"].task_id in s.in_preflight
        )

    return case


def t_pending_optional_dependency_running() -> None:
    """An optional dependency that has not ended holds its dependent back: the dependency is an order."""
    s, _ = started(plan(task("a", optional=True), task("b", "a")))
    s, _ = step(s, PreflightPassed(task_id="a", idempotency_key="k"))
    assert s.tasks["b"].status == "pending"


def t_pending_dependency_failed() -> None:
    s, _ = started(plan(task("a"), task("b", "a")))
    s, _ = step(s, PreflightFailed(task_id="a", error=err("policy.denied")))
    assert s.tasks["b"].status == "skipped"


def t_pending_dependency_skipped() -> None:
    s, _ = started(plan(task("a"), task("b", "a")))
    s, _ = step(s, PreflightSkipped(task_id="a"))
    assert s.tasks["b"].status == "skipped"


def t_pending_dependency_cancelled() -> None:
    # Reached in a run only through a stop, which cancels every task; set up directly.
    s, _ = started(plan(task("a"), task("b", "a"), task("c")))
    s = with_task(s, "a", status="cancelled", completed_seq=1)
    s = s.model_copy(update={"in_preflight": ("c",)})
    s, _ = step(s, PreflightPassed(task_id="c", idempotency_key="k"))
    assert s.tasks["b"].status == "skipped"


def t_ready_when_false() -> None:
    s, _ = started(plan(task("a"), task("b", "a")))
    s, _ = step(s, PreflightSkipped(task_id="a"))
    assert s.tasks["a"].status == "skipped" and s.tasks["b"].status == "skipped"  # dependents skip too


def t_ready_preflight_passed() -> None:
    s, _ = started(plan(task("a")))
    assert s.tasks["a"].attempt == 0
    s, effects = step(s, PreflightPassed(task_id="a", idempotency_key="key-a"))
    assert s.tasks["a"].status == "running" and s.tasks["a"].attempt == 1
    assert ExecuteTask(task_id="a", attempt=1, idempotency_key="key-a") in effects


def t_ready_needs_approval() -> None:
    s, _ = started(plan(task("a")))
    s, effects = step(s, PreflightNeedsApproval(task_id="a", approval_spec=spec()))
    assert s.tasks["a"].status == "waiting_approval"
    assert RequestApproval(task_id="a", approval_spec=spec()) in effects


def t_ready_preflight_failed() -> None:
    s, _ = started(plan(task("a")), {"a": meta(retry="transient-only")})
    s, effects = step(s, PreflightFailed(task_id="a", error=err("tool.upstream_unavailable")))
    # Never retried, even with a code the policy would retry.
    assert s.tasks["a"].status == "failed" and s.tasks["a"].error == err("tool.upstream_unavailable")
    assert not any(isinstance(e, ScheduleRetry) for e in effects)


def t_ready_preflight_failed_after_unknown() -> None:
    s = unknown_then_ready()
    # A durable task's refusal of a locked subject is `policy.denied` with the platform's reason (02 §12.4).
    s, _ = step(s, PreflightFailed(task_id="a", error=err("policy.denied", reason="subject.locked")))
    error = s.tasks["a"].error
    assert s.tasks["a"].status == "failed" and error is not None
    assert error.code == "tool.outcome_unknown" and error.details["blocked_by"] == "subject.locked"


def t_running_refused_before_call_after_unknown() -> None:
    s = unknown_then_ready()
    s, _ = step(s, PreflightPassed(task_id="a", idempotency_key="key-a"))
    refusal = TaskFailed(task_id="a", error=err("approval.expired"), jitter_u=0.1, refused_before_call=True)
    s, _ = step(s, refusal)
    error = s.tasks["a"].error
    assert s.tasks["a"].status == "failed" and error is not None
    assert error.code == "tool.outcome_unknown" and error.details["blocked_by"] == "approval.expired"


def t_waiting_approval_approved() -> None:
    s = waiting_a()
    s, effects = step(s, ApprovalDecided(task_id="a", decision="approved"))
    assert s.tasks["a"].status == "ready" and released(effects) == ["a"]  # preflight runs again


def t_waiting_approval_rejected() -> None:
    s = waiting_a()
    s, _ = step(s, ApprovalDecided(task_id="a", decision="rejected"))
    assert s.tasks["a"].status == "failed" and s.tasks["a"].error == err("approval.rejected")


def t_waiting_approval_expired() -> None:
    s = waiting_a()
    s, _ = step(s, ApprovalExpired(task_id="a"))
    assert s.tasks["a"].status == "failed" and s.tasks["a"].error == err("approval.expired")


def t_running_succeeded() -> None:
    s = running_a()
    s, _ = step(s, TaskSucceeded(task_id="a", output_ref="out_a"))
    assert s.tasks["a"].status == "succeeded" and s.tasks["a"].output_ref == "out_a"


def t_running_poll_time_remains() -> None:
    s, _ = started(plan(task("a", poll=POLL)))
    s, _ = step(s, PreflightPassed(task_id="a", idempotency_key="k0"))
    s, effects = step(s, TaskSucceeded(task_id="a", output_ref="out_1", poll_satisfied=False), T0)
    assert s.tasks["a"].status == "retry_scheduled" and s.tasks["a"].poll_iteration == 1
    assert ScheduleRetry(task_id="a", delay_ms=10_000.0) in effects
    assert s.tasks["a"].attempt == 1  # a poll does not consume an attempt


def t_running_poll_time_exhausted() -> None:
    s, _ = started(plan(task("a", poll=POLL)))
    s, _ = step(s, PreflightPassed(task_id="a", idempotency_key="k0"))
    late = T0 + timedelta(seconds=25)  # 25 + 10 > 30
    s, _ = step(s, TaskSucceeded(task_id="a", output_ref="out_1", poll_satisfied=False), late)
    assert s.tasks["a"].status == "failed" and s.tasks["a"].error is not None
    assert s.tasks["a"].error.code == "tool.timeout"


def t_running_unknown_reconcile() -> None:
    s = running_a(side_effect=True, idempotent=False, reconcile=(5000, 30000, 120000))
    s, effects = step(s, TaskFailed(task_id="a", error=err("tool.outcome_unknown"), jitter_u=0.5))
    a = s.tasks["a"]
    assert a.status == "retry_scheduled" and a.reconcile_attempts == 1 and a.attempt == 1
    assert ScheduleRetry(task_id="a", delay_ms=5000.0) in effects


def t_running_failed_retryable() -> None:
    s = running_a(retry="transient-only")
    s, effects = step(s, TaskFailed(task_id="a", error=err("tool.upstream_unavailable"), jitter_u=0.75))
    assert s.tasks["a"].status == "retry_scheduled"
    expected = delay_ms(meta(retry="transient-only").retry, 1, 0.75)
    assert ScheduleRetry(task_id="a", delay_ms=expected) in effects


def t_running_failed_otherwise() -> None:
    s = running_a(retry="transient-only")
    s, _ = step(s, TaskFailed(task_id="a", error=err("tool.business_rule"), jitter_u=0.5))
    assert s.tasks["a"].status == "failed" and s.tasks["a"].error == err("tool.business_rule")


def t_retry_due() -> None:
    s = running_a(retry="transient-only")
    s, _ = step(s, TaskFailed(task_id="a", error=err("tool.timeout"), jitter_u=0.5))
    s, effects = step(s, RetryDue(task_id="a"))
    assert s.tasks["a"].status == "ready" and released(effects) == ["a"]


def _cancel_in(status: str) -> Callable[[], None]:
    def case() -> None:
        s, _ = started(plan(task("a"), task("b"), task("c", "a")), max_parallel=1)
        # a released; b ready (parallel limit); c pending.
        if status == "running":
            s, _ = step(s, PreflightPassed(task_id="a", idempotency_key="k"))
            s, effects = step(s, CancelRequested())
            assert CancelTask(task_id="a") in effects and s.tasks["a"].status == "running"
            s, _ = step(s, TaskCancelled(task_id="a"))
            assert s.tasks["a"].status == "cancelled"
            return
        if status == "waiting_approval":
            s, _ = step(s, PreflightNeedsApproval(task_id="a", approval_spec=spec()))
        if status == "retry_scheduled":
            s = with_task(s, "a", status="retry_scheduled", next_pass="retry")
            s = s.model_copy(update={"in_preflight": ()})
        target = {"pending": "c", "ready": "b", "waiting_approval": "a", "retry_scheduled": "a"}[status]
        assert s.tasks[target].status == status
        s, effects = step(s, CancelRequested())
        assert s.tasks[target].status == "cancelled" and not any(isinstance(e, CancelTask) for e in effects)

    return case


# ------------------------------------------------------------------------------------ 02 §10.3: workflows


def w_created_start() -> None:
    s, effects = step(state_of(plan(task("a"))), WorkflowStarted())
    assert s.status == "validating" and released(effects) == []


def w_validating_valid() -> None:
    s, _ = step(state_of(plan(task("a"))), WorkflowStarted())
    s, effects = step(s, PlanValidated(ok=True))
    assert s.status == "running" and released(effects) == ["a"]


def w_validating_invalid() -> None:
    s, _ = step(state_of(plan(task("a"))), WorkflowStarted())
    s, effects = step(s, PlanValidated(ok=False, error=err("plan.cycle")))
    assert s.status == "failed" and s.error == err("plan.cycle")
    assert CompleteWorkflow(status="failed", error=err("plan.cycle")) in effects
    assert s.tasks["a"].status == "cancelled"  # nothing of an invalid plan runs


def w_running_completed() -> None:
    s = running_a()
    s, effects = step(s, TaskSucceeded(task_id="a", output_ref="out_a"))
    assert s.status == "completed" and CompleteWorkflow(status="completed") in effects


def w_running_failed() -> None:
    s = running_a()
    s, effects = step(s, TaskFailed(task_id="a", error=err("tool.business_rule"), jitter_u=0.5))
    assert s.status == "failed" and s.error is not None and s.error.details["task_id"] == "a"
    assert effects[-1] == CompleteWorkflow(status="failed", error=s.error)


def w_running_waiting_approval() -> None:
    s, _ = started(plan(task("a")))
    s, _ = step(s, PreflightNeedsApproval(task_id="a", approval_spec=spec()))
    assert s.status == "waiting_approval"


def w_waiting_approval_decided() -> None:
    s = waiting_a()
    s, _ = step(s, ApprovalCreated(task_id="a", approval_id="apr_01JE7T2K9Q4M8XW3V5C6B7N8P9", expires_at=T0))
    assert s.status == "waiting_approval" and s.tasks["a"].approval_id is not None
    s, _ = step(s, ApprovalDecided(task_id="a", decision="approved"))
    assert s.status == "running"


def failed_beside(in_flight: str = "b") -> ExecutionState:
    """`c` running, `a` (required) failed, `b`'s preflight still in flight: the outcome is decided."""
    s, _ = started(plan(task("c"), task("a"), task(in_flight)), max_parallel=3)
    s, _ = step(s, PreflightPassed(task_id="c", idempotency_key="kc"))
    s, _ = step(s, PreflightFailed(task_id="a", error=err("policy.denied")))
    assert s.status == "running" and s.in_preflight == (in_flight,)
    return s


def t_ready_passed_after_the_outcome() -> None:
    s, effects = step(failed_beside(), PreflightPassed(task_id="b", idempotency_key="kb"))
    assert s.tasks["b"].status == "cancelled" and not any(isinstance(e, ExecuteTask) for e in effects)


def t_ready_needs_approval_after_the_outcome() -> None:
    s, effects = step(failed_beside(), PreflightNeedsApproval(task_id="b", approval_spec=spec()))
    assert s.tasks["b"].status == "cancelled" and not any(isinstance(e, RequestApproval) for e in effects)


def t_ready_skipped_after_an_attempt() -> None:
    s = unknown_then_ready()
    s, _ = step(s, PreflightSkipped(task_id="a"))
    a = s.tasks["a"]
    assert a.status == "failed" and a.error is not None and a.error.code == "tool.outcome_unknown"
    assert a.error.details["blocked_by"] == "internal.error"


def t_running_write_cancelled(call_started: bool) -> Callable[[], None]:
    def case() -> None:
        s = running_a(side_effect=True, idempotent=False)
        s, _ = step(s, CancelRequested())
        s, _ = step(s, TaskCancelled(task_id="a", call_started=call_started))
        a = s.tasks["a"]
        assert a.status == "cancelled" and s.status == "cancelled"
        if call_started:
            assert a.error is not None and a.error.code == "tool.outcome_unknown"
            assert a.error.details == {"reason": "cancelled"}
            assert s.error is not None and s.error.details["outcome_unknown_tasks"] == ["a"]
        else:
            assert a.error is None and s.error is not None and "outcome_unknown_tasks" not in s.error.details

    return case


def looking_up(delays: tuple[int, ...]) -> ExecutionState:
    """A non-idempotent write whose call went unanswered, now in its first reconcile look-up."""
    s = running_a(retry="transient-only", side_effect=True, idempotent=False, reconcile=delays)
    s, _ = step(s, TaskFailed(task_id="a", error=err("tool.outcome_unknown"), jitter_u=0.5))
    s, _ = step(s, RetryDue(task_id="a"))
    s, _ = step(s, PreflightPassed(task_id="a", idempotency_key="key-a"))
    assert s.tasks["a"].looking_up and s.tasks["a"].attempt == 1
    return s


def t_running_lookup_could_not_look() -> None:
    s, effects = step(
        looking_up((5000, 30000)),
        TaskFailed(task_id="a", error=err("tool.upstream_unavailable"), jitter_u=0.5),
    )
    a = s.tasks["a"]
    assert a.status == "retry_scheduled" and a.reconcile_attempts == 2 and a.next_pass == "reconcile"
    assert ScheduleRetry(task_id="a", delay_ms=30000.0) in effects


def t_running_last_lookup_could_not_look() -> None:
    s, _ = step(
        looking_up((5000,)), TaskFailed(task_id="a", error=err("tool.upstream_unavailable"), jitter_u=0.5)
    )
    a = s.tasks["a"]
    assert a.status == "failed" and a.error is not None and a.error.code == "tool.outcome_unknown"
    assert a.error.details["blocked_by"] == "tool.upstream_unavailable"


def w_approval_moves_the_deadline() -> None:
    """02 §10.3: a run never expires under an approval it waits for. Created or escalated, an approval whose
    `expires_at` plus an hour is past the deadline moves it there; one that is not leaves it."""
    s = waiting_a()
    assert s.deadline_at == DEADLINE
    early = DEADLINE - timedelta(hours=1, seconds=1)  # plus an hour, still before the deadline
    s, effects = step(s, ApprovalCreated(task_id="a", approval_id="apr_1", expires_at=early))
    assert s.deadline_at == DEADLINE and effects == [PersistState()]  # unmoved; the approval id is recorded
    later = DEADLINE + timedelta(days=1)
    s, effects = step(s, ApprovalEscalated(task_id="a", expires_at=later))
    assert s.deadline_at == later + timedelta(hours=1) and effects == [PersistState()]
    s, effects = step(s, ApprovalEscalated(task_id="a", expires_at=later - timedelta(hours=5)))
    assert s.deadline_at == later + timedelta(hours=1) and effects == []  # never earlier
    with pytest.raises(IllegalTransition):
        core.apply(s, DeadlineReached(), DEADLINE + timedelta(minutes=1))  # not yet: the deadline moved
    expired, _ = step(s, DeadlineReached(), later + timedelta(hours=1))
    assert expired.status == "expired"


def _stop_in(status: str, event: Event) -> Callable[[], None]:
    def case() -> None:
        s = state_of(plan(task("a"), task("b")))
        now = DEADLINE if isinstance(event, DeadlineReached) else T0
        target = "cancelled" if isinstance(event, CancelRequested) else "expired"
        if status in ("validating", "running", "waiting_approval", "waiting_input"):
            s, _ = step(s, WorkflowStarted())
        if status in ("running", "waiting_approval"):
            s, _ = step(s, PlanValidated(ok=True))
        if status == "waiting_approval":
            s, _ = step(s, PreflightNeedsApproval(task_id="a", approval_spec=spec()))
            s, _ = step(s, PreflightNeedsApproval(task_id="b", approval_spec=spec()))
        if status == "waiting_input":
            s = s.model_copy(update={"status": "waiting_input"})  # no event leads here (02 §10.4)
        if status == "running":
            s, _ = step(s, PreflightPassed(task_id="a", idempotency_key="k"))
        assert s.status == status
        s, effects = step(s, event, now)
        if status == "running":
            assert (
                s.status == "running" and CancelTask(task_id="a") in effects
            )  # after running tasks acknowledge
            s, effects = step(s, TaskCancelled(task_id="a"), now)
        assert s.status == target and all(t.status == "cancelled" for t in s.tasks.values())
        assert isinstance(effects[-1], CompleteWorkflow) and effects[-1].status == target

    return case


TASK_ROWS: list[tuple[str, Callable[[], None]]] = [
    ("pending | all dependencies succeeded | ready", t_pending_dependencies_succeeded),
    *[
        (
            f"pending | an optional dependency {how}, the rest succeeded | ready",
            t_pending_optional_dependency_ended(how),
        )
        for how in ("succeeded", "failed", "skipped")
    ],
    ("pending | an optional dependency still running | pending", t_pending_optional_dependency_running),
    ("pending | a non-optional dependency is failed | skipped", t_pending_dependency_failed),
    ("pending | a non-optional dependency is cancelled | skipped", t_pending_dependency_cancelled),
    ("pending | a non-optional dependency is skipped | skipped", t_pending_dependency_skipped),
    ("ready | preflight finds when false | skipped", t_ready_when_false),
    ("ready | preflight passed | running", t_ready_preflight_passed),
    ("ready | preflight needs approval | waiting_approval", t_ready_needs_approval),
    ("ready | preflight failed | failed", t_ready_preflight_failed),
    ("ready | preflight failed after tool.outcome_unknown | failed", t_ready_preflight_failed_after_unknown),
    (
        "running | refused before the call after tool.outcome_unknown | failed",
        t_running_refused_before_call_after_unknown,
    ),
    ("waiting_approval | approved | ready", t_waiting_approval_approved),
    ("waiting_approval | rejected | failed", t_waiting_approval_rejected),
    ("waiting_approval | approval expired | failed", t_waiting_approval_expired),
    ("running | succeeded | succeeded", t_running_succeeded),
    ("running | succeeded, poll, until false, time remains | retry_scheduled", t_running_poll_time_remains),
    ("running | succeeded, poll, until false, time exhausted | failed", t_running_poll_time_exhausted),
    (
        "running | tool.outcome_unknown, not idempotent, look-ups left | retry_scheduled",
        t_running_unknown_reconcile,
    ),
    ("running | failed, retryable, attempts remain | retry_scheduled", t_running_failed_retryable),
    (
        "running | a look-up that could not look, look-ups left | retry_scheduled",
        t_running_lookup_could_not_look,
    ),
    ("running | the last look-up could not look | failed", t_running_last_lookup_could_not_look),
    ("ready | preflight passed after the outcome was decided | cancelled", t_ready_passed_after_the_outcome),
    (
        "ready | preflight needs approval after the outcome was decided | cancelled",
        t_ready_needs_approval_after_the_outcome,
    ),
    ("ready | preflight says skip after an attempt | failed", t_ready_skipped_after_an_attempt),
    ("running | cancel, a write, its call started | cancelled", t_running_write_cancelled(True)),
    ("running | cancel, a write, its call not started | cancelled", t_running_write_cancelled(False)),
    ("running | failed, otherwise | failed", t_running_failed_otherwise),
    ("retry_scheduled | retry due | ready", t_retry_due),
    *[
        (f"{s} | cancel | cancelled", _cancel_in(s))
        for s in ("pending", "ready", "waiting_approval", "retry_scheduled", "running")
    ],
]

WORKFLOW_ROWS: list[tuple[str, Callable[[], None]]] = [
    ("created | start | validating", w_created_start),
    ("validating | plan valid | running", w_validating_valid),
    ("validating | plan invalid | failed", w_validating_invalid),
    ("running | every task terminal, no non-optional failed | completed", w_running_completed),
    ("running | a non-optional task failed, none running or retry_scheduled | failed", w_running_failed),
    ("running | nothing runnable, a task waiting_approval | waiting_approval", w_running_waiting_approval),
    ("waiting_approval | an approval was decided | running", w_waiting_approval_decided),
    ("waiting_approval | approval created or escalated | deadline_at moved", w_approval_moves_the_deadline),
    *[
        (f"{s} | cancel requested | cancelled", _stop_in(s, CancelRequested()))
        for s in ("created", "validating", "running", "waiting_input", "waiting_approval")
    ],
    *[
        (f"{s} | now >= deadline_at | expired", _stop_in(s, DeadlineReached()))
        for s in ("created", "validating", "running", "waiting_input", "waiting_approval")
    ],
]


@pytest.mark.parametrize(("row", "case"), TASK_ROWS, ids=[r for r, _ in TASK_ROWS])
def test_task_row(row: str, case: Callable[[], None]) -> None:
    case()


@pytest.mark.parametrize(("row", "case"), WORKFLOW_ROWS, ids=[r for r, _ in WORKFLOW_ROWS])
def test_workflow_row(row: str, case: Callable[[], None]) -> None:
    case()


# --------------------------------------------------------------------------------- everything else raises

# The (task status, event) pairs the task table allows; `TaskCancelled` only while a stop is under way.
ALLOWED: dict[str, set[str]] = {
    "pending": set(),
    "ready": {"preflight_passed", "preflight_skipped", "preflight_needs_approval", "preflight_failed"},
    "running": {"task_succeeded", "task_failed"},
    "waiting_approval": {"approval_created", "approval_escalated", "approval_decided", "approval_expired"},
    "retry_scheduled": {"retry_due"},
}


def task_events(task_id: str) -> list[Event]:
    return [
        PreflightPassed(task_id=task_id, idempotency_key="k"),
        PreflightSkipped(task_id=task_id),
        PreflightNeedsApproval(task_id=task_id, approval_spec=spec()),
        PreflightFailed(task_id=task_id, error=err("policy.denied")),
        ApprovalCreated(task_id=task_id, approval_id="apr_01JE7T2K9Q4M8XW3V5C6B7N8P9", expires_at=T0),
        ApprovalEscalated(task_id=task_id, expires_at=T0),
        ApprovalDecided(task_id=task_id, decision="approved"),
        ApprovalExpired(task_id=task_id),
        TaskSucceeded(task_id=task_id, output_ref="out_a"),
        TaskFailed(task_id=task_id, error=err("tool.business_rule"), jitter_u=0.5),
        RetryDue(task_id=task_id),
        TaskCancelled(task_id=task_id),
    ]


def state_with_a_in(status: str) -> ExecutionState:
    s, _ = started(plan(task("a"), task("z")), max_parallel=3)
    in_preflight = ("a", "z") if status == "ready" else ("z",)
    s = with_task(s, "a", status=status)
    return s.model_copy(update={"in_preflight": in_preflight, "status": "running"})


@pytest.mark.parametrize("status", sorted(ALLOWED))
def test_unlisted_transition_raises(status: str) -> None:
    for event in task_events("a"):
        state = state_with_a_in(status)
        if event.kind in ALLOWED[status]:
            core.apply(state, event, T0)  # a row of the table: no exception
            continue
        with pytest.raises(IllegalTransition):
            core.apply(state, event, T0)


def test_unlisted_workflow_transitions_raise() -> None:
    fresh = state_of(plan(task("a")))
    with pytest.raises(IllegalTransition):
        core.apply(fresh, PlanValidated(ok=True), T0)  # not validating yet
    validating, _ = step(fresh, WorkflowStarted())
    with pytest.raises(IllegalTransition):
        core.apply(validating, WorkflowStarted(), T0)
    with pytest.raises(IllegalTransition):
        core.apply(validating, PreflightPassed(task_id="a", idempotency_key="k"), T0)  # no task runs yet
    running, _ = step(validating, PlanValidated(ok=True))
    with pytest.raises(IllegalTransition):
        core.apply(running, PlanValidated(ok=True), T0)
    with pytest.raises(IllegalTransition):
        core.apply(running, DeadlineReached(), T0)  # the deadline has not passed
    with pytest.raises(IllegalTransition):
        core.apply(running, RetryDue(task_id="nope"), T0)  # no such task
    waiting_input = running.model_copy(update={"status": "waiting_input"})
    with pytest.raises(IllegalTransition):
        core.apply(waiting_input, PreflightPassed(task_id="a", idempotency_key="k"), T0)


def test_task_cancelled_without_a_stop_raises() -> None:
    s = running_a()
    with pytest.raises(IllegalTransition):
        core.apply(s, TaskCancelled(task_id="a"), T0)


def test_preflight_answer_without_a_preflight_raises() -> None:
    s, _ = started(plan(task("a"), task("b")), max_parallel=1)
    assert s.tasks["b"].status == "ready" and "b" not in s.in_preflight
    with pytest.raises(IllegalTransition):
        core.apply(s, PreflightPassed(task_id="b", idempotency_key="k"), T0)


def test_poll_answer_must_match_the_task() -> None:
    s = running_a()
    with pytest.raises(IllegalTransition):
        core.apply(s, TaskSucceeded(task_id="a", output_ref="o", poll_satisfied=True), T0)
    p, _ = started(plan(task("a", poll=POLL)))
    p, _ = step(p, PreflightPassed(task_id="a", idempotency_key="k"))
    with pytest.raises(IllegalTransition):
        core.apply(p, TaskSucceeded(task_id="a", output_ref="o"), T0)


# ---------------------------------------------------------------------------------------- late events


def test_late_event_for_terminal_task_is_ignored() -> None:
    s, _ = started(plan(task("a"), task("b")))
    s, _ = step(s, PreflightPassed(task_id="a", idempotency_key="k"))
    s, _ = step(s, TaskSucceeded(task_id="a", output_ref="out_a"))
    for event in task_events("a"):
        after, effects = core.apply(s, event, T0)
        # Counted (the fence, 02 §10.6), nothing else changed, nothing asked for — not even a write.
        assert after == s.model_copy(update={"seq": s.seq + 1}) and effects == []
    # A cancelled task's result may still arrive.
    c, _ = started(plan(task("a"), task("b")))
    c, _ = step(c, PreflightPassed(task_id="a", idempotency_key="k"))
    c, _ = step(c, PreflightPassed(task_id="b", idempotency_key="k2"))
    c, _ = step(c, CancelRequested())
    c, _ = step(c, TaskCancelled(task_id="a"))
    late, effects = core.apply(c, TaskSucceeded(task_id="a", output_ref="late"), T0)
    assert late == c.model_copy(update={"seq": c.seq + 1}) and effects == []


def test_late_event_for_terminal_workflow_is_ignored() -> None:
    s = running_a()
    s, _ = step(s, TaskSucceeded(task_id="a", output_ref="out_a"))
    assert s.status == "completed"
    for event in [
        *task_events("a"),
        CancelRequested(),
        DeadlineReached(),
        WorkflowStarted(),
        RetryDue(task_id="x"),
    ]:
        after, effects = core.apply(s, event, DEADLINE)
        assert after == s and effects == []


def test_a_second_stop_changes_nothing() -> None:
    s = running_a()
    s, _ = step(s, CancelRequested())
    again, effects = core.apply(s, DeadlineReached(), DEADLINE)
    assert again == s.model_copy(update={"seq": s.seq + 1}) and effects == []
    s, effects = step(s, TaskCancelled(task_id="a"))
    assert s.status == "cancelled"  # the first stop decided


def test_every_terminal_task_status_is_terminal() -> None:
    assert TERMINAL_TASK == {"succeeded", "failed", "cancelled", "skipped"}
