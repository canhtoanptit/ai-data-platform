"""`TaskRunner`: the engine-independent bodies of *preflight a task* and *execute a task* (WP-4.2), over the
capability invoker. Both engines call these and nothing else, so they cannot diverge; each answers with the
core's event and never raises for anything a task does.

**Preflight** — `preflight(task, state, ctx, run=)`:

1. A `when` condition is evaluated against the stored outputs; false → `PreflightSkipped`.
2. The call: the task's literal input and bindings, `scope_id` = the workflow id, the request's message (for a
   `part_<n>` task of a compound plan, its part's text). A polling task's call carries its `poll_iteration`:
   the idempotency key's task component is then `"<task_id>#<n>"`, so each poll is a fresh read and a retry of
   one poll is still deduplicated — and that is all `#<n>` is. The execution, the stored output and everything
   a binding or the plan result reads name the task's own id; the newest output wins (`OutputStore.for_task`).
3. The context's taint: the run's (`state.taint`) merged into the request's — except in a compound plan, whose
   parts are separate requests that share a message: a `part_<n>` task gets its own part's taint only, never
   a sibling's, whichever finished first (02 §10.4).
4. `defaults_at`: read once, at the task's first preflight, and stored on its row; every later preflight and
   the execution pass the stored instant, so `$ctx.today` and `$ctx.now` — and with them the idempotency key
   and an approved payload's hash — cannot drift (05 §7 step 2).
5. `invoker.preflight` → `PreflightPassed` (the input is recorded on the task row for display, redacted by the
   capability's `data.redactInputFields`, its tool's `redaction.inputFields` and the global patterns),
   `PreflightNeedsApproval` or `PreflightFailed`.

**A runner that cannot wait for a person** (`waits_for_people=False`, the inline engine's): an obligation —
a confirmation or an approval — is not asked for. The preflight is `PreflightFailed` with
`workflow.durable_engine_unavailable` and `details.needs` (`approval` when the spec names approvers,
`confirmation` when it needs only the requester's), so no record is created and nothing unapproved runs
(02 §10.6). The seam for WP-5.3: there such a run is handed over to the durable engine instead.

**Execute** — `execute(task, state, ctx, run=)`: `invoker.preflight` again — authorization is re-checked at
the moment of execution, and a refusal there is `TaskFailed(refused_before_call=True)`, as is an obligation
that appeared since (`approval.required`, 05 §6.7 step 5; the same `workflow.durable_engine_unavailable`
refusal as a preflight's from a runner that cannot wait) — then `invoker.invoke` with the key the core holds;
for a polling task `until` is evaluated on the output. A refusal the gateway raised before it inserted the
`running` row carries `details.stage = "pre_call"` (WP-3.2) and is reported `refused_before_call=True`;
nothing else is. A failure from the call itself whose code is an answer about the action —
`tool.business_rule`, `tool.entity_not_found`, `tool.input_invalid` — is reported `settles_unknown=True`:
after an unanswered write only such an answer, or a success, settles the task (02 §10.2).

**Nothing escapes.** A `PlatformError` is the task's error. Any other exception is a defect, logged by class:
a preflight's is `PreflightFailed(internal.error)`; an execution's is `TaskFailed(internal.error)` — or
`tool.outcome_unknown` for a side-effecting task, whose write may have happened (05 §6.8, 02 §11.7). Only a
cancellation leaves, so the engine can report `TaskCancelled`.
"""

import random
import re
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Final

import structlog
from pydantic import Field

from aep.common.approvals import ApprovalSpec
from aep.common.capabilities import CapabilityCall
from aep.common.capabilities import PreflightFailed as InvokerPreflightFailed
from aep.common.capabilities import PreflightNeedsApproval as InvokerNeedsApproval
from aep.common.capabilities import PreflightPassed as InvokerPreflightPassed
from aep.common.clock import Clock
from aep.common.errors import ErrorInfo, PlatformError
from aep.common.plan import PlanSource, PlanTask
from aep.common.ports import CapabilityCaller
from aep.common.redaction import redact
from aep.common.retry import NAMED_POLICIES
from aep.common.types import ContractModel, JsonValue, RequestContext, Taint, UsageSummary
from aep.orchestration.conditions import ConditionUnresolved, evaluate
from aep.orchestration.state import (
    Event,
    ExecutionState,
    PreflightFailed,
    PreflightNeedsApproval,
    PreflightPassed,
    PreflightSkipped,
    TaskFailed,
    TaskMeta,
    TaskSucceeded,
)
from aep.registry.snapshot import CurrentSnapshot, RegistrySnapshot
from aep.registry.views import CapabilityView, ToolView
from aep.storage.repositories.outputs import OutputStore
from aep.storage.repositories.workflows import WorkflowRepository

