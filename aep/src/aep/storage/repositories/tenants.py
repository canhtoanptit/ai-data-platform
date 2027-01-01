"""The list of tenants, `control.tenants` (03 §3).

Every method takes the connection of the session its caller opened, and row security decides what that
session sees: through `control_session()` the control plane reads and writes every tenant (`tenant_admin`);
through `tenant_session(t)` the request path reads its own row and nothing else. Writes, and
`exists_in_any_status`, therefore belong in a control session.
"""

import builtins
from collections.abc import Mapping
from datetime import datetime
from typing import Literal, NoReturn

from pydantic import JsonValue
from sqlalchemy import RowMapping, exists, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.clock import Clock
from aep.common.errors import PlatformError
from aep.common.types import ContractModel
from aep.storage.session import is_tenant_id
from aep.storage.tables import tenants

TenantStatus = Literal["provisioning", "active", "suspended", "offboarding", "purged"]

# A system tenant is never provisioned and is billed nothing (04 §5.4): the evaluation, containment and
# canary tenants.
_ZERO_BUDGET: dict[str, JsonValue] = {"budget": {"daily_cost_usd": 0.0, "monthly_cost_usd": 0.0}}


class Tenant(ContractModel):
    tenant_id: str
    idp_org_id: str | None
    display_name: str
    status: TenantStatus
    status_reason: str
    status_changed_by: str | None
    status_changed_at: datetime
    purge_after: datetime | None
    purge_authorised: dict[str, JsonValue] | None
    provisioning: builtins.list[JsonValue]
    data_residency: str
    settings: dict[str, JsonValue]
    settings_version: int
    bindings_version: int
    system: bool
    created_at: datetime
    updated_at: datetime


def _tenant(row: RowMapping) -> Tenant:
    return Tenant.model_validate(dict(row))


def _check_new_id(tenant_id: str) -> None:
    if not is_tenant_id(tenant_id):
        # `_platform` included: it exists from migration 0001 and is the only id that may break the pattern.
        raise PlatformError("request.invalid", f"{tenant_id!r} is not a valid tenant id.")


class TenantRepository:
    def __init__(self, clock: Clock) -> None:
        self._clock = clock

    async def get(self, conn: AsyncConnection, tenant_id: str) -> Tenant | None:
        result = await conn.execute(select(tenants).where(tenants.c.tenant_id == tenant_id))
        row = result.mappings().one_or_none()
        return None if row is None else _tenant(row)

    async def list(self, conn: AsyncConnection, *, include_system: bool = False) -> builtins.list[Tenant]:
        query = select(tenants).order_by(tenants.c.tenant_id)
        if not include_system:
            query = query.where(tenants.c.system.is_(False))
        result = await conn.execute(query)
        return [_tenant(row) for row in result.mappings()]

    async def create(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        display_name: str,
        *,
        status: TenantStatus = "provisioning",
        data_residency: str = "any",
        settings: Mapping[str, JsonValue] | None = None,
        idp_org_id: str | None = None,
        system: bool = False,
    ) -> Tenant:
        """Insert a tenant. It starts `provisioning` unless told otherwise: a half-made tenant serves nobody.

        An id that exists in any status — a purged one included — is `conflict.state` (04 §5.2 step 1).
        """
        _check_new_id(tenant_id)
        now = self._clock.now()
        statement = (
            insert(tenants)
            .values(
                tenant_id=tenant_id,
                idp_org_id=idp_org_id,
                display_name=display_name,
                status=status,
                status_changed_at=now,
                data_residency=data_residency,
                settings=dict(settings or {}),
                system=system,
                created_at=now,
                updated_at=now,
            )
            .returning(tenants)
        )
        try:
            result = await conn.execute(statement)
        except IntegrityError as exc:
            raise PlatformError("conflict.state", "This tenant id is already in use.", cause=exc) from exc
        return _tenant(result.mappings().one())

    async def create_system(self, conn: AsyncConnection, tenant_id: str, display_name: str) -> Tenant:
        """A tenant that is never provisioned: `system`, `active` at once, with a zero budget."""
        return await self.create(
            conn, tenant_id, display_name, status="active", settings=_ZERO_BUDGET, system=True
        )

    async def update_settings(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        settings: Mapping[str, JsonValue],
        *,
        expected_version: int,
    ) -> Tenant:
        """Replace the settings if `settings_version` is still `expected_version` (02 §21.3 If-Match)."""
        statement = (
            update(tenants)
            .where(tenants.c.tenant_id == tenant_id, tenants.c.settings_version == expected_version)
            .values(
                settings=dict(settings),
                settings_version=tenants.c.settings_version + 1,
                updated_at=self._clock.now(),
            )
            .returning(tenants)
        )
        row = (await conn.execute(statement)).mappings().one_or_none()
        if row is None:
            await self._raise_missing_or_stale(conn, tenant_id)
        return _tenant(row)

    async def set_status(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        status: TenantStatus,
        *,
        reason: str,
        changed_by: str,
        purge_after: datetime | None = None,
    ) -> Tenant:
        """Record a status. Which moves are allowed is the lifecycle's to decide (02 §21.6), not this."""
        now = self._clock.now()
        values: dict[str, object] = {
            "status": status,
            "status_reason": reason,
            "status_changed_by": changed_by,
            "status_changed_at": now,
            "updated_at": now,
        }
        if purge_after is not None:
            values["purge_after"] = purge_after
        statement = update(tenants).where(tenants.c.tenant_id == tenant_id).values(values).returning(tenants)
        row = (await conn.execute(statement)).mappings().one_or_none()
        if row is None:
            raise PlatformError("resource.not_found")
        return _tenant(row)

    async def exists_in_any_status(self, conn: AsyncConnection, tenant_id: str) -> bool:
        """Whether the id was ever used — `purged` included, since an id is never given out twice."""
        result = await conn.execute(select(exists().where(tenants.c.tenant_id == tenant_id)))
        return bool(result.scalar())

    async def _raise_missing_or_stale(self, conn: AsyncConnection, tenant_id: str) -> NoReturn:
        if await self.exists_in_any_status(conn, tenant_id):
            raise PlatformError("conflict.state", "The settings were changed since they were read.")
        raise PlatformError("resource.not_found")
