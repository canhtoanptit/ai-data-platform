"""Ports: what a lower layer needs from a higher one, without importing it."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import structlog

_log = structlog.get_logger(__name__)


class PlanExampleChecker(Protocol):
    """Checks a pack's plan example with the planner's own validator (02 §9.3).

    The registry never imports `aep.planning`: the composition root injects an implementation (WP-4.1).
    Each returned issue is a one-line message; an empty list means the example passes.
    """

    def check(
        self,
        tasks: Sequence[Mapping[str, Any]],
        intent_spec: Any,
        entities: Mapping[str, Any],
        request: str,
        bundle: Any,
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
