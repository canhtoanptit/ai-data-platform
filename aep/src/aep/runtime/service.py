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
"""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

import structlog
from pydantic import JsonValue

from aep.common.budget import budget_scope
from aep.common.clock import Clock
from aep.common.errors import ErrorInfo, PlatformError
from aep.common.hashing import canonical_json, sha256_hex
from aep.common.ids import IdPrefix, new_id
from aep.common.ports import ConfirmationReplies, ProposalStore
from aep.common.request_models import RequestBody, RequestOutput, RequestResult
from aep.common.routing_types import Routed, RoutingDecision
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
from aep.observability.audit import AuditEmitter, AuditEvent, Outcome
from aep.runtime.context import build_request_context
from aep.runtime.outcomes import status_for_decision
from aep.runtime.ports import Executor, Responder, Router
from aep.runtime.results import to_result
from aep.storage.engine import Engines
from aep.storage.repositories.requests import (
    NewRequest,
    RequestRepository,
    StoredRequest,
    StoredStatus,
)
from aep.storage.session import tenant_session

_log = structlog.get_logger(__name__)

# The assistant message's `content_meta` keys this module writes (03 §5): what a later turn reads back.
_MESSAGE_ROLE_ASSISTANT: Final = "assistant"
# A completion must sort after the user message of the same request even when a test's clock is fixed.
_MESSAGE_GAP: Final = timedelta(milliseconds=1)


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


def _redact(text: str) -> str:
    """Where secret redaction drops in (WP-6.4, 05 §2.2 step 8). The text stored and used downstream is what
    this returns; until the guard stage exists nothing is removed, and nothing is logged either way."""
    return text


# What a structured call's routing may refuse with an HTTP answer of its own (02 §5.1).
_STRUCTURED_REFUSALS: Final = frozenset({"capability.not_found", "request.invalid"})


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
        },
    )


def _audit_outcome(status: StoredStatus) -> Outcome:
    if status in ("completed", "waiting_input", "waiting_approval"):
        return "success"
    return "denied" if status == "refused" else "failure"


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
    ) -> None:
        self._engines = engines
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
        return to_result(stored)

    async def _replay(self, principal: Principal, key: str, payload_hash: str) -> RequestResult | None:
        async with tenant_session(self._engines, principal.tenant_id) as conn:
            stored = await self._requests.by_idempotency_key(
                conn, principal.tenant_id, principal.subject_id, key
            )
        if stored is None:
            return None
        if stored.input_meta.get("payload_hash") != payload_hash:
            raise PlatformError("conflict.idempotency_mismatch")
        return to_result(stored)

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
        async with tenant_session(self._engines, ctx.tenant_id) as conn:
            await self._requests.record_routing(
                conn, ctx.tenant_id, ctx.request_id, decision, origin=ctx.origin, initial_taint=ctx.taint
            )
            await self._audit.emit(conn, _routing_event(ctx, routed))
            if ctx.conversation_id is not None:
                if routed.pending is not None:
                    await self._conversations.set_pending_clarification(
                        conn, ctx.tenant_id, ctx.conversation_id, routed.pending
                    )
                elif routed.clear_pending:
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
        if body.options.route_only or body.options.plan_only:
            # Classify and route, then stop (02 §5.1). The plan `plan_only` also builds arrives with the
            # planner (WP-4.3): until then it stops where `route_only` does.
            return _Outcome("completed", decision, None, None, ctx=ctx)
        # A structured call's own arguments; a message's are the decision's entities (05 §4.1).
        given = None if body.invoke is None or body.invoke.capability_id is None else body.invoke.arguments
        output = await self._executor.execute(ctx, decision, message=message, arguments=given or {})
        return _Outcome("completed", decision, output, None, text=output.text, ctx=ctx)

    async def _finish(
        self, ctx: RequestContext, outcome: _Outcome, usage_so_far: UsageSummary, started: datetime
    ) -> RequestResult:
        completed_at = self._clock.now()
        latency_ms = max(0, int((completed_at - started).total_seconds() * 1000))
        usage = usage_so_far.model_copy(update={"latency_ms": latency_ms})
        text = outcome.text
        if text is None and outcome.error is not None:
            text = outcome.error.message
        retention = timedelta(days=ctx.tenant_settings.retention.conversation_days)
        async with tenant_session(self._engines, ctx.tenant_id) as conn:
            await self._requests.finish(
                conn,
                ctx.tenant_id,
                ctx.request_id,
                status=outcome.status,
                result=outcome.output,
                error=outcome.error,
                usage=usage,
                completed_at=completed_at,
            )
            if ctx.conversation_id is not None and text is not None:
                meta: dict[str, JsonValue] = {"status": outcome.status}
                if outcome.output is not None:
                    if outcome.output.interpretation is not None:
                        meta["interpretation"] = outcome.output.interpretation
                    if outcome.output.citations:
                        meta["citations"] = [c.model_dump(mode="json") for c in outcome.output.citations]
                if ctx.taint.untrusted_content:
                    meta["taint"] = ctx.taint.model_dump(mode="json")
                if outcome.offered:
                    # The sentences this answer put in the user's mouth: what a later message equal to one of
                    # them is recognised by (05 §2.3).
                    meta["offered"] = list(outcome.offered)
                at = max(completed_at, ctx.received_at + _MESSAGE_GAP)
                await self._conversations.append_message(
                    conn,
                    message_id=new_id(IdPrefix.MESSAGE),
                    conversation_id=ctx.conversation_id,
                    tenant_id=ctx.tenant_id,
                    request_id=ctx.request_id,
                    role=_MESSAGE_ROLE_ASSISTANT,
                    content=text,
                    content_meta=meta,
                    created_at=at,
                )
                await self._conversations.touch(
                    conn, ctx.tenant_id, ctx.conversation_id, updated_at=at, expires_at=at + retention
                )
            details: dict[str, JsonValue] = {
                "status": outcome.status,
                "error_code": None if outcome.error is None else outcome.error.code,
                "execution_mode": None if outcome.decision is None else outcome.decision.execution_mode,
                "reason_codes": [] if outcome.decision is None else list(outcome.decision.reason_codes),
                "model_calls": usage.model_calls,
                "tool_calls": usage.tool_calls,
                "latency_ms": latency_ms,
            }
            await self._audit.emit(
                conn,
                AuditEvent(
                    tenant_id=ctx.tenant_id,
                    event_type="request.completed",
                    outcome=_audit_outcome(outcome.status),
                    actor=ctx.actor_chain,
                    subject_id=ctx.principal.subject_id,
                    target={"type": "request", "id": ctx.request_id},
                    request_id=ctx.request_id,
                    trace_id=ctx.trace_id,
                    details=details,
                ),
            )
            stored = await self._requests.get(conn, ctx.tenant_id, ctx.principal.subject_id, ctx.request_id)
        if stored is None:  # written a statement ago, in this transaction
            raise PlatformError("internal.error")
        return to_result(stored)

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
        return to_result(stored)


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
