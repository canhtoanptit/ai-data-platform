"""How a request ends — one way, whoever ends it (05 §2.2 step 10).

`RequestFinisher.finish(conn, ending)` is step 10: the request row's status, result, error, usage and
completion time; the assistant message and the conversation's expiry; `request.completed` in the audit trail;
and on the progress stream `output.delta` (once, the whole rendered text) then `request.completed` or
`request.failed` (02 §5.4). `RequestService` ends every request it serves through it; `RequestFinalizer` ends
a request whose plan ran (`finalize_request`); the janitor ends a request whose process is gone. It writes
only a request that is still open (`received`, `running`, `waiting_approval`) and returns False otherwise, so
a second ending — a run that outlived the janitor's verdict, a finalize called twice — changes nothing.

`RequestFinalizer.finalize(workflow_id, tenant_id)` (`finalize_request`, WP-4.2) reads the run as stored,
never an engine: a run that is not terminal, or a request that is no longer open, is left alone. Otherwise:

- run `completed` → request `completed`; `output` is the plan's result (02 §9.2) as the `PlanRenderer`
  renders it;
- `failed` → `failed` with the run's error (the first non-optional task's, with its `task_id`);
- `expired` → `failed` with `workflow.deadline_exceeded` (02 §5.1: how the request service ends a run past its
  time);
- `cancelled` → `cancelled` with the run's error: the cancel's reason when it is a catalogue code
  (`confirmation.declined`, WP-5.1), else `workflow.cancelled`.

The run's error passes with its details as they are — `details.outcome_unknown_tasks`, the tasks whose write
may have happened, included (02 §10.2, last row); the words the user reads for them are WP-5.6's. The engine
and the janitor both call `finalize`; the finisher writes only a request that is still open, so the second
call ends nothing and `finalize` answers False.

The usage is the run's counters, with the request's latency. The run's counters start from what the request
spent before it (`RunSpec.usage`: routing's and a planner's model calls), so they are the request's usage; an
answer that needs a model call of its own (`llm_summary`, WP-4.3) is made inside a budget seeded from them, so
it is refused when the request has nothing left and counted when it is made. An answer that cannot be written
— the model unavailable, the budget spent — ends the request `failed` with that error (05 §14), never open.
The assistant message carries the request's starting taint merged with every tainted output of the run.

`PlanRenderer` is the seam the planned and compound paths fill, chosen by the plan's source (WP-4.3 answers a
planner's plan; WP-4.5 registers `compound` to assemble the parts): the default one returns the result as
`data` with no text, and then no assistant message and no `output.delta` are written. A renderer also words a
failed run (`failure_text`): for a planner's plan the failed step by its capability's title
(`fail.plan_step`), which becomes the error's message and the assistant message.

**A compound request's answer** (WP-4.5, 05 §13): `CompoundAnswer` renders every part; the assistant message
stores the joined text, the answered parts' interpretations joined by line breaks as
`content_meta.interpretation` (the top-level output has none), and the folded wording of every deferred part
as `content_meta.offered`, read from the stored decision — what routing recognises when the user sends one
back (05 §2.3). Its taint, like a planned request's, is the request's starting taint (`initial_taint`, with
routing's `conversation:<id>` when the parts were worded from a tainted window) joined with
`output:<task_id>` for every part whose stored output is tainted: the message shows every part, so it carries
what any of them read.

**`degraded_classification`** (02 §5.2, 05 §3.5): `RequestFinisher.finish`, the one way every request ends,
adds the warning to an output whose ending holds the reason code (`Ending.reason_codes` — the decision's, on
both ways an `Ending` is built: the request service's and this module's finalizer); nothing else adds it to a
top-level output. A compound request's top-level code list holds it when any part's does (joined by routing,
`aep.routing.compound`).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Final, Protocol

import structlog
from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.budget import BudgetTracker, budget_scope
from aep.common.clock import Clock
from aep.common.errors import ErrorInfo, PlatformError
from aep.common.ids import IdPrefix, new_id
from aep.common.plan import Plan, PlanSource
from aep.common.request_models import RequestOutput
from aep.common.types import Actor, Taint, TenantSettings, UsageSummary
from aep.memory.conversations import ConversationRepository
from aep.observability.audit import AuditEmitter, AuditEvent, Outcome
from aep.orchestration.service import plan_result
from aep.response.compound import joined_interpretation
from aep.routing.compound import DEGRADED_CLASSIFICATION as DEGRADED
from aep.routing.compound import deferred_wording
from aep.storage.engine import Engines
from aep.storage.outbox import Outbox
from aep.storage.repositories.outputs import OutputStore
from aep.storage.repositories.requests import RequestRepository, StoredRequest, StoredStatus
from aep.storage.repositories.workflows import PlanRepository, StoredWorkflow, WorkflowRepository
from aep.storage.session import tenant_session
from aep.storage.tables import requests as requests_table

__all__ = [
    "OPEN_STATUSES",
    "Ending",
    "PassthroughRenderer",
    "PlanRenderer",
    "RequestFinalizer",
    "RequestFinisher",
    "TenantSettingsSource",
    "outcome_of",
]

_log = structlog.get_logger(__name__)

OPEN_STATUSES: Final = frozenset({"received", "running", "waiting_approval"})
# A completion must sort after the user message of the same request even when a test's clock is fixed.
_MESSAGE_GAP: Final = timedelta(milliseconds=1)
_FAILED: Final = frozenset({"failed", "expired"})
_DELTA: Final = frozenset({"completed", "refused", "waiting_input"})


def outcome_of(status: StoredStatus) -> Outcome:
    if status in ("completed", "waiting_input", "waiting_approval"):
        return "success"
    return "denied" if status == "refused" else "failure"


@dataclass(frozen=True)
class Ending:
    """Everything step 10 writes, whoever ends the request."""

    tenant_id: str
    request_id: str
    subject_id: str
    conversation_id: str | None
    actor_chain: Sequence[Actor]
    trace_id: str | None
    received_at: datetime
    retention_days: int
    status: StoredStatus
    output: RequestOutput | None
    error: ErrorInfo | None
    usage: UsageSummary
    completed_at: datetime
    text: str | None = None
    taint: Taint = field(default_factory=Taint)
    offered: tuple[str, ...] = ()
    workflow_id: str | None = None
    execution_mode: str | None = None
    reason_codes: tuple[str, ...] = ()
    # What the assistant message keeps as `content_meta.interpretation` when it is not the output's own: a
    # compound answer's parts' interpretations, joined (05 §13). None: the output's.
    interpretation: str | None = None


def _with_degraded_warning(ending: Ending) -> Ending:
    """The one place the warning `degraded_classification` reaches an answer (02 §5.2, 05 §3.5): an output
    whose request's decision holds the reason code of that name gets the warning, once — a direct call, an
    agent's answer, a plan's and a compound request's alike. A request that ends without an output (a
    clarification, a refusal) keeps the reason code and has no warning to carry."""
    output = ending.output
    if output is None or DEGRADED not in ending.reason_codes or DEGRADED in output.warnings:
        return ending
    return replace(ending, output=output.model_copy(update={"warnings": [*output.warnings, DEGRADED]}))


class RequestFinisher:
    def __init__(
        self,
        audit: AuditEmitter,
        outbox: Outbox,
        *,
        requests: RequestRepository | None = None,
        conversations: ConversationRepository | None = None,
    ) -> None:
        self._audit = audit
        self._outbox = outbox
        self._requests = requests or RequestRepository()
        self._conversations = conversations or ConversationRepository()

    async def finish(self, conn: AsyncConnection, ending: Ending) -> bool:
        """Step 10 in the caller's transaction (a session of the request's tenant). False, and nothing
        written, when the request is no longer open. The row is locked first, so of two endings racing —
        a run's and the janitor's — the second sees the first's status and writes nothing."""
        current = (
            await conn.execute(
                select(requests_table.c.status)
                .where(
                    requests_table.c.tenant_id == ending.tenant_id,
                    requests_table.c.request_id == ending.request_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if current not in OPEN_STATUSES:
            return False
        ending = _with_degraded_warning(ending)
        await self._requests.finish(
            conn,
            ending.tenant_id,
            ending.request_id,
            status=ending.status,
            result=ending.output,
            error=ending.error,
            usage=ending.usage,
            completed_at=ending.completed_at,
        )
        text = ending.text
        if text is None and ending.error is not None:
            text = ending.error.message
        if ending.conversation_id is not None and text is not None:
            await self._message(conn, ending, text)
        await self._audit.emit(conn, self._completed(ending))
        if ending.status in _DELTA and ending.text:
            await self._emit(conn, ending, "output.delta", {"text": ending.text})
        await self._emit(
            conn,
            ending,
            "request.failed" if ending.status in _FAILED else "request.completed",
            {"status": ending.status, "error_code": None if ending.error is None else ending.error.code},
        )
        return True

    async def _message(self, conn: AsyncConnection, ending: Ending, text: str) -> None:
        assert ending.conversation_id is not None
        meta: dict[str, JsonValue] = {"status": ending.status}
        if ending.output is not None:
            interpretation = ending.interpretation or ending.output.interpretation
            if interpretation is not None:
                meta["interpretation"] = interpretation
            if ending.output.citations:
                meta["citations"] = [c.model_dump(mode="json") for c in ending.output.citations]
        if ending.taint.untrusted_content:
            meta["taint"] = ending.taint.model_dump(mode="json")
        if ending.offered:
            # The sentences this answer put in the user's mouth: what a later message equal to one of them is
            # recognised by (05 §2.3).
            meta["offered"] = list(ending.offered)
        at = max(ending.completed_at, ending.received_at + _MESSAGE_GAP)
        retention = timedelta(days=ending.retention_days)
        await self._conversations.append_message(
            conn,
            message_id=new_id(IdPrefix.MESSAGE),
            conversation_id=ending.conversation_id,
            tenant_id=ending.tenant_id,
            request_id=ending.request_id,
            role="assistant",
            content=text,
            content_meta=meta,
            created_at=at,
        )
        await self._conversations.touch(
            conn,
            ending.tenant_id,
            ending.conversation_id,
            updated_at=at,
            expires_at=at + retention,
        )

    def _completed(self, ending: Ending) -> AuditEvent:
        details: dict[str, JsonValue] = {
            "status": ending.status,
            "error_code": None if ending.error is None else ending.error.code,
            "execution_mode": ending.execution_mode,
            "reason_codes": list(ending.reason_codes),
            "model_calls": ending.usage.model_calls,
            "tool_calls": ending.usage.tool_calls,
            "latency_ms": ending.usage.latency_ms,
        }
        if ending.workflow_id is not None:
            details["workflow_id"] = ending.workflow_id
        return AuditEvent(
            tenant_id=ending.tenant_id,
            event_type="request.completed",
            outcome=outcome_of(ending.status),
            actor=list(ending.actor_chain),
            subject_id=ending.subject_id,
            target={"type": "request", "id": ending.request_id},
            request_id=ending.request_id,
            workflow_id=ending.workflow_id,
            trace_id=ending.trace_id,
            details=details,
        )

    async def _emit(
        self, conn: AsyncConnection, ending: Ending, event_type: str, data: dict[str, JsonValue]
    ) -> None:
        await self._outbox.emit(
            conn,
            event_type,
            tenant_id=ending.tenant_id,
            request_id=ending.request_id,
            workflow_id=ending.workflow_id,
            trace_id=ending.trace_id,
            data=data,
        )


# ===================================================================================================== plans


class PlanRenderer(Protocol):
    """The answer of a finished plan (WP-4.3 answers a planner's result; WP-4.5 assembles a compound one).
    `outputs` are the stored outputs of every task that has one, by task id — what an interpretation line
    reads (02 §5.2); `result` is the plan's result (02 §9.2). `failure_text` words a run that failed, or None
    for the error's own message."""

    async def render(
        self,
        request: StoredRequest,
        run: StoredWorkflow,
        plan: Plan,
        result: dict[str, JsonValue],
        *,
        outputs: Mapping[str, dict[str, JsonValue]],
    ) -> RequestOutput: ...

    async def failure_text(self, request: StoredRequest, run: StoredWorkflow, plan: Plan) -> str | None: ...


class PassthroughRenderer:
    """The result as `data`, no text: what a plan answers until its path's renderer exists."""

    async def render(
        self,
        request: StoredRequest,
        run: StoredWorkflow,
        plan: Plan,
        result: dict[str, JsonValue],
        *,
        outputs: Mapping[str, dict[str, JsonValue]],
    ) -> RequestOutput:
        return RequestOutput(text="", data=result)

    async def failure_text(self, request: StoredRequest, run: StoredWorkflow, plan: Plan) -> str | None:
        return None


class TenantSettingsSource(Protocol):
    async def get(self, tenant_id: str) -> TenantSettings: ...


def _actors(run: StoredWorkflow) -> list[Actor]:
    principal = run.principal_snapshot
    first = (
        Actor(type="service", id=principal.client_id or principal.subject_id)
        if principal.subject_type == "service"
        else Actor(type="user", id=principal.subject_id)
    )
    return [first, Actor(type="platform", id="aep-api")]


def _merge(base: Taint, sources: Sequence[str]) -> Taint:
    if not sources:
        return base
    return Taint(
        untrusted_content=True,
        sources=list(dict.fromkeys([*base.sources, *sources])),
        contained=list(base.contained),
    )


class RequestFinalizer:
    """`finalize_request(workflow_id, tenant_id)`: the request of a terminal run, ended the one way."""

    def __init__(
        self,
        engines: Engines,
        clock: Clock,
        finisher: RequestFinisher,
        workflows: WorkflowRepository,
        outputs: OutputStore,
        tenants: TenantSettingsSource,
        *,
        renderer: PlanRenderer | None = None,
        renderers: Mapping[PlanSource, PlanRenderer] | None = None,
        plans: PlanRepository | None = None,
        requests: RequestRepository | None = None,
    ) -> None:
        self._engines = engines
        self._clock = clock
        self._finisher = finisher
        self._workflows = workflows
        self._outputs = outputs
        self._tenants = tenants
        self._renderer = renderer or PassthroughRenderer()
        # By the plan's source (the `runtime.plans` column): a planner's plan is answered by WP-4.3's
        # renderer, a compound one by WP-4.5's; any other by the default.
        self._renderers: dict[PlanSource, PlanRenderer] = dict(renderers or {})
        self._plans = plans or PlanRepository()
        self._requests = requests or RequestRepository()

    def renderer_for(self, source: PlanSource) -> PlanRenderer:
        return self._renderers.get(source, self._renderer)

    @property
    def finisher(self) -> RequestFinisher:
        """The one way a request ends, for the janitor to end one the same way."""
        return self._finisher

    async def finalize(self, workflow_id: str, tenant_id: str) -> bool:
        """End the request of a terminal run from the run: its status, its result or its error with the
        error's details as they are (`outcome_unknown_tasks` among them). True when this call ended it; False
        when the run is not terminal or the request is no longer open — the engine and the janitor may both
        try, and the second writes nothing."""
        async with tenant_session(self._engines, tenant_id) as conn:
            run = await self._workflows.view(workflow_id, tenant_id, conn=conn)
            if run is None or not run.terminal:
                return False
            request = await self._requests.get_in_tenant(conn, tenant_id, run.request_id)
            if request is None or request.status not in OPEN_STATUSES:
                return False
            stored_plan = await self._plans.get(conn, tenant_id, run.plan_id)
        if stored_plan is None:  # the run's foreign key names it
            raise PlatformError("internal.error", details={"reason": "plan_row_missing"})
        outputs: dict[str, dict[str, JsonValue]] = {}
        tainted: list[str] = []
        for task in run.tasks:
            if task.output_ref is None:
                continue
            stored = await self._outputs.get(task.output_ref, tenant_id)
            if stored is None:
                continue
            outputs[task.task_id] = stored.content
            if stored.tainted:
                tainted.append(f"output:{task.task_id}")
        status: StoredStatus
        output: RequestOutput | None = None
        error: ErrorInfo | None = run.error
        renderer = self.renderer_for(stored_plan.source)
        # The answer's own model call, if it makes one, is checked against and counted in what the request
        # has left: a budget seeded from the run's counters, which already hold everything the request spent.
        tracker = BudgetTracker(run.budgets, usage=run.counters)
        if run.status == "completed":
            status, error = "completed", None
            result = plan_result({t.task_id: t.status for t in run.tasks}, stored_plan.plan, outputs)
            try:
                async with budget_scope(tracker):
                    output = await renderer.render(request, run, stored_plan.plan, result, outputs=outputs)
            except PlatformError as exc:
                # No answer could be written — the model unavailable, the budget spent (05 §14): the request
                # fails with that error rather than staying open for the janitor.
                status, output, error = "failed", None, exc.to_error_info()
            except Exception as exc:
                _log.error("request.render_failed", workflow_id=workflow_id, error=type(exc).__name__)
                status, output = "failed", None
                error = PlatformError("internal.error", details={"reason": "render_failed"}).to_error_info()
        elif run.status == "cancelled":
            status = "cancelled"
            error = error or PlatformError("workflow.cancelled").to_error_info()
        elif run.status == "expired":
            status = "failed"
            if error is None or error.code != "workflow.deadline_exceeded":
                error = PlatformError("workflow.deadline_exceeded").to_error_info()
        else:
            status = "failed"
            error = error or PlatformError("internal.error").to_error_info()
            worded = await renderer.failure_text(request, run, stored_plan.plan)
            if worded:
                # The failed step named for the user (`fail.plan_step`); the code and details are the task's.
                error = error.model_copy(update={"message": worded})
        settings = await self._tenants.get(tenant_id)
        completed_at = self._clock.now()
        latency = max(0, int((completed_at - request.created_at).total_seconds() * 1000))
        routing = request.routing
        offered: tuple[str, ...] = ()
        interpretation: str | None = None
        if stored_plan.source == "compound" and output is not None:
            # What the answer offered and what it ran, as the assistant message keeps them (05 §2.3, §13).
            offered = tuple(deferred_wording(routing.parts if routing is not None else []))
            interpretation = joined_interpretation(output)
        ending = Ending(
            tenant_id=tenant_id,
            request_id=request.request_id,
            subject_id=request.subject_id,
            conversation_id=request.conversation_id,
            actor_chain=_actors(run),
            trace_id=request.trace_id,
            received_at=request.created_at,
            retention_days=settings.retention.conversation_days,
            status=status,
            output=output,
            error=error,
            usage=tracker.usage(latency_ms=latency),
            completed_at=completed_at,
            text=(output.text or None) if output is not None else None,
            taint=_merge(request.initial_taint, tainted),
            offered=offered,
            workflow_id=workflow_id,
            execution_mode=None if routing is None else routing.execution_mode,
            reason_codes=() if routing is None else tuple(routing.reason_codes),
            interpretation=interpretation,
        )
        async with tenant_session(self._engines, tenant_id) as conn:
            return await self._finisher.finish(conn, ending)
