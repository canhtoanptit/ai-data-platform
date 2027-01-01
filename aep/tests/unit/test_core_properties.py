"""Properties of the core over random acyclic plans, driven by a random but valid event source (05 §6.1).

The source plays the engine: it answers each effect the core asked for — a preflight with any of its four
answers, an execution with a success (tainted or not, a poll satisfied or not) or a failure (any code, refused
before the call or not, settling an earlier unanswered write or not), a retry when it is due, an approval's
creation, escalation, decision or expiry, a cancelled task's acknowledgement or the result that beat it — in
an order Hypothesis chooses, with a cancel or a deadline arriving at any point. Time moves forward only, and
the deadline — the state's, which an approval may have moved — is sent, as an engine sends it, once it has
passed. No test sleeps.

After every event:

- a task is asked to preflight or execute only when each required dependency has succeeded and each optional
  one has ended (02 §10.2);
- running tasks plus preflights in flight never exceed `max_parallel_tasks`;
- the deadline never moves earlier, and after an approval's creation or escalation it is at least an hour past
  that approval's `expires_at`;

and at the end every run has terminated, with a status that agrees with its tasks', and a task that ever had
an unanswered write (`tool.outcome_unknown`) that no later answer settled ends `succeeded` or `failed` with
`tool.outcome_unknown` — never a plain failure. There is always something to answer until the run is over.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import event as label
from hypothesis import strategies as st

from aep.common.plan import Condition, InputBinding, Plan, PollSpec
from aep.common.retry import NAMED_POLICIES, RetryPolicy
from aep.common.types import ExecutionBudget, UsageSummary
from aep.orchestration import core
from aep.orchestration.state import (
    ApprovalCreated,
    ApprovalDecided,
    ApprovalEscalated,
    ApprovalExpired,
    CancelRequested,
    CancelTask,
    CompleteWorkflow,
    DeadlineReached,
    Effect,
    Event,
    ExecuteTask,
    ExecutionState,
    PlanValidated,
    PreflightFailed,
    PreflightNeedsApproval,
    PreflightPassed,
    PreflightSkipped,
    PreflightTask,
    RequestApproval,
    RetryDue,
    ScheduleRetry,
    TaskCancelled,
    TaskFailed,
    TaskMeta,
    TaskSucceeded,
    WorkflowStarted,
)
from tests.support.orchestration import DEADLINE, T0, WORKFLOW_ID, err, plan, spec, task

pytestmark = pytest.mark.unit

MAX_STEPS = 2_000
SETTLING = {"tool.business_rule", "tool.entity_not_found", "tool.input_invalid"}
CODES = [
    "tool.upstream_unavailable",
    "tool.timeout",
    "tool.business_rule",
    "tool.entity_not_found",
    "tool.outcome_unknown",
    "internal.error",
    "policy.denied",
    "budget.exhausted",
    "approval.expired",
]
PREFLIGHT_CODES = ["policy.denied", "tool.input_invalid", "capability.revoked", "budget.exhausted"]


@st.composite
def runs(draw: st.DrawFn) -> tuple[Plan, dict[str, TaskMeta], ExecutionBudget]:
    count = draw(st.integers(min_value=1, max_value=8))
    tasks = []
    metas: dict[str, TaskMeta] = {}
    for i in range(count):
        earlier = [f"t{j}" for j in range(i)]
        depends = draw(st.lists(st.sampled_from(earlier), unique=True, max_size=3)) if earlier else []
        poll = None
        if draw(st.integers(0, 4)) == 0:
            poll = PollSpec(
                until=Condition(path=InputBinding(task_id=f"t{i}", path="$.s"), op="equals", value=1),
                interval_seconds=draw(st.sampled_from([5, 10])),
                timeout_seconds=draw(st.sampled_from([10, 30, 60])),
            )
        tasks.append(task(f"t{i}", *depends, optional=draw(st.booleans()), poll=poll))
        # Writes, idempotent ones and unanswered attempts are drawn often: the rules about an unanswered write
        # need a write that is retried after one.
        side_effect = poll is None and draw(st.integers(0, 3)) > 0
        retry: RetryPolicy = draw(
            st.sampled_from(
                [
                    NAMED_POLICIES["none"],
                    NAMED_POLICIES["transient-only"],
                    RetryPolicy(max_attempts=5, retry_on=frozenset(CODES)),
                ]
            )
        )
        metas[f"t{i}"] = TaskMeta(
            retry=retry,
            side_effect=side_effect,
            idempotent=draw(st.integers(0, 3)) > 0,
            reconcile_delays_ms=tuple(draw(st.sampled_from([(), (5000,), (5000, 30000, 120000)]))),
            timeout_seconds=5,
        )
    budget = ExecutionBudget(
        max_parallel_tasks=draw(st.integers(1, 4)),
        max_tool_calls=draw(st.integers(1, 40)),
    )
    return plan(*tasks), metas, budget


@dataclass
class Engine:
    """What an engine owes the core: one answer for each effect."""

    preflights: list[str] = field(default_factory=list)
    executions: list[str] = field(default_factory=list)
    retries: dict[str, datetime] = field(default_factory=dict)
    cancels: list[str] = field(default_factory=list)
    approvals: list[str] = field(default_factory=list)
    unanswered: set[str] = field(default_factory=set)  # tasks with a write no later answer settled

    def take(self, effects: list[Effect], now: datetime) -> None:
        for effect in effects:
            match effect:
                case PreflightTask():
                    self.preflights.append(effect.task_id)
                case ExecuteTask():
                    self.executions.append(effect.task_id)
                case ScheduleRetry():
                    self.retries[effect.task_id] = now + timedelta(milliseconds=effect.delay_ms)
                case CancelTask():
                    self.cancels.append(effect.task_id)
                case RequestApproval():
                    self.approvals.append(effect.task_id)
                case _:
                    pass

    def owed(self) -> list[tuple[str, str]]:
        return [
            *(("preflight", t) for t in self.preflights),
            *(("execution", t) for t in self.executions),
            *(("retry", t) for t in self.retries),
            *(("cancel", t) for t in self.cancels),
            *(("approval", t) for t in self.approvals),
        ]


def answer(draw: st.DrawFn, engine: Engine, kind: str, task_id: str, state: ExecutionState) -> Event:
    if kind == "preflight":
        engine.preflights.remove(task_id)
        choice = draw(st.sampled_from(["passed", "passed", "passed", "skipped", "approval", "failed"]))
        if choice == "passed":
            return PreflightPassed(task_id=task_id, idempotency_key=f"key-{task_id}")
        if choice == "skipped":
            return PreflightSkipped(task_id=task_id)
        if choice == "approval":
            return PreflightNeedsApproval(task_id=task_id, approval_spec=spec())
        return PreflightFailed(task_id=task_id, error=err(draw(st.sampled_from(PREFLIGHT_CODES))))
    if kind == "execution":
        if task_id in engine.cancels and draw(st.booleans()):
            engine.cancels.remove(task_id)
            engine.executions.remove(task_id)
            return TaskCancelled(task_id=task_id, call_started=draw(st.booleans()))
        engine.executions.remove(task_id)
        usage = UsageSummary(tool_calls=1)
        if draw(st.booleans()):
            engine.unanswered.discard(task_id)
            polled = state.tasks[task_id].poll is not None
            return TaskSucceeded(
                task_id=task_id,
                output_ref=f"out_{task_id}",
                poll_satisfied=draw(st.booleans()) if polled else None,
                usage=usage,
                tainted=draw(st.booleans()),
                taint_sources=(f"output:{task_id}",),
            )
        code = draw(st.sampled_from([*CODES, *["tool.outcome_unknown"] * 3]))
        before_call = code != "tool.outcome_unknown" and draw(st.booleans())
        settles = code in SETTLING and not before_call and draw(st.booleans())
        if code == "tool.outcome_unknown":
            engine.unanswered.add(task_id)
        elif settles:
            engine.unanswered.discard(task_id)
        return TaskFailed(
            task_id=task_id,
            error=err(code),
            jitter_u=draw(st.floats(min_value=0.0, max_value=0.999)),
            usage=usage,
            refused_before_call=before_call,
            settles_unknown=settles,
        )
    if kind == "retry":
        del engine.retries[task_id]
        return RetryDue(task_id=task_id)
    if kind == "cancel":
        engine.cancels.remove(task_id)
        if task_id in engine.executions:
            engine.executions.remove(task_id)
        return TaskCancelled(task_id=task_id, call_started=draw(st.booleans()))
    # an approval
    choice = draw(st.sampled_from(["created", "escalated", "approved", "rejected", "expired"]))
    if choice in ("created", "escalated"):
        expires_at = state.deadline_at + timedelta(minutes=draw(st.integers(-180, 180)))
        if choice == "created":
            return ApprovalCreated(
                task_id=task_id, approval_id="apr_01JE7T2K9Q4M8XW3V5C6B7N8P9", expires_at=expires_at
            )
        return ApprovalEscalated(task_id=task_id, expires_at=expires_at)
    engine.approvals.remove(task_id)
    if choice == "expired":
        return ApprovalExpired(task_id=task_id)
    return ApprovalDecided(task_id=task_id, decision="approved" if choice == "approved" else "rejected")


ENDED = ("succeeded", "failed", "skipped")


def satisfied(state: ExecutionState, task_id: str) -> bool:
    """Each required dependency succeeded, each optional one ended (02 §10.2)."""
    deps = [state.tasks[d] for d in state.tasks[task_id].depends_on]
    return all(d.status in (ENDED if d.optional else ("succeeded",)) for d in deps)


def decided(state: ExecutionState) -> bool:
    """The run's outcome is decided: a non-optional task has failed, or the run is stopping."""
    return state.cancel_requested or any(
        t.status == "failed" and not t.optional for t in state.tasks.values()
    )


