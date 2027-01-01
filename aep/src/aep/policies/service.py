"""`PolicyService`: the one place that builds a policy input, asks the decision point and records the answer.

`authorize(action, resource, ctx, …)` assembles the full input of 02 §12.1 — every key present, `null` where
it does not apply. `subject.permissions` comes from the permission resolver (02 §12.2), so the operator rule
and a machine's ceiling are applied to whatever context a caller hands in; `subject.operator` from
`is_operator(tenant)`; `context.data_residency` from the tenant row; `context.tenant_settings`, `origin`,
`confirm_requested` and `taint` from the context. Nothing else in the codebase builds a policy input.

Every decision is recorded (03 §6): a `runtime.policy_decisions` row with its id, the SHA-256 of the canonical
input, **the input itself** — or `null` when `AEP_POLICY_INPUT_RETENTION_DAYS` is 0 — and the latency, in the
subject's tenant. A denial, or an allow that carries an approval or confirmation obligation, is also audited
as `policy.evaluated` in the same transaction; a plain allow is in the table only. A decision that cannot be
recorded is not given: `policy.unavailable`, fail closed. Decisions are never cached: approval state and time
are inputs (only permission resolution is cached, by the resolver).

`require` raises `policy.denied` when `allow` is false. Its `details` carry the `decision_id`, which stays on
the server with every other detail, and one **public** reason: the reasons the engine gave are stored with
the decision and never sent (02 §12.4); what a caller is told is the short code WP-1.5 fixed for the
administrative refusals (02 §4.1) — `service.not_permitted`, `scope.operator_only`, `permission`,
`change.self`, `change.not_requester`, `lock.self`, `baseline.self_approval` — chosen from the reasons by
`public_reason`, in the order those checks ran before the engine decided them. A route whose WP-1.5 check was
one yes-or-no "is this an operator" (enabling a pack, a service client, the operator's settings keys, a held
change of the operator plane, the operator queue) answered `scope.operator_only` for every refusal but a
machine's; it passes `refused_as="scope.operator_only"` and its callers are told exactly that again.

`check(...)` builds the same input and asks the same engine — a *question*, not a decision (02 §12.5): it
stores nothing, audits nothing and counts `aep_policy_checks_total{action, allow}`. It is for filtering a list
the caller did not name the items of (`GET /v1/capabilities`, `GET /v1/agents`; the router's look at an
intent's candidates and the access explanation later); whatever it lets through is decided again, and
recorded, when the caller acts on it. `tests/unit/test_policy_check_guard.py` names the modules that may call
it.
`record_platform_denial` stores a decision the platform made before asking the engine (`tenant.suspended`,
`subject.locked`, `authz.expired`, 02 §12.4) with the same row and the same audit event.
"""

import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime
from typing import Final, Literal, Protocol

import structlog
from pydantic import JsonValue
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.approvals import ApprovalContext
from aep.common.clock import Clock, format_timestamp
from aep.common.errors import PlatformError
from aep.common.hashing import canonical_json, sha256_hex
from aep.common.ids import IdPrefix, new_id
from aep.common.settings import Settings
from aep.common.types import ActingAgent, ContractModel, RequestContext
from aep.observability import counters
from aep.observability.audit import AuditEmitter, AuditEvent
from aep.policies.denials import REPEATS_COUNTER, DenialFolder, DenialKey
from aep.policies.models import (
    Confirmation,
    Obligations,
    PolicyAction,
    PolicyContext,
    PolicyDecision,
    PolicyInput,
    PolicyResource,
    PolicySubject,
    PolicyTaint,
    RequireApproval,
    RequireConfirmation,
    TenantPolicySettings,
)
from aep.policies.ports import PolicyDecisionPoint
from aep.policies.scopes import is_operator
from aep.storage.engine import Engines
from aep.storage.session import tenant_session
from aep.storage.tables import policy_decisions

_log = structlog.get_logger(__name__)

DECISIONS_COUNTER: Final = "aep_policy_decisions_total"
CHECKS_COUNTER: Final = "aep_policy_checks_total"
PLATFORM_REASONS: Final = frozenset({"tenant.suspended", "subject.locked", "authz.expired"})

# What a caller is told when the engine refuses (02 §4.1, §12.4): the administrative refusals' public codes,
# in the order WP-1.5's checks ran — a machine first, then the operator plane, then the permission, then the
# separation of duties. Every other reason maps to `permission`, the code an administrative route has always
# answered for "you may not". `permission.missing`, `tenant.mismatch`, `owner.mismatch` … are never sent.
_PUBLIC_FIRST: Final = ("service.not_permitted", "scope.operator_only")
_PUBLIC_SEPARATION: Final = ("change.self", "change.not_requester", "lock.self", "baseline.self_approval")
_PUBLIC_MESSAGES: Final[Mapping[str, str]] = {
    "service.not_permitted": "A machine does not administer.",
    "change.self": "A change is decided by someone other than the person who asked for it.",
    "change.not_requester": "Only the person who asked for a change can withdraw it.",
    "lock.self": "Nobody locks or unlocks themselves, and whoever set a lock does not lift it.",
}


