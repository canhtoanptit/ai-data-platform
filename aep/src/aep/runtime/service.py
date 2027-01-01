"""`RequestService`: a request from the moment it is accepted to its stored result (05 §2.2).

`submit` is steps 2-8 — idempotency, normalisation, locale, the conversation, the context, the row and its
audit event — and `handle` is steps 9-10: run the pipeline and persist the result, the assistant message and
the usage. They are two methods so that the router stays an adapter and each can be tested on its own.

Four things hold throughout:

- **Nothing is stored before it is owned.** A conversation that is not the caller's is `404` before any row
  is written; a proposal that cannot be spent is refused inside the accepting transaction, which then
  writes nothing.
- **The request row is written before the request is understood** (03 §5), `received` and then `running` in
  one transaction with its user message and its `request.received` audit event: a request that was
  accepted has all three or none.
- **One owner of the result.** `handle` always does step 10 itself, including for a run cut short by its
  budget's time limit, which ends `failed` with `workflow.deadline_exceeded`. With a `background` task group
  (the container's) the run is its own task in it, and `submit` only waits for it: for `sync_timeout_s`, then
  it answers with the request as it stands (`running`, which the route makes a `202`) and the run goes on. A
  caller who leaves cancels nothing (05 §2.2 step 9).
- **No message text is logged or audited.** Audit details and log fields are identifiers, codes and counts.

**The planned path** (`planned_multi_step`, WP-4.3): plan → `ExecutionService.start(…, source="planner")` →
`finalize_request` → respond. The planner's goal is the classifier's stand-alone wording routing handed on
(`Routed.standalone_text`), else the message; the grounding's user text is the message followed by the user
messages among the turns the classifier was shown (`routing.plan_values.user_turns`), never the goal. A plan
the planner declined or could not make valid refuses the request with nothing run. A valid plan is started
with what the request has spent so far (the run's counters start from it) and waited for: the inline run ends
the request itself through `finalize_request`, and `_finish` then writes nothing. `options.plan_only` stops
after the planning loop: the request is `completed` with no output, and its result's `plan` is the last
stored attempt, read back from `runtime.plans` (02 §5.2) — a valid plan stays `validated` and nothing runs.

**The compound path** (`compound`, WP-4.5, 02 §8.7): the runnable parts become the platform's own plan
(`compile_compound`), validated with `source = "compound"` — a plan that fails is a defect, `internal.error`,
its issue codes logged — and started like any other with what the request has spent so far, so the parts
share one budget with routing's classifications and lookups. Once the run has started, the first part that
asks for a value is stored as the conversation's pending clarification (routing handed it over, the routing
transaction only dropped the one the message was answering). The run's ending answers the request
(`finalize_request`, `aep.response.compound.CompoundAnswer`). `options.plan_only` stores the compiled plan
`validated` and stops: nothing runs and no clarification is kept.

**Offered wording sent back** (05 §2.3): a message routing recognised as wording the platform offered
(reason code `offered_wording`) has its user message marked `content_meta.model_worded` in the transaction
that stores its routing, so nothing later takes a value from it.
"""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

import structlog
from pydantic import JsonValue
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.budget import budget_scope, current_budget
from aep.common.clock import Clock
from aep.common.errors import ErrorInfo, PlatformError
from aep.common.hashing import canonical_json, sha256_hex
from aep.common.ids import IdPrefix, new_id
from aep.common.plan import PlanSource, PlanTask, PlanValidationReport
from aep.common.ports import ConfirmationReplies, ProposalStore
from aep.common.redaction import redact
from aep.common.request_models import (
    PlanTaskView,
    PlanValidationView,
    PlanView,
    RequestBody,
    RequestOutput,
    RequestResult,
)
from aep.common.routing_types import Routed, RoutingDecision, conceals_target
from aep.common.text import normalise_input
from aep.common.types import (
    ExecutionBudget,
    Principal,
    RequestContext,
    Taint,
    TenantSettings,
    UsageSummary,
)
from aep.memory.context_window import ContextWindow, ConversationContext
from aep.memory.conversations import ConversationRepository
from aep.observability.audit import AuditEmitter, AuditEvent
from aep.orchestration.service import ExecutionService
from aep.orchestration.tasks import tool_of
from aep.orchestration.views import WorkflowViews
from aep.planning.compiler import compile_compound
from aep.planning.planner import PlanRejected
from aep.planning.validator import PlanValidator
from aep.registry.snapshot import CurrentSnapshot, RegistrySnapshot
from aep.routing.plan_values import user_words
from aep.runtime.context import build_request_context
from aep.runtime.finalize import Ending, RequestFinisher
from aep.runtime.outcomes import status_for_decision
from aep.runtime.ports import Executor, Planning, Responder, Router
from aep.runtime.results import routing_summary, to_result
from aep.storage.engine import Engines
from aep.storage.outbox import Outbox
from aep.storage.repositories.requests import (
    NewRequest,
    RequestRepository,
    StoredRequest,
    StoredStatus,
)
from aep.storage.repositories.workflows import PlanRepository, PlanRow
from aep.storage.session import tenant_session

_log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class _Done:
    """How a run in the background ended, as its waiter reads it: the stored result, or the error `handle`
    raised — which a detached run has nobody to raise to and so only logs."""

    result: RequestResult | None = None
    error: Exception | None = None


class _Duplicate(Exception):
    """The caller's idempotency key already names a request: roll back and read it."""


