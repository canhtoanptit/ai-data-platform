"""The scheduling rule of 05 §6.1 and the rules of 02 §10.2 to §10.5 over whole runs: what is released,
retried, polled, looked up, cancelled, expired and refused, driven event by event as an engine would.
"""

from datetime import timedelta

import pytest

from aep.common.plan import Condition, InputBinding, PollSpec
from aep.common.retry import NAMED_POLICIES, RetryPolicy, delay_ms
from aep.common.types import ExecutionBudget, Taint, UsageSummary
from aep.orchestration import core
from aep.orchestration.state import (
    ApprovalCreated,
    ApprovalDecided,
    ApprovalExpired,
    CancelRequested,
    CancelTask,
    CompleteWorkflow,
    DeadlineReached,
    ExecuteTask,
    ExecutionState,
    PreflightFailed,
    PreflightNeedsApproval,
    PreflightPassed,
    PreflightSkipped,
    RetryDue,
    ScheduleRetry,
    TaskCancelled,
    TaskFailed,
    TaskMeta,
    TaskSucceeded,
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
    step,
    task,
)

pytestmark = pytest.mark.unit

ONE_CALL = UsageSummary(tool_calls=1)


def run(s: ExecutionState, task_id: str, key: str = "k") -> ExecutionState:
    s, _ = step(s, PreflightPassed(task_id=task_id, idempotency_key=key))
    return s


def succeed(s: ExecutionState, task_id: str) -> tuple[ExecutionState, list[str]]:
    s, effects = step(s, TaskSucceeded(task_id=task_id, output_ref=f"out_{task_id}", usage=ONE_CALL))
    return s, released(effects)


def test_dependencies_respected() -> None:
    # A diamond: b and c after a, d after both.
    s, effects = started(plan(task("a"), task("b", "a"), task("c", "a"), task("d", "b", "c")))
    assert released(effects) == ["a"]
    s = run(s, "a")
    s, rel = succeed(s, "a")
    assert rel == ["b", "c"]
    s = run(s, "b")
    s, rel = succeed(s, "b")
    assert rel == [] and s.tasks["d"].status == "pending"  # c has not finished
    s = run(s, "c")
    s, rel = succeed(s, "c")
    assert rel == ["d"]


def test_parallel_limit_respected() -> None:
    s, effects = started(plan(*(task(f"t{i}") for i in range(5))), max_parallel=2)
    assert released(effects) == ["t0", "t1"]
    s = run(s, "t0")
    s, _ = step(s, PreflightSkipped(task_id="t1"))  # one slot frees
    assert s.in_preflight == ("t2",)
    s, rel = succeed(s, "t0")
    assert rel == ["t3"]


def test_optional_failure_does_not_fail_workflow() -> None:
    s, _ = started(plan(task("a", optional=True), task("b")))
    s, _ = step(s, PreflightFailed(task_id="a", error=err("tool.input_invalid")))
    s = run(s, "b")
    s, _ = succeed(s, "b")
    assert s.status == "completed" and s.tasks["a"].status == "failed"


def test_failure_skips_dependents_and_fails_workflow() -> None:
    s, _ = started(plan(task("a"), task("b", "a"), task("c", "b")))
    s = run(s, "a")
    s, effects = step(s, TaskFailed(task_id="a", error=err("tool.business_rule"), jitter_u=0.2))
    assert [s.tasks[t].status for t in "abc"] == ["failed", "skipped", "skipped"]
    assert s.status == "failed" and effects[-1] == CompleteWorkflow(status="failed", error=s.error)


def test_nothing_is_released_after_a_nonoptional_failure() -> None:
    # a and b run; c waits for a slot. a fails for good: c is never started, and once b ends the run fails
    # with every task terminal.
    s, effects = started(plan(task("a"), task("b"), task("c")), max_parallel=2)
    s = run(s, "a")
    s = run(s, "b")
    s, effects = step(s, TaskFailed(task_id="a", error=err("tool.business_rule"), jitter_u=0.2))
    assert released(effects) == [] and s.status == "running"
    s, effects = succeed(s, "b")
    assert s.status == "failed" and s.tasks["c"].status == "cancelled"
    assert all(t.terminal for t in s.tasks.values())


