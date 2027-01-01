"""`InlineEngine` (05 §6.3): the core's effects performed in the API process, over a `TaskGroup`.

The loop is 05 §6.3's: apply an event, perform its effects, wait for the next event. It makes no scheduling
decision of its own — what runs, what is retried, what is cancelled is the core's — and it only ever feeds the
core an event that answers an effect it performed, or a stop:

- `PersistState` → `WorkflowRepository.save`, awaited before the step's other effects run (the state is on
  record before anything acts on it) and shielded: a save that started is never lost to a cancellation.
- `PreflightTask` / `ExecuteTask` → a child task running `TaskRunner.preflight` / `.execute`.
- `ScheduleRetry` → a child task that waits on the injected `Sleeper`, then answers `RetryDue`.
- `CancelTask` → the execution's child task is cancelled; `TaskCancelled` is reported from its done callback,
  so a task cancelled before its first instruction is acknowledged too.
- `RequestApproval` → `EngineMismatch`, a defect (below).
- `CompleteWorkflow` → the loop ends, the leftover children (a retry's wait) are cancelled, and the request is
  finished by the injected `RequestFinalizer`, shielded.

**Stops.** `_next_event` gives the core `DeadlineReached` once the state's `deadline_at` has passed (the
core's value, which an approval's lifetime may move, 02 §10.3) and `CancelRequested` once
`workflow_runs.cancel_requested_at` is set — it reads that column at least every `cancel_poll_seconds`
(default 1 s), so a cancel reaches the run on whichever replica runs it, and the HTTP call that started the
run has no part in it (05 §2.2 step 9): a client that disconnects cancels nothing.

**What escapes.** Nothing a task does: `TaskRunner` turns every failure into an event, and each child wraps it
once more — an exception the runner let through (a defect) becomes that task's `internal.error`, or
`tool.outcome_unknown` for a side-effecting execution (05 §6.8); its siblings go on, and the core decides
what the failure means for the run (a non-optional task's failure fails it once nothing is running). A child
never raises into the group, so no sibling is cancelled by another's defect. A defect of the loop itself —
the core refusing an event, a save that cannot be written — ends the run at once the way the janitor would
end it (`failed`, `internal.error`, unfinished tasks `cancelled`, 05 §14) and finishes its request; if even
that cannot be written, the janitor does it after the request's `run_deadline_at`. The log line names the
exception inside the task group's `ExceptionGroup`, not the group.

**A cancellation nobody asked for** — a library that leaks a `CancelledError`, a timeout scope — is a failed
attempt, decided where the child ends: a `CancelledError` out of an execution the engine did not cancel (the
task is not in `stopping`, and `asyncio.current_task().cancelling()` is 0, so neither the engine nor the
process stopping asked) becomes `TaskFailed` — `tool.outcome_unknown` for a side-effecting task, whose call
may have happened, `internal.error` otherwise — and one out of a preflight `PreflightFailed(internal.error)`.
The ordinary rows decide what follows. A real cancel still propagates.

**Nothing waits for ever.** `CancelTask` for a task whose execution has already ended is answered at once with
`TaskCancelled` (the execution's own event, queued before it, decides; this one is then late). And the loop
holds an invariant: it never waits on an empty queue while nothing is in flight — no preflight, no execution,
no retry timer — because no event could then come but a stop. Reaching that state with a run that is not
terminal is a defect: the run is closed through the lost-run path (`internal.error`, reason `stalled`) and
its request finished.

**One writer** (02 §10.6). Every save carries the state's count, and the repository writes it only when it is
above the stored one. A save refused as stale (`StaleWrite`) means another writer owns the run — a second
engine, or the janitor that closed it: this engine stops at once, cancels its children, writes nothing more,
closes nothing and finishes nothing, and logs `workflow.stale_writer` with the two counts.

**An obligation it cannot wait for.** A plan the report says needs approval is never given to this engine
(05 §6.5). An obligation the report could not predict — one that depends on a bound argument, a `$ctx` default
or taint (02 §9.3 check 5) — is refused by the engine's runner, built with `waits_for_people=False`: the
preflight is `PreflightFailed(workflow.durable_engine_unavailable, details.needs)`, no approval record is
created and nothing unapproved runs; the core's ordinary rows decide the rest — a required task fails the run
and the request ends `failed` with that code, an optional one fails alone (02 §10.6). The core therefore never
enters `waiting_approval` in an inline run, and a `RequestApproval` reaching this engine is a defect
(`EngineMismatch`), ended like any other defect of the loop. WP-5.3 replaces the runner's refusal with a
hand-over to the durable engine.
"""