def public_reason(reasons: Sequence[str]) -> str:
    for reason in _PUBLIC_FIRST:
        if reason in reasons:
            return reason
    if "permission.missing" in reasons:
        return "permission"
    for reason in _PUBLIC_SEPARATION:
        if reason in reasons:
            return reason
    return "permission"


def denied(decision: PolicyDecision, refused_as: str | None = None) -> PlatformError:
    """`403 policy.denied` for a decision that did not allow; `refused_as`, when given, is the public reason
    of every refusal but a machine's."""
    reason = public_reason(decision.reasons)
    if refused_as is not None and reason != "service.not_permitted":
        reason = refused_as
    return PlatformError(
        "policy.denied",
        _PUBLIC_MESSAGES.get(reason),
        details={"decision_id": decision.decision_id, "reason": reason},
    )


class PermissionSource(Protocol):
    """`aep.policies.permissions.PermissionResolver`, as the service needs it."""

    async def resolve(
        self,
        tenant_id: str,
        principals: Sequence[str],
        *,
        subject_type: Literal["user", "service"] = "user",
    ) -> frozenset[str]: ...


ResidencyLookup = Callable[[str], Awaitable[str]]


class DecisionRecord(ContractModel):
    """A row of `runtime.policy_decisions` (03 §6)."""

    decision_id: str
    tenant_id: str
    request_id: str | None
    subject_id: str
    action: str
    resource_type: str
    resource_id: str
    allow: bool
    reasons: list[str]
    obligations: dict[str, JsonValue]
    policy_revision: str
    input_hash: str
    input: dict[str, JsonValue] | None
    opa_decision_id: str | None
    latency_ms: int
    created_at: datetime


class DecisionRecorder(Protocol):
    async def record(self, record: DecisionRecord, event: AuditEvent | None) -> None:
        """Store the decision, and its audit event when it has one, in one transaction of its tenant."""
        ...


class DatabaseDecisionRecorder:
    """On the request-path role, in the subject's tenant session: forced row security holds the row to it."""

    def __init__(self, engines: Engines, audit: AuditEmitter) -> None:
        self._engines = engines
        self._audit = audit

    async def record(self, record: DecisionRecord, event: AuditEvent | None) -> None:
        async with tenant_session(self._engines, record.tenant_id) as conn:
            await insert_decision(conn, record)
            if event is not None:
                await self._audit.emit(conn, event)


async def insert_decision(conn: AsyncConnection, record: DecisionRecord) -> None:
    await conn.execute(insert(policy_decisions).values(**record.model_dump()))


def input_hash(document: Mapping[str, JsonValue]) -> str:
    """SHA-256 of the canonical input, hex: what a replay recomputes to know it has the same input."""
    return sha256_hex(canonical_json(document))


def client_id(ctx: RequestContext) -> str | None:
    """The registered client of a machine — the part after `service:` of its first principal — and null for a
    person (02 §12.1)."""
    first = ctx.principal.principals()[0]
    return first.removeprefix("service:") if ctx.principal.subject_type == "service" else None


