"""Which tenant a verified token is for (04 §3.2, §3.8).

For a person, the tenant is the one alias of the organization claim (`AEP_AUTH_TENANT_CLAIM`): an object gives
its keys, an array its items, a string itself — and exactly one must remain. A token that names two
organizations is refused, never given the union of the two, and the platform never chooses for the caller.

For a machine, the tenant is the one its client is registered to, read from `control.service_clients` and from
nowhere in the token. If the token carries an organization claim anyway, it must name that tenant and only it.

Then, for both, the alias must be a tenant id and not `_platform`, and the tenant must exist (`404`-like:
`auth.tenant_unresolved`), be `active` (else `auth.tenant_suspended`) and have a residency this cell can hold
(else `auth.tenant_unresolved`, and an ERROR line: such a tenant should not be here).

No header, query parameter, body field or path segment reaches this code.
"""

from typing import NoReturn

import structlog

from aep.auth.service_clients import CallerKind, ServiceClientRegistry
from aep.auth.tenant_settings import TenantSettingsCache
from aep.auth.verifier import VerifiedClaims
from aep.common.errors import PlatformError
from aep.common.types import JsonValue
from aep.storage.session import PLATFORM_TENANT, is_tenant_id

_log = structlog.get_logger(__name__)

ANY_REGION = "any"


def tenant_unresolved() -> NoReturn:
    raise PlatformError("auth.tenant_unresolved", details={"reason": "tenant_unresolved"})


def organization_aliases(value: JsonValue | None) -> list[str]:
    """04 §3.2 step 2: an object → its keys; an array → its items; a string → itself; anything else → none.

    An array holding anything but strings is not a list of aliases at all: it gives none.
    """
    if isinstance(value, dict):
        return list(value)
    if isinstance(value, list):
        return list(value) if all(isinstance(item, str) for item in value) else []  # type: ignore[arg-type]
    if isinstance(value, str):
        return [value]
    return []


class TenantResolver:
    def __init__(
        self,
        tenants: TenantSettingsCache,
        service_clients: ServiceClientRegistry,
        *,
        tenant_claim: str,
        cell_region: str,
    ) -> None:
        self._tenants = tenants
        self._service_clients = service_clients
        self._claim = tenant_claim
        self._region = cell_region

    async def resolve(self, claims: VerifiedClaims, kind: CallerKind) -> str:
        if kind == "user":
            aliases = organization_aliases(claims.claims.get(self._claim))
            if len(aliases) != 1:
                tenant_unresolved()
            tenant_id = aliases[0]
        else:
            tenant_id = await self._registered_tenant(claims)

        if tenant_id == PLATFORM_TENANT or not is_tenant_id(tenant_id):
            tenant_unresolved()
        tenant = await self._tenants.get_tenant(tenant_id)
        if tenant is None:
            tenant_unresolved()
        if tenant.status != "active":
            # provisioning, suspended, offboarding and purged all serve nobody (04 §5.2).
            raise PlatformError("auth.tenant_suspended", details={"reason": "tenant_suspended"})
        if tenant.data_residency not in (ANY_REGION, self._region):
            _log.error("auth.tenant_outside_cell", tenant_id=tenant_id, cell_region=self._region)
            tenant_unresolved()
        return tenant_id

    async def _registered_tenant(self, claims: VerifiedClaims) -> str:
        client = None
        if claims.authorized_party is not None:
            client = await self._service_clients.lookup(claims.authorized_party)
        if client is None:
            tenant_unresolved()
        if self._claim in claims.claims:
            # A rule for identity providers that issue the claim to machines; Keycloak 26.8 never does.
            if organization_aliases(claims.claims[self._claim]) != [client.tenant_id]:
                tenant_unresolved()
        return client.tenant_id