class _Rejected(Exception):
    """A structured call routing could not accept (a capability that is not there, arguments that fail its
    schema): stored as `refused`, then raised, so that the caller is answered `404` or `422` (02 §5.1)."""

    def __init__(self, error: PlatformError) -> None:
        super().__init__(error.code)
        self.error = error


def _joined(base: Taint, added: Taint) -> Taint:
    """The request's taint with what a result added: untrusted if either is, the sources of both."""
    if not added.untrusted_content and not added.contained:
        return base
    return Taint(
        untrusted_content=base.untrusted_content or added.untrusted_content,
        sources=list(dict.fromkeys([*base.sources, *added.sources])),
        contained=list(dict.fromkeys([*base.contained, *added.contained])),
    )


def _redact(text: str) -> str:
    """Where secret redaction drops in (WP-6.4, 05 §2.2 step 8). The text stored and used downstream is what
    this returns; until the guard stage exists nothing is removed, and nothing is logged either way."""
    return text


# What a structured call's routing may refuse with an HTTP answer of its own (02 §5.1).
_STRUCTURED_REFUSALS: Final = frozenset({"capability.not_found", "request.invalid"})
# Routing recognised the message as wording the platform offered, sent back (05 §2.3, WP-2.4).
_OFFERED_WORDING: Final = "offered_wording"
# The modes whose plan `options.plan_only` shows (02 §5.1), and the plan source each is stored under.
_PLAN_SOURCES: Final[Mapping[str, PlanSource]] = {"planned_multi_step": "planner", "compound": "compound"}


def _parts_summary(decision: RoutingDecision, *, concealed: bool) -> list[JsonValue]:
    """A compound request's parts as an event carries them (WP-4.5): index, status, reason, intent and
    capability — never a part's text. `concealed`: as a result shows them, without what a refusal must not
    name (the progress stream, which the caller reads); the audit trail keeps the decision's own."""
    summary: list[JsonValue] = []
    for part in decision.parts:
        target = part.decision
        hidden = target is None or (concealed and conceals_target(target))
        summary.append(
            {
                "index": part.index,
                "status": part.status,
                "reason": part.reason,
                "intent": None if hidden or target is None else target.intent,
                "capability": None if hidden or target is None else target.capability,
            }
        )
    return summary


def _routing_event(ctx: RequestContext, routed: Routed) -> AuditEvent:
    """`routing.decided` (02 §16.2): identifiers and codes, never the message or an entity's value."""
    decision = routed.decision
    return AuditEvent(
        tenant_id=ctx.tenant_id,
        event_type="routing.decided",
        outcome="success",
        actor=ctx.actor_chain,
        subject_id=ctx.principal.subject_id,
        capability_id=decision.capability,
        target={"type": "request", "id": ctx.request_id},
        request_id=ctx.request_id,
        trace_id=ctx.trace_id,
        details={
            "execution_mode": decision.execution_mode,
            "intent": decision.intent,
            "intent_confidence": decision.intent_confidence,
            "capability": decision.capability,
            "reason_codes": list(decision.reason_codes),
            "candidates": len(decision.candidates),
            "authorized": sum(1 for c in decision.candidates if c.authorized),
            "origin": routed.origin,
            "tainted": routed.taint.untrusted_content,
            "decision_table_version": decision.decision_table_version,
            **({"parts": _parts_summary(decision, concealed=False)} if decision.parts else {}),
        },
    )


def _routing_data(decision: RoutingDecision) -> dict[str, JsonValue]:
    """`routing.decided` on the progress stream (02 §5.4): what the result's `routing` shows — a refusal that
    must not say what it is about shows no intent and no capability (02 §12.4) — without the entities, whose
    values come from the message: an event carries identifiers and codes (ADR-008)."""
    summary = routing_summary(decision)
    data: dict[str, JsonValue] = {
        "execution_mode": summary.execution_mode,
        "intent": summary.intent,
        "capability": summary.capability,
        "capability_version": summary.capability_version,
        "intent_confidence": summary.intent_confidence,
        "reason_codes": list(summary.reason_codes),
    }
    if decision.parts:
        data["parts"] = _parts_summary(decision, concealed=True)
    return data


@dataclass(frozen=True)
class _Outcome:
    """What the pipeline came to, before it is stored."""

    status: StoredStatus
    decision: RoutingDecision | None
    output: RequestOutput | None
    error: ErrorInfo | None
    text: str | None = None
    # The context as routing left it (origin, taint) and the wording the answer offered, folded: what the
    # assistant message is stored with (05 §2.3).
    ctx: RequestContext | None = None
    offered: tuple[str, ...] = ()


