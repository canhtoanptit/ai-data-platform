"""The `Principal` of a verified token whose tenant is resolved (02 §3.1, 04 §2.2, ADR-024 decision 1).

A person's roles and groups are those of the resolved tenant's entry of the organization claim —
`organization[<tenant>].realm_access.roles` and `.groups` — and nothing else. Realm roles, user attributes and
any other claim at the top of a person's token are the same in every organization the person belongs to;
reading them would carry what one tenant granted into another, and that is the defect this module exists to
prevent. An entry that is missing, not an object, or the array form of the claim gives no roles and no groups:
a person with no roles, never a reason to look elsewhere in the token.

Attributes (`team`, `department`, `region`, …) are derived from those groups by prefix
(`AEP_AUTH_GROUP_ATTRIBUTES`): the one group directly under the prefix names the value; none or several give
no value, and a nested group (`/teams/a/b`) does not count.

`AEP_AUTH_ROLES_SOURCE=claim` reads roles from `AEP_AUTH_ROLES_CLAIM` and attributes from the string claims of
`AEP_AUTH_ATTRIBUTE_CLAIMS`, with no groups — for an identity provider whose tokens are already scoped to one
tenant; never the default.

A machine's roles are its service account's, from `AEP_AUTH_ROLES_CLAIM` — realm-wide, and harmless for being
so, because its client resolves to one tenant only (04 §3.8). It has no groups and no attributes.
"""

from collections.abc import Iterable, Mapping
from typing import Literal

from pydantic import Field

from aep.auth.service_clients import CallerKind
from aep.auth.verifier import VerifiedClaims
from aep.common.hashing import sha256_hex
from aep.common.settings import Settings
from aep.common.types import ContractModel, JsonValue, Principal


class IdentityRules(ContractModel):
    """The settings `build_principal` reads (02 §19)."""

    roles_source: Literal["organization", "claim"] = "organization"
    tenant_claim: str = "organization"
    roles_claim: str = "roles"
    attribute_claims: tuple[str, ...] = ("team", "department", "region")
    group_attributes: dict[str, str] = Field(
        default_factory=lambda: {"team": "/teams", "department": "/departments", "region": "/regions"}
    )

    @classmethod
    def from_settings(cls, settings: Settings) -> "IdentityRules":
        return cls(
            roles_source=settings.auth_roles_source,
            tenant_claim=settings.auth_tenant_claim,
            roles_claim=settings.auth_roles_claim,
            attribute_claims=tuple(settings.auth_attribute_claims),
            group_attributes=dict(settings.auth_group_attributes),
        )


def subject_ref(tenant_id: str, subject_id: str) -> str:
    """The pseudonymous reference of a subject, for telemetry and model calls (02 §15): not the subject id.

    The colon cannot occur in a tenant id, so two different (tenant, subject) pairs never hash the same input.
    """
    return sha256_hex(f"{tenant_id}:{subject_id}".encode())[:16]


def group_attributes(groups: Iterable[str], mapping: Mapping[str, str]) -> dict[str, str]:
    """For each attribute, the last segment of the one group directly under its prefix; else no attribute."""
    groups = list(groups)
    attributes: dict[str, str] = {}
    for name, prefix in mapping.items():
        base = prefix.rstrip("/") + "/"
        values = {
            group[len(base) :]
            for group in groups
            if group.startswith(base) and group[len(base) :] and "/" not in group[len(base) :]
        }
        if len(values) == 1:
            attributes[name] = values.pop()
    return attributes


def _strings(value: JsonValue | None) -> frozenset[str]:
    if not isinstance(value, list):
        return frozenset()
    return frozenset(item for item in value if isinstance(item, str) and item)


def organization_entry(claims: VerifiedClaims, tenant_claim: str, tenant_id: str) -> Mapping[str, JsonValue]:
    """The tenant's own entry of the organization claim; empty when there is none or it is not an object."""
    organization = claims.claims.get(tenant_claim)
    if not isinstance(organization, dict):
        return {}  # the array or string form carries a tenant and no roles (04 §2.2)
    entry = organization.get(tenant_id)
    return entry if isinstance(entry, dict) else {}


def _person_roles_groups_attributes(
    claims: VerifiedClaims, tenant_id: str, rules: IdentityRules
) -> tuple[frozenset[str], frozenset[str], dict[str, str]]:
    if rules.roles_source == "claim":
        attributes = {
            name: value
            for name in rules.attribute_claims
            if isinstance(value := claims.claims.get(name), str) and value
        }
        return _strings(claims.claims.get(rules.roles_claim)), frozenset(), attributes
    entry = organization_entry(claims, rules.tenant_claim, tenant_id)
    realm_access = entry.get("realm_access")
    roles = _strings(realm_access.get("roles")) if isinstance(realm_access, dict) else frozenset()
    groups = _strings(entry.get("groups"))
    return roles, groups, group_attributes(groups, rules.group_attributes)


def build_principal(
    claims: VerifiedClaims, tenant_id: str, kind: CallerKind, rules: IdentityRules | None = None
) -> Principal:
    """The principal of a token classified as `kind` whose tenant resolved to `tenant_id`."""
    rules = rules or IdentityRules()
    if kind == "service":
        roles: frozenset[str] = _strings(claims.claims.get(rules.roles_claim))
        groups: frozenset[str] = frozenset()
        attributes: dict[str, str] = {}
    else:
        roles, groups, attributes = _person_roles_groups_attributes(claims, tenant_id, rules)
    return Principal(
        subject_id=claims.subject,
        subject_type=kind,
        tenant_id=tenant_id,
        username=claims.username,
        email=claims.email,
        email_verified=claims.email_verified,
        roles=roles,
        groups=groups,
        attributes=attributes,
        scopes=claims.scopes,
        authorized_party=claims.authorized_party,
        token_id=claims.token_id,
        auth_time=claims.auth_time,
        expires_at=claims.expires_at,
    )