def test_preflight_skipped_skips_dependents() -> None:
    s, _ = started(plan(task("a"), task("b", "a"), task("c")))
    s, _ = step(s, PreflightSkipped(task_id="a"))
    assert s.tasks["b"].status == "skipped"
    s = run(s, "c")
    s, _ = succeed(s, "c")
    assert s.status == "completed"  # a skipped task is not a failure


def test_retry_then_ready() -> None:
    s, _ = started(plan(task("a")), {"a": meta(retry="transient-only")})
    s = run(s, "a")
    s, effects = step(s, TaskFailed(task_id="a", error=err("tool.upstream_unavailable"), jitter_u=0.75))
    policy = NAMED_POLICIES["transient-only"]
    assert ScheduleRetry(task_id="a", delay_ms=delay_ms(policy, 1, 0.75)) in effects
    s, effects = step(s, RetryDue(task_id="a"))
    assert released(effects) == ["a"]
    s, effects = step(s, PreflightPassed(task_id="a", idempotency_key="k"))
    assert ExecuteTask(task_id="a", attempt=2, idempotency_key="k") in effects


def test_retry_exhausted() -> None:
    s, _ = started(plan(task("a")), {"a": meta(retry="transient-only")})
    delays = []
    for attempt in (1, 2, 3):
        s = run(s, "a")
        assert s.tasks["a"].attempt == attempt
        s, effects = step(s, TaskFailed(task_id="a", error=err("tool.upstream_unavailable"), jitter_u=0.5))
        delays += [e.delay_ms for e in effects if isinstance(e, ScheduleRetry)]
        if attempt < 3:
            s, _ = step(s, RetryDue(task_id="a"))
    assert len(delays) == 2  # no fourth attempt
    assert s.tasks["a"].status == "failed" and s.status == "failed"
    assert s.tasks["a"].error is not None and s.tasks["a"].error.code == "tool.upstream_unavailable"


POLL = PollSpec(
    until=Condition(path=InputBinding(task_id="a", path="$.state"), op="equals", value="done"),
    interval_seconds=10,
    timeout_seconds=60,
)


def test_poll_reschedules_without_consuming_attempt() -> None:
    s, _ = started(plan(task("a", poll=POLL)))
    now = T0
    for iteration in range(1, 4):
        s, effects = step(s, PreflightPassed(task_id="a", idempotency_key=f"k#{iteration - 1}"), now)
        assert [e.attempt for e in effects if isinstance(e, ExecuteTask)] == [1]
        s, effects = step(s, TaskSucceeded(task_id="a", output_ref="o", poll_satisfied=False), now)
        assert s.tasks["a"].poll_iteration == iteration and s.tasks["a"].attempt == 1
        assert ScheduleRetry(task_id="a", delay_ms=10_000.0) in effects
        now += timedelta(seconds=10)
        s, _ = step(s, RetryDue(task_id="a"), now)
    s = run(s, "a")
    s, _ = step(s, TaskSucceeded(task_id="a", output_ref="o", poll_satisfied=True), now)
    assert s.status == "completed" and s.tasks["a"].attempt == 1


def test_poll_timeout_fails_with_tool_timeout() -> None:
    s, _ = started(plan(task("a", poll=POLL)))
    now = T0
    while True:
        s = step(s, PreflightPassed(task_id="a", idempotency_key="k"), now)[0]
        s, _ = step(s, TaskSucceeded(task_id="a", output_ref="o", poll_satisfied=False), now)
        if s.tasks["a"].status == "failed":
            break
        now += timedelta(seconds=10)
        s, _ = step(s, RetryDue(task_id="a"), now)
    assert s.tasks["a"].error is not None and s.tasks["a"].error.code == "tool.timeout"
    assert now + timedelta(seconds=10) > T0 + timedelta(seconds=60)