def check_step(before: ExecutionState, event: Event, state: ExecutionState, effects: list[Effect]) -> None:
    # The fence (02 §10.6): one more for every step of a run that is not terminal, none after.
    assert state.seq == (before.seq if before.terminal else before.seq + 1)
    if decided(before):
        assert not [e for e in effects if isinstance(e, ExecuteTask | RequestApproval)], (
            "a task was released after the outcome was decided"
        )
    if isinstance(event, TaskCancelled) and before.tasks[event.task_id].status == "running":
        task = state.tasks[event.task_id]
        if task.meta.side_effect and event.call_started:
            assert task.error is not None and task.error.code == "tool.outcome_unknown"
            assert task.error.details["reason"] == "cancelled", "a cancelled write lost its unknown outcome"
    for effect in effects:
        if isinstance(effect, PreflightTask | ExecuteTask):
            assert satisfied(state, effect.task_id), "a task ran before its dependencies"
    for t in state.tasks.values():
        if t.status == "running":
            assert satisfied(state, t.task_id)
    assert state.deadline_at >= before.deadline_at, "the deadline moved earlier"
    if isinstance(event, ApprovalCreated | ApprovalEscalated) and not before.tasks[event.task_id].terminal:
        assert state.deadline_at >= event.expires_at + timedelta(hours=1)
    running = sum(1 for t in state.tasks.values() if t.status == "running")
    assert running + len(state.in_preflight) <= state.budget.max_parallel_tasks


