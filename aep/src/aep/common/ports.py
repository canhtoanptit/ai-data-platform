"""Ports: what a lower layer needs from a higher one, without importing it."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol

import structlog
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.approvals import VerifiedRecord
from aep.common.capabilities import CapabilityCall, CapabilityResult, PreflightResult
from aep.common.errors import PlatformError
from aep.common.routing_types import EntityOption
from aep.common.tools import ToolCall
from aep.common.types import (
    ActingAgent,
    Actor,
    ContractModel,
    JsonValue,
    Principal,
    PrincipalSnapshot,
    RequestContext,
    Taint,
)

if TYPE_CHECKING:
    from aep.common.entities import LookupEntitySpec

_log = structlog.get_logger(__name__)


class PlanExampleChecker(Protocol):
    """Checks a pack's plan example with the planner's own validator (02 §9.3).

    The registry never imports `aep.planning`: the composition root injects an implementation
    (`aep.planning.validator.ExampleChecker`, WP-4.1). Each returned issue is a one-line message; an empty
    list means the example passes. `existing` is what the registry holds (`RuleEnv.existing`, the validator's
    `Existing`): a capability of a pack the bundle declares it depends on is resolved from it (08 §12 C10).
    """

    def check(
        self,
        tasks: Sequence[Mapping[str, Any]],
        intent_spec: Any,
        entities: Mapping[str, Any],
        request: str,
        bundle: Any,
        *,
        existing: Mapping[tuple[str, str], Any] | None = None,
    ) -> list[str]: ...


# --- WP-1.3: what `policies` and the administration need to know about packs, without importing `registry`
# ---


@dataclass(frozen=True)
class CapabilityRef:
    """An active capability, as `is_sensitive` needs it (02 §21.2): what it is, how risky, how classified."""

    capability_id: str
    tier: str  # R0..R4
    classification: str  # public | internal | confidential | restricted


@dataclass(frozen=True)
class DefaultBinding:
    """One permission a pack hands to one principal when it is enabled (`spec.roleBindings`, 08 §3)."""

    principal: str
    permission: str


@dataclass(frozen=True)
class SharedCredentialTool:
    """A tool that acts with a credential of its own, not the caller's (rule SF31)."""

    tool_id: str
    pack_id: str
    auth_mode: str


class PermissionCatalogue(Protocol):
    """What the registry knows about permissions, read through a port: `policies` never imports `registry`
    (05 §1). The registry snapshot implements it.

    The first group is *for a tenant*, over the packs enabled for it and the capabilities active in them.
    The second is *for one pack's active release*, whether or not any tenant has the pack enabled: what
    enabling checks, because the pack being enabled is not yet enabled. Only `active` capabilities count in
    either: a deprecated or suspended one gates nothing new.
    """

    def declared_permissions(self, tenant_id: str) -> frozenset[str]: ...

    def declared_sensitive(self, tenant_id: str) -> frozenset[str]: ...

    def capabilities_for(self, tenant_id: str, permission: str) -> Sequence[CapabilityRef]: ...

    def shared_credential_tools(self, tenant_id: str) -> Sequence[SharedCredentialTool]: ...

    def domains(self, tenant_id: str) -> frozenset[str]: ...

    def default_bindings(self, pack_id: str) -> Sequence[DefaultBinding]: ...

    def pack_declared_sensitive(self, pack_id: str) -> frozenset[str]: ...

    def pack_capabilities_for(self, pack_id: str, permission: str) -> Sequence[CapabilityRef]: ...

    def active_release_id(self, pack_id: str) -> str | None: ...


# --- WP-1.5: what `auth` needs to stop a locked subject's work, which lives two layers above it -----------


class WorkflowCanceller(Protocol):
    """Cancels running durable workflows (05 §1): `LockService` calls it for a lock with `cancel_running`;
    WP-7.7 calls `cancel_for_tenant` when a tenant is suspended. Implemented in `orchestration` and
    injected by the composition root, so `auth` never imports what is above it. Each returns how many it
    cancelled."""

    async def cancel_for_subject(self, tenant_id: str, subject_id: str, reason: str) -> int: ...

    async def cancel_for_tenant(self, tenant_id: str, reason: str) -> int: ...


