"""Plans, task facts and a few events for the tests of the orchestration core (WP-4.2).

Pure helpers: no database, no clock of their own — `T0` is the instant every core test starts at, and a test
passes `now` explicitly, as an engine does.
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from aep.common.approvals import ApprovalSpec
from aep.common.errors import ErrorInfo, PlatformError
from aep.common.plan import Plan, PlanTask, PollSpec
from aep.common.retry import NAMED_POLICIES, RetryPolicy
from aep.common.types import ExecutionBudget, JsonValue, Taint
from aep.orchestration import core
from aep.orchestration.state import (
    Effect,
    Event,
    ExecutionState,
    PlanValidated,
    PreflightTask,
    TaskMeta,
    WorkflowStarted,
)

T0 = datetime(2026, 12, 6, 9, 0, 0, tzinfo=UTC)
DEADLINE = T0 + timedelta(minutes=2)
WORKFLOW_ID = "wf_01JE7T2K9Q4M8XW3V5C6B7N8P9"


def err(code: str, **details: JsonValue) -> ErrorInfo:
    return PlatformError(code, details=dict(details)).to_error_info()


def meta(
    *,
    retry: RetryPolicy | str = "none",
    side_effect: bool = False,
    idempotent: bool = True,
    reconcile: Sequence[int] = (),
    timeout_seconds: int = 5,
) -> TaskMeta:
    policy = NAMED_POLICIES[retry] if isinstance(retry, str) else retry
    return TaskMeta(
        retry=policy,
        side_effect=side_effect,
        idempotent=idempotent,
        reconcile_delays_ms=tuple(reconcile),
        timeout_seconds=timeout_seconds,
    )


def task(
    task_id: str, *depends_on: str, optional: bool = False, poll: PollSpec | None = None, **extra: Any
) -> PlanTask:
    return PlanTask(
        task_id=task_id,
        capability_id=extra.pop("capability_id", "testing.echo.run"),
        capability_version="1.0.0",
        input=extra.pop("input", {"text": task_id}),
        depends_on=list(depends_on),
        optional=optional,
        poll=poll,
        **extra,
    )


def plan(*tasks: PlanTask, source_mode: str = "planned_multi_step") -> Plan:
    return Plan.model_validate(
        {
            "plan_id": "plan_01JE7T2K9Q4M8XW3V5C6B7N8P9",
            "goal": "a test plan",
            "execution_mode": source_mode,
            "tasks": [t.model_dump() for t in tasks],
        }
    )


def state_of(
    the_plan: Plan,
    metas: Mapping[str, TaskMeta] | None = None,
    *,
    max_parallel: int = 3,
    deadline: datetime = DEADLINE,
    taint: Taint | None = None,
    budget: ExecutionBudget | None = None,
) -> ExecutionState:
    facts = {t.task_id: (metas or {}).get(t.task_id, meta()) for t in the_plan.tasks}
    return core.initial_state(
        the_plan,
        workflow_id=WORKFLOW_ID,
        budget=budget or ExecutionBudget(max_parallel_tasks=max_parallel),
        deadline_at=deadline,
        task_meta=facts,
        taint=taint,
    )


def started(
    the_plan: Plan, metas: Mapping[str, TaskMeta] | None = None, **kw: Any
) -> tuple[ExecutionState, list[Effect]]:
    """A run after `WorkflowStarted` and `PlanValidated(ok)`: the first tasks released."""
    state, _ = core.apply(state_of(the_plan, metas, **kw), WorkflowStarted(), T0)
    return core.apply(state, PlanValidated(ok=True), T0)


def step(state: ExecutionState, event: Event, now: datetime = T0) -> tuple[ExecutionState, list[Effect]]:
    return core.apply(state, event, now)


def released(effects: Sequence[Effect]) -> list[str]:
    return [e.task_id for e in effects if isinstance(e, PreflightTask)]


def kinds(effects: Sequence[Effect]) -> list[str]:
    return [e.kind for e in effects]


def spec() -> ApprovalSpec:
    return ApprovalSpec(
        capability_id="testing.write.run",
        capability_version="1.0.0",
        arguments={"text": "x"},
        payload_hash="0" * 64,
        approver_principals=["role:manager"],
        min_approvals=1,
        expires_in_seconds=3600,
        confirmation_required=False,
        policy_rule="test",
    )


def with_task(state: ExecutionState, task_id: str, **update: Any) -> ExecutionState:
    """A state with one task changed: for the rows of the table a run reaches only through a stop."""
    tasks = dict(state.tasks)
    tasks[task_id] = tasks[task_id].model_copy(update=update)
    return state.model_copy(update={"tasks": tasks})
