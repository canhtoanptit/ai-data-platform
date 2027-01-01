"""The resources a decision is about (02 §12.1, §12.3): one builder per kind, so that every caller describes
the same thing the same way.

`policies` does not import `registry` (05 §1): the builders read a registry view through the structural
protocols below, which `CapabilityView` and `ToolView` satisfy.

- `capability_resource(view, *, enabled, reaches_outside)` — `capability.invoke`. A capability is a global
  definition (its `tenant_id` is null); whether the caller's tenant may use it is `enabled_for_tenant` and
  `status`. `external_communication` is the capability's declaration, or what the caller computed from the
  tool's egress list (`reaches_outside`, 02 §20.8).
- `tool_resource(view, capability, *, enabled, reaches_outside)` — `tool.execute`, with `approval_mode` and
  `confirmation_mode` copied from the capability that calls the tool, so the gateway decides on the invoker's
  facts (02 §12.1).
- `knowledge_resource(view, *, enabled, tenant_id)` — `knowledge.read` and the ingestion and review actions.
  `tenant_id` is the tenant whose documents are written or reviewed (`knowledge.write`, `knowledge.review`:
  a tenant's thing names its tenant, 04 §4.3) and `None` for `knowledge.read` of the shared source.
- `owned_resource(type, id, tenant_id, owner_id)` — a tenant's thing: a request, a conversation, a tenant, a
  subject (owner: who set its lock), a held change (owner: its requester; `permission`: what it needs).
- `platform_resource(type)` — what every tenant shares (a release, the list of tenants): a null tenant, which
  the baseline accepts only for the actions on shared things (`shared_actions`, 04 §4.3).

`enabled`, `reaches_outside` and the knowledge source's `tenant_id` have no default: each caller states what
it knows, and a permissive default would answer for a caller that forgot to ask.

`policy_arguments_summary` is the one place that cuts a call's arguments down to the fields a capability lists
under `spec.authorization.policyArguments` (04 §4.4): the input never carries a whole payload.
"""

from collections.abc import Mapping, Sequence
from typing import Protocol

from pydantic import JsonValue

from aep.policies.models import PolicyResource

__all__ = [
    "CapabilityFacts",
    "KnowledgeFacts",
    "ToolFacts",
    "capability_resource",
    "knowledge_resource",
    "owned_resource",
    "platform_resource",
    "policy_arguments_summary",
    "tenant_resource",
    "tool_resource",
]


class CapabilityFacts(Protocol):
    @property
    def capability_id(self) -> str: ...
    @property
    def version(self) -> str: ...
    @property
    def pack_id(self) -> str: ...
    @property
    def domain(self) -> str: ...
    @property
    def permission(self) -> str: ...
    @property
    def execution_type(self) -> str: ...
    @property
    def risk_tier(self) -> str: ...
    @property
    def side_effect(self) -> bool: ...
    @property
    def external_communication(self) -> bool: ...
    @property
    def approval_mode(self) -> str: ...
    @property
    def confirmation_mode(self) -> str: ...
    @property
    def classification(self) -> str: ...
    @property
    def residency(self) -> str: ...
    @property
    def status(self) -> str: ...


class ToolFacts(Protocol):
    @property
    def tool_id(self) -> str: ...
    @property
    def version(self) -> str: ...
    @property
    def pack_id(self) -> str: ...
    @property
    def permission(self) -> str: ...
    @property
    def risk_tier(self) -> str: ...
    @property
    def side_effect(self) -> bool: ...
    @property
    def status(self) -> str: ...


class KnowledgeFacts(Protocol):
    @property
    def source_id(self) -> str: ...
    @property
    def version(self) -> str: ...
    @property
    def pack_id(self) -> str: ...
    @property
    def domain(self) -> str: ...
    @property
    def permission(self) -> str: ...
    @property
    def classification(self) -> str: ...
    @property
    def residency(self) -> str: ...
    @property
    def status(self) -> str: ...


def capability_resource(view: CapabilityFacts, *, enabled: bool, reaches_outside: bool) -> PolicyResource:
    return PolicyResource(
        type="capability",
        id=view.capability_id,
        version=view.version,
        tenant_id=None,
        owner_id=None,
        pack_id=view.pack_id,
        domain=view.domain,
        permission=view.permission,
        execution_type=view.execution_type,
        risk_tier=view.risk_tier,
        side_effect=view.side_effect,
        external_communication=view.external_communication or reaches_outside,
        approval_mode=view.approval_mode,
        confirmation_mode=view.confirmation_mode,
        classification=view.classification,
        residency=view.residency,
        enabled_for_tenant=enabled,
        status=view.status,
    )


def tool_resource(
    view: ToolFacts, capability: CapabilityFacts, *, enabled: bool, reaches_outside: bool
) -> PolicyResource:
    """The tool as the gateway asks about it: its own id, version, permission, tier and status; the calling
    capability's modes, domain, classification and residency, so both decisions rest on the same facts."""
    return PolicyResource(
        type="tool",
        id=view.tool_id,
        version=view.version,
        tenant_id=None,
        owner_id=None,
        pack_id=view.pack_id,
        domain=capability.domain,
        permission=view.permission,
        execution_type=capability.execution_type,
        risk_tier=view.risk_tier,
        side_effect=view.side_effect or capability.side_effect,
        external_communication=capability.external_communication or reaches_outside,
        approval_mode=capability.approval_mode,
        confirmation_mode=capability.confirmation_mode,
        classification=capability.classification,
        residency=capability.residency,
        enabled_for_tenant=enabled,
        status=view.status,
    )


def knowledge_resource(view: KnowledgeFacts, *, enabled: bool, tenant_id: str | None) -> PolicyResource:
    return PolicyResource(
        type="knowledge_source",
        id=view.source_id,
        version=view.version,
        tenant_id=tenant_id,
        pack_id=view.pack_id,
        domain=view.domain,
        permission=view.permission,
        execution_type="retrieval",
        side_effect=False,
        external_communication=False,
        classification=view.classification,
        residency=view.residency,
        enabled_for_tenant=enabled,
        status=view.status,
    )


def owned_resource(
    type: str,  # the input's own key (02 §12.1)
    id: str,
    tenant_id: str,
    owner_id: str | None,
    *,
    permission: str | None = None,
) -> PolicyResource:
    return PolicyResource(type=type, id=id, tenant_id=tenant_id, owner_id=owner_id, permission=permission)


def tenant_resource(tenant_id: str) -> PolicyResource:
    """The tenant an administrative call acts on (`acted_on_tenant`, 05 §2.1): `tenant.mismatch` applies to it
    unless the operator rule exempts the action."""
    return owned_resource("tenant", tenant_id, tenant_id, None)


def platform_resource(type: str, id: str = "*") -> PolicyResource:
    """Something every tenant shares. `id` is `*` for the collection (the list of tenants, a release not yet
    submitted)."""
    return PolicyResource(type=type, id=id, tenant_id=None)


def policy_arguments_summary(
    arguments: Mapping[str, JsonValue], declared: Sequence[str]
) -> dict[str, JsonValue]:
    """The arguments a capability exposes to policy, and none of the others. A declared field the call does
    not carry is absent, not null: a rule tests `arguments_summary.<field>` and an absent one is undefined."""
    return {name: arguments[name] for name in declared if name in arguments}
