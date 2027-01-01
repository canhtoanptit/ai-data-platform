"""Valkey keys and the tenant cache (04 §5, 05 §1).

Two rules, and this module is where both are kept:

- **`key(tenant_id, namespace, *parts)` is the only way to build a Valkey key.** Every key starts with the
  tenant it belongs to, so a key built for one tenant can never name another's value, and no module writes
  a key by hand (a unit test reads the source for it).
- **`TenantCache` is the only way to read or write a cached value.** A value is stored as
  `{"t": tenant_id, "v": value}`; `get` checks the `t` against the tenant the key was built for, and a
  value stored for another tenant is a *miss*, counted in `aep_cache_tenant_mismatch_total` — so even a
  key that collided, or a store that was written to by mistake, cannot hand one tenant another's data.

Counters and rate-limit buckets hold no tenant data and use `key()` with the raw client. This is not the
in-process `TenantSettingsCache` of `aep.auth` (which holds `TenantSettings` only); the two never share a
store.

A cache is an optimisation: a Valkey that cannot be reached is a miss on read and a dropped write, logged
and counted, never an error for the caller.
"""

import json
import re
from collections.abc import Callable
from typing import Final
from urllib.parse import quote

import structlog
from pydantic import JsonValue
from redis.asyncio import Redis
from redis.exceptions import RedisError

_log = structlog.get_logger(__name__)

KEY_PREFIX: Final = "aep"
# The tenant id of 02 §2, as `aep.storage.session.TENANT_ID_PATTERN` has it: this module is below `storage`
# and cannot import it, so a unit test holds the two patterns equal.
TENANT_ID: Final = re.compile(r"[a-z0-9][a-z0-9_-]{1,62}")
_MAX_KEY_LENGTH = 512


class Miss:
    """What `TenantCache.get` returns for no value, an unreadable one, or one stored for another tenant."""

    _instance: "Miss | None" = None

    def __new__(cls) -> "Miss":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "MISS"

    def __bool__(self) -> bool:
        return False


MISS: Final = Miss()


def key(tenant_id: str, namespace: str, *parts: str) -> str:
    """`aep:<tenant>:<namespace>:<part>:…`. A part is percent-encoded, so a `:` in an id (`service:client`)
    cannot be read as a separator, and two different part lists never give one key."""
    if TENANT_ID.fullmatch(tenant_id) is None:
        raise ValueError("a cache key needs a tenant id")
    if not namespace or not namespace.replace("_", "").replace(".", "").isalnum():
        raise ValueError(f"{namespace!r} is not a cache namespace")
    built = ":".join([KEY_PREFIX, tenant_id, namespace, *(quote(part, safe="") for part in parts)])
    if len(built) > _MAX_KEY_LENGTH:
        raise ValueError("a cache key is at most 512 characters")
    return built


class TenantCache:
    """`on_mismatch(namespace)` is how the count of `aep_cache_tenant_mismatch_total` (WP-0.3's registry,
    exported by WP-7.1) reaches `aep.observability.counters`: this module sits below `observability` and may
    not import it, so the composition root passes the counter in (`aep.runtime.container.tenant_cache`)."""

    def __init__(self, client: Redis, *, on_mismatch: Callable[[str], None]) -> None:
        self._client = client
        self._on_mismatch = on_mismatch

    async def get(self, tenant_id: str, namespace: str, *parts: str) -> JsonValue | Miss:
        built = key(tenant_id, namespace, *parts)
        try:
            raw = await self._client.get(built)
        except (RedisError, OSError, TimeoutError):
            _log.warning("cache.unavailable", op="get", namespace=namespace)
            return MISS
        if raw is None:
            return MISS
        try:
            stored = json.loads(raw)
        except ValueError:
            return MISS
        if not isinstance(stored, dict) or "v" not in stored:
            return MISS
        if stored.get("t") != tenant_id:
            self._on_mismatch(namespace)
            _log.warning("cache.tenant_mismatch", namespace=namespace)
            return MISS
        value: JsonValue = stored["v"]
        return value

    async def set(self, tenant_id: str, namespace: str, *parts: str, value: JsonValue, ttl: int) -> None:
        built = key(tenant_id, namespace, *parts)
        payload = json.dumps({"t": tenant_id, "v": value}, separators=(",", ":"), allow_nan=False)
        try:
            await self._client.set(built, payload, ex=ttl)
        except (RedisError, OSError, TimeoutError):
            _log.warning("cache.unavailable", op="set", namespace=namespace)