def test_cancel_mixed_statuses() -> None:
    s, _ = started(
        plan(task("run"), task("wait"), task("retry"), task("rdy"), task("pend", "run")),
        {"retry": meta(retry="transient-only")},
        max_parallel=3,
    )
    s = run(s, "run")
    s, _ = step(s, PreflightNeedsApproval(task_id="wait", approval_spec=spec()))
    s = run(s, "retry")
    s, _ = step(s, TaskFailed(task_id="retry", error=err("tool.timeout"), jitter_u=0.5))
    assert {t: s.tasks[t].status for t in s.tasks} == {
        "run": "running",
        "wait": "waiting_approval",
        "retry": "retry_scheduled",
        "rdy": "ready",
        "pend": "pending",
    }
    s, effects = step(s, CancelRequested(reason="workflow.cancelled"))
    assert [e for e in effects if isinstance(e, CancelTask)] == [CancelTask(task_id="run")]
    assert {t: s.tasks[t].status for t in s.tasks if t != "run"} == dict.fromkeys(
        ["wait", "retry", "rdy", "pend"], "cancelled"
    )
    assert s.status == "running" and s.tasks["run"].status == "running"
    s, effects = step(s, TaskCancelled(task_id="run"))
    assert s.status == "cancelled" and effects[-1] == CompleteWorkflow(status="cancelled", error=s.error)
    assert s.error is not None and s.error.code == "workflow.cancelled"


def test_cancel_reason_becomes_the_error_when_it_is_a_code() -> None:
    s, _ = started(plan(task("a")))
    s, _ = step(s, CancelRequested(reason="confirmation.declined"))
    assert s.status == "cancelled" and s.error is not None and s.error.code == "confirmation.declined"
    t, _ = started(plan(task("a")))
    t, _ = step(t, CancelRequested(reason="I changed my mind"))  # free text is never stored
    assert (
        t.error is not None
        and t.error.code == "workflow.cancelled"
        and "mind" not in t.error.model_dump_json()
    )


def test_a_task_that_finishes_while_cancelling_keeps_its_result() -> None:
    s, _ = started(plan(task("a"), task("b")))
    s = run(s, "a")
    s = run(s, "b")
    s, _ = step(s, CancelRequested())
    s, _ = step(s, TaskSucceeded(task_id="a", output_ref="out_a"))  # the result won the race
    assert s.tasks["a"].status == "succeeded" and s.status == "running"
    s, _ = step(s, TaskFailed(task_id="b", error=err("tool.timeout"), jitter_u=0.5))
    assert s.status == "cancelled" and s.tasks["b"].status == "failed"
    late, effects = core.apply(s, TaskCancelled(task_id="a"), T0)
    assert late == s and effects == []


def test_deadline_expires() -> None:
    s, _ = started(plan(task("a"), task("b", "a")))
    s = run(s, "a")
    s, effects = step(s, DeadlineReached(), DEADLINE)
    assert CancelTask(task_id="a") in effects and s.tasks["b"].status == "cancelled"
    s, effects = step(s, TaskCancelled(task_id="a"), DEADLINE)
    assert s.status == "expired" and s.error is not None and s.error.code == "workflow.deadline_exceeded"
    assert effects[-1] == CompleteWorkflow(status="expired", error=s.error)


def test_budget_exhaustion_fails_next_release() -> None:
    budget = ExecutionBudget(max_parallel_tasks=1, max_tool_calls=2)
    s, _ = started(plan(task("a"), task("b"), task("c")), budget=budget)
    s = run(s, "a")
    s, rel = succeed(s, "a")
    assert rel == ["b"]
    s = run(s, "b")
    s, rel = succeed(s, "b")
    assert rel == [] and s.counters.tool_calls == 2
    assert s.tasks["c"].status == "failed" and s.tasks["c"].error is not None
    assert (
        s.tasks["c"].error.code == "budget.exhausted"
        and s.tasks["c"].error.details["limit"] == "max_tool_calls"
    )
    assert s.status == "failed"


def test_budget_exhaustion_fails_every_optional_release_and_completes() -> None:
    budget = ExecutionBudget(max_parallel_tasks=1, max_tool_calls=1)
    s, _ = started(
        plan(task("p1", optional=True), task("p2", optional=True), task("p3", optional=True)), budget=budget
    )
    s = run(s, "p1")
    s, rel = succeed(s, "p1")
    assert rel == []
    assert [s.tasks[t].status for t in ("p2", "p3")] == ["failed", "failed"]
    assert s.status == "completed"  # the parts that were answered are returned (05 §14)