__all__ = ["RunFacts", "TaskRunner", "build_task_meta", "part_of", "taint_for", "tool_of"]

_log = structlog.get_logger(__name__)

_PART: Final = re.compile(r"^(part_[0-9]+)(?![0-9])")
_TOOL_REF: Final = re.compile(r"^(?P<tool>[A-Za-z0-9_.\-]+)@(?P<major>[0-9]+)$")
DEFAULT_TIMEOUT_SECONDS: Final = (
    30  # a capability that is not a tool (an agent, a retrieval) has no tool timeout
)
# The system of record's own verdict on the call: it answers for the action, so it settles an earlier
# unanswered write (02 §10.2). A refusal before the call (`pre_call`) answers nothing about the action.
SETTLING_CODES: Final = frozenset({"tool.business_rule", "tool.entity_not_found", "tool.input_invalid"})


class RunFacts(ContractModel):
    """What the tasks of one run read from its request, fixed for the run (05 §7 step 2)."""

    workflow_id: str
    tenant_id: str
    source: PlanSource
    message: str | None = None
    part_messages: dict[int, str] = Field(default_factory=dict)


def part_of(task_id: str) -> str:
    """The part a task of a compound plan answers: `part_<n>` for `part_<n>` and `part_<n>_…`; otherwise the
    task is a part of its own."""
    match = _PART.match(task_id)
    return match.group(1) if match else task_id


def _union(base: Taint, more: Taint) -> Taint:
    if not more.untrusted_content and not more.sources and not more.contained:
        return base
    return Taint(
        untrusted_content=base.untrusted_content or more.untrusted_content,
        sources=list(dict.fromkeys([*base.sources, *more.sources])),
        contained=list(dict.fromkeys([*base.contained, *more.contained])),
    )


def taint_for(task_id: str, state: ExecutionState, start: Taint, source: PlanSource) -> Taint:
    """The taint a task's call is made with (02 §10.4): the run's, over the request's starting taint — or, in
    a compound plan, the starting taint and what tasks of the same part produced, never a sibling part's."""
    if source != "compound":
        return _union(start, state.taint)
    part = part_of(task_id)
    sources: list[str] = []
    for other in state.tasks.values():
        if other.tainted and part_of(other.task_id) == part:
            sources.extend(other.taint_sources)
    if not sources:
        return start
    return _union(start, Taint(untrusted_content=True, sources=sources))


def tool_of(snapshot: RegistrySnapshot, capability: CapabilityView) -> ToolView | None:
    """The tool a `tool` capability runs (`toolRef` is `<tool id>@<major>`); None for any other type."""
    if capability.execution_type != "tool":
        return None
    match = _TOOL_REF.match(capability.tool_ref or "")
    if match is None:
        return None
    return snapshot.tool(match["tool"], match["major"])


def build_task_meta(
    capability: CapabilityView, tool: ToolView | None, *, reconcile_delays_s: Sequence[int] = ()
) -> TaskMeta:
    """The facts of a task's capability the core needs (02 §10.4). `reconcile_delays_ms` stays empty in
    WP-4.2; WP-5.6 passes `AEP_RECONCILE_DELAYS_S` for a capability that declares `reconcile`."""
    return TaskMeta(
        retry=NAMED_POLICIES.get(capability.retry_policy, NAMED_POLICIES["none"]),
        side_effect=capability.side_effect,
        idempotent=capability.idempotent,
        reconcile_delays_ms=tuple(s * 1000 for s in reconcile_delays_s)
        if capability.reconcile_capability
        else (),
        timeout_seconds=tool.timeout_seconds if tool is not None else DEFAULT_TIMEOUT_SECONDS,
    )


def _internal(reason: str) -> ErrorInfo:
    return PlatformError("internal.error", details={"reason": reason}).to_error_info()


def _cannot_wait(spec: ApprovalSpec) -> ErrorInfo:
    """The refusal of an obligation a runner cannot wait for (02 §10.6). A spec with `min_approvals = 0`
    needs only the requester's confirmation."""
    needs = "approval" if spec.min_approvals > 0 else "confirmation"
    return PlatformError("workflow.durable_engine_unavailable", details={"needs": needs}).to_error_info()


