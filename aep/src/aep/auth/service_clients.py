"""Machine callers, and which kind of caller a token is (04 §3.1 check 7, §3.8; 02 §21.5).

The kind is decided by which list the token's `azp` is on — never by the token's shape:

| `azp`                                        | Outcome                                                  |
|----------------------------------------------|----------------------------------------------------------|
| in `AEP_AUTH_ALLOWED_CLIENTS`                | a person, whatever other claims the token carries        |
| a registered service client                  | a machine — and the token must be the client's own: its  |
|                                              | `client_id` claim equals `azp`, else refused             |
| on both lists                                | refused: a client is one or the other, never both        |
| on neither                                   | refused                                                  |

A refusal is `401 auth.invalid_token` with the audit reason `client_not_allowed`, the same body as every other
authentication failure. A registered client whose row is `disabled` is still classified a machine here; the
request is refused as a locked subject after its tenant is resolved (05 §2.1 step 5).

`control.service_clients` is global — read before a tenant is known — so it has no row policy (03 §3); the
request path reads it on the runtime role in the platform's own session, and caches each answer, an absent
row included, for `AEP_SUBJECT_LOCK_CACHE_S`. When the table cannot be read and nothing fresh is cached, the
request is answered `503 auth.unavailable` (dependency `clients`).
"""

import re
from collections import OrderedDict
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Literal, Protocol

import structlog
from sqlalchemy import select

from aep.auth.verifier import VerifiedClaims, reject
from aep.common.clock import Clock
from aep.common.errors import PlatformError
from aep.common.types import ContractModel
from aep.storage.engine import Engines
from aep.storage.session import platform_session
from aep.storage.tables import service_clients

_log = structlog.get_logger(__name__)

CLIENT_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{1,62}")  # 02 §2
MAX_CACHED_CLIENTS = 4096

CallerKind = Literal["user", "service"]


class ServiceClient(ContractModel):
    """A row of `control.service_clients`: one client, one tenant (04 §3.8)."""

    client_id: str
    tenant_id: str
    status: Literal["active", "disabled"]


class ServiceClientLoader(Protocol):
    async def load(self, client_id: str) -> ServiceClient | None: ...


class DatabaseServiceClientLoader:
    def __init__(self, engines: Engines) -> None:
        self._engines = engines

    async def load(self, client_id: str) -> ServiceClient | None:
        query = select(
            service_clients.c.client_id, service_clients.c.tenant_id, service_clients.c.status
        ).where(service_clients.c.client_id == client_id)
        async with platform_session(self._engines) as conn:
            row = (await conn.execute(query)).mappings().one_or_none()
        return None if row is None else ServiceClient.model_validate(dict(row))


class ServiceClientRegistry:
    def __init__(
        self,
        loader: ServiceClientLoader,
        clock: Clock,
        *,
        allowed_clients: Iterable[str],
        cache_seconds: int,
    ) -> None:
        self._loader = loader
        self._clock = clock
        self._allowed = frozenset(allowed_clients)
        self._ttl = timedelta(seconds=cache_seconds)
        self._cache: OrderedDict[str, tuple[ServiceClient | None, datetime]] = OrderedDict()

    async def lookup(self, client_id: str) -> ServiceClient | None:
        """The registration of `client_id`, at most `AEP_SUBJECT_LOCK_CACHE_S` old; None when unregistered."""
        if CLIENT_ID_PATTERN.fullmatch(client_id) is None:
            return None  # cannot be a row: the table's check constraint has the same pattern
        now = self._clock.now()
        cached = self._cache.get(client_id)
        if cached is not None and now - cached[1] < self._ttl:
            return cached[0]
        try:
            client = await self._loader.load(client_id)
        except Exception as exc:
            # Nothing fresh to answer with: the caller's kind cannot be told, which is not the caller's fault.
            _log.error("auth.service_client_load_failed", error=type(exc).__name__)
            raise PlatformError("auth.unavailable", details={"dependency": "clients"}) from None
        self._cache[client_id] = (client, now)
        self._cache.move_to_end(client_id)
        while len(self._cache) > MAX_CACHED_CLIENTS:
            self._cache.popitem(last=False)
        return client

    def invalidate(self, client_id: str | None = None) -> None:
        """For whoever changes a row in this process (WP-1.5): the next lookup reads the table."""
        if client_id is None:
            self._cache.clear()
        else:
            self._cache.pop(client_id, None)

    async def classify(self, claims: VerifiedClaims) -> CallerKind:
        azp = claims.authorized_party
        if azp is None:
            reject("client_not_allowed")
        client = await self.lookup(azp)
        if azp in self._allowed:
            if client is not None:
                # A misconfiguration (02 §19, 04 §3.1 check 7): neither reading of the token is safe.
                _log.error("auth.client_on_both_lists", client_id=azp)
                reject("client_not_allowed")
            return "user"
        if client is None:
            reject("client_not_allowed")
        if claims.client_id != azp:
            # A person's token obtained through a machine's client: Keycloak sets `client_id` only on a
            # client-credentials token (04 §3.8).
            reject("client_not_allowed")
        return "service"