def test_taint_is_sticky() -> None:
    s, _ = started(plan(task("a"), task("b"), task("c", "a", "b")))
    s = run(s, "a")
    s = run(s, "b")
    s, _ = step(s, TaskSucceeded(task_id="a", output_ref="o", tainted=True, taint_sources=("output:a",)))
    assert s.taint.untrusted_content and s.taint.sources == ["output:a"]
    s, _ = step(s, TaskSucceeded(task_id="b", output_ref="o", tainted=False))
    assert s.taint.untrusted_content and s.taint.sources == ["output:a"]  # nothing clears it
    assert s.tasks["a"].tainted and not s.tasks["b"].tainted


def test_initial_taint_reaches_first_preflight() -> None:
    initial = Taint(untrusted_content=True, sources=["proposal:pa_1"])
    s, effects = started(plan(task("a")), taint=initial)
    assert (
        released(effects) == ["a"] and s.taint == initial
    )  # what the runner merges into the first preflight


def test_waiting_approval_then_approved_repreflights() -> None:
    s, _ = started(plan(task("a"), task("b", "a")))
    s, effects = step(s, PreflightNeedsApproval(task_id="a", approval_spec=spec()))
    assert s.status == "waiting_approval" and released(effects) == []
    s, _ = step(s, ApprovalCreated(task_id="a", approval_id="apr_01JE7T2K9Q4M8XW3V5C6B7N8P9", expires_at=T0))
    s, effects = step(s, ApprovalDecided(task_id="a", decision="approved"))
    assert s.status == "running" and released(effects) == ["a"]
    s, effects = step(s, PreflightPassed(task_id="a", idempotency_key="k"))
    assert ExecuteTask(task_id="a", attempt=1, idempotency_key="k") in effects
    assert s.tasks["a"].approval_id == "apr_01JE7T2K9Q4M8XW3V5C6B7N8P9"


def test_approval_rejected() -> None:
    s, _ = started(plan(task("a"), task("b", "a")))
    s, _ = step(s, PreflightNeedsApproval(task_id="a", approval_spec=spec()))
    s, _ = step(s, ApprovalDecided(task_id="a", decision="rejected"))
    assert s.tasks["a"].error is not None and s.tasks["a"].error.code == "approval.rejected"
    assert s.tasks["b"].status == "skipped" and s.status == "failed"


def test_approval_expired() -> None:
    s, _ = started(plan(task("a")))
    s, _ = step(s, PreflightNeedsApproval(task_id="a", approval_spec=spec()))
    s, _ = step(s, ApprovalExpired(task_id="a"))
    assert s.tasks["a"].error is not None and s.tasks["a"].error.code == "approval.expired"
    assert s.status == "failed"


WRITE_IDEMPOTENT = {"a": meta(retry="transient-only", side_effect=True, idempotent=True)}
WRITE_RECONCILABLE = {
    "a": meta(retry="transient-only", side_effect=True, idempotent=False, reconcile=(5000, 30000, 120000))
}
WRITE_BARE = {"a": meta(retry="transient-only", side_effect=True, idempotent=False)}


def test_unknown_outcome_of_idempotent_task_is_retried() -> None:
    s, _ = started(plan(task("a")), WRITE_IDEMPOTENT)
    s = run(s, "a", key="key-a")
    s, effects = step(s, TaskFailed(task_id="a", error=err("tool.outcome_unknown"), jitter_u=0.5))
    assert any(isinstance(e, ScheduleRetry) for e in effects)
    assert s.tasks["a"].error is not None and s.tasks["a"].error.code == "tool.outcome_unknown"
    s, _ = step(s, RetryDue(task_id="a"))
    assert (
        s.tasks["a"].error is not None and s.tasks["a"].error.code == "tool.outcome_unknown"
    )  # kept in ready
    s, effects = step(s, PreflightPassed(task_id="a", idempotency_key="key-a"))
    assert ExecuteTask(task_id="a", attempt=2, idempotency_key="key-a") in effects  # the unchanged key
    s, _ = succeed(s, "a")
    assert s.status == "completed" and s.tasks["a"].error is None