class RequestService:
    def __init__(
        self,
        engines: Engines,
        clock: Clock,
        audit: AuditEmitter,
        *,
        router: Router,
        executor: Executor,
        responder: Responder,
        replies: ConfirmationReplies,
        proposals: ProposalStore,
        window: ContextWindow,
        requests: RequestRepository | None = None,
        conversations: ConversationRepository | None = None,
        background: asyncio.TaskGroup | None = None,
        sync_timeout_s: float = 25.0,
        inline_detached_max_per_subject: int = 3,
        outbox: Outbox | None = None,
        finisher: RequestFinisher | None = None,
        workflow_views: WorkflowViews | None = None,
        planning: Planning | None = None,
        execution: ExecutionService | None = None,
        registry: CurrentSnapshot | None = None,
        plans: PlanRepository | None = None,
        validator: PlanValidator | None = None,
    ) -> None:
        self._engines = engines
        self._workflow_views = workflow_views
        # The compound path (WP-4.5): the validator the platform's own plan goes through (`source =
        # "compound"`); without it, or the execution service, a compound request is `capability.unavailable`.
        self._validator = validator
        # The planned path (WP-4.3): the planning loop, the engine that runs its plan, and what a plan's view
        # reads (titles, redaction). Without them a planned request is `capability.unavailable`.
        self._planning = planning
        self._execution = execution
        self._registry = registry
        self._plans = plans or PlanRepository()
        self._clock = clock
        self._audit = audit
        self._router = router
        self._executor = executor
        self._responder = responder
        self._replies = replies
        self._proposals = proposals
        self._window = window
        self._requests = requests or RequestRepository()
        self._conversations = conversations or ConversationRepository()
        self._background = background
        self._sync_timeout_s = sync_timeout_s
        self._detached_max = inline_detached_max_per_subject
        # One outbox per process, shared with the workflow repository: its stamps order a request's events.
        self._outbox = outbox or Outbox(engines, clock)
        self._finisher = finisher or RequestFinisher(
            audit, self._outbox, requests=self._requests, conversations=self._conversations
        )

    # --- steps 2-8: accept ----------------------------------------------------------------------------------

    async def submit(
        self,
        principal: Principal,
        body: RequestBody,
        *,
        tenant_settings: TenantSettings,
        request_id: str,
        trace_id: str,
        registry_revision: int,
        policy_revision: str,
        idempotency_key: str | None = None,
        accept_language: str | None = None,
        platform_budget: ExecutionBudget | None = None,
    ) -> RequestResult:
        if principal.subject_type == "service":
            # 05 §2.4: a machine's request is a structured call; there is nothing to classify and nobody to
            # confirm with, and it has no conversation. Refused before anything is read or written.
            if body.input is not None:
                raise PlatformError(
                    "request.invalid", "A machine sends no text.", details={"reason": "machine_text"}
                )
            if body.conversation_id is not None:
                raise PlatformError(
                    "request.invalid",
                    "A machine's request has no conversation.",
                    details={"reason": "machine_conversation"},
                )
        payload_hash = sha256_hex(canonical_json(body.model_dump(mode="json")))
        if idempotency_key is not None:
            replay = await self._replay(principal, idempotency_key, payload_hash)
            if replay is not None:
                return replay
        message = None if body.input is None else _redact(normalise_input(body.input.text))
        if self._background is not None:
            await self._refuse_too_many_detached(principal)

        ctx = build_request_context(
            principal,
            body,
            tenant_settings=tenant_settings,
            request_id=request_id,
            trace_id=trace_id,
            received_at=self._clock.now(),
            registry_revision=registry_revision,
            policy_revision=policy_revision,
            accept_language=accept_language,
            idempotency_key=idempotency_key,
            conversation_id=body.conversation_id,
            platform_budget=platform_budget,
        )
        if message is not None and body.conversation_id is not None:
            # Step 6. The placeholder never finds a record to confirm, so a message is always a request.
            await self._replies.pending_for(ctx.tenant_id, body.conversation_id, principal.subject_id)
        invoke_meta: dict[str, JsonValue] | None = None
        if body.invoke is not None:
            if body.invoke.proposal_id is not None:
                # The stored capability and arguments are filled in by `_accept`, which spends the proposal in
                # its own transaction, once the idempotency row is won (02 §13.7).
                invoke_meta = {"proposal_id": body.invoke.proposal_id}
            else:
                invoke_meta = {
                    "capability_id": body.invoke.capability_id,
                    "arguments": body.invoke.arguments or {},
                }

        try:
            ctx = await self._accept(ctx, body, message, payload_hash, invoke_meta)
        except _Duplicate:
            replay = await self._replay(principal, idempotency_key or "", payload_hash)
            if replay is None:  # the winner's row vanished between two statements: not a state to answer from
                raise PlatformError("internal.error") from None
            return replay
        return await self._serve(ctx, body, message)

    async def _refuse_too_many_detached(self, principal: Principal) -> None:
        """05 §2.2 step 9: a subject may have `AEP_INLINE_DETACHED_MAX_PER_SUBJECT` runs that outlived the
        wait — `running`, a deadline set, older than the wait (and not past their own deadline: a run that
        is, is no longer going). Counted before anything is written, so a refused call leaves no row."""
        now = self._clock.now()
        async with tenant_session(self._engines, principal.tenant_id) as conn:
            going = await self._requests.count_detached(
                conn,
                principal.tenant_id,
                principal.subject_id,
                created_before=now - timedelta(seconds=self._sync_timeout_s),
                now=now,
            )
        if going >= self._detached_max:
            raise PlatformError("rate_limit.exceeded", details={"reason": "detached_runs"})

    async def _serve(self, ctx: RequestContext, body: RequestBody, message: str | None) -> RequestResult:
        """Steps 9-10: run the request, as its own task when the application gave a task group to run it in,
        and wait for it as long as the call may wait."""
        if self._background is None:
            return await self.handle(ctx, body, message=message)
        task = self._background.create_task(self._detached(ctx, body, message))
        try:
            done = await asyncio.wait_for(asyncio.shield(task), self._sync_timeout_s)
        except TimeoutError:
            # Not finished: the run goes on by itself and persists its own result; the call answers with the
            # request as it stands now (`running`, a `202` to the route).
            return await self._current(ctx)
        if done.error is not None:
            raise done.error
        assert done.result is not None
        return done.result

    async def _detached(self, ctx: RequestContext, body: RequestBody, message: str | None) -> _Done:
        """`handle` in a task of the application's group. It never raises: an exception in a task group would
        cancel every other run in it, and a caller that left would never see it — it is logged by class name
        (`handle` has stored the failure), and handed to a waiter who is still there."""
        try:
            return _Done(result=await self.handle(ctx, body, message=message))
        except Exception as exc:
            if not isinstance(exc, PlatformError | _Rejected):
                _log.error("request.run_failed", request_id=ctx.request_id, error=type(exc).__name__)
            return _Done(error=exc)

    async def _current(self, ctx: RequestContext) -> RequestResult:
        async with tenant_session(self._engines, ctx.tenant_id) as conn:
            stored = await self._requests.get(conn, ctx.tenant_id, ctx.principal.subject_id, ctx.request_id)
            if stored is None:  # accepted a moment ago, in a transaction that committed
                raise PlatformError("internal.error")
            return await self.result(stored, conn=conn)

    async def _replay(self, principal: Principal, key: str, payload_hash: str) -> RequestResult | None:
        async with tenant_session(self._engines, principal.tenant_id) as conn:
            stored = await self._requests.by_idempotency_key(
                conn, principal.tenant_id, principal.subject_id, key
            )
            if stored is None:
                return None
            if stored.input_meta.get("payload_hash") != payload_hash:
                raise PlatformError("conflict.idempotency_mismatch")
            return await self.result(stored, conn=conn)

    async def _accept(
        self,
        ctx: RequestContext,
        body: RequestBody,
        message: str | None,
        payload_hash: str,
        invoke_meta: dict[str, JsonValue] | None,
    ) -> RequestContext:
        """Steps 5 and 7 in one transaction: the conversation, the request row, the user message, the audit
        event. Returns the context with the conversation id filled in."""
        principal = ctx.principal
        tenant_id = ctx.tenant_id
        now = ctx.received_at
        retention = timedelta(days=ctx.tenant_settings.retention.conversation_days)
        machine = principal.subject_type == "service"
        async with tenant_session(self._engines, tenant_id) as conn:
            conversation_id: str | None = None
            if not machine:
                if body.conversation_id is not None:
                    owned = await self._conversations.get(
                        conn, tenant_id, principal.subject_id, body.conversation_id
                    )
                    if owned is None:
                        raise PlatformError("resource.not_found")
                    conversation_id = owned.conversation_id
                else:
                    conversation_id = new_id(IdPrefix.CONVERSATION)
                    await self._conversations.create(
                        conn,
                        conversation_id=conversation_id,
                        tenant_id=tenant_id,
                        subject_id=principal.subject_id,
                        channel=ctx.channel,
                        title="",
                        now=now,
                        expires_at=now + retention,
                    )
            ctx = ctx.model_copy(update={"conversation_id": conversation_id})
            meta: dict[str, JsonValue] = {
                "payload_hash": payload_hash,
                "mode": body.mode,
                "options": {"route_only": body.options.route_only, "plan_only": body.options.plan_only},
            }
            if body.client_context:
                meta["client_context"] = body.client_context
            if invoke_meta is not None:
                meta["invoke"] = invoke_meta
            inserted = await self._requests.insert(
                conn,
                NewRequest(
                    request_id=ctx.request_id,
                    tenant_id=tenant_id,
                    subject_id=principal.subject_id,
                    conversation_id=conversation_id,
                    channel=ctx.channel,
                    origin=ctx.origin,
                    confirm_requested=ctx.confirm_requested,
                    initial_taint=Taint(),
                    idempotency_key=ctx.idempotency_key,
                    input_text=message or "",
                    input_meta=meta,
                    locale=ctx.locale,
                    timezone=ctx.timezone,
                    registry_revision=ctx.registry_revision,
                    policy_revision=ctx.policy_revision,
                    trace_id=ctx.trace_id,
                    created_at=now,
                ),
            )
            if not inserted:
                raise _Duplicate
            if body.invoke is not None and body.invoke.proposal_id is not None:
                # Only now, with the request row ours: a repeat of the same key never reaches this line, and
                # a refusal, or a failure of anything below, rolls the proposal's spending back with the row.
                consumed = await self._proposals.consume(
                    conn,
                    tenant_id=tenant_id,
                    subject_id=principal.subject_id,
                    proposal_id=body.invoke.proposal_id,
                    request_id=ctx.request_id,
                )
                invoke_meta = {
                    "proposal_id": body.invoke.proposal_id,
                    "capability_id": consumed.capability_id,
                    "arguments": consumed.arguments,
                }
                meta["invoke"] = invoke_meta
                ctx = ctx.model_copy(update={"taint": consumed.taint})
                await self._requests.record_proposal(
                    conn, tenant_id, ctx.request_id, initial_taint=consumed.taint, input_meta=meta
                )
            if conversation_id is not None:
                await self._conversations.append_message(
                    conn,
                    message_id=new_id(IdPrefix.MESSAGE),
                    conversation_id=conversation_id,
                    tenant_id=tenant_id,
                    request_id=ctx.request_id,
                    role="user",
                    content=message if message is not None else _invocation_label(invoke_meta),
                    content_meta={} if invoke_meta is None else {"invoke": _invocation_summary(invoke_meta)},
                    created_at=now,
                )
                await self._conversations.touch(
                    conn, tenant_id, conversation_id, updated_at=now, expires_at=now + retention
                )
            await self._requests.mark_running(
                conn,
                tenant_id,
                ctx.request_id,
                deadline=now + timedelta(seconds=ctx.budget.max_runtime_seconds),
            )
            await self._audit.emit(
                conn,
                AuditEvent(
                    tenant_id=tenant_id,
                    event_type="request.received",
                    outcome="success",
                    actor=ctx.actor_chain,
                    subject_id=principal.subject_id,
                    target={"type": "request", "id": ctx.request_id},
                    request_id=ctx.request_id,
                    trace_id=ctx.trace_id,
                    details={
                        "channel": ctx.channel,
                        "origin": ctx.origin,
                        "input": "text" if message is not None else "invoke",
                        "conversation_id": conversation_id,
                    },
                ),
            )
            await self._outbox.emit(
                conn,
                "request.accepted",
                tenant_id=tenant_id,
                request_id=ctx.request_id,
                trace_id=ctx.trace_id,
                data={"status": "running"},
            )
        return ctx

    # --- steps 9-10: run and persist ------------------------------------------------------------------------

    async def handle(
        self, ctx: RequestContext, body: RequestBody, *, message: str | None = None
    ) -> RequestResult:
        """Run the pipeline for an accepted request and store what came of it.

        `message` is the cleaned text of a text request; left out, it is computed from the body.
        """
        if message is None and body.input is not None:
            message = _redact(normalise_input(body.input.text))
        started = self._clock.now()
        outcome: _Outcome
        async with budget_scope(ctx.budget) as budget:
            try:
                async with asyncio.timeout(ctx.budget.max_runtime_seconds):
                    outcome = await self._run(ctx, body, message)
            except _Rejected as rejected:
                refused = _Outcome("refused", None, None, rejected.error.to_error_info())
                await self._finish(ctx, refused, budget.usage(), started)
                raise rejected.error from None
            except TimeoutError:
                outcome = _Outcome(
                    "failed", None, None, PlatformError("workflow.deadline_exceeded").to_error_info()
                )
            except PlatformError as exc:
                outcome = _Outcome("failed", None, None, exc.to_error_info())
            except Exception as exc:
                # A bug. The row must not stay `running` until the janitor finds it: store the failure, then
                # let the error layer answer 500.
                _log.error("request.pipeline_failed", request_id=ctx.request_id, error=type(exc).__name__)
                failed = _Outcome("failed", None, None, PlatformError("internal.error").to_error_info())
                await self._finish(ctx, failed, budget.usage(), started)
                raise
            usage = budget.usage()
        return await self._finish(outcome.ctx or ctx, outcome, usage, started)

    async def _run(self, ctx: RequestContext, body: RequestBody, message: str | None) -> _Outcome:
        window = ConversationContext.empty()
        if message is not None and ctx.conversation_id is not None:
            window = await self._window.load(ctx.conversation_id, ctx)
        try:
            routed = await self._router.route(ctx, body, message=message, window=window)
        except PlatformError as exc:
            if body.invoke is not None and exc.code in _STRUCTURED_REFUSALS:
                raise _Rejected(exc) from None
            raise
        decision = routed.decision
        # What routing decided about origin and taint is stored before anything runs, with the decision
        # itself and the clarification it asks, in one transaction (05 §2.3): a workflow resumed days later
        # rebuilds its context from this row and must find what routing found.
        ctx = ctx.model_copy(update={"origin": routed.origin, "taint": routed.taint})
        compound = decision.execution_mode == "compound"
        async with tenant_session(self._engines, ctx.tenant_id) as conn:
            await self._requests.record_routing(
                conn, ctx.tenant_id, ctx.request_id, decision, origin=ctx.origin, initial_taint=ctx.taint
            )
            if ctx.conversation_id is not None and _OFFERED_WORDING in decision.reason_codes:
                # The classifier worded this message, not the person (05 §2.3): from now on it is not among
                # the user's own words, and no later request grounds a value in it (05 §5.1).
                await self._conversations.mark_model_worded(conn, ctx.tenant_id, ctx.request_id)
            await self._audit.emit(conn, _routing_event(ctx, routed))
            await self._outbox.emit(
                conn,
                "routing.decided",
                tenant_id=ctx.tenant_id,
                request_id=ctx.request_id,
                trace_id=ctx.trace_id,
                data=_routing_data(decision),
            )
            if ctx.conversation_id is not None:
                if routed.pending is not None and not compound:
                    await self._conversations.set_pending_clarification(
                        conn, ctx.tenant_id, ctx.conversation_id, routed.pending
                    )
                elif routed.clear_pending or routed.pending is not None:
                    # A compound request's part question is kept once its run has started (02 §8.7 step 5);
                    # the one this message arrived to is used up now, whatever happens next.
                    await self._conversations.clear_pending_clarification(
                        conn, ctx.tenant_id, ctx.conversation_id
                    )
        offered = tuple(routed.offered)
        ends = status_for_decision(decision)
        if ends == "refused":
            error = decision.refusal or PlatformError("capability.not_found").to_error_info()
            return _Outcome(
                "refused",
                decision,
                None,
                error,
                text=self._responder.refusal_text(ctx, decision),
                ctx=ctx,
                offered=offered,
            )
        if ends == "waiting_input" and decision.clarification is not None:
            # The question is the answer: the request waits for the reply (02 §8.5).
            return _Outcome(
                "waiting_input",
                decision,
                None,
                None,
                text=decision.clarification.question,
                ctx=ctx,
                offered=offered,
            )
        planned = decision.execution_mode == "planned_multi_step"
        if body.options.route_only or (body.options.plan_only and not (planned or compound)):
            # Classify and route, then stop (02 §5.1). `plan_only` builds the plan of a planned or a compound
            # request (below); a workflow's arrives with WP-5.3, and a single read has none, so for those it
            # stops where `route_only` does.
            return _Outcome("completed", decision, None, None, ctx=ctx)
        if planned:
            return await self._planned(ctx, body, message, routed, window, offered)
        if compound:
            return await self._compound(ctx, body, message, routed, offered)
        # A structured call's own arguments; a message's are the decision's entities (05 §4.1).
        given = None if body.invoke is None or body.invoke.capability_id is None else body.invoke.arguments
        # The reply to a part's question continues that part (02 §8.5): a capability that takes the request's
        # message is given the part's wording followed by the reply, never the compound message.
        text = (
            message
            if routed.continued_part is None or message is None
            else f"{routed.continued_part}\n{message}"
        )
        executed = await self._executor.execute(ctx, decision, message=text, arguments=given or {})
        # What the result read taints the request's ending, as a planned request's outputs do (04 §7.2):
        # the assistant message then carries it, and a later turn that shows it starts tainted.
        ctx = ctx.model_copy(update={"taint": _joined(ctx.taint, executed.taint)})
        output = executed.output
        return _Outcome("completed", decision, output, None, text=output.text, ctx=ctx)

    async def _planned(
        self,
        ctx: RequestContext,
        body: RequestBody,
        message: str | None,
        routed: Routed,
        window: ConversationContext,
        offered: tuple[str, ...],
    ) -> _Outcome:
        """The planned path (see the module). Nothing runs before a plan validated, and the planner is never
        called again once a task has run: a failed step fails the request through `finalize_request`."""
        decision = routed.decision
        if self._planning is None or self._execution is None:
            raise PlatformError(
                "capability.unavailable", details={"reason": "planned_multi_step_not_available"}
            )
        if body.mode == "async" and not self._execution.durable_available:
            # `async` needs the durable engine (02 §5.1): refused before the planner is called, so no model
            # call is spent on a plan that could not start (05 §5.1).
            raise PlatformError("workflow.durable_engine_unavailable")
        text = message or ""
        # The user's own words, which alone may ground a number (02 §9.3): never the reworded goal.
        user_text = user_words(text, window)
        goal = planner_goal(routed, text, window)
        try:
            plan, report = await self._planning.plan(ctx, decision, goal=goal, user_text=user_text)
        except PlanRejected as rejected:
            if body.options.plan_only:
                # Showing the plan was what was asked: the refused plan is shown with its issues (05 §5.4).
                return _Outcome("completed", decision, None, None, ctx=ctx, offered=offered)
            error = rejected.to_error_info()
            return _Outcome("refused", decision, None, error, text=error.message, ctx=ctx, offered=offered)
        if body.options.plan_only:
            return _Outcome("completed", decision, None, None, ctx=ctx, offered=offered)
        handle = await self._execution.start(
            plan,
            report,
            ctx,
            source="planner",
            requested_mode=body.mode,
            stored=True,
            usage=current_budget().usage(),
        )
        if handle.engine != "inline":
            # A model-written plan only reads and runs inline (05 §6.5); no durable engine is built before
            # WP-5.2, whose hand-over will leave the request open here. Never a completion nobody ran.
            raise PlatformError("internal.error", details={"reason": "planned_run_not_inline"})
        await handle.wait()
        # The run's ending has finished the request (`finalize_request`) and `_finish` writes nothing. This is
        # what is written only when that ending could not be, so the request never stays open.
        lost = PlatformError("internal.error", details={"reason": "run_not_finished"}).to_error_info()
        return _Outcome("failed", decision, None, lost, ctx=ctx, offered=offered)

    async def _compound(
        self,
        ctx: RequestContext,
        body: RequestBody,
        message: str | None,
        routed: Routed,
        offered: tuple[str, ...],
    ) -> _Outcome:
        """The compound path (see the module). Each part was routed and authorised as the caller by routing;
        here the runnable ones become one plan of reads, which the validator and then the engine hold to the
        same rules as any plan, inside the request's one budget."""
        decision = routed.decision
        if self._validator is None or self._execution is None or self._registry is None:
            raise PlatformError("capability.unavailable", details={"reason": "compound_not_available"})
        if body.mode == "async" and not self._execution.durable_available:
            # `async` needs the durable engine (02 §5.1): refused before a plan is built or stored.
            raise PlatformError("workflow.durable_engine_unavailable")
        snapshot = await self._registry.current()
        plan = compile_compound(decision.parts, snapshot, ctx, goal=message or "")
        report = await self._validator.validate(plan, ctx, source="compound")
        if not report.valid:
            # Routing sends only reads that passed the table: a plan of them that fails is the platform's
            # defect, not the user's. Codes and task ids only — an issue never carries a value (02 §9.3).
            _log.error(
                "compound.plan_invalid",
                request_id=ctx.request_id,
                issues=[(issue.code, issue.task_id, issue.details.get("reason")) for issue in report.issues],
            )
            raise PlatformError("internal.error", details={"reason": "compound_plan_invalid"})
        plan = self._validator.normalise(plan, report)
        if body.options.plan_only:
            # Showing the plan was what was asked (05 §5.4): stored `validated`; nothing runs, nothing is
            # asked of the user later.
            async with tenant_session(self._engines, ctx.tenant_id) as conn:
                await self._plans.insert(
                    conn,
                    plan=plan,
                    report=report,
                    tenant_id=ctx.tenant_id,
                    request_id=ctx.request_id,
                    source="compound",
                    source_ref=None,
                    status="validated",
                    created_at=self._clock.now(),
                )
            return _Outcome("completed", decision, None, None, ctx=ctx, offered=offered)
        handle = await self._execution.start(
            plan,
            report,
            ctx,
            source="compound",
            requested_mode=body.mode,
            usage=current_budget().usage(),
        )
        if routed.pending is not None and ctx.conversation_id is not None:
            # The first part that asks for a value, kept once the run has started (02 §8.7 step 5): the
            # reply continues it as an ordinary request.
            async with tenant_session(self._engines, ctx.tenant_id) as conn:
                await self._conversations.set_pending_clarification(
                    conn, ctx.tenant_id, ctx.conversation_id, routed.pending
                )
        if handle.engine != "inline":
            # Every part only reads, so the run is inline unless `async` asked otherwise; no durable engine is
            # built before WP-5.2. Never a completion nobody ran.
            raise PlatformError("internal.error", details={"reason": "compound_run_not_inline"})
        await handle.wait()
        lost = PlatformError("internal.error", details={"reason": "run_not_finished"}).to_error_info()
        return _Outcome("failed", decision, None, lost, ctx=ctx, offered=offered)

    async def _finish(
        self, ctx: RequestContext, outcome: _Outcome, usage_so_far: UsageSummary, started: datetime
    ) -> RequestResult:
        """Step 10, the one way every request ends (`RequestFinisher`, shared with `finalize_request` and the
        janitor). A request another ending closed first is read back as that ending left it."""
        completed_at = self._clock.now()
        latency_ms = max(0, int((completed_at - started).total_seconds() * 1000))
        decision = outcome.decision
        ending = Ending(
            tenant_id=ctx.tenant_id,
            request_id=ctx.request_id,
            subject_id=ctx.principal.subject_id,
            conversation_id=ctx.conversation_id,
            actor_chain=ctx.actor_chain,
            trace_id=ctx.trace_id,
            received_at=ctx.received_at,
            retention_days=ctx.tenant_settings.retention.conversation_days,
            status=outcome.status,
            output=outcome.output,
            error=outcome.error,
            usage=usage_so_far.model_copy(update={"latency_ms": latency_ms}),
            completed_at=completed_at,
            text=outcome.text,
            taint=ctx.taint,
            offered=outcome.offered,
            execution_mode=None if decision is None else decision.execution_mode,
            reason_codes=() if decision is None else tuple(decision.reason_codes),
        )
        async with tenant_session(self._engines, ctx.tenant_id) as conn:
            await self._finisher.finish(conn, ending)
            stored = await self._requests.get(conn, ctx.tenant_id, ctx.principal.subject_id, ctx.request_id)
            if stored is None:  # written a statement ago, in this transaction
                raise PlatformError("internal.error")
            return await self.result(stored, conn=conn)

    # --- reading ------------------------------------------------------------------------------------------

    async def find(self, principal: Principal, request_id: str) -> StoredRequest | None:
        """See `find_request`: what `GET /v1/requests/{id}` asks the engine about."""
        return await find_request(self._engines, self._requests, principal, request_id)

    async def get(self, principal: Principal, request_id: str) -> RequestResult:
        """The current result of the caller's own request. One query, one answer for "not yours", "not in
        your tenant" and "no such request"."""
        async with tenant_session(self._engines, principal.tenant_id) as conn:
            stored: StoredRequest | None = await self._requests.get(
                conn, principal.tenant_id, principal.subject_id, request_id
            )
            if stored is None:
                raise PlatformError("resource.not_found")
            return await self.result(stored, conn=conn)

    async def result(self, stored: StoredRequest, *, conn: AsyncConnection | None = None) -> RequestResult:
        """The request as the API answers it (02 §5.2), with its run — `workflow` — when it has one: on the
        answer to `POST /v1/requests` and on `GET /v1/requests/{id}` alike. The caller has decided the reader
        may see the request; its run is the request's, so the same decision covers it."""
        workflow = None
        if stored.workflow_id is not None and self._workflow_views is not None:
            workflow = await self._workflow_views.of(stored.workflow_id, stored.tenant_id, conn=conn)
        result = to_result(stored, workflow=workflow)
        if _shows_plan(stored):
            result = result.model_copy(update={"plan": await self._plan_view(stored, conn=conn)})
        return result

    async def _plan_view(self, stored: StoredRequest, *, conn: AsyncConnection | None) -> PlanView | None:
        """`RequestResult.plan` of a `plan_only` planned request (02 §5.2): its last stored attempt, each task
        with its capability's title and its literal input redacted as `task_runs` would show it."""
        mode = stored.routing.execution_mode if stored.routing is not None else ""
        source = _PLAN_SOURCES.get(mode, "planner")
        if conn is None:
            async with tenant_session(self._engines, stored.tenant_id) as own:
                row = await self._plans.latest_for_request(
                    own, stored.tenant_id, stored.request_id, source=source
                )
        else:
            row = await self._plans.latest_for_request(
                conn, stored.tenant_id, stored.request_id, source=source
            )
        if row is None:
            return None
        snapshot = None if self._registry is None else await self._registry.current()
        return plan_view(row, snapshot)


