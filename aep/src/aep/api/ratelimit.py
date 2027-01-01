"""Requests per minute, per user and per tenant: one token bucket each, in Valkey (04 §9.4, 05 §2.1 step 4).

Both buckets are checked and charged by one Lua script, so that they move together: a request is let
through only when the person *and* the tenant have a token, and then both pay; a refused request pays
nothing, so a tenant at its limit does not also drain each of its users'. A bucket holds a minute's
allowance (the limit per minute) and refills continuously. Time is the injected `Clock`'s, passed to the
script, so a test fixes it.

**Fail open.** A limiter that cannot reach Valkey lets the request through and counts it in
`aep_ratelimit_failopen_total`: an outage of a cache must not become an outage of the platform. Everything
else that bounds a request — the execution budget, the tenant's workflow ceiling, the database's statement
timeout — is not in Valkey and still holds.

Buckets hold no tenant data, so they use `cache.key` with the raw client (05 §1).
"""

import math
from typing import Annotated, Final

import structlog
from fastapi import Depends, Request
from redis.asyncio import Redis
from redis.exceptions import RedisError

from aep.api.deps import CtxDep
from aep.common import cache
from aep.common.clock import Clock
from aep.common.errors import PlatformError
from aep.common.types import RateLimits
from aep.observability import counters

_log = structlog.get_logger(__name__)

FAILOPEN_COUNTER: Final = "aep_ratelimit_failopen_total"
_WINDOW_MS: Final = 60_000
_TTL_MS: Final = 2 * _WINDOW_MS  # a bucket idle for a full refill is a full bucket: nothing to remember

# KEYS: user bucket, tenant bucket. ARGV: now (ms), then for each bucket its capacity and its refill per ms.
# Returns {allowed, retry_after_ms, scope}: scope 1 is the user's bucket, 2 the tenant's.
_SCRIPT: Final = """
local now = tonumber(ARGV[1])
local function refill(key, capacity, rate)
  local data = redis.call('HMGET', key, 'tokens', 'at')
  local tokens = tonumber(data[1])
  local at = tonumber(data[2])
  if tokens == nil or at == nil then
    return capacity, now
  end
  if now > at then
    tokens = math.min(capacity, tokens + (now - at) * rate)
    at = now
  end
  return tokens, at
end
local cap_u, rate_u = tonumber(ARGV[2]), tonumber(ARGV[3])
local cap_t, rate_t = tonumber(ARGV[4]), tonumber(ARGV[5])
local tok_u, at_u = refill(KEYS[1], cap_u, rate_u)
local tok_t, at_t = refill(KEYS[2], cap_t, rate_t)
local allowed, wait, scope = 1, 0, 0
if tok_u < 1 then
  allowed, wait, scope = 0, math.ceil((1 - tok_u) / rate_u), 1
elseif tok_t < 1 then
  allowed, wait, scope = 0, math.ceil((1 - tok_t) / rate_t), 2
else
  tok_u, tok_t = tok_u - 1, tok_t - 1
end
redis.call('HSET', KEYS[1], 'tokens', tostring(tok_u), 'at', tostring(at_u))
redis.call('PEXPIRE', KEYS[1], tonumber(ARGV[6]))
redis.call('HSET', KEYS[2], 'tokens', tostring(tok_t), 'at', tostring(at_t))
redis.call('PEXPIRE', KEYS[2], tonumber(ARGV[6]))
return {allowed, wait, scope}
"""


class RateLimited(PlatformError):
    """`429 rate_limit.exceeded` with its `Retry-After` (RFC 9110 §10.2.3)."""

    def __init__(self, retry_after_seconds: int, scope: str) -> None:
        super().__init__("rate_limit.exceeded", details={"scope": scope})
        self.response_headers = {"Retry-After": str(max(1, retry_after_seconds))}


class RateLimiter:
    def __init__(self, client: Redis, clock: Clock) -> None:
        self._clock = clock
        self._script = client.register_script(_SCRIPT)

    async def check(self, tenant_id: str, subject_id: str, limits: RateLimits) -> None:
        """Charge one request to the person and the tenant, or raise `RateLimited`. A Valkey that cannot be
        reached lets the request through (see the module's note)."""
        per_user = limits.requests_per_minute_per_user
        per_tenant = limits.requests_per_minute_per_tenant
        now_ms = int(self._clock.now().timestamp() * 1000)
        try:
            allowed, wait_ms, scope = await self._script(
                keys=[
                    cache.key(tenant_id, "ratelimit", "user", subject_id),
                    cache.key(tenant_id, "ratelimit", "tenant"),
                ],
                args=[
                    now_ms,
                    per_user,
                    per_user / _WINDOW_MS,
                    per_tenant,
                    per_tenant / _WINDOW_MS,
                    _TTL_MS,
                ],
            )
        except (RedisError, OSError, TimeoutError):
            counters.inc(FAILOPEN_COUNTER)
            _log.warning("ratelimit.failopen", tenant_id=tenant_id)
            return
        if int(allowed) != 1:
            raise RateLimited(math.ceil(int(wait_ms) / 1000), "user" if int(scope) == 1 else "tenant")


def get_rate_limiter(request: Request) -> RateLimiter:
    limiter: RateLimiter = request.app.state.rate_limiter
    return limiter


async def enforce_rate_limit(ctx: CtxDep, limiter: Annotated[RateLimiter, Depends(get_rate_limiter)]) -> None:
    """Step 4 of 05 §2.1, as a dependency of the routes that start work: after authentication, which is what
    names the person and the tenant, and before the handler."""
    await limiter.check(ctx.tenant_id, ctx.principal.subject_id, ctx.tenant_settings.rate_limits)


RateLimitDep = Annotated[None, Depends(enforce_rate_limit)]