def test_unknown_outcome_schedules_reconcile_attempts_with_given_delays() -> None:
    s, _ = started(plan(task("a")), WRITE_RECONCILABLE)
    s = run(s, "a")
    delays: list[float] = []
    for look_up in (1, 2, 3):
        s, effects = step(s, TaskFailed(task_id="a", error=err("tool.outcome_unknown"), jitter_u=0.5))
        delays += [e.delay_ms for e in effects if isinstance(e, ScheduleRetry)]
        assert s.tasks["a"].reconcile_attempts == look_up and s.tasks["a"].attempt == 1
        s, _ = step(s, RetryDue(task_id="a"))
        s = run(s, "a")
        assert s.tasks["a"].attempt == 1  # a look-up is not an attempt
    s, effects = step(s, TaskFailed(task_id="a", error=err("tool.outcome_unknown"), jitter_u=0.5))
    assert delays == [5000.0, 30000.0, 120000.0]
    assert s.tasks["a"].status == "failed" and s.tasks["a"].error is not None
    assert s.tasks["a"].error.code == "tool.outcome_unknown" and s.status == "failed"


def test_unknown_outcome_without_idempotency_or_reconcile_fails_at_once() -> None:
    s, _ = started(plan(task("a"), task("b", "a")), WRITE_BARE)
    s = run(s, "a")
    s, effects = step(s, TaskFailed(task_id="a", error=err("tool.outcome_unknown"), jitter_u=0.5))
    assert not any(isinstance(e, ScheduleRetry) for e in effects)
    assert s.tasks["a"].status == "failed" and s.status == "failed"
    assert s.error is not None and s.error.code == "tool.outcome_unknown"
    assert not any(t.startswith("undo_") for t in s.tasks)  # nothing is undone (compensation is WP-5.3's)


def _unknown_then_ready(metas: dict[str, TaskMeta], budget: ExecutionBudget | None = None) -> ExecutionState:
    s, _ = started(plan(task("a"), task("b", "a")), metas, budget=budget)
    s = run(s, "a")
    s, _ = step(s, TaskFailed(task_id="a", error=err("tool.outcome_unknown"), jitter_u=0.5, usage=ONE_CALL))
    return s


def test_refused_retry_keeps_unknown_outcome() -> None:
    # An idempotent write, unknown, then its retry's preflight refused: the subject was locked meanwhile.
    s = _unknown_then_ready(WRITE_IDEMPOTENT)
    s, _ = step(s, RetryDue(task_id="a"))
    s, _ = step(s, PreflightFailed(task_id="a", error=err("policy.denied", reason="subject.locked")))
    a = s.tasks["a"]
    assert a.status == "failed" and a.error is not None and a.error.code == "tool.outcome_unknown"
    assert a.error.details["blocked_by"] == "subject.locked"
    assert s.status == "failed" and not any(t.startswith("undo_") for t in s.tasks)

    # A reconcile look-up refused at release: the budget is spent.
    r = _unknown_then_ready(WRITE_RECONCILABLE, budget=ExecutionBudget(max_tool_calls=1))
    assert r.tasks["a"].status == "retry_scheduled" and r.tasks["a"].reconcile_attempts == 1
    r, effects = step(r, RetryDue(task_id="a"))
    assert released(effects) == []
    a = r.tasks["a"]
    assert a.status == "failed" and a.error is not None and a.error.code == "tool.outcome_unknown"
    assert a.error.details["blocked_by"] == "budget.exhausted"

    # The attempt after an unknown one passes preflight and is refused at the gateway before the tool is
    # called.
    g = _unknown_then_ready(WRITE_IDEMPOTENT)
    g, _ = step(g, RetryDue(task_id="a"))
    g = run(g, "a")
    refusal = TaskFailed(task_id="a", error=err("approval.expired"), jitter_u=0.5, refused_before_call=True)
    g, _ = step(g, refusal)
    a = g.tasks["a"]
    assert a.status == "failed" and a.error is not None and a.error.code == "tool.outcome_unknown"
    assert a.error.details["blocked_by"] == "approval.expired"


def test_refusal_keeps_unknown_when_the_approval_it_needed_lapses() -> None:
    s = _unknown_then_ready(WRITE_IDEMPOTENT)
    s, _ = step(s, RetryDue(task_id="a"))
    s, _ = step(s, PreflightNeedsApproval(task_id="a", approval_spec=spec()))
    s, _ = step(s, ApprovalExpired(task_id="a"))
    a = s.tasks["a"]
    assert a.error is not None and a.error.code == "tool.outcome_unknown"
    assert a.error.details["blocked_by"] == "approval.expired"