import asyncio
import functools
import random
from collections.abc import Callable, Coroutine
from contextlib import AbstractAsyncContextManager, nullcontext
from typing import Any, Final, Literal, TypeVar

import structlog

from aep.common.budget import budget_scope, current_budget
from aep.common.clock import Clock
from aep.common.errors import PlatformError
from aep.common.plan import Plan, PlanTask
from aep.common.request_models import WorkflowView
from aep.common.types import ExecutionBudget, RequestContext, UsageSummary
from aep.orchestration import core
from aep.orchestration.ports import EngineMismatch, RequestFinalizer, RunSpec, WorkflowHandle
from aep.orchestration.retry import AsyncioSleeper, Sleeper
from aep.orchestration.state import (
    CancelRequested,
    CancelTask,
    DeadlineReached,
    Event,
    ExecuteTask,
    ExecutionState,
    PersistState,
    PlanValidated,
    PreflightFailed,
    PreflightTask,
    RequestApproval,
    RetryDue,
    ScheduleRetry,
    TaskCancelled,
    TaskFailed,
    WorkflowStarted,
)
from aep.orchestration.tasks import RunFacts, TaskRunner
from aep.orchestration.views import snapshot_of, view_of
from aep.registry.snapshot import CurrentSnapshot
from aep.storage.repositories.workflows import StaleWrite, WorkflowRepository

__all__ = ["InlineEngine"]

_log = structlog.get_logger(__name__)
T = TypeVar("T")

CANCEL_POLL_SECONDS: Final = 1.0


class _Run:
    """The live parts of one run: its queue, its children, and which executions were asked to stop."""

    def __init__(self, plan: Plan, spec: RunSpec, ctx: RequestContext) -> None:
        self.plan = plan
        self.spec = spec
        self.ctx = ctx
        self.tasks: dict[str, PlanTask] = {t.task_id: t for t in plan.tasks}
        self.facts = RunFacts(
            workflow_id=spec.workflow_id,
            tenant_id=spec.tenant_id,
            source=spec.source,
            message=spec.message,
            part_messages=spec.part_messages,
        )
        self.queue: asyncio.Queue[Event] = asyncio.Queue()
        self.executions: dict[str, asyncio.Task[None]] = {}
        self.stopping: set[str] = set()
        self.children: set[asyncio.Task[None]] = set()
        # Tasks whose current execution has entered the invoker: a write cancelled after that may have
        # happened (`TaskCancelled.call_started`, 02 §10.2).
        self.calls_started: set[str] = set()
        self.next_poll = 0.0
        self.state: ExecutionState | None = None  # the state as the last step left it