class PolicyService:
    def __init__(
        self,
        pdp: PolicyDecisionPoint,
        recorder: DecisionRecorder,
        permissions: PermissionSource,
        residency: ResidencyLookup,
        settings: Settings,
        clock: Clock,
        *,
        id_factory: Callable[[str], str] = new_id,
        monotonic: Callable[[], float] = time.perf_counter,
        folder: DenialFolder | None = None,
    ) -> None:
        self._pdp = pdp
        self._folder = folder
        self._recorder = recorder
        self._permissions = permissions
        self._residency = residency
        self._settings = settings
        self._clock = clock
        self._new_id = id_factory
        self._monotonic = monotonic

    @property
    def pdp(self) -> PolicyDecisionPoint:
        return self._pdp

    async def build_input(
        self,
        action: str,
        resource: PolicyResource,
        ctx: RequestContext,
        *,
        approval: ApprovalContext | None = None,
        acting_agent: ActingAgent | None = None,
        arguments_summary: Mapping[str, JsonValue] | None = None,
        execution_mode: str | None = None,
        confirmation: Confirmation = "none",
        compensation: bool = False,
    ) -> PolicyInput:
        principal = ctx.principal
        permissions = await self._permissions.resolve(
            principal.tenant_id, principal.principals(), subject_type=principal.subject_type
        )
        approvals = ctx.tenant_settings.approvals
        return PolicyInput(
            subject=PolicySubject(
                type=principal.subject_type,
                id=principal.subject_id,
                client_id=client_id(ctx),
                tenant_id=principal.tenant_id,
                operator=is_operator(principal.tenant_id, self._settings),
                roles=sorted(principal.roles),
                groups=sorted(principal.groups),
                attributes=dict(principal.attributes),
                permissions=sorted(permissions),
            ),
            # A copy: the record must not change when the context's chain grows afterwards.
            actor_chain=[actor.model_copy() for actor in ctx.actor_chain],
            action=PolicyAction(name=action),
            resource=resource,
            context=PolicyContext(
                request_id=ctx.request_id,
                channel=ctx.channel,
                execution_mode=execution_mode,
                environment=self._settings.env,
                time=format_timestamp(self._clock.now()),
                tenant_settings=TenantPolicySettings(
                    r2_requires_approval=approvals.r2_requires_approval,
                    r3_dual_control=approvals.r3_dual_control,
                ),
                taint=PolicyTaint(untrusted_content=ctx.taint.untrusted_content),
                origin=ctx.origin,
                confirm_requested=ctx.confirm_requested,
                compensation=compensation,
                confirmation=confirmation,
                acting_agent=acting_agent,
                approval=approval,
                arguments_summary=None if arguments_summary is None else dict(arguments_summary),
                data_residency=await self._residency(principal.tenant_id),
            ),
        )

    async def authorize(
        self,
        action: str,
        resource: PolicyResource,
        ctx: RequestContext,
        *,
        approval: ApprovalContext | None = None,
        acting_agent: ActingAgent | None = None,
        arguments_summary: Mapping[str, JsonValue] | None = None,
        execution_mode: str | None = None,
        confirmation: Confirmation = "none",
        compensation: bool = False,
    ) -> PolicyDecision:
        """A decision: asked, recorded (and audited when it denies or carries an obligation), counted."""
        request = await self.build_input(
            action,
            resource,
            ctx,
            approval=approval,
            acting_agent=acting_agent,
            arguments_summary=arguments_summary,
            execution_mode=execution_mode,
            confirmation=confirmation,
            compensation=compensation,
        )
        started = self._monotonic()
        decision = await self._pdp.evaluate(request)
        latency_ms = max(0, round((self._monotonic() - started) * 1000))
        opa_id = getattr(decision, "opa_decision_id", None)
        return await self._record(
            request,
            PolicyDecision(**decision.model_dump(include=set(PolicyDecision.model_fields))),
            ctx,
            latency_ms,
            opa_id if isinstance(opa_id, str) else None,
        )

    async def check(
        self,
        action: str,
        resource: PolicyResource,
        ctx: RequestContext,
        *,
        approval: ApprovalContext | None = None,
        acting_agent: ActingAgent | None = None,
        arguments_summary: Mapping[str, JsonValue] | None = None,
        execution_mode: str | None = None,
        confirmation: Confirmation = "none",
        compensation: bool = False,
    ) -> PolicyDecision:
        """A question (02 §12.5): the same input and engine as `authorize`, nothing stored, nothing audited;
        counted as `aep_policy_checks_total`. Its answer authorises nothing and has no `decision_id`."""
        request = await self.build_input(
            action,
            resource,
            ctx,
            approval=approval,
            acting_agent=acting_agent,
            arguments_summary=arguments_summary,
            execution_mode=execution_mode,
            confirmation=confirmation,
            compensation=compensation,
        )
        decision = await self._pdp.evaluate(request)
        counters.inc(CHECKS_COUNTER, action=action, allow=str(decision.allow).lower())
        return PolicyDecision(
            **decision.model_dump(include=set(PolicyDecision.model_fields) - {"decision_id"})
        )

    async def require(
        self,
        action: str,
        resource: PolicyResource,
        ctx: RequestContext,
        *,
        approval: ApprovalContext | None = None,
        acting_agent: ActingAgent | None = None,
        arguments_summary: Mapping[str, JsonValue] | None = None,
        execution_mode: str | None = None,
        confirmation: Confirmation = "none",
        compensation: bool = False,
        refused_as: str | None = None,
    ) -> PolicyDecision:
        decision = await self.authorize(
            action,
            resource,
            ctx,
            approval=approval,
            acting_agent=acting_agent,
            arguments_summary=arguments_summary,
            execution_mode=execution_mode,
            confirmation=confirmation,
            compensation=compensation,
        )
        if not decision.allow:
            raise denied(decision, refused_as)
        return decision

    async def record_platform_denial(
        self, action: str, resource: PolicyResource, ctx: RequestContext, reason: str
    ) -> PolicyDecision:
        """A denial the platform decided before the engine was asked (02 §12.4): stored and audited like any
        other, so a refusal looks the same wherever it was decided. The engine is not asked — such a denial
        must not depend on it being reachable — and the revision is the one this process last served."""
        if reason not in PLATFORM_REASONS:
            raise ValueError(f"{reason!r} is not a reason the platform decides (02 §12.4)")
        request = await self.build_input(action, resource, ctx)
        decision = PolicyDecision(
            allow=False,
            reasons=[reason],
            obligations=_no_obligations(),
            policy_revision=ctx.policy_revision,
        )
        return await self._record(request, decision, ctx, 0, None)

    async def _record(
        self,
        request: PolicyInput,
        decision: PolicyDecision,
        ctx: RequestContext,
        latency_ms: int,
        opa_decision_id: str | None,
    ) -> PolicyDecision:
        document = request.document()
        key: DenialKey | None = None
        if not decision.allow and self._folder is not None:
            # A repeated denial is folded (02 §12.5): nothing written in the request, the first one's id.
            key, first = self._folder.repeat_of(
                DenialKey(
                    ctx.tenant_id,
                    ctx.principal.subject_id,
                    request.action.name,
                    request.resource.type,
                    request.resource.id,
                    tuple(decision.reasons),
                )
            )
            if first is not None:
                self._count(request.action.name, decision)
                counters.inc(REPEATS_COUNTER, action=request.action.name)
                _log.info("policy.denied_repeat", action=request.action.name, decision_id=first)
                return decision.model_copy(update={"decision_id": first})
        decision = decision.model_copy(update={"decision_id": self._new_id(IdPrefix.POLICY_DECISION)})
        assert decision.decision_id is not None
        record = DecisionRecord(
            decision_id=decision.decision_id,
            tenant_id=ctx.tenant_id,
            request_id=ctx.request_id,
            subject_id=ctx.principal.subject_id,
            action=request.action.name,
            resource_type=request.resource.type,
            resource_id=request.resource.id,
            allow=decision.allow,
            reasons=list(decision.reasons),
            obligations=decision.obligations.model_dump(mode="json"),
            policy_revision=decision.policy_revision,
            input_hash=input_hash(document),
            input=document if self._settings.policy_input_retention_days > 0 else None,
            opa_decision_id=opa_decision_id,
            latency_ms=latency_ms,
            created_at=self._clock.now(),
        )
        event = (
            _evaluated(record, request, ctx) if (not decision.allow or decision.obligation_raised) else None
        )
        try:
            await self._recorder.record(record, event)
        except PlatformError:
            raise
        except Exception as exc:
            # A decision nobody can account for is not given.
            _log.error("policy.record_failed", error=type(exc).__name__, action=record.action)
            raise PlatformError("policy.unavailable", details={"cause": "record_failed"}) from None
        if key is not None and event is not None and self._folder is not None:
            self._folder.opened(key, decision.decision_id, event)
        self._count(record.action, decision)
        return decision

    @staticmethod
    def _count(action: str, decision: PolicyDecision) -> None:
        for reason in decision.reasons:
            counters.inc(DECISIONS_COUNTER, action=action, allow=str(decision.allow).lower(), reason=reason)