class NoDurableWorkflows:
    """The canceller until WP-5.2 builds durable workflows: it cancels nothing and answers 0.

    This is not a stubbed check (00-plan rule 17). Before WP-5.2 there is no durable workflow to cancel, so
    "0 cancelled" is the true answer; the lock itself — the control that matters — is complete without it,
    and every task of a locked subject is refused at its preflight once tasks exist (04 §3.7). It says so in
    the log each time it is asked, so nobody mistakes the 0 for a search that found nothing.
    """

    async def cancel_for_subject(self, tenant_id: str, subject_id: str, reason: str) -> int:
        _log.info(
            "workflows.cancel_skipped", scope="subject", tenant_id=tenant_id, why="no_durable_workflows"
        )
        return 0

    async def cancel_for_tenant(self, tenant_id: str, reason: str) -> int:
        _log.info("workflows.cancel_skipped", scope="tenant", tenant_id=tenant_id, why="no_durable_workflows")
        return 0


# --- WP-2.1: what the request pipeline needs from milestone 5, which `aep.approvals` supplies ---------------


class ConfirmationReplies(Protocol):
    """Whether the caller has a record awaiting their confirmation in a conversation (05 §2.2 step 6).

    The real one (WP-5.7) answers with the record a typed "yes" or "no" would settle; until then the
    placeholder answers `None` always, so step 6 never fires and every message is an ordinary request.
    """

    async def pending_for(self, tenant_id: str, conversation_id: str, subject_id: str) -> None: ...


class NoConfirmationReplies:
    """No reply is ever a confirmation. Not a skipped check: before WP-5.1 no record can await one."""

    async def pending_for(self, tenant_id: str, conversation_id: str, subject_id: str) -> None:
        return None


class ConsumedProposal(ContractModel):
    """What spending a proposal gives (02 §13.7): the stored capability and arguments, and the taint the
    proposal carried."""

    capability_id: str
    arguments: dict[str, JsonValue]
    taint: Taint


class ProposalStore(Protocol):
    """Where an agent's proposed actions are kept until their owner starts one (02 §13.7).

    `consume` spends a proposal for `subject_id` in `tenant_id` and records which request used it. It runs
    **inside the transaction that accepts the request**, on `conn` (a session of that tenant), after the
    request row is won — so the spending and the row commit or roll back together, and a repeat of an
    `Idempotency-Key` never calls it. Refusals (02 §13.7): a proposal that does not exist or is not the
    caller's is `resource.not_found`; the caller's own that was already used or has expired is
    `conflict.state`. Either rolls the whole acceptance back.
    """

    async def consume(
        self, conn: AsyncConnection, *, tenant_id: str, subject_id: str, proposal_id: str, request_id: str
    ) -> ConsumedProposal: ...


class NoProposalStore:
    """No proposal exists until WP-5.8 builds the store, so every `invoke.proposal_id` is `404`."""

    async def consume(
        self, conn: AsyncConnection, *, tenant_id: str, subject_id: str, proposal_id: str, request_id: str
    ) -> ConsumedProposal:
        raise PlatformError("resource.not_found")


# --- WP-2.3: the guard on request text a model wrote -------------------------------------------------------

GuardVerdict = Literal["allow", "flag", "block"]


class TextGuard(Protocol):
    """The injection guard of 04 §7.3 behind a port, applied to request text a *model* wrote — the
    classifier's stand-alone wording, the parts of a compound request (05 §4.6). `flag` is advisory: the text
    is used and `suspected_injection` joins the request's safety flags. `block` is returned only for a tenant
    whose `guards.detection.user_input` is `enforce`; a blocked stand-alone wording is discarded, a blocked
    part refused. The real one is WP-6.4's."""

    def check(self, text: str, ctx: RequestContext) -> GuardVerdict: ...


class NullTextGuard:
    """Allows everything, until WP-6.4 registers the real guard in its place. Not a skipped check: nothing
    that could flag a text exists yet, and the container says which one it wired."""

    def check(self, text: str, ctx: RequestContext) -> GuardVerdict:
        return "allow"


# --- WP-2.4: values from a system of record (02 §8.6) ------------------------------------------------------


class Resolved(ContractModel):
    value: JsonValue
    label: str


class Ambiguous(ContractModel):
    options: list[EntityOption]  # 2 .. maxOptions


class NotFound(ContractModel):
    failed: bool = False  # True when the lookup itself failed (denied, timeout, error)


class EntityResolver(Protocol):
    """Resolves the mention of a `lookup` entity, as the caller (05 §4.5). `LookupEntitySpec` is what the
    entity type's manifest says about the search; it lives in `aep.common.entities` with `match_rows`."""

    async def resolve(
        self, entity_type: "LookupEntitySpec", raw: str, ctx: RequestContext
    ) -> Resolved | Ambiguous | NotFound: ...