def test_a_refusal_without_an_earlier_unknown_is_the_refusal() -> None:
    s, _ = started(plan(task("a")), WRITE_IDEMPOTENT)
    s = run(s, "a")
    s, _ = step(
        s, TaskFailed(task_id="a", error=err("approval.expired"), jitter_u=0.5, refused_before_call=True)
    )
    assert s.tasks["a"].error is not None and s.tasks["a"].error.code == "approval.expired"


def test_unknown_outcome_on_optional_task_does_not_fail_workflow() -> None:
    s, _ = started(plan(task("a", optional=True), task("b")), WRITE_BARE)
    s = run(s, "a")
    s = run(s, "b")
    s, _ = step(s, TaskFailed(task_id="a", error=err("tool.outcome_unknown"), jitter_u=0.5))
    s, _ = succeed(s, "b")
    assert s.status == "completed" and s.tasks["a"].error is not None
    assert s.tasks["a"].error.code == "tool.outcome_unknown"


def test_optional_dependency_failed_dependent_runs() -> None:
    """02 §10.2: a dependency on an optional task is satisfied once it has ended, however it ended."""
    s, _ = started(plan(task("a", optional=True), task("b", "a")))
    s, effects = step(s, PreflightFailed(task_id="a", error=err("tool.input_invalid")))
    assert s.tasks["b"].status == "ready" and released(effects) == ["b"]
    s, _ = succeed(run(s, "b"), "b")
    assert s.status == "completed" and s.tasks["a"].status == "failed"


def test_optional_dependency_skipped_dependent_runs() -> None:
    s, _ = started(plan(task("a", optional=True), task("b", "a")))
    s, effects = step(s, PreflightSkipped(task_id="a"))
    assert s.tasks["b"].status == "ready" and released(effects) == ["b"]


def test_required_optional_required_chain() -> None:
    """`a` (required) → `b` (optional) → `c` (required): `c` waits for `b` to end and runs when it fails; when
    `a` fails, the run fails and `c` never runs."""
    the_plan = plan(task("a"), task("b", "a", optional=True), task("c", "b"))
    s, _ = started(the_plan)
    s, effects = succeed(run(s, "a"), "a")
    assert effects == ["b"] and s.tasks["c"].status == "pending"
    s = run(s, "b")
    assert s.tasks["c"].status == "pending"  # still running: the order holds
    s, _ = step(s, TaskFailed(task_id="b", error=err("tool.business_rule"), jitter_u=0.5))
    assert s.tasks["c"].status == "ready"
    s, _ = succeed(run(s, "c"), "c")
    assert s.status == "completed"

    s, _ = started(the_plan)
    s, _ = step(s, PreflightFailed(task_id="a", error=err("policy.denied")))
    # `b` is skipped (its required dependency failed); `c`'s optional dependency has then ended, but nothing
    # is released after a required failure, and the failed run cancels what it will never run.
    assert [s.tasks[t].status for t in ("a", "b", "c")] == ["failed", "skipped", "cancelled"]
    assert s.status == "failed"


# --------------------------------------------------------------------- only an answer settles an unknown

TWO_ATTEMPTS = RetryPolicy(max_attempts=2, retry_on=NAMED_POLICIES["transient-only"].retry_on)


def _unknown_then_retried(*, optional: bool = False) -> ExecutionState:
    """An idempotent write of two attempts whose first ended `tool.outcome_unknown`, now running again."""
    metas = {"a": meta(retry=TWO_ATTEMPTS, side_effect=True, idempotent=True)}
    s, _ = started(plan(task("a", optional=optional)), metas)
    s = run(s, "a")
    s, _ = step(s, TaskFailed(task_id="a", error=err("tool.outcome_unknown"), jitter_u=0.5))
    assert s.tasks["a"].status == "retry_scheduled" and s.tasks["a"].unanswered is not None
    s, _ = step(s, RetryDue(task_id="a"))
    return run(s, "a")


def test_unknown_then_unavailable_with_attempts_spent_ends_unknown() -> None:
    """02 §10.5 rule 3: attempt 2 certainly did not write (connection refused), but attempt 1 may have — the
    task ends `tool.outcome_unknown`, the last failure in `blocked_by`, never a plain failure."""
    s = _unknown_then_retried()
    s, _ = step(s, TaskFailed(task_id="a", error=err("tool.upstream_unavailable"), jitter_u=0.5))
    a = s.tasks["a"]
    assert a.status == "failed" and a.error is not None and a.error.code == "tool.outcome_unknown"
    assert a.error.details["blocked_by"] == "tool.upstream_unavailable"
    assert s.status == "failed" and s.error is not None and s.error.code == "tool.outcome_unknown"


