"""The scopes of permission (02 §21.1) and what makes a permission sensitive (02 §21.2).

One table holds every platform permission, its plane and whether it is sensitive. An *operator* permission
takes effect only for a subject of the operator tenant (04 §4.7): three places enforce it — the resolver drops
it elsewhere (`permissions.resolve`), the binding rules refuse to bind it elsewhere (WP-1.5), and the policy
engine denies an operator action from elsewhere (WP-3.1). This module is what all three read.

`is_sensitive` and `sensitive_defaults` are the same clauses over two different views of the registry: the
packs enabled for a tenant, and one pack's own active release (the pack being enabled is not yet enabled for
the tenant, so the first view cannot see it). Both read the registry through the `PermissionCatalogue` port;
`policies` never imports `registry` (05 §1).
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from aep.common.ports import CapabilityRef, DefaultBinding, PermissionCatalogue
from aep.common.settings import Settings

Plane = Literal["operator", "tenant"]


@dataclass(frozen=True)
class PlatformPermission:
    plane: Plane
    sensitive: bool


# 02 §21.1, row for row. `platform.insights.read` is the one that is not sensitive: it opens figures and
# never content.
PLATFORM_PERMISSIONS: Final[dict[str, PlatformPermission]] = {
    "platform.registry.read": PlatformPermission("operator", True),
    "platform.registry.submit": PlatformPermission("operator", True),
    "platform.registry.review": PlatformPermission("operator", True),
    "platform.registry.activate": PlatformPermission("operator", True),
    "platform.killswitch": PlatformPermission("operator", True),
    "platform.tenants.manage": PlatformPermission("operator", True),
    "platform.tenant.admin": PlatformPermission("tenant", True),
    "platform.access.admin": PlatformPermission("tenant", True),
    "platform.subjects.lock": PlatformPermission("tenant", True),
    "platform.audit.read": PlatformPermission("tenant", True),
    "platform.approvals.decide": PlatformPermission("tenant", True),
    "platform.understanding.review": PlatformPermission("tenant", True),
    "platform.knowledge.review": PlatformPermission("tenant", True),
    "platform.guards.review": PlatformPermission("tenant", True),
    "platform.quality.review": PlatformPermission("tenant", True),
    "platform.requests.inspect": PlatformPermission("tenant", True),
    "platform.knowledge.ingest": PlatformPermission("tenant", True),
    "platform.insights.read": PlatformPermission("tenant", False),
    "data.clearance.restricted": PlatformPermission("tenant", True),
}

OPERATOR_PERMISSIONS: Final[frozenset[str]] = frozenset(
    p for p, scope in PLATFORM_PERMISSIONS.items() if scope.plane == "operator"
)

# The platform permissions a `service:` principal may be bound (02 §21.1). The two registry ones are operator
# permissions, so they are of use only to a client of the operator tenant: a release pipeline.
MACHINE_PERMISSIONS: Final[frozenset[str]] = frozenset(
    {
        "platform.registry.submit",
        "platform.registry.read",
        "platform.knowledge.ingest",
        "platform.audit.read",
        "platform.subjects.lock",
    }
)

WILDCARD = ".*"


def is_wildcard(permission: str) -> bool:
    """`<prefix>.*` with something before the dot. A bare `*` or `.*` is no wildcard: it matches nothing."""
    return permission.endswith(WILDCARD) and len(permission) > len(WILDCARD)


def has_permission(permissions: Iterable[str], wanted: str) -> bool:
    """Whether `permissions` grant `wanted`: equal, or a wildcard whose prefix `wanted` starts with.

    `collections.*` grants `collections.metrics.read` and `collections.a.b.c`, not `collections` and not
    `collectionsx.y`: the dot belongs to the prefix.
    """
    for permission in permissions:
        if permission == wanted:
            return True
        if is_wildcard(permission) and wanted.startswith(permission[:-1]):
            return True
    return False


def is_operator_permission(permission: str) -> bool:
    """True for an operator permission, and for a wildcard that could match one: `platform.*` and
    `platform.registry.*` both are; `platform.tenant.*` is not, because no operator permission starts
    `platform.tenant.` (`platform.tenants.manage` does not).
    """
    if permission in OPERATOR_PERMISSIONS:
        return True
    if is_wildcard(permission):
        prefix = permission[:-1]
        return any(operator.startswith(prefix) for operator in OPERATOR_PERMISSIONS)
    return False


def reaches_platform(permission: str) -> bool:
    """A platform permission, one under `platform.`, or a wildcard that could match a platform permission
    (`data.*` matches `data.clearance.restricted`; `platform.*` matches them all)."""
    if (
        permission in PLATFORM_PERMISSIONS
        or permission.startswith("platform.")
        or is_operator_permission(permission)
    ):
        return True
    return is_wildcard(permission) and any(p.startswith(permission[:-1]) for p in PLATFORM_PERMISSIONS)


def machine_may_hold(permission: str) -> bool:
    """Whether a service subject may hold `permission` (02 §21.1, 04 §3.8): anything that does not reach a
    platform permission — a pack's permissions and its domain wildcard — and, of the platform's, only
    `MACHINE_PERMISSIONS`. A wildcard that could match a platform permission is never one of them.

    The binding rules use it to refuse a `service:` binding (02 §21.2, rule 2), and the resolver to drop what
    a machine was given any other way — a role or group its account holds, a pack default, a platform row.
    """
    return not reaches_platform(permission) or permission in MACHINE_PERMISSIONS


def is_operator(tenant_id: str, settings: Settings) -> bool:
    """Whether `tenant_id` is the operator tenant: a fact about the caller's tenant, not about a role name."""
    return tenant_id == settings.operator_tenant