# --- WP-3.2: what the tool gateway needs from milestone 5 ---------------------------------------------------


class ApprovalVerifier(Protocol):
    """The stored facts about a call's authorization record (02 §13.3), which the invoker and the gateway
    learn here and from nowhere else — so a caller cannot claim a confirmation or an approval it lacks.

    `verify` loads and checks the record a call carries (`approval.mismatch`, `approval.expired`,
    `approval.rejected`, `approval.not_authorized`); `confirmation_state` answers for a call without one:
    `"inherited"` when another task of the same workflow has a record its requester confirmed."""

    async def verify(self, approval_id: str, call: ToolCall, ctx: RequestContext) -> VerifiedRecord: ...

    async def confirmation_state(
        self, workflow_id: str | None, task_id: str | None, ctx: RequestContext
    ) -> Literal["inherited", "none"]: ...


class NoApprovalsVerifier:
    """The verifier until WP-5.1 stores authorization records: no record exists, so none verifies.

    Not a skipped check (00-plan rule 17) but the true answer before records exist, and fail-closed: any
    approval id is `approval.required` (nothing can be shown to have been approved), and no confirmation was
    ever given. A tool that needs approval, and a write whose request came from a sentence, cannot run in this
    build; that is intended.
    """

    async def verify(self, approval_id: str, call: ToolCall, ctx: RequestContext) -> VerifiedRecord:
        raise PlatformError("approval.required", details={"reason": "no_approval_records"})

    async def confirmation_state(
        self, workflow_id: str | None, task_id: str | None, ctx: RequestContext
    ) -> Literal["inherited", "none"]:
        return "none"


class TransactionTokenIssuer(Protocol):
    """Mints the short-lived token a first-party service decides on the caller with (02 §18). Reached only
    from the gateway's step 9, after policy allowed the call; WP-5.4 supplies the real one."""

    def mint(
        self,
        *,
        audience: str,
        subject: Principal | PrincipalSnapshot,
        actor_chain: Sequence[Actor],
        purpose: str,
        request_id: str,
        azd: Mapping[str, JsonValue],
    ) -> str: ...


class UnconfiguredTokenIssuer:
    """No token can be minted until WP-5.4: a tool that needs the caller's identity fails with
    `tool.upstream_unavailable` and never falls back to another credential (04 §3.3)."""

    def mint(
        self,
        *,
        audience: str,
        subject: Principal | PrincipalSnapshot,
        actor_chain: Sequence[Actor],
        purpose: str,
        request_id: str,
        azd: Mapping[str, JsonValue],
    ) -> str:
        raise PlatformError("tool.upstream_unavailable", details={"reason": "transaction_tokens_unavailable"})


# --- WP-3.3: how anything above a capability runs one (05 §7) ---------------------------------------------


class CapabilityCaller(Protocol):
    """The one way a capability is run: `CapabilityInvoker` implements it. The entity resolver, the direct
    path, both engines and the agent runtime call it through this port, so none of them reaches the tool
    gateway, the knowledge service or another agent directly.

    `preflight` decides whether the call may run and with what (its arguments resolved, its idempotency key
    derived, policy asked); `invoke` runs it. `defaults_at` is the instant the task's context defaults
    (`$ctx.today`, `$ctx.now`) were resolved at — `None` at the task's first preflight, the instant the
    earlier one returned on every later call."""

    async def preflight(
        self, call: CapabilityCall, ctx: RequestContext, *, defaults_at: datetime | None = None
    ) -> PreflightResult: ...

    async def invoke(
        self,
        call: CapabilityCall,
        ctx: RequestContext,
        *,
        idempotency_key: str,
        approval_id: str | None = None,
        defaults_at: datetime | None = None,
    ) -> CapabilityResult: ...

    async def may_invoke(
        self, capability_ids: Sequence[str], ctx: RequestContext, *, acting_agent: ActingAgent
    ) -> frozenset[str]:
        """Which of `capability_ids` policy would let the subject invoke with `acting_agent` acting (WP-4.4):
        the functions an agent is offered (05 §8). A *check* of `capability.invoke` for each (02 §12.5) —
        the same input and rules as the decision every call still gets at its preflight, nothing stored. It
        filters a list and authorises nothing."""
        ...
