"""The ways the platform opens a database transaction, and the tenant each one is bound to (03 §2.1, 04 §5).

Every session is a transaction. The tenant is set with `set_config('app.tenant_id', …, true)` — local to that
transaction — so a pooled connection never carries one request's tenant into the next; a session-level
setting would. Row security keys every tenant table on that setting, and a transaction that has none sees no
tenant's row and can insert none.
"""

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.errors import PlatformError
from aep.storage.engine import Engines

# The reserved pseudo-tenant of the platform's own records (03 §2.1 "The platform's own rows").
PLATFORM_TENANT = "_platform"
TENANT_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{1,62}")  # 02 §2; `_platform` does not match it

# The jobs that may use the bypass role (04 §5 rule 2). A job that works tenant by tenant lists the tenants
# here once and opens a tenant session for each; the bypass role is for the statement that has to span
# tenants, not for convenience.
ALLOWED_OPS_JOBS: frozenset[str] = frozenset(
    {"retention_sweep", "usage_rollup", "audit_export", "janitor", "outbox_relay"}
)

_SET_TENANT = text("select set_config('app.tenant_id', :tenant_id, true)")


def is_tenant_id(value: str) -> bool:
    """True for an id a tenant can have; false for `_platform`, which no tenant has."""
    return TENANT_ID_PATTERN.fullmatch(value) is not None


def _require_tenant(tenant_id: str) -> None:
    # Checked before any connection is taken: a tenant id that came out of a token must never select the
    # platform's rows, and a malformed one must never reach SQL.
    if tenant_id == PLATFORM_TENANT or not is_tenant_id(tenant_id):
        raise PlatformError("auth.tenant_unresolved")


async def _set_tenant(conn: AsyncConnection, tenant_id: str) -> None:
    await conn.execute(_SET_TENANT, {"tenant_id": tenant_id})


@asynccontextmanager
async def tenant_session(engines: Engines, tenant_id: str) -> AsyncIterator[AsyncConnection]:
    """A request-path (`aep_app`) transaction bound to one tenant. Commits on exit, rolls back on error."""
    _require_tenant(tenant_id)
    async with engines.runtime.begin() as conn:
        await _set_tenant(conn, tenant_id)
        yield conn


@asynccontextmanager
async def platform_session(engines: Engines) -> AsyncIterator[AsyncConnection]:
    """A request-path transaction bound to `_platform`: what the runtime records on its own account."""
    async with engines.runtime.begin() as conn:
        await _set_tenant(conn, PLATFORM_TENANT)
        yield conn


@asynccontextmanager
async def control_session(engines: Engines, tenant_id: str | None = None) -> AsyncIterator[AsyncConnection]:
    """A control-plane (`aep_control`) transaction.

    With a tenant it can write that tenant's control rows; with `"_platform"`, the platform's own (a registry
    transition and its audit event). Without one it reaches only the global tables and the list of tenants.
    """
    if tenant_id is not None and tenant_id != PLATFORM_TENANT:
        _require_tenant(tenant_id)
    async with engines.control.begin() as conn:
        if tenant_id is not None:
            await _set_tenant(conn, tenant_id)
        yield conn


@asynccontextmanager
async def ops_session(engines: Engines, job_name: str) -> AsyncIterator[AsyncConnection]:
    """A transaction on the bypass role, for the named maintenance jobs only."""
    if job_name not in ALLOWED_OPS_JOBS:
        raise PlatformError(
            "internal.error", f"{job_name!r} is not a job allowed to use the bypass role (ALLOWED_OPS_JOBS)."
        )
    async with engines.ops.begin() as conn:
        yield conn


@asynccontextmanager
async def purge_session(engines: Engines, tenant_id: str) -> AsyncIterator[AsyncConnection]:
    """A transaction on the purge role, bound to the tenant being removed exactly as a request's would be.

    The row policy then admits the role to that tenant's rows only while `control.purge_allowed` is true.
    """
    _require_tenant(tenant_id)
    async with engines.purge.begin() as conn:
        await _set_tenant(conn, tenant_id)
        yield conn