class InlineEngine:
    name: Literal["inline"] = "inline"

    def __init__(
        self,
        runner: TaskRunner,
        workflows: WorkflowRepository,
        registry: CurrentSnapshot,
        clock: Clock,
        background: asyncio.TaskGroup,
        *,
        finalizer: RequestFinalizer | None = None,
        sleeper: Sleeper | None = None,
        rng: random.Random | None = None,
        cancel_poll_seconds: float = CANCEL_POLL_SECONDS,
    ) -> None:
        self._runner = runner
        self._workflows = workflows
        self._registry = registry
        self._clock = clock
        self._background = background
        self._finalizer = finalizer
        self._sleeper = sleeper or AsyncioSleeper()
        self._rng = rng or random.Random()
        self._poll = cancel_poll_seconds
        self._endings: set[asyncio.Task[Any]] = set()

    def attach_finalizer(self, finalizer: RequestFinalizer) -> None:
        """The composition root builds the finalizer after the engine (it reads what the engine wrote)."""
        self._finalizer = finalizer

    # ----------------------------------------------------------------------------------------- the port

    async def start(self, plan: Plan, ctx: RequestContext, *, run: RunSpec) -> WorkflowHandle:
        """Start the run in the application's task group and return at once: the run is not tied to the
        caller (05 §2.2 step 9). The rows exist already (`ExecutionService.start` wrote them)."""
        done = asyncio.Event()
        self._background.create_task(self._guarded(plan, ctx, run, done))
        return WorkflowHandle(workflow_id=run.workflow_id, engine="inline", done=done)

    async def cancel(self, workflow_id: str, reason: str, *, tenant_id: str) -> None:
        """Through the column, as the endpoint does: whichever replica runs the run reads it."""
        await self._workflows.request_cancel(tenant_id, workflow_id, self._clock.now())

    async def signal_approval(self, workflow_id: str, task_id: str, decision: str, *, tenant_id: str) -> None:
        # An inline run never waits for an approval (its runner refuses the obligation); nothing to signal.
        raise PlatformError("conflict.state", details={"reason": "inline_run_has_no_approval"})

    async def describe(self, workflow_id: str, *, tenant_id: str) -> WorkflowView | None:
        stored = await self._workflows.view(workflow_id, tenant_id)
        if stored is None:
            return None
        snapshot = await self._registry.current()
        return view_of(stored, snapshot)

    # ------------------------------------------------------------------------------------------ the run

    async def _guarded(self, plan: Plan, ctx: RequestContext, spec: RunSpec, done: asyncio.Event) -> None:
        """The run as a task of the application's group. It never raises — an exception there would cancel
        every other run and request in the group. A cancellation (the process stopping) leaves the rows to
        the janitor (05 §14)."""
        try:
            try:
                if await self._run(_Run(plan, spec, ctx)) is None:
                    return  # stale: another writer owns the run, and ends it
            except Exception as exc:
                defect = _innermost(exc)
                _log.error(
                    "workflow.engine_failed", workflow_id=spec.workflow_id, error=type(defect).__name__
                )
                reason = "stalled" if isinstance(defect, _Stalled) else "engine_failed"
                await self._shielded(self._close_lost(spec, reason))
            if self._finalizer is not None:
                await self._shielded(self._finalizer.finalize(spec.workflow_id, spec.tenant_id))
        except Exception as exc:
            # Even the ending could not be written: the rows stay as they are until the janitor finds the
            # request past its `run_deadline_at`.
            _log.error("workflow.ending_failed", workflow_id=spec.workflow_id, error=type(exc).__name__)
        finally:
            done.set()

    async def _close_lost(self, spec: RunSpec, reason: str) -> None:
        error = PlatformError("internal.error", details={"reason": reason}).to_error_info()
        await self._workflows.close_run(spec.tenant_id, spec.workflow_id, error)

    def _budget(self, budget: ExecutionBudget) -> AbstractAsyncContextManager[object]:
        """The request's budget when the run was started inside it (the planned path); otherwise the run's
        own, so that every call the run makes is counted and capped (02 §10.4)."""
        try:
            current_budget()
        except RuntimeError:
            return budget_scope(budget)
        return nullcontext()

    async def _run(self, run: _Run) -> ExecutionState | None:
        """The loop; None when a save was refused as stale and the run belongs to another writer."""
        spec = run.spec
        state = core.initial_state(
            run.plan,
            workflow_id=spec.workflow_id,
            budget=spec.budget,
            deadline_at=spec.deadline_at,
            task_meta=spec.task_meta,
            taint=spec.taint,
            counters=spec.usage,
        )
        async with self._budget(spec.budget):
            async with asyncio.TaskGroup() as group:
                try:
                    state = await self._step(group, run, state, WorkflowStarted())
                    # The plan was validated before the run was created (ExecutionService.start).
                    state = await self._step(group, run, state, PlanValidated(ok=True))
                    while not state.terminal:
                        event = await self._next_event(run, state)
                        state = await self._step(group, run, state, event)
                except StaleWrite as stale:
                    # Caught inside the group, so the children are cancelled (below) and nothing escapes.
                    _log.warning(
                        "workflow.stale_writer",
                        workflow_id=spec.workflow_id,
                        seq=stale.offered,
                        stored_seq=stale.stored,
                    )
                    return None
                finally:
                    for child in list(run.children):
                        child.cancel()
        return state

    async def _step(
        self, group: asyncio.TaskGroup, run: _Run, state: ExecutionState, event: Event
    ) -> ExecutionState:
        """Apply one event and perform its effects in order. A `RequestApproval` is a defect: raised as
        `EngineMismatch`, it ends the run as `_guarded` ends any defect of the loop."""
        state, effects = core.apply(state, event, self._clock.now())
        run.state = state
        for effect in effects:
            match effect:
                case PersistState():
                    await self._shielded(
                        self._workflows.save(snapshot_of(state), tenant_id=run.spec.tenant_id)
                    )
                case PreflightTask():
                    self._spawn(group, run, self._preflight(run, effect.task_id, state))
                case ExecuteTask():
                    run.calls_started.discard(effect.task_id)
                    child = self._spawn(
                        group,
                        run,
                        self._execute(run, effect.task_id, state),
                        on_done=functools.partial(self._execution_ended, run, effect.task_id),
                    )
                    run.executions[effect.task_id] = child
                case ScheduleRetry():
                    self._spawn(group, run, self._retry_after(run, effect.task_id, effect.delay_ms))
                case CancelTask():
                    run.stopping.add(effect.task_id)
                    running = run.executions.get(effect.task_id)
                    if running is not None:
                        running.cancel()
                    else:
                        # Its execution has ended and its event is queued ahead of this answer, which is then
                        # late. Without it nothing would ever answer the core (02 §10.2).
                        run.queue.put_nowait(TaskCancelled(task_id=effect.task_id))
                case RequestApproval():
                    raise EngineMismatch(run.spec.workflow_id)
                case _:
                    pass  # CompleteWorkflow: the loop sees the terminal state
        return state

    def _spawn(
        self,
        group: asyncio.TaskGroup,
        run: _Run,
        work: Coroutine[Any, Any, None],
        *,
        on_done: Callable[[asyncio.Task[None]], None] | None = None,
    ) -> asyncio.Task[None]:
        child = group.create_task(work)
        run.children.add(child)
        if on_done is not None:
            # Before the discard: a child's answer is on the queue before the child leaves `children`, so the
            # loop's "nothing in flight and nothing queued" is never seen between the two.
            child.add_done_callback(on_done)
        child.add_done_callback(run.children.discard)
        return child

    def _execution_ended(self, run: _Run, task_id: str, done: asyncio.Task[None]) -> None:
        run.executions.pop(task_id, None)
        if done.cancelled() and task_id in run.stopping:
            started = task_id in run.calls_started
            run.queue.put_nowait(TaskCancelled(task_id=task_id, call_started=started))

    async def _next_event(self, run: _Run, state: ExecutionState) -> Event:
        loop = asyncio.get_running_loop()
        while True:
            now = self._clock.now()
            if not state.cancel_requested:
                if now >= state.deadline_at:
                    return DeadlineReached()
                if loop.time() >= run.next_poll:
                    run.next_poll = loop.time() + self._poll
                    if await self._workflows.cancel_requested(run.spec.tenant_id, run.spec.workflow_id):
                        return CancelRequested()
            if not run.queue.empty():
                return run.queue.get_nowait()
            if not run.children:
                # The invariant: nothing queued and nothing in flight, so no answer can come; only a stop
                # could. A run left so is a defect, closed as lost rather than held until its deadline.
                raise _Stalled(run.spec.workflow_id)
            if state.cancel_requested:
                timeout = self._poll  # stopping: only the running tasks' acknowledgements are awaited
            else:
                left = (state.deadline_at - now).total_seconds()
                timeout = max(0.001, min(run.next_poll - loop.time(), left))
            try:
                async with asyncio.timeout(timeout):
                    return await run.queue.get()
            except TimeoutError:
                continue

    # -------------------------------------------------------------------------------------- the children

    async def _preflight(self, run: _Run, task_id: str, state: ExecutionState) -> None:
        try:
            event = await self._runner.preflight(run.tasks[task_id], state, run.ctx, run=run.facts)
        except asyncio.CancelledError:
            if _asked_to_stop():
                raise
            # A cancellation nobody asked for: a failed preflight, not a silence.
            _log.error("task.preflight_cancelled", workflow_id=run.spec.workflow_id, task_id=task_id)
            error = PlatformError("internal.error", details={"reason": "spurious_cancel"}).to_error_info()
            event = PreflightFailed(task_id=task_id, error=error)
        except BaseException as exc:  # the runner answers every failure; this is a defect of its own
            _log.error(
                "task.preflight_defect",
                workflow_id=run.spec.workflow_id,
                task_id=task_id,
                error=type(exc).__name__,
            )
            error = PlatformError("internal.error", details={"reason": "preflight_defect"}).to_error_info()
            event = PreflightFailed(task_id=task_id, error=error)
        run.queue.put_nowait(event)

    async def _execute(self, run: _Run, task_id: str, state: ExecutionState) -> None:
        try:
            event = await self._runner.execute(
                run.tasks[task_id],
                state,
                run.ctx,
                run=run.facts,
                on_call=functools.partial(run.calls_started.add, task_id),
            )
        except asyncio.CancelledError:
            if task_id in run.stopping or _asked_to_stop():
                raise  # reported as `TaskCancelled` by the done callback when the core asked for it
            # A cancellation nobody asked for is a failed attempt; a write's call may have happened.
            _log.error("task.execute_cancelled", workflow_id=run.spec.workflow_id, task_id=task_id)
            side_effect = state.tasks[task_id].meta.side_effect
            code = "tool.outcome_unknown" if side_effect else "internal.error"
            event = TaskFailed(
                task_id=task_id,
                error=PlatformError(code, details={"reason": "spurious_cancel"}).to_error_info(),
                jitter_u=self._rng.random(),
                usage=UsageSummary(tool_calls=1 if task_id in run.calls_started else 0),
            )
        except BaseException as exc:
            _log.error(
                "task.execute_defect",
                workflow_id=run.spec.workflow_id,
                task_id=task_id,
                error=type(exc).__name__,
            )
            side_effect = state.tasks[task_id].meta.side_effect
            code = "tool.outcome_unknown" if side_effect else "internal.error"
            error = PlatformError(code, details={"reason": "execute_defect"}).to_error_info()
            event = TaskFailed(
                task_id=task_id,
                error=error,
                jitter_u=self._rng.random(),
                usage=UsageSummary(tool_calls=1 if side_effect else 0),
            )
        run.queue.put_nowait(event)

    async def _retry_after(self, run: _Run, task_id: str, delay_ms: float) -> None:
        await self._sleeper.sleep(delay_ms)
        run.queue.put_nowait(RetryDue(task_id=task_id))

    # --------------------------------------------------------------------------------------- shielding

    async def _shielded(self, ending: Coroutine[Any, Any, T]) -> T:
        """Run a write that must not be lost in a task this engine holds, awaited under `asyncio.shield`: a
        cancelled caller gets its cancellation at once and the write completes on its own (as the gateway
        ends a row, WP-3.2)."""
        task = asyncio.get_running_loop().create_task(ending)
        self._endings.add(task)
        task.add_done_callback(self._ended)
        return await asyncio.shield(task)

    def _ended(self, task: asyncio.Task[Any]) -> None:
        self._endings.discard(task)
        if task.cancelled():
            return
        failure = task.exception()
        if failure is not None and not isinstance(
            failure, StaleWrite
        ):  # a stale save is the loop's to report
            _log.error("workflow.write_failed", error=type(failure).__name__)


class _Stalled(RuntimeError):
    """The loop's invariant broken: a run that is not terminal, with nothing queued and nothing in flight."""


def _asked_to_stop() -> bool:
    """Whether the current task was cancelled by someone — the engine, or the process stopping — rather than
    by a `CancelledError` a library raised on its own (`Task.cancelling()` counts the requests)."""
    current = asyncio.current_task()
    return current is not None and current.cancelling() > 0


def _innermost(exc: BaseException) -> BaseException:
    """The exception a task group wrapped: its first leaf, for the log line of a defect."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc
