"""The orchestration core's data (02 §10): statuses, the state of a run, the events it is fed and the effects
it asks for.

Everything here is an immutable Pydantic model; `aep.orchestration.core.apply` returns a new state and never
changes one in place. Like the core, this module imports only the standard library, `pydantic` and
`aep.common` (05 §1, contract 3; `tests/unit/test_core_purity.py`).

Beyond the fields 02 §10.4 and the work package name, a `TaskState` carries four that the rules need and the
documents leave to the implementation — each written down where it is used in `core`:

- `meta`: the task's `TaskMeta`, so a retry decision made days later reads the facts the run started with;
- `next_pass`: why a task waiting in `retry_scheduled` will run again (`retry`, `poll` or `reconcile`), so
  that only an ordinary retry counts as an attempt (02 §10.2: a poll and a look-up "do not consume a retry
  attempt");
- `tainted` and `taint_sources`: what this task's own output added to the run's taint, so that the parts of a
  compound plan can each be handed their own taint (02 §10.4);
- `unanswered`: the `tool.outcome_unknown` no later attempt has settled (02 §10.2);
- `looking_up`: the pass running now is a reconcile look-up (02 §10.5 rule 2).

An `ExecutionState` adds `stop_status` — `cancelled` or `expired`, whichever stop came first — to the fields
of the work package: a cancel and a deadline both wait for running tasks to acknowledge, and end
differently. Its `seq` is the fence of 02 §10.6 (`WorkflowState.seq` there): 0 in `initial_state`, one more
after every `apply` to a run that is not terminal, and the run's row keeps the count of the state last
written (`workflow_runs.state_seq`).
"""

from datetime import datetime
from typing import Annotated, Final, Literal

from pydantic import Field

from aep.common.approvals import ApprovalSpec
from aep.common.errors import ErrorInfo
from aep.common.plan import PollSpec
from aep.common.retry import RetryPolicy
from aep.common.types import ContractModel, ExecutionBudget, Taint, UsageSummary

__all__ = [
    "TERMINAL_TASK",
    "TERMINAL_WORKFLOW",
    "ApprovalCreated",
    "ApprovalDecided",
    "ApprovalEscalated",
    "ApprovalExpired",
    "CancelRequested",
    "CancelTask",
    "CompleteWorkflow",
    "DeadlineReached",
    "Effect",
    "Event",
    "ExecuteTask",
    "ExecutionState",
    "IllegalTransition",
    "PersistState",
    "PlanValidated",
    "PreflightFailed",
    "PreflightNeedsApproval",
    "PreflightPassed",
    "PreflightSkipped",
    "PreflightTask",
    "RequestApproval",
    "RetryDue",
    "ScheduleRetry",
    "TaskCancelled",
    "TaskFailed",
    "TaskMeta",
    "TaskState",
    "TaskStatus",
    "TaskSucceeded",
    "WorkflowStarted",
    "WorkflowStatus",
]

# 02 §10.1
TaskStatus = Literal[
    "pending",
    "ready",
    "running",
    "waiting_approval",
    "succeeded",
    "failed",
    "retry_scheduled",
    "cancelled",
    "skipped",
]
WorkflowStatus = Literal[
    "created",
    "validating",
    "running",
    "waiting_input",
    "waiting_approval",
    "completed",
    "failed",
    "cancelled",
    "expired",
]
TERMINAL_TASK: Final[frozenset[str]] = frozenset({"succeeded", "failed", "cancelled", "skipped"})
TERMINAL_WORKFLOW: Final[frozenset[str]] = frozenset({"completed", "failed", "cancelled", "expired"})

# Why a task in `retry_scheduled` runs again: only `retry` is a new attempt (02 §10.2).
NextPass = Literal["retry", "poll", "reconcile"]


class TaskMeta(ContractModel):
    """Facts about a task's capability that the core needs, resolved by the caller (02 §10.4)."""

    retry: RetryPolicy
    side_effect: bool
    idempotent: bool
    # Non-empty when the capability declares `reconcile`: the wait before each look-up (02 §11.7).
    reconcile_delays_ms: tuple[int, ...] = ()
    timeout_seconds: int


class TaskState(ContractModel):
    task_id: str
    status: TaskStatus = "pending"
    attempt: int = 0  # ordinary attempts started; a poll iteration or a look-up is not one
    poll_iteration: int = 0
    first_started_at: datetime | None = None
    depends_on: tuple[str, ...] = ()
    optional: bool = False
    poll: PollSpec | None = None
    idempotency_key: str | None = None
    approval_id: str | None = None
    output_ref: str | None = None
    # The last attempt's error. A task waiting to repeat an unanswered write keeps `tool.outcome_unknown`
    # here through `retry_scheduled` and `ready` (02 §10.2).
    error: ErrorInfo | None = None
    # The `tool.outcome_unknown` of an attempt no later attempt has settled: until one succeeds or answers for
    # the action itself (`TaskFailed.settles_unknown`), the task can only end `succeeded` or with this error,
    # whatever the attempts after it failed with (02 §10.2, §10.5 rule 3).
    unanswered: ErrorInfo | None = None
    # The pass running now looks an unanswered write up (02 §10.5 rule 2): a failure of it that settles
    # nothing schedules the next look-up, whatever its code.
    looking_up: bool = False
    completed_seq: int | None = None
    reconcile_attempts: int = 0
    meta: TaskMeta
    next_pass: NextPass | None = None
    tainted: bool = False
    taint_sources: tuple[str, ...] = ()

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL_TASK


class ExecutionState(ContractModel):
    workflow_id: str
    status: WorkflowStatus = "created"
    tasks: dict[str, TaskState]  # in plan order; a dict keeps its insertion order, in Python and in JSON
    budget: ExecutionBudget
    deadline_at: datetime
    counters: UsageSummary = Field(default_factory=UsageSummary)
    taint: Taint = Field(default_factory=Taint)
    in_preflight: tuple[str, ...] = ()  # task ids whose preflight is in flight, in plan order
    cancel_requested: bool = False
    stop_status: Literal["cancelled", "expired"] | None = None
    completion_seq: int = 0
    error: ErrorInfo | None = None
    # The fence (02 §10.6): how many times `apply` has stepped this run. A snapshot is written only when its
    # count is above the stored one, so an older state — a second writer, a late save — writes nothing.
    seq: int = 0

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL_WORKFLOW


# ========================================================================================== events (02 §10.4)


class WorkflowStarted(ContractModel):
    kind: Literal["workflow_started"] = "workflow_started"


class PlanValidated(ContractModel):
    kind: Literal["plan_validated"] = "plan_validated"
    ok: bool
    error: ErrorInfo | None = None


class PreflightPassed(ContractModel):
    kind: Literal["preflight_passed"] = "preflight_passed"
    task_id: str
    idempotency_key: str


class PreflightSkipped(ContractModel):
    kind: Literal["preflight_skipped"] = "preflight_skipped"
    task_id: str


class PreflightNeedsApproval(ContractModel):
    kind: Literal["preflight_needs_approval"] = "preflight_needs_approval"
    task_id: str
    approval_spec: ApprovalSpec


class PreflightFailed(ContractModel):
    kind: Literal["preflight_failed"] = "preflight_failed"
    task_id: str
    error: ErrorInfo


class ApprovalCreated(ContractModel):
    kind: Literal["approval_created"] = "approval_created"
    task_id: str
    approval_id: str
    # The approval's `expires_at`: the run's deadline is moved to an hour after it when that is later
    # (02 §10.3) — a run never expires under an approval it is waiting for.
    expires_at: datetime


class ApprovalEscalated(ContractModel):
    """An escalation gave the task's pending approval a later `expires_at` (WP-5.1); the deadline follows."""

    kind: Literal["approval_escalated"] = "approval_escalated"
    task_id: str
    expires_at: datetime


class ApprovalDecided(ContractModel):
    kind: Literal["approval_decided"] = "approval_decided"
    task_id: str
    decision: Literal["approved", "rejected"]


class ApprovalExpired(ContractModel):
    kind: Literal["approval_expired"] = "approval_expired"
    task_id: str