async def find_request(
    engines: Engines, repository: RequestRepository, principal: Principal, request_id: str
) -> StoredRequest | None:
    """The caller's own request — or, when it is not theirs, the tenant's request of that id, read only so
    that the policy decision is recorded about whose it is (`request.read` is the owner's, 02 §12.3); None
    when the tenant has no request of that id, and then nothing is asked (02 §12.5)."""
    async with tenant_session(engines, principal.tenant_id) as conn:
        own = await repository.get(conn, principal.tenant_id, principal.subject_id, request_id)
        if own is not None:
            return own
        return await repository.get_in_tenant(conn, principal.tenant_id, request_id)


def planner_goal(routed: Routed, message: str, window: ConversationContext) -> str:
    """The planner's goal (05 §5.1 item 7). After a clarification ("Which quarters should I compare?" —
    "Q2 and Q3"): the user message of the request that asked, a line break, then the reply — both the user's
    own words, and the reply alone says with what but not what to do; the reply alone when that message is no
    longer in the window. When the question was asked for a part of a compound request, the part's wording
    and the reply — never the whole message, which held other requests (`Routed.continued_part`). Otherwise
    the classifier's stand-alone wording, else the message. Not stored."""
    if routed.continued_part is not None:
        return f"{routed.continued_part}\n{message}"
    if routed.answered_request_id is not None:
        asked = next(
            (
                m.content
                for m in window.messages
                if m.role == "user" and m.request_id == routed.answered_request_id
            ),
            None,
        )
        return f"{asked}\n{message}" if asked else message
    return routed.standalone_text or message