def _no_obligations() -> Obligations:
    return Obligations(
        require_approval=RequireApproval(
            required=False,
            approver_principals=[],
            min_approvals=1,
            expires_in_seconds=86400,
            rule="",
        ),
        require_confirmation=RequireConfirmation(required=False, rule=""),
        redact_fields=[],
        max_rows=None,
        log_level="metadata_only",
    )


def _evaluated(record: DecisionRecord, request: PolicyInput, ctx: RequestContext) -> AuditEvent:
    """`policy.evaluated` (02 §16.2): identifiers and codes only, never the input."""
    obligations = record.obligations
    approval = obligations.get("require_approval")
    confirmation = obligations.get("require_confirmation")
    resource = request.resource
    return AuditEvent(
        tenant_id=record.tenant_id,
        occurred_at=record.created_at,
        event_type="policy.evaluated",
        outcome="success" if record.allow else "denied",
        actor=list(ctx.actor_chain),
        subject_id=record.subject_id,
        capability_id=resource.id if resource.type == "capability" else None,
        tool_id=resource.id if resource.type == "tool" else None,
        target={"type": resource.type, "id": resource.id},
        request_id=record.request_id,
        trace_id=ctx.trace_id,
        policy_decision_id=record.decision_id,
        details={
            "decision_id": record.decision_id,
            "action": record.action,
            "allow": record.allow,
            "reasons": list(record.reasons),
            "policy_revision": record.policy_revision,
            "approval_required": isinstance(approval, dict) and approval.get("required") is True,
            "confirmation_required": isinstance(confirmation, dict) and confirmation.get("required") is True,
        },
    )
