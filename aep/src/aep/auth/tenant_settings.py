"""The one tenant cache (02 §3.3, §21.3; 04 §3.2 step 5).

`TenantSettingsCache.get(tenant_id)` reads a tenant's row of `control.tenants` once and serves it for at most
60 seconds — the injected `Clock` decides, so a test moves the clock instead of sleeping. `get_tenant` gives
the status, residency and display name the tenant resolver and `GET /v1/me` need from the same read; `get`
gives the validated `TenantSettings` every later work package reads as `ctx.tenant_settings`, never from the
repository. `invalidate(tenant_id)` drops one tenant in this process: WP-1.5 calls it when it applies a
settings change.

A tenant that does not exist is cached as absent for the same 60 seconds; a newly provisioned tenant starts in
`provisioning` and serves nobody until it is made active, which is seen within the same time.

Stored settings that do not validate are not served and not cached: every request for that tenant fails until
they are fixed, which is the closed side of a settings document nobody can read. A row that cannot be read at
all, with nothing fresh cached, is `503 auth.unavailable` (dependency `tenant`).
"""

from collections import OrderedDict
from datetime import datetime, timedelta
from typing import Protocol

import structlog
from pydantic import ValidationError

from aep.common.clock import Clock
from aep.common.errors import PlatformError
from aep.common.types import ContractModel, TenantSettings
from aep.storage.engine import Engines
from aep.storage.repositories.tenants import Tenant, TenantRepository, TenantStatus
from aep.storage.session import tenant_session

_log = structlog.get_logger(__name__)

TENANT_CACHE_TTL = timedelta(seconds=60)
MAX_CACHED_TENANTS = 10_000


class CachedTenant(ContractModel):
    tenant_id: str
    display_name: str
    status: TenantStatus
    data_residency: str
    settings: TenantSettings


class TenantReader(Protocol):
    async def read(self, tenant_id: str) -> Tenant | None: ...


class SessionTenantReader:
    """Reads the row in the tenant's own session: the request path's role sees its own row, nothing else."""

    def __init__(self, engines: Engines, repository: TenantRepository) -> None:
        self._engines = engines
        self._repository = repository

    async def read(self, tenant_id: str) -> Tenant | None:
        async with tenant_session(self._engines, tenant_id) as conn:
            return await self._repository.get(conn, tenant_id)


class TenantSettingsCache:
    def __init__(self, repository: TenantReader, clock: Clock) -> None:
        self._reader = repository
        self._clock = clock
        self._entries: OrderedDict[str, tuple[CachedTenant | None, datetime]] = OrderedDict()

    async def get_tenant(self, tenant_id: str) -> CachedTenant | None:
        now = self._clock.now()
        entry = self._entries.get(tenant_id)
        if entry is not None and now - entry[1] < TENANT_CACHE_TTL:
            return entry[0]
        try:
            row = await self._reader.read(tenant_id)
        except Exception as exc:
            _log.error("auth.tenant_load_failed", tenant_id=tenant_id, error=type(exc).__name__)
            raise PlatformError("auth.unavailable", details={"dependency": "tenant"}) from None
        cached = None if row is None else self._from_row(row)
        self._entries[tenant_id] = (cached, now)
        self._entries.move_to_end(tenant_id)
        while len(self._entries) > MAX_CACHED_TENANTS:
            self._entries.popitem(last=False)
        return cached

    async def get(self, tenant_id: str) -> TenantSettings:
        """The tenant's settings, at most 60 seconds old. Called only for a tenant the resolver accepted."""
        tenant = await self.get_tenant(tenant_id)
        if tenant is None:
            raise PlatformError("auth.tenant_unresolved")
        return tenant.settings

    def invalidate(self, tenant_id: str) -> None:
        self._entries.pop(tenant_id, None)

    @staticmethod
    def _from_row(row: Tenant) -> CachedTenant:
        try:
            settings = TenantSettings.model_validate(row.settings)
        except ValidationError as exc:
            # The field paths only, never the values: a settings document can hold a secret reference.
            _log.error(
                "tenant.settings_invalid",
                tenant_id=row.tenant_id,
                fields=sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors()}),
            )
            raise PlatformError("internal.error") from None
        return CachedTenant(
            tenant_id=row.tenant_id,
            display_name=row.display_name,
            status=row.status,
            data_residency=row.data_residency,
            settings=settings,
        )
