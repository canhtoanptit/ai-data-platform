"""The orchestration core (02 §10, 05 §6.1): plan in, events in, effects out.

No I/O, no clock, no randomness, no id generator: `now` and `jitter_u` arrive as arguments, conditions are
evaluated by the engine and reported as events, and an output is never read. Both engines drive this module
and nothing else decides what runs next (ADR-002). It imports only the standard library, `pydantic` and
`aep.common` (05 §1, contract 3), which `tests/unit/test_core_purity.py` checks.

`apply` is total: every (status, event) pair is a row of 02 §10.2 / §10.3, a late event for a task or a
workflow that is already terminal (ignored, no effects), or `IllegalTransition`. After every event the
scheduling rule of 05 §6.1 runs and the workflow's status is recomputed. Every `apply` to a run that is not
terminal adds one to `ExecutionState.seq` — a late event for a terminal task included, which changes nothing
else and asks for no write — so the state carries the fence of 02 §10.6: the run's row is written only by a
snapshot whose count is above the stored one.

Where the tables leave the implementation room, this module reads them so (each is in the work package's
report):

- **An attempt.** `ready | preflight passed | running` adds one to `attempt` for an ordinary attempt only —
  a task's first, or one after `retry_scheduled` for a retry. A poll iteration and a reconcile look-up
  "do not consume a retry attempt" (02 §10.2), so `TaskState.next_pass` says which kind of pass comes next.
- **An unanswered write.** Once an attempt has ended `tool.outcome_unknown`, the task's error stays
  `tool.outcome_unknown` until an attempt settles it (`TaskState.unanswered`): one that succeeds, or whose
  failure answers for the action itself (`TaskFailed.settles_unknown`). Any other failure still follows the
  retry rows, but whenever the task ends `failed` — attempts spent, a refused preflight, a refusal before the
  call, the budget at release, an approval rejected or expired — its error is that `tool.outcome_unknown`,
  with the code of what ended it in `details.blocked_by` (02 §10.2, §10.5 rule 3, §11.7: "a refusal to look
  again does not turn 'may have happened' into 'failed'").
- **A dependency on an optional task** is satisfied once that task has ended — `succeeded`, `failed` or
  `skipped`: nothing may read its output (02 §9.3 check 9), so the dependent only wanted the order (02 §10.2).
- **The budget.** A counter "passes its limit" for a release once another call would pass it: the counts at
  their maximum, the tokens or the cost reached — what `BudgetTracker` refuses before a call. The task that
  would have been released fails with `budget.exhausted` as a refused preflight.
- **After the outcome is decided** — a non-optional task has failed, or the run is stopping — nothing further
  is released: the workflow fails once nothing is running or waiting to retry (02 §10.3); a task started then
  would only spend budget, or — in an authored workflow — write more for a compensation to undo. A preflight
  already in flight that then passes, or then needs an approval, ends the task `cancelled`: no `ExecuteTask`,
  no `RequestApproval` (02 §10.2). One that comes back skipped or failed keeps its own row. The tasks the run
  will never run are cancelled when it fails (the cancel row), so every task of a terminal workflow is
  terminal.
- **A skip after an attempt.** A `when` is decided on a task's first pass: `PreflightSkipped` for a task that
  has made an attempt is a refused preflight with `internal.error` (02 §10.2), so an unanswered write stays
  `tool.outcome_unknown`.
- **A look-up that could not look.** In a reconcile pass (`TaskState.looking_up`), a failure that does not
  settle the question and is not a refusal before the call schedules the next look-up while any remain,
  whatever its code; the last one spent ends the task `tool.outcome_unknown` (02 §10.5 rule 2).
- **Approvals.** `ApprovalCreated` records the approval id, `ApprovalEscalated` nothing but a later expiry;
  both move `deadline_at` to the approval's `expires_at` plus an hour when that is later (02 §10.3) — the
  core is the one place a run's deadline is decided. Neither changes a status. "An approval was decided"
  (02 §10.3) covers a rejection and an expiry as well as an approval: the workflow returns to `running` and
  the running rows apply.
- **Cancellation** is acknowledged by `TaskCancelled`, which is legal only for a `running` task of a workflow
  that is stopping; non-running tasks are cancelled at once. A side-effecting task cancelled with its call
  started (`TaskCancelled.call_started`) ends with `tool.outcome_unknown`, `details.reason = "cancelled"`; a
  task cancelled while it waited to repeat or look up an unanswered write keeps that error. A run that ends
  `failed`, `cancelled` or `expired` with any task whose error is `tool.outcome_unknown` keeps its own error
  code and lists those tasks, in plan order, in `details.outcome_unknown_tasks` (02 §10.2, last row).

Not implemented: the rows `running | user input required | waiting_input` and `waiting_input | input provided
| running`, which 02 §10.3 reserves (no event produces them; a request waits for input before any run
exists). A `waiting_input` state can still be cancelled or expired.
"""