class TaskRunner:
    def __init__(
        self,
        caller: CapabilityCaller,
        registry: CurrentSnapshot,
        outputs: OutputStore,
        workflows: WorkflowRepository,
        clock: Clock,
        *,
        waits_for_people: bool,
        rng: random.Random | None = None,
    ) -> None:
        # Whether the engine that owns this runner can wait for a confirmation or an approval: the inline one
        # cannot (02 §10.6). Required, so no engine gets the other's behaviour by default.
        self._waits_for_people = waits_for_people
        self._caller = caller
        self._registry = registry
        self._outputs = outputs
        self._workflows = workflows
        self._clock = clock
        self._rng = rng or random.Random()

    # ------------------------------------------------------------------------------------------- shared

    def _call(self, task: PlanTask, state: ExecutionState, run: RunFacts) -> CapabilityCall:
        current = state.tasks[task.task_id]
        message = run.message
        if run.source == "compound":
            part = part_of(task.task_id)
            message = run.part_messages.get(int(part[5:]), message) if part.startswith("part_") else message
        return CapabilityCall(
            capability_id=task.capability_id,
            capability_version=task.capability_version,
            arguments=dict(task.input),
            input_bindings=dict(task.input_bindings),
            scope_id=run.workflow_id,
            task_id=task.task_id,
            workflow_id=run.workflow_id,
            message=message,
            poll_iteration=current.poll_iteration if task.poll is not None else None,
        )

    def _context(
        self, task: PlanTask, state: ExecutionState, ctx: RequestContext, run: RunFacts
    ) -> RequestContext:
        taint = taint_for(task.task_id, state, ctx.taint, run.source)
        return ctx if taint == ctx.taint else ctx.model_copy(update={"taint": taint})

    async def _defaults_at(self, run: RunFacts, task_id: str) -> datetime:
        stored = await self._workflows.defaults_at(run.tenant_id, run.workflow_id, task_id)
        if stored is not None:
            return stored
        return await self._workflows.pin_defaults_at(
            run.tenant_id, run.workflow_id, task_id, self._clock.now()
        )

    async def _output(self, run: RunFacts, task_id: str) -> JsonValue | None:
        stored = await self._outputs.for_task(run.tenant_id, task_id=task_id, workflow_id=run.workflow_id)
        return None if stored is None else stored.content

    async def _record_input(self, run: RunFacts, task: PlanTask, arguments: dict[str, JsonValue]) -> None:
        snapshot = await self._registry.current()
        capability = snapshot.capability(task.capability_id, task.capability_version)
        tool = None if capability is None else tool_of(snapshot, capability)
        fields = [] if capability is None else list(capability.redact_input_fields)
        fields += [] if tool is None else [f for f in tool.redact_input_fields if f not in fields]
        redacted = redact(arguments, field_paths=fields).value
        await self._workflows.record_input(
            run.tenant_id, run.workflow_id, task.task_id, redacted if isinstance(redacted, dict) else {}
        )

    # ---------------------------------------------------------------------------------------- preflight

    async def preflight(
        self, task: PlanTask, state: ExecutionState, ctx: RequestContext, *, run: RunFacts
    ) -> Event:
        try:
            if task.when is not None:
                try:
                    holds = await evaluate(task.when, lambda tid: self._output(run, tid))
                except ConditionUnresolved:
                    error = PlatformError("tool.input_invalid", details={"reason": "condition_unresolved"})
                    return PreflightFailed(task_id=task.task_id, error=error.to_error_info())
                if not holds:
                    return PreflightSkipped(task_id=task.task_id)
            call = self._call(task, state, run)
            context = self._context(task, state, ctx, run)
            defaults_at = await self._defaults_at(run, task.task_id)
            result = await self._caller.preflight(call, context, defaults_at=defaults_at)
            if isinstance(result, InvokerPreflightPassed):
                await self._record_input(run, task, result.arguments)
                return PreflightPassed(task_id=task.task_id, idempotency_key=result.idempotency_key)
            if isinstance(result, InvokerNeedsApproval):
                await self._record_input(run, task, result.spec.arguments)
                if not self._waits_for_people:
                    # WP-5.3: hand the run over to the durable engine here instead of refusing.
                    return PreflightFailed(task_id=task.task_id, error=_cannot_wait(result.spec))
                return PreflightNeedsApproval(task_id=task.task_id, approval_spec=result.spec)
            assert isinstance(result, InvokerPreflightFailed)
            return PreflightFailed(task_id=task.task_id, error=result.error)
        except PlatformError as exc:
            return PreflightFailed(task_id=task.task_id, error=exc.to_error_info())
        except Exception as exc:
            _log.error(
                "task.preflight_failed",
                workflow_id=run.workflow_id,
                task_id=task.task_id,
                error=type(exc).__name__,
            )
            return PreflightFailed(task_id=task.task_id, error=_internal("preflight_exception"))

    # ------------------------------------------------------------------------------------------ execute

    def _failed(
        self,
        task_id: str,
        error: ErrorInfo,
        *,
        before_call: bool,
        tool_calls: int = 0,
        settles: bool = False,
    ) -> TaskFailed:
        return TaskFailed(
            task_id=task_id,
            error=error,
            jitter_u=self._rng.random(),
            usage=UsageSummary(tool_calls=tool_calls),
            refused_before_call=before_call,
            settles_unknown=settles,
        )

    async def execute(
        self,
        task: PlanTask,
        state: ExecutionState,
        ctx: RequestContext,
        *,
        run: RunFacts,
        on_call: Callable[[], None] | None = None,
    ) -> Event:
        """`on_call` is called just before the invoker is entered: from then on, a cancelled write may have
        happened (`TaskCancelled.call_started`, 02 §10.2)."""
        current = state.tasks[task.task_id]
        key = current.idempotency_key
        if key is None:
            return self._failed(task.task_id, _internal("no_idempotency_key"), before_call=True)
        call = self._call(task, state, run)
        context = self._context(task, state, ctx, run)
        try:
            defaults_at = await self._defaults_at(run, task.task_id)
            again = await self._caller.preflight(call, context, defaults_at=defaults_at)
        except PlatformError as exc:
            return self._failed(task.task_id, exc.to_error_info(), before_call=True)
        except Exception as exc:
            _log.error(
                "task.recheck_failed",
                workflow_id=run.workflow_id,
                task_id=task.task_id,
                error=type(exc).__name__,
            )
            return self._failed(task.task_id, _internal("recheck_exception"), before_call=True)
        if isinstance(again, InvokerPreflightFailed):
            return self._failed(task.task_id, again.error, before_call=True)
        if isinstance(again, InvokerNeedsApproval):
            if not self._waits_for_people:
                return self._failed(task.task_id, _cannot_wait(again.spec), before_call=True)
            required = PlatformError("approval.required", details={"reason": "obligation_at_execution"})
            return self._failed(task.task_id, required.to_error_info(), before_call=True)
        if again.idempotency_key != key:
            # The arguments the key was derived from are not the ones about to run: refuse rather than send an
            # action under another action's key.
            return self._failed(task.task_id, _internal("key_drift"), before_call=True)
        if on_call is not None:
            on_call()
        try:
            result = await self._caller.invoke(
                call, context, idempotency_key=key, approval_id=current.approval_id, defaults_at=defaults_at
            )
        except PlatformError as exc:
            stage = exc.details.get("stage")
            return self._failed(
                task.task_id,
                exc.to_error_info(),
                before_call=stage == "pre_call",
                tool_calls=1 if stage == "call" else 0,
                # Only the call's own answer settles; the runner's errors (a poll it cannot evaluate, a
                # defect) and a refusal before the call say nothing about the action.
                settles=stage != "pre_call" and exc.code in SETTLING_CODES,
            )
        except Exception as exc:
            _log.error(
                "task.execute_failed",
                workflow_id=run.workflow_id,
                task_id=task.task_id,
                error=type(exc).__name__,
            )
            if current.meta.side_effect:
                unknown = PlatformError("tool.outcome_unknown", details={"reason": "runner_exception"})
                return self._failed(task.task_id, unknown.to_error_info(), before_call=False, tool_calls=1)
            return self._failed(task.task_id, _internal("execute_exception"), before_call=False)
        poll_satisfied: bool | None = None
        if task.poll is not None:
            own = result.output

            async def load(task_id: str) -> JsonValue | None:
                return own if task_id == task.task_id else await self._output(run, task_id)

            try:
                poll_satisfied = await evaluate(task.poll.until, load)
            except ConditionUnresolved:
                error = PlatformError("tool.input_invalid", details={"reason": "condition_unresolved"})
                return self._failed(task.task_id, error.to_error_info(), before_call=False, tool_calls=1)
        sources: tuple[str, ...] = ()
        if result.tainted:
            sources = tuple(dict.fromkeys([*context.taint.sources, f"output:{task.task_id}"]))
        return TaskSucceeded(
            task_id=task.task_id,
            output_ref=result.output_ref,
            poll_satisfied=poll_satisfied,
            usage=result.usage,
            tainted=result.tainted,
            taint_sources=sources,
        )