class TaskSucceeded(ContractModel):
    kind: Literal["task_succeeded"] = "task_succeeded"
    task_id: str
    output_ref: str
    poll_satisfied: bool | None = None  # None for a task without `poll`
    usage: UsageSummary = Field(default_factory=UsageSummary)
    tainted: bool = False
    taint_sources: tuple[str, ...] = ()


class TaskFailed(ContractModel):
    kind: Literal["task_failed"] = "task_failed"
    task_id: str
    error: ErrorInfo
    jitter_u: float = Field(ge=0.0, lt=1.0)
    usage: UsageSummary = Field(default_factory=UsageSummary)
    # The attempt was refused before its tool was called: the gateway's refusals before the `running` row
    # carry `details.stage = "pre_call"` (02 §11.4 steps 1-7), and the runner sets this from that and from a
    # refusal of its own re-check at execution.
    refused_before_call: bool = False
    # The failure is an answer about the action itself — the system of record said no to the call
    # (`tool.business_rule`, `tool.entity_not_found`, `tool.input_invalid`, not `pre_call`), or a look-up
    # found nothing (WP-5.6) — so it settles an earlier unanswered write (02 §10.2).
    settles_unknown: bool = False


class RetryDue(ContractModel):
    kind: Literal["retry_due"] = "retry_due"
    task_id: str


class CancelRequested(ContractModel):
    kind: Literal["cancel_requested"] = "cancel_requested"
    # A code of the error catalogue becomes the workflow's error (`confirmation.declined`, WP-5.1); anything
    # else is `workflow.cancelled`. Never stored as text.
    reason: str = "workflow.cancelled"


class TaskCancelled(ContractModel):
    kind: Literal["task_cancelled"] = "task_cancelled"
    task_id: str
    # False only when the engine cancelled the execution before the invoker was entered: a side-effecting task
    # cancelled with its call started may have written, and ends with `tool.outcome_unknown` (02 §10.2).
    call_started: bool = True


class DeadlineReached(ContractModel):
    kind: Literal["deadline_reached"] = "deadline_reached"


Event = Annotated[
    WorkflowStarted
    | PlanValidated
    | PreflightPassed
    | PreflightSkipped
    | PreflightNeedsApproval
    | PreflightFailed
    | ApprovalCreated
    | ApprovalEscalated
    | ApprovalDecided
    | ApprovalExpired
    | TaskSucceeded
    | TaskFailed
    | RetryDue
    | CancelRequested
    | TaskCancelled
    | DeadlineReached,
    Field(discriminator="kind"),
]


# ========================================================================================= effects (02 §10.4)


class PreflightTask(ContractModel):
    kind: Literal["preflight_task"] = "preflight_task"
    task_id: str


class RequestApproval(ContractModel):
    kind: Literal["request_approval"] = "request_approval"
    task_id: str
    approval_spec: ApprovalSpec


class ExecuteTask(ContractModel):
    kind: Literal["execute_task"] = "execute_task"
    task_id: str
    attempt: int
    idempotency_key: str


class ScheduleRetry(ContractModel):
    kind: Literal["schedule_retry"] = "schedule_retry"
    task_id: str
    delay_ms: float


class CancelTask(ContractModel):
    kind: Literal["cancel_task"] = "cancel_task"
    task_id: str


class PersistState(ContractModel):
    kind: Literal["persist_state"] = "persist_state"


class CompleteWorkflow(ContractModel):
    kind: Literal["complete_workflow"] = "complete_workflow"
    status: WorkflowStatus
    error: ErrorInfo | None = None


Effect = Annotated[
    PreflightTask
    | RequestApproval
    | ExecuteTask
    | ScheduleRetry
    | CancelTask
    | PersistState
    | CompleteWorkflow,
    Field(discriminator="kind"),
]


class IllegalTransition(Exception):
    """A (status, event) pair that is not a row of 02 §10.2 or §10.3: a bug in whoever fed the event.

    The message names the statuses and the event's kind, never a value."""

    def __init__(self, status: str, event: str, *, task_id: str | None = None, why: str = "") -> None:
        where = f"task {task_id} in {status}" if task_id is not None else f"workflow in {status}"
        super().__init__(f"{event} is not a transition of a {where}" + (f": {why}" if why else ""))
        self.status = status
        self.event = event
        self.task_id = task_id