def _shows_plan(stored: StoredRequest) -> bool:
    """A completed `plan_only` request that routed to the planner, or to the parts of a compound request,
    shows its plan (02 §5.1, §5.2)."""
    options = stored.input_meta.get("options")
    return (
        stored.status == "completed"
        and isinstance(options, dict)
        and options.get("plan_only") is True
        and stored.routing is not None
        and stored.routing.execution_mode in _PLAN_SOURCES
    )


def _task_view(task: PlanTask, snapshot: RegistrySnapshot | None, *, accepted: bool) -> PlanTaskView:
    """One task of a stored plan. A task whose capability the validator did not accept (check 3, or the
    version check 4 reads) is shown by the id as it was written, with no title looked up and no input: a
    refused plan never says what exists outside the list the planner was given (02 §5.2)."""
    bindings = {name: b.model_dump(mode="json") for name, b in task.input_bindings.items()}
    if not accepted:
        return PlanTaskView(
            task_id=task.task_id,
            capability_id=task.capability_id,
            title=task.capability_id,
            depends_on=list(task.depends_on),
            input={},
            input_bindings=bindings,
        )
    view = None
    if snapshot is not None:
        try:
            view = snapshot.capability(task.capability_id, task.capability_version)
        except PlatformError:
            view = None  # a version stopped since: the task is shown by its capability id
    fields = [] if view is None else list(view.redact_input_fields)
    tool = None if view is None or snapshot is None else tool_of(snapshot, view)
    fields += [] if tool is None else [f for f in tool.redact_input_fields if f not in fields]
    shown = redact(dict(task.input), field_paths=fields).value
    return PlanTaskView(
        task_id=task.task_id,
        capability_id=task.capability_id,
        title=view.title if view is not None else task.capability_id,
        depends_on=list(task.depends_on),
        input=shown if isinstance(shown, dict) else {},
        input_bindings=bindings,
    )