def test_unknown_then_a_settling_answer_ends_with_that_answer() -> None:
    """The system of record's own verdict on the repeated call answers for the first attempt too."""
    s = _unknown_then_retried()
    verdict = TaskFailed(task_id="a", error=err("tool.business_rule"), jitter_u=0.5, settles_unknown=True)
    s, _ = step(s, verdict)
    a = s.tasks["a"]
    assert a.status == "failed" and a.error is not None and a.error.code == "tool.business_rule"
    assert a.unanswered is None


def test_unknown_then_unavailable_then_success_succeeds() -> None:
    metas = {"a": meta(retry="transient-only", side_effect=True, idempotent=True)}
    s, _ = started(plan(task("a")), metas)
    s = run(s, "a")
    for code in ("tool.outcome_unknown", "tool.upstream_unavailable"):
        s, _ = step(s, TaskFailed(task_id="a", error=err(code), jitter_u=0.5))
        assert s.tasks["a"].status == "retry_scheduled" and s.tasks["a"].unanswered is not None
        s, _ = step(s, RetryDue(task_id="a"))
        s = run(s, "a")
    s, _ = succeed(s, "a")
    a = s.tasks["a"]
    assert a.status == "succeeded" and a.error is None and a.unanswered is None and s.status == "completed"


def test_unknown_on_an_optional_task_that_is_never_answered() -> None:
    s = _unknown_then_retried(optional=True)
    s, _ = step(s, TaskFailed(task_id="a", error=err("tool.timeout"), jitter_u=0.5))
    a = s.tasks["a"]
    assert a.status == "failed" and a.error is not None and a.error.code == "tool.outcome_unknown"
    assert a.error.details["blocked_by"] == "tool.timeout" and s.status == "completed"


def test_a_settling_flag_without_an_earlier_unknown_changes_nothing() -> None:
    s, _ = started(plan(task("a")), {"a": meta(retry="transient-only")})
    s = run(s, "a")
    s, _ = step(
        s, TaskFailed(task_id="a", error=err("tool.business_rule"), jitter_u=0.5, settles_unknown=True)
    )
    assert s.tasks["a"].error is not None and s.tasks["a"].error.code == "tool.business_rule"


# ----------------------------------------------------------------------------------- the round-3 review


def test_a_preflight_in_flight_is_not_released_after_the_outcome() -> None:
    """The review's case: `a` fails while `c` runs and `b`'s preflight is in flight. `b` passing afterwards is
    cancelled — no `ExecuteTask` — and the run fails once `c` ends."""
    s, _ = started(
        plan(task("c"), task("a"), task("b")), {"b": meta(side_effect=True, idempotent=False)}, max_parallel=3
    )
    s, _ = step(s, PreflightPassed(task_id="c", idempotency_key="kc"))
    s, _ = step(s, PreflightFailed(task_id="a", error=err("policy.denied")))
    s, effects = step(s, PreflightPassed(task_id="b", idempotency_key="kb"))
    assert s.tasks["b"].status == "cancelled" and [e.kind for e in effects] == ["persist_state"]
    s, effects = succeed(s, "c")
    assert s.status == "failed" and s.error is not None and s.error.details["task_id"] == "a"


def test_a_write_cancelled_in_mid_call_is_listed_on_the_run() -> None:
    """A write cancelled while running may have happened: its error is `tool.outcome_unknown` and the run,
    cancelled, says which tasks — a read cancelled beside it is not marked."""
    metas = {"w": meta(side_effect=True, idempotent=False), "r": meta()}
    s, _ = started(plan(task("w"), task("r")), metas)
    s = run(run(s, "w"), "r")
    s, effects = step(s, CancelRequested())
    assert {e.task_id for e in effects if isinstance(e, CancelTask)} == {"w", "r"}
    s, _ = step(s, TaskCancelled(task_id="r"))
    s, _ = step(s, TaskCancelled(task_id="w"))
    assert s.tasks["r"].error is None
    assert s.status == "cancelled" and s.error is not None and s.error.code == "workflow.cancelled"
    assert s.error.details == {"outcome_unknown_tasks": ["w"]}


