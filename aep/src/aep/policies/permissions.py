"""What a subject may do: the permissions resolved from the tenant's role bindings (02 §12.2).

`resolve(tenant_id, principals)` is the union of `permission` over the tenant's `active` bindings whose
principal is one of the caller's `role:`, `group:` or `service:` principals — a `suppressed` row grants
nothing, and neither does a row seeded by a pack that is not enabled for the tenant — **minus every operator
permission unless the tenant is the operator tenant** (02 §21.1). A binding of `platform.killswitch` that
the seed wrote into `globex` (scenario S66) is therefore a row that exists and a permission nobody holds.

Resolutions are cached per (tenant, the principals considered — the service id is one of them) for 60 seconds
by the injected clock, and dropped when the registry revision moves (every binding change bumps it) or when
this process changed a tenant's bindings (`invalidate`). A binding read that fails is not answered from an
expired entry: a permission that was taken away must not outlive its cache because the database hiccuped.
"""

from collections import OrderedDict
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import Literal, Protocol

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.clock import Clock
from aep.common.errors import PlatformError
from aep.common.settings import Settings
from aep.policies.scopes import effective_permissions, has_permission, machine_may_hold
from aep.storage import tables as t
from aep.storage.engine import Engines
from aep.storage.session import tenant_session

__all__ = [
    "BindingReader",
    "DatabaseBindingReader",
    "PermissionResolver",
    "binding_principals",
    "has_permission",
]

_log = structlog.get_logger(__name__)

CACHE_TTL = timedelta(seconds=60)
MAX_CACHED = 10_000
# The principal kinds a binding names (03 §3). `user:`, `email:` and `tenant:` are access principals for
# document ACLs, not subjects of a role binding.
BINDING_PREFIXES = ("role:", "group:", "service:")


def binding_principals(principals: Sequence[str]) -> list[str]:
    return sorted({p for p in principals if p.startswith(BINDING_PREFIXES)})


class BindingReader(Protocol):
    async def read(self, tenant_id: str, principals: Sequence[str]) -> frozenset[str]:
        """The permissions the tenant's bindings give any of `principals`, operator ones included."""
        ...


class DatabaseBindingReader:
    """Reads in the tenant's own session, on the request-path role."""

    def __init__(self, engines: Engines) -> None:
        self._engines = engines

    async def read(self, tenant_id: str, principals: Sequence[str]) -> frozenset[str]:
        async with tenant_session(self._engines, tenant_id) as conn:
            return await self._read(conn, tenant_id, principals)

    async def _read(self, conn: AsyncConnection, tenant_id: str, principals: Sequence[str]) -> frozenset[str]:
        bindings, packs = t.role_bindings, t.tenant_packs
        enabled = (
            select(packs.c.pack_id)
            .where(packs.c.tenant_id == tenant_id, packs.c.enabled.is_(True))
            .scalar_subquery()
        )
        query = select(bindings.c.permission).where(
            bindings.c.tenant_id == tenant_id,
            bindings.c.status == "active",
            bindings.c.principal.in_(list(principals)),
            # A pack's defaults grant only while the pack is enabled; a tenant's and the platform's always do.
            (bindings.c.source != "pack") | (bindings.c.pack_id.in_(enabled)),
        )
        return frozenset((await conn.execute(query)).scalars().all())


class PermissionResolver:
    def __init__(
        self,
        reader: BindingReader,
        clock: Clock,
        settings: Settings,
        *,
        revision: Callable[[], int] = lambda: 0,
    ) -> None:
        self._reader = reader
        self._clock = clock
        self._settings = settings
        self._revision = revision
        self._entries: OrderedDict[tuple[str, str, tuple[str, ...]], tuple[frozenset[str], datetime, int]] = (
            OrderedDict()
        )

    async def resolve(
        self,
        tenant_id: str,
        principals: Sequence[str],
        *,
        subject_type: Literal["user", "service"] = "user",
    ) -> frozenset[str]:
        """The permissions `principals` hold in the tenant: operator permissions only in the operator tenant,
        and, for a service subject, only what a machine may hold (`scopes.machine_may_hold`) — whichever
        binding gave it the rest: its `service:` principal, a role or group of its account, a pack default or
        a platform row (04 §3.8)."""
        considered = binding_principals(principals)
        key = (tenant_id, subject_type, tuple(considered))
        now = self._clock.now()
        revision = self._revision()
        entry = self._entries.get(key)
        if entry is not None and now - entry[1] < CACHE_TTL and entry[2] == revision:
            self._entries.move_to_end(key)
            return entry[0]
        try:
            granted = await self._reader.read(tenant_id, considered) if considered else frozenset()
        except PlatformError:
            raise
        except Exception as exc:
            self._entries.pop(key, None)
            _log.error("permissions.resolve_failed", tenant_id=tenant_id, error=type(exc).__name__)
            raise PlatformError("policy.unavailable") from None
        effective = effective_permissions(granted, tenant_id, self._settings)
        if subject_type == "service":
            effective = frozenset(p for p in effective if machine_may_hold(p))
        self._entries[key] = (effective, now, revision)
        self._entries.move_to_end(key)
        while len(self._entries) > MAX_CACHED:
            self._entries.popitem(last=False)
        return effective

    def invalidate(self, tenant_id: str | None = None) -> None:
        """Drop this process's cached resolutions of a tenant (every tenant without an argument); other
        processes follow the registry revision."""
        if tenant_id is None:
            self._entries.clear()
            return
        for key in [k for k in self._entries if k[0] == tenant_id]:
            del self._entries[key]