def check_terminal(state: ExecutionState, effects: list[Effect], unanswered: set[str]) -> None:
    assert state.terminal, "the run did not terminate"
    assert all(t.terminal for t in state.tasks.values()) and state.in_preflight == ()
    failed = [t for t in state.tasks.values() if t.status == "failed" and not t.optional]
    if state.status == "completed":
        assert not failed and state.error is None
    elif state.status == "failed":
        assert failed and state.error is not None
        assert state.error.details.get("task_id") in {t.task_id for t in failed}
    else:
        assert state.status in ("cancelled", "expired") and state.stop_status == state.status
    assert isinstance(effects[-1], CompleteWorkflow) and effects[-1].status == state.status
    for t in state.tasks.values():
        if t.task_id in unanswered:
            assert t.status != "skipped"
            if t.status in ("failed", "cancelled"):
                assert t.error is not None and t.error.code == "tool.outcome_unknown", (
                    "an unanswered write became a failure or a plain cancel"
                )
        if t.status == "succeeded":
            assert t.error is None and t.unanswered is None
    # A run that ends with a write that may have happened lists those tasks, in plan order (02 §10.2).
    unknown = [t.task_id for t in state.tasks.values() if t.error and t.error.code == "tool.outcome_unknown"]
    if state.status != "completed" and unknown:
        assert state.error is not None and state.error.details["outcome_unknown_tasks"] == unknown
    elif state.error is not None:
        assert "outcome_unknown_tasks" not in state.error.details


@settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(run=runs(), data=st.data())
def test_random_runs_keep_the_invariants_and_terminate(run: Any, data: st.DataObject) -> None:
    the_plan, metas, budget = run
    state = core.initial_state(
        the_plan, workflow_id=WORKFLOW_ID, budget=budget, deadline_at=DEADLINE, task_meta=metas
    )
    now = T0
    assert state.seq == 0
    validating, effects = core.apply(state, WorkflowStarted(), now)
    state, effects = core.apply(validating, PlanValidated(ok=True), now)
    engine = Engine()
    engine.take(effects, now)
    check_step(validating, PlanValidated(ok=True), state, effects)
    for _ in range(MAX_STEPS):
        if state.terminal:
            break
        now += timedelta(milliseconds=data.draw(st.integers(0, 3000)))
        owed = engine.owed()
        event: Event
        stop = 2 if state.cancel_requested else data.draw(st.integers(0, 60))
        if now >= state.deadline_at and not state.cancel_requested:
            event = DeadlineReached()
        elif stop == 0:
            event = CancelRequested(
                reason=data.draw(st.sampled_from(["workflow.cancelled", "typed by a person"]))
            )
        elif stop == 1:
            now = max(now, state.deadline_at)  # the engine's timer fires: time has reached the deadline
            event = DeadlineReached()
        else:
            assert owed, "nothing to answer and the run is not over"
            kind, task_id = data.draw(st.sampled_from(owed))
            if kind == "retry":
                now = max(now, engine.retries[task_id])
            event = answer(data.draw, engine, kind, task_id, state)
        before = state
        state, effects = core.apply(state, event, now)
        engine.take(effects, now)
        check_step(before, event, state, effects)
    check_terminal(state, effects, engine.unanswered)
    label(f"ended {state.status}")