def plan_view(row: PlanRow, snapshot: RegistrySnapshot | None) -> PlanView:
    """A stored plan as `RequestResult.plan` shows it. A task of a refused attempt that does not read as a
    plan task is left out; the issues say what was wrong with it. Titles and redaction fields are looked up
    only for the tasks the validator resolved a capability version for (`resolved_versions`: checks 3 and 4
    accepted them); any other task is shown by its id as written."""
    report = PlanValidationReport.model_validate(row.validation)
    written = row.plan.get("tasks")
    tasks: list[PlanTaskView] = []
    for item in written if isinstance(written, list) else []:
        try:
            task = PlanTask.model_validate(item)
        except ValueError:
            continue
        tasks.append(_task_view(task, snapshot, accepted=task.task_id in report.resolved_versions))
    return PlanView(
        plan_id=row.plan_id,
        source=row.source,
        tasks=tasks,
        validation=PlanValidationView(
            valid=report.valid,
            issues=list(report.issues),
            approvals_required=list(report.approvals_required),
            estimated=dict(report.estimated),
        ),
    )


def _invocation_summary(invoke: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """What the conversation keeps of a structured call: which capability, never its arguments."""
    summary: dict[str, JsonValue] = {}
    for name in ("capability_id", "proposal_id"):
        if name in invoke:
            summary[name] = invoke[name]
    return summary


def _invocation_label(invoke: Mapping[str, JsonValue] | None) -> str:
    """The user message of a request that has no text: a structured call. Written by the platform, not the
    person, and the same in every locale."""
    if invoke is None:
        return ""
    target = invoke.get("capability_id") or invoke.get("proposal_id")
    return f"invoke: {target}"