from collections.abc import Mapping
from datetime import datetime, timedelta

from aep.common.errors import ERROR_CATALOGUE, ErrorInfo, PlatformError
from aep.common.plan import Plan
from aep.common.retry import delay_ms, should_retry
from aep.common.types import ExecutionBudget, JsonValue, Taint, UsageSummary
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
    IllegalTransition,
    PersistState,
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
    TaskState,
    TaskStatus,
    TaskSucceeded,
    WorkflowStarted,
    WorkflowStatus,
)

__all__ = ["apply", "budget_exhausted", "initial_state"]

OUTCOME_UNKNOWN = "tool.outcome_unknown"
_BLOCKING_DEPENDENCY: frozenset[str] = frozenset({"failed", "cancelled", "skipped"})
_SUCCEEDED: frozenset[str] = frozenset({"succeeded"})
# How an optional dependency may have ended for its dependent to run (`cancelled` only happens while the run
# stops, and then the dependent is cancelled too).
_ENDED: frozenset[str] = frozenset({"succeeded", "failed", "skipped"})
APPROVAL_MARGIN = timedelta(hours=1)
_ACTIVE: frozenset[str] = frozenset({"running", "retry_scheduled"})
_RUNNABLE: frozenset[str] = frozenset({"ready", "running", "retry_scheduled"})
# Effects that name a task and mean nothing once that task is terminal (a stop in the same step).
_TASK_EFFECTS = (PreflightTask, ExecuteTask, ScheduleRetry, RequestApproval)


def initial_state(
    plan: Plan,
    *,
    workflow_id: str,
    budget: ExecutionBudget,
    deadline_at: datetime,
    task_meta: Mapping[str, TaskMeta],
    taint: Taint | None = None,
    counters: UsageSummary | None = None,
) -> ExecutionState:
    """The state of a run before `WorkflowStarted`: every task `pending`, in plan order. `counters` is what
    the request spent before the run (a planner's model calls), which the run's budget checks include.

    The plan is the normalised one (02 §9.3 "The stored plan"): tasks in topological order, so a dependency
    always names a task before it. Anything else — a task without its `TaskMeta`, an unknown or later
    dependency, a repeated id — is a programming error (`ValueError`), never a run.
    """
    seen: set[str] = set()
    tasks: dict[str, TaskState] = {}
    for task in plan.tasks:
        if task.task_id in seen:
            raise ValueError("a task id appears twice in the plan")
        if task.task_id not in task_meta:
            raise ValueError("every task needs its TaskMeta")
        for dependency in task.depends_on:
            if dependency not in seen:
                raise ValueError("a dependency must name an earlier task (the plan is not normalised)")
        seen.add(task.task_id)
        tasks[task.task_id] = TaskState(
            task_id=task.task_id,
            depends_on=tuple(task.depends_on),
            optional=task.optional,
            poll=task.poll,
            meta=task_meta[task.task_id],
        )
    return ExecutionState(
        workflow_id=workflow_id,
        tasks=tasks,
        budget=budget,
        deadline_at=deadline_at,
        taint=taint or Taint(),
        counters=counters or UsageSummary(),
    )


def budget_exhausted(counters: UsageSummary, budget: ExecutionBudget) -> str | None:
    """The limit another call would pass, or None (02 §10.4; `BudgetTracker`'s rule before a call)."""
    if counters.tool_calls >= budget.max_tool_calls:
        return "max_tool_calls"
    if counters.model_calls >= budget.max_model_calls:
        return "max_model_calls"
    if counters.input_tokens + counters.output_tokens >= budget.max_tokens:
        return "max_tokens"
    if counters.cost_usd >= budget.max_cost_usd:
        return "max_cost_usd"
    return None