def test_an_unanswered_write_waiting_to_repeat_keeps_its_error_when_cancelled_or_expired() -> None:
    s, _ = started(plan(task("a")), WRITE_IDEMPOTENT)
    s = run(s, "a")
    s, _ = step(s, TaskFailed(task_id="a", error=err("tool.outcome_unknown"), jitter_u=0.5))
    expired, _ = step(s, DeadlineReached(), DEADLINE)
    w = expired.tasks["a"]
    assert w.status == "cancelled" and w.error is not None and w.error.code == "tool.outcome_unknown"
    assert expired.status == "expired" and expired.error is not None
    assert expired.error.code == "workflow.deadline_exceeded"
    assert expired.error.details == {"outcome_unknown_tasks": ["a"]}


def test_lookups_that_could_not_look_are_all_spent() -> None:
    """02 §10.5 rule 2: each look-up that fails without settling the question schedules the next, at the
    declared delays; the third spent ends the task `tool.outcome_unknown`."""
    s, _ = started(plan(task("a")), WRITE_RECONCILABLE)
    s = run(s, "a")
    s, effects = step(s, TaskFailed(task_id="a", error=err("tool.outcome_unknown"), jitter_u=0.5))
    delays = [e.delay_ms for e in effects if isinstance(e, ScheduleRetry)]
    for _ in range(3):
        s, _ = step(s, RetryDue(task_id="a"))
        s = run(s, "a")
        s, effects = step(s, TaskFailed(task_id="a", error=err("tool.upstream_unavailable"), jitter_u=0.5))
        delays += [e.delay_ms for e in effects if isinstance(e, ScheduleRetry)]
    w = s.tasks["a"]
    assert delays == [5000.0, 30000.0, 120000.0] and w.reconcile_attempts == 3 and w.attempt == 1
    assert w.status == "failed" and w.error is not None and w.error.code == "tool.outcome_unknown"
    assert w.error.details["blocked_by"] == "tool.upstream_unavailable"


def test_a_lookup_that_finds_nothing_settles_it() -> None:
    s, _ = started(plan(task("a")), WRITE_RECONCILABLE)
    s = run(s, "a")
    s, _ = step(s, TaskFailed(task_id="a", error=err("tool.outcome_unknown"), jitter_u=0.5))
    s, _ = step(s, RetryDue(task_id="a"))
    s = run(s, "a")
    found_nothing = TaskFailed(
        task_id="a", error=err("tool.entity_not_found"), jitter_u=0.5, settles_unknown=True
    )
    s, _ = step(s, found_nothing)
    w = s.tasks["a"]
    assert w.status == "failed" and w.error is not None and w.error.code == "tool.entity_not_found"


def test_a_skip_on_a_first_pass_is_a_skip() -> None:
    s, _ = started(plan(task("a")))
    s, _ = step(s, PreflightSkipped(task_id="a"))
    assert s.tasks["a"].status == "skipped" and s.status == "completed"


def test_seq_counts_every_step() -> None:
    s = core.initial_state(
        plan(task("a")),
        workflow_id="wf_1",
        budget=ExecutionBudget(),
        deadline_at=DEADLINE,
        task_meta={"a": meta()},
    )
    assert s.seq == 0
    s, _ = started(plan(task("a")))
    assert s.seq == 2
    s = run(s, "a")
    s, _ = succeed(s, "a")
    assert s.seq == 4 and s.status == "completed"
    after, effects = step(s, RetryDue(task_id="a"))
    assert after.seq == 4 and effects == []  # a terminal run's count is final


def test_core_reads_time_only_from_its_argument() -> None:
    # The poll's time is counted from the task's first start, which is the `now` the engine passed then.
    s, _ = started(plan(task("a", poll=POLL)))
    first = T0 + timedelta(seconds=55)
    s, _ = step(s, PreflightPassed(task_id="a", idempotency_key="k"), first)
    s, _ = step(s, TaskSucceeded(task_id="a", output_ref="o", poll_satisfied=False), first)
    assert s.tasks["a"].status == "retry_scheduled" and s.tasks["a"].first_started_at == first