def effective_permissions(permissions: Iterable[str], tenant_id: str, settings: Settings) -> frozenset[str]:
    """The permissions a subject of `tenant_id` really holds: operator permissions only in the operator
    tenant."""
    if is_operator(tenant_id, settings):
        return frozenset(permissions)
    return frozenset(p for p in permissions if not is_operator_permission(p))


SensitiveReason = Literal["platform", "wildcard", "declared", "tier_r3", "restricted"]


def _reason(
    permission: str, declared_sensitive: frozenset[str], capabilities: Sequence[CapabilityRef]
) -> SensitiveReason | None:
    scope = PLATFORM_PERMISSIONS.get(permission)
    if scope is not None and scope.sensitive:
        return "platform"
    if is_wildcard(permission):
        return "wildcard"
    if permission in declared_sensitive:
        return "declared"
    # Computed from the registry, so a pack that forgot the flag is still covered (02 §21.2).
    if any(c.tier == "R3" for c in capabilities):
        return "tier_r3"
    if any(c.classification == "restricted" for c in capabilities):
        return "restricted"
    return None


def sensitive_reason(
    permission: str, catalogue: PermissionCatalogue, tenant_id: str
) -> SensitiveReason | None:
    return _reason(
        permission, catalogue.declared_sensitive(tenant_id), catalogue.capabilities_for(tenant_id, permission)
    )


def is_sensitive(permission: str, catalogue: PermissionCatalogue, tenant_id: str) -> bool:
    """02 §21.2: a permission is sensitive when it is in the table of 02 §21.1 and the table says so; ends in
    `.*`; is declared `sensitive: true` by a pack enabled for the tenant; or is the `authorization.permission`
    of an active capability of such a pack whose `risk.tier` is `R3` or whose classification is `restricted`.
    """
    return sensitive_reason(permission, catalogue, tenant_id) is not None


def sensitive_defaults(pack_id: str, catalogue: PermissionCatalogue) -> list[DefaultBinding]:
    """The default bindings of a pack's active release that grant a sensitive permission.

    The clauses of `is_sensitive`, over the pack's own release instead of the tenant's enabled packs — which
    is what the enable check needs, because the pack being enabled is not enabled yet.
    """
    declared = catalogue.pack_declared_sensitive(pack_id)
    return [
        binding
        for binding in catalogue.default_bindings(pack_id)
        if _reason(binding.permission, declared, catalogue.pack_capabilities_for(pack_id, binding.permission))
        is not None
    ]


@dataclass(frozen=True)
class ActiveBinding:
    """A binding of a tenant that grants something now."""

    principal: str
    permission: str
    source: str
    pack_id: str | None = None


def newly_sensitive(
    tenant_id: str,
    bindings: Iterable[ActiveBinding],
    before: PermissionCatalogue,
    after: PermissionCatalogue,
) -> list[ActiveBinding]:
    """Every active binding whose permission was not sensitive under `before` and is under `after` (02 §21.2).

    Nothing is suspended: an upgrade must not take away access people are using. The caller audits each
    result and says whether its principal is broad.
    """
    return [
        binding
        for binding in bindings
        if not is_sensitive(binding.permission, before, tenant_id)
        and is_sensitive(binding.permission, after, tenant_id)
    ]