def apply(state: ExecutionState, event: Event, now: datetime) -> tuple[ExecutionState, list[Effect]]:
    """The next state and the effects the engine must perform, in order: `PersistState` first (the engine
    records the state before it acts on it), the task effects in plan order, `CompleteWorkflow` last."""
    if state.terminal:
        return state, []  # a late event for a terminal workflow: ignored, and the run's count is final
    counted = state.model_copy(update={"seq": state.seq + 1})
    work = _Work(counted)
    if not work.handle(event, now):
        return counted, []  # a late event for a terminal task: counted, nothing else changes or is written
    work.settle()
    new = work.build()
    effects: list[Effect] = [
        e for e in work.effects if not (isinstance(e, _TASK_EFFECTS) and new.tasks[e.task_id].terminal)
    ]
    if new != counted:
        effects.insert(0, PersistState())
    if new.terminal:
        effects.append(CompleteWorkflow(status=new.status, error=new.error))
    return new, effects


# ================================================================================================= internals


def _error(code: str, **details: JsonValue) -> ErrorInfo:
    return PlatformError(code, details=dict(details)).to_error_info()


def _add(total: UsageSummary, delta: UsageSummary) -> UsageSummary:
    """Each attempt's usage added to the run's counters (the latency of an attempt is not a count)."""
    return UsageSummary(
        model_calls=total.model_calls + delta.model_calls,
        tool_calls=total.tool_calls + delta.tool_calls,
        input_tokens=total.input_tokens + delta.input_tokens,
        output_tokens=total.output_tokens + delta.output_tokens,
        cached_tokens=total.cached_tokens + delta.cached_tokens,
        cost_usd=total.cost_usd + delta.cost_usd,
        latency_ms=total.latency_ms,
    )


def _blocked_by(refusal: ErrorInfo) -> str:
    """What refused a look again (02 §10.2: `subject.locked`, `budget.exhausted`, `approval.expired`, …): the
    refusal's code, or — for a policy denial, which is always `policy.denied` — the reason it carries, such as
    the platform's own `subject.locked`, `tenant.suspended` or `authz.expired` (02 §12.4)."""
    reason = refusal.details.get("reason")
    if refusal.code == "policy.denied" and isinstance(reason, str) and reason:
        return reason
    return refusal.code


def _unknown_after(unanswered: ErrorInfo | None, last: ErrorInfo) -> ErrorInfo:
    """`last`, unless an unanswered write is behind it: then that write's `tool.outcome_unknown`, with the
    code (or the policy reason) of what came after it in `details.blocked_by`."""
    if unanswered is None or last.code == OUTCOME_UNKNOWN:
        return last
    details = {**unanswered.details, "blocked_by": _blocked_by(last)}
    return unanswered.model_copy(update={"details": details})


def _tainted(taint: Taint, sources: tuple[str, ...]) -> Taint:
    """Taint only ever turns on within a run; nothing clears it (02 §3.7)."""
    return Taint(
        untrusted_content=True,
        sources=list(dict.fromkeys([*taint.sources, *sources])),
        contained=list(taint.contained),
    )


class _Work:
    """One application of `apply`: a working copy of the state that is built into a new `ExecutionState` at
    the end. The input state is never changed."""

    def __init__(self, state: ExecutionState) -> None:
        self.state = state
        self.status: WorkflowStatus = state.status
        self.tasks: dict[str, TaskState] = dict(state.tasks)
        self.in_preflight: list[str] = list(state.in_preflight)
        self.counters = state.counters
        self.taint = state.taint
        self.cancel_requested = state.cancel_requested
        self.stop_status = state.stop_status
        self.deadline_at = state.deadline_at
        self.completion_seq = state.completion_seq
        self.error = state.error
        self.effects: list[Effect] = []

    def build(self) -> ExecutionState:
        order = list(self.tasks)
        error = self.error
        if self.status in ("failed", "cancelled", "expired") and error is not None:
            # A run that ends with a write that may have happened says which (02 §10.2, last row): its error
            # keeps its code and lists them, in plan order. Reached once: a terminal run is not stepped again.
            unknown: list[JsonValue] = [
                t.task_id
                for t in self.tasks.values()
                if t.error is not None and t.error.code == OUTCOME_UNKNOWN
            ]
            if unknown:
                error = error.model_copy(
                    update={"details": {**error.details, "outcome_unknown_tasks": unknown}}
                )
        return self.state.model_copy(
            update={
                "status": self.status,
                "tasks": self.tasks,
                "in_preflight": tuple(t for t in order if t in self.in_preflight),
                "counters": self.counters,
                "taint": self.taint,
                "cancel_requested": self.cancel_requested,
                "stop_status": self.stop_status,
                "deadline_at": self.deadline_at,
                "completion_seq": self.completion_seq,
                "error": error,
            }
        )

    # ------------------------------------------------------------------------------------------- tasks

    def _set(self, task_id: str, **update: object) -> TaskState:
        task = self.tasks[task_id].model_copy(update=update)
        self.tasks[task_id] = task
        return task

    def _finish(self, task_id: str, status: TaskStatus, **update: object) -> None:
        """A task reaches a terminal status: it gets the next completion number (the order compensation
        reverses, 05 §6.6) and leaves the preflights in flight."""
        self.completion_seq += 1
        self._set(task_id, status=status, completed_seq=self.completion_seq, **update)
        if task_id in self.in_preflight:
            self.in_preflight.remove(task_id)

    def _cancel(self, task: TaskState) -> None:
        """A task that is not running ends `cancelled`. One waiting to repeat or look up an unanswered write
        keeps that `tool.outcome_unknown` as its error (02 §10.2, last row); another keeps its last error."""
        self._finish(task.task_id, "cancelled", error=task.unanswered or task.error)

    def _outcome_decided(self) -> bool:
        """A non-optional task has failed, or the run is stopping: nothing more is released (02 §10.2)."""
        return self.cancel_requested or self._nonoptional_failed()

    def _refused(self, task: TaskState, refusal: ErrorInfo) -> ErrorInfo:
        """The error a task ends with when `refusal` ends it. After an unanswered write no later attempt has
        settled, it keeps `tool.outcome_unknown`, with what ended it in `details.blocked_by` (02 §10.2)."""
        return _unknown_after(task.unanswered, refusal)

    def _task(self, event_name: str, task_id: str) -> TaskState | None:
        task = self.tasks.get(task_id)
        if task is None:
            raise IllegalTransition(self.status, event_name, task_id=task_id, why="no such task")
        if task.terminal:
            return None
        if self.status not in ("running", "waiting_approval"):
            raise IllegalTransition(self.status, event_name, task_id=task_id)
        return task

    def _expect(self, task: TaskState, event_name: str, *statuses: str) -> None:
        if task.status not in statuses:
            raise IllegalTransition(task.status, event_name, task_id=task.task_id)

    def _in_preflight(self, task: TaskState, event_name: str) -> None:
        self._expect(task, event_name, "ready")
        if task.task_id not in self.in_preflight:
            raise IllegalTransition(
                task.status, event_name, task_id=task.task_id, why="no preflight was asked"
            )

    # ------------------------------------------------------------------------------------------ events

    def handle(self, event: Event, now: datetime) -> bool:
        """Apply one event; False when it is a late event for a terminal task and must change nothing."""
        name = event.kind
        match event:
            case WorkflowStarted():
                if self.status != "created":
                    raise IllegalTransition(self.status, name)
                self.status = "validating"
            case PlanValidated():
                if self.status != "validating":
                    raise IllegalTransition(self.status, name)
                if event.ok:
                    self.status = "running"
                else:
                    self.status = "failed"
                    self.error = event.error or _error("plan.schema_invalid")
                    self._cancel_leftovers()
            case CancelRequested():
                if self.cancel_requested:
                    return False  # already stopping: the first stop decides how the run ends
                reason = event.reason if event.reason in ERROR_CATALOGUE else "workflow.cancelled"
                self._stop("cancelled", _error(reason))
            case DeadlineReached():
                if now < self.deadline_at:
                    raise IllegalTransition(self.status, name, why="the deadline has not passed")
                if self.cancel_requested:
                    return False
                self._stop("expired", _error("workflow.deadline_exceeded"))
            case _:
                return self._task_event(event, now)
        return True

    def _task_event(self, event: Event, now: datetime) -> bool:
        assert not isinstance(event, (WorkflowStarted, PlanValidated, CancelRequested, DeadlineReached))
        name = event.kind
        task = self._task(name, event.task_id)
        if task is None:
            return False
        match event:
            case PreflightPassed() if self._outcome_decided():
                # A preflight that was in flight when the outcome was decided: nothing is released (02 §10.2).
                self._in_preflight(task, name)
                self._cancel(task)
            case PreflightNeedsApproval() if self._outcome_decided():
                self._in_preflight(task, name)
                self._cancel(task)
            case PreflightPassed():
                self._in_preflight(task, name)
                ordinary = task.next_pass in (None, "retry")
                attempt = task.attempt + 1 if ordinary else task.attempt
                self._set(
                    task.task_id,
                    status="running",
                    attempt=attempt,
                    idempotency_key=event.idempotency_key,
                    first_started_at=task.first_started_at or now,
                    next_pass=None,
                    looking_up=task.next_pass == "reconcile",
                )
                self.in_preflight.remove(task.task_id)
                self.effects.append(
                    ExecuteTask(task_id=task.task_id, attempt=attempt, idempotency_key=event.idempotency_key)
                )
            case PreflightSkipped():
                self._in_preflight(task, name)
                if task.attempt >= 1:
                    # A `when` is decided on a task's first pass; a skip after an attempt is a refused
                    # preflight, so an unanswered write stays `tool.outcome_unknown` (02 §10.2, last row).
                    refusal = _error("internal.error", reason="skipped_after_attempt")
                    self._finish(task.task_id, "failed", error=self._refused(task, refusal))
                else:
                    self._finish(task.task_id, "skipped")
            case PreflightNeedsApproval():
                self._in_preflight(task, name)
                self._set(task.task_id, status="waiting_approval")
                self.in_preflight.remove(task.task_id)
                self.effects.append(RequestApproval(task_id=task.task_id, approval_spec=event.approval_spec))
            case PreflightFailed():
                self._in_preflight(task, name)
                self._finish(task.task_id, "failed", error=self._refused(task, event.error))
            case ApprovalCreated():
                self._expect(task, name, "waiting_approval")
                self._set(task.task_id, approval_id=event.approval_id)
                self._outlive(event.expires_at)
            case ApprovalEscalated():
                self._expect(task, name, "waiting_approval")
                self._outlive(event.expires_at)
            case ApprovalDecided():
                self._expect(task, name, "waiting_approval")
                if event.decision == "approved":
                    self._set(task.task_id, status="ready")
                else:
                    self._finish(
                        task.task_id, "failed", error=self._refused(task, _error("approval.rejected"))
                    )
                self._approval_settled()
            case ApprovalExpired():
                self._expect(task, name, "waiting_approval")
                self._finish(task.task_id, "failed", error=self._refused(task, _error("approval.expired")))
                self._approval_settled()
            case TaskSucceeded():
                self._expect(task, name, "running")
                self._succeeded(task, event, now)
            case TaskFailed():
                self._expect(task, name, "running")
                self._failed(task, event)
            case RetryDue():
                self._expect(task, name, "retry_scheduled")
                self._set(task.task_id, status="ready")
            case TaskCancelled():
                self._expect(task, name, "running")
                if not self.cancel_requested:
                    raise IllegalTransition(
                        task.status, name, task_id=task.task_id, why="no cancel was requested"
                    )
                if task.meta.side_effect and event.call_started:
                    # A cancelled write is not a write that did not happen (02 §10.2, last row).
                    self._finish(task.task_id, "cancelled", error=_error(OUTCOME_UNKNOWN, reason="cancelled"))
                else:
                    self._cancel(task)
        return True

    def _outlive(self, expires_at: datetime) -> None:
        """A run never expires under an approval it is waiting for: its deadline moves to an hour after the
        approval's `expires_at` when that is later (02 §10.3). Never earlier."""
        self.deadline_at = max(self.deadline_at, expires_at + APPROVAL_MARGIN)

    def _approval_settled(self) -> None:
        if self.status == "waiting_approval":
            self.status = "running"

    def _succeeded(self, task: TaskState, event: TaskSucceeded, now: datetime) -> None:
        self.counters = _add(self.counters, event.usage)
        # Any answered call settles an earlier unanswered one, a poll whose `until` is still false included.
        update: dict[str, object] = {"output_ref": event.output_ref, "unanswered": None}
        if event.tainted:
            self.taint = _tainted(self.taint, event.taint_sources)
            update["tainted"] = True
            update["taint_sources"] = tuple(dict.fromkeys([*task.taint_sources, *event.taint_sources]))
        if task.poll is None:
            if event.poll_satisfied is not None:
                raise IllegalTransition(
                    task.status, event.kind, task_id=task.task_id, why="the task has no poll"
                )
            self._finish(task.task_id, "succeeded", error=None, **update)
            return
        if event.poll_satisfied is None:
            raise IllegalTransition(
                task.status, event.kind, task_id=task.task_id, why="a poll needs its answer"
            )
        if event.poll_satisfied:
            self._finish(task.task_id, "succeeded", error=None, **update)
            return
        started = task.first_started_at or now
        interval = timedelta(seconds=task.poll.interval_seconds)
        if now + interval <= started + timedelta(seconds=task.poll.timeout_seconds):
            self._set(
                task.task_id,
                status="retry_scheduled",
                poll_iteration=task.poll_iteration + 1,
                next_pass="poll",
                **update,
            )
            self.effects.append(
                ScheduleRetry(task_id=task.task_id, delay_ms=float(task.poll.interval_seconds * 1000))
            )
        else:
            self._finish(
                task.task_id, "failed", error=_error("tool.timeout", reason="poll_timeout"), **update
            )

    def _failed(self, task: TaskState, event: TaskFailed) -> None:
        """02 §10.2's `running | failed` rows, and the rule for an unanswered write: once an attempt has ended
        `tool.outcome_unknown`, only an attempt that succeeds or answers for the action itself
        (`settles_unknown`) clears it. Any other failure still retries by the ordinary rows, but whenever the
        task ends `failed` its error is that `tool.outcome_unknown`, the last failure in `blocked_by`."""
        self.counters = _add(self.counters, event.usage)
        meta, error = task.meta, event.error
        unanswered = task.unanswered
        if error.code == OUTCOME_UNKNOWN:
            unanswered = error
        elif event.settles_unknown:
            unanswered = None
        lookups_left = task.reconcile_attempts < len(meta.reconcile_delays_ms)
        if event.refused_before_call and task.unanswered is not None:
            self._finish(task.task_id, "failed", error=self._refused(task, error))
        elif task.looking_up and not event.settles_unknown:
            # A look-up that could not look settles nothing: the next one is scheduled while any remain,
            # whatever its code (02 §10.5 rule 2); the last one spent ends the task `tool.outcome_unknown`.
            if lookups_left:
                delay = meta.reconcile_delays_ms[task.reconcile_attempts]
                self._set(
                    task.task_id,
                    status="retry_scheduled",
                    reconcile_attempts=task.reconcile_attempts + 1,
                    next_pass="reconcile",
                    error=error,
                    unanswered=unanswered,
                )
                self.effects.append(ScheduleRetry(task_id=task.task_id, delay_ms=float(delay)))
            else:
                self._finish(
                    task.task_id, "failed", error=_unknown_after(unanswered, error), unanswered=unanswered
                )
        elif error.code == OUTCOME_UNKNOWN and not meta.idempotent and lookups_left:
            delay = meta.reconcile_delays_ms[task.reconcile_attempts]
            self._set(
                task.task_id,
                status="retry_scheduled",
                reconcile_attempts=task.reconcile_attempts + 1,
                next_pass="reconcile",
                error=error,
                unanswered=unanswered,
            )
            self.effects.append(ScheduleRetry(task_id=task.task_id, delay_ms=float(delay)))
        elif should_retry(
            meta.retry, error, task.attempt, side_effect=meta.side_effect, idempotent=meta.idempotent
        ):
            self._set(
                task.task_id, status="retry_scheduled", next_pass="retry", error=error, unanswered=unanswered
            )
            self.effects.append(
                ScheduleRetry(
                    task_id=task.task_id, delay_ms=delay_ms(meta.retry, task.attempt, event.jitter_u)
                )
            )
        else:
            self._finish(
                task.task_id, "failed", error=_unknown_after(unanswered, error), unanswered=unanswered
            )

    def _stop(self, how: str, error: ErrorInfo) -> None:
        """A cancel or a deadline (02 §10.2 last row, §10.3): what is not running is cancelled at once, what
        is running is asked to stop and ends on its `TaskCancelled`."""
        self.cancel_requested = True
        self.stop_status = "cancelled" if how == "cancelled" else "expired"
        self.error = error
        for task_id, task in self.tasks.items():
            if task.status == "running":
                self.effects.append(CancelTask(task_id=task_id))

    def _cancel_leftovers(self) -> None:
        for task in list(self.tasks.values()):
            if not task.terminal and task.status != "running":
                self._cancel(task)

    # ---------------------------------------------------------------------------------------- settling

    def settle(self) -> None:
        """After every event: the stop's sweep, or the scheduling rule (05 §6.1) and the workflow's status."""
        if self.status in ("completed", "failed", "cancelled", "expired"):
            return
        if self.cancel_requested:
            self._cancel_leftovers()
            if not any(t.status == "running" for t in self.tasks.values()):
                assert self.stop_status is not None
                self.status = self.stop_status
            return
        if self.status not in ("running", "waiting_approval"):
            return
        self._schedule()
        self._recompute()

    def _nonoptional_failed(self) -> bool:
        return any(t.status == "failed" and not t.optional for t in self.tasks.values())

    def _schedule(self) -> None:
        changed = True
        while changed:
            changed = self._promote_pending()
            changed = self._release() or changed

    def _promote_pending(self) -> bool:
        changed = False
        for task_id, task in self.tasks.items():
            if task.status != "pending":
                continue
            dependencies = [self.tasks[d] for d in task.depends_on]
            if any(d.status in _BLOCKING_DEPENDENCY and not d.optional for d in dependencies):
                self._finish(task_id, "skipped")
                changed = True
            elif all(d.status in (_ENDED if d.optional else _SUCCEEDED) for d in dependencies):
                # A dependency on an optional task is an ordering: nothing may read its output (02 §9.3
                # check 9), so it is satisfied once that task has ended, however it ended (02 §10.2).
                self._set(task_id, status="ready")
                changed = True
        return changed

    def _release(self) -> bool:
        if self._nonoptional_failed():
            return False
        changed = False
        released = sum(1 for t in self.tasks.values() if t.status == "running") + len(self.in_preflight)
        for task_id, task in self.tasks.items():
            if task.status != "ready" or task_id in self.in_preflight:
                continue
            if released >= self.state.budget.max_parallel_tasks:
                break
            limit = budget_exhausted(self.counters, self.state.budget)
            if limit is not None:
                refusal = _error("budget.exhausted", limit=limit)
                self._finish(task_id, "failed", error=self._refused(task, refusal))
                changed = True
                if not task.optional:
                    break
                continue
            self.in_preflight.append(task_id)
            self.effects.append(PreflightTask(task_id=task_id))
            released += 1
            changed = True
        return changed

    def _recompute(self) -> None:
        tasks = self.tasks.values()
        if all(t.terminal for t in tasks) and not self._nonoptional_failed():
            self.status = "completed"
            self.error = None
        elif self._nonoptional_failed() and not any(t.status in _ACTIVE for t in tasks):
            self.status = "failed"
            self.error = self._failure()
            self._cancel_leftovers()
        elif not any(t.status in _RUNNABLE for t in tasks) and any(
            t.status == "waiting_approval" for t in tasks
        ):
            self.status = "waiting_approval"
        else:
            self.status = "running"

    def _failure(self) -> ErrorInfo:
        """The workflow's error: the first non-optional task to fail, with its id."""
        failed = [t for t in self.tasks.values() if t.status == "failed" and not t.optional]
        first = min(failed, key=lambda t: t.completed_seq or 0)
        assert first.error is not None
        return first.error.model_copy(update={"details": {**first.error.details, "task_id": first.task_id}})
