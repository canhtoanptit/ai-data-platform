"""Tool rate limits, gateway step 7 (02 §11.4, 04 §9.4, 05 §9): per tenant per tool, and per subject per tool.

- **Per tenant** — a token bucket under `cache.key(tenant_id, "toolrate", tool_id)`: capacity and refill are
  the manifest's `rateLimit.perTenantPerMinute` (a minute's allowance, refilled continuously).
- **Per subject** — when the manifest sets `rateLimit.perSubjectPerHour` (a side-effecting tool only, 08 §5):
  a sliding hour, a sorted set of the calls' times under `cache.key(tenant_id, "toolrate", tool_id,
  "subject", <hash of subject_id>)` — a hash, so the key holds no identifier and has one shape whatever the
  id. A bound on what one account can change before anyone looks (04 §8).

Both are checked and charged by **one Lua script**, so they move together: a call is let through only when
both have room, and only then do both pay; a refused call pays nothing. Time is the injected `Clock`'s.

**Fails open.** Anything that stops the check — a Valkey that cannot be reached above all — lets the call
through and counts it in `aep_ratelimit_failopen_total`: rate limiting protects capacity, not correctness
(05 §9) — policy, the execution budget and the idempotency indexes are not in Valkey and still hold.
"""

import math
from collections.abc import Callable
from typing import Final, Literal

import structlog
from redis.asyncio import Redis

from aep.common import cache
from aep.common.clock import Clock
from aep.common.hashing import sha256_hex
from aep.common.ids import new_id
from aep.observability import counters

__all__ = ["FAILOPEN_COUNTER", "RateDecision", "ToolRateLimiter"]

_log = structlog.get_logger(__name__)

FAILOPEN_COUNTER: Final = "aep_ratelimit_failopen_total"
_MINUTE_MS: Final = 60_000
_HOUR_MS: Final = 3_600_000
_BUCKET_TTL_MS: Final = 2 * _MINUTE_MS  # a bucket idle for a full refill is a full bucket

# KEYS: tenant bucket, subject window.
# ARGV: now (ms), use bucket (0/1), capacity, refill per ms, use window (0/1), limit, member, window (ms),
#       bucket ttl (ms).
# Returns {allowed, retry_after_ms, scope}: scope 1 is the tenant's bucket, 2 the subject's window.
_SCRIPT: Final = """
local now = tonumber(ARGV[1])
local use_bucket = ARGV[2] == '1'
local capacity, rate = tonumber(ARGV[3]), tonumber(ARGV[4])
local use_window = ARGV[5] == '1'
local limit, member, window = tonumber(ARGV[6]), ARGV[7], tonumber(ARGV[8])
local tokens, at = capacity, now
if use_bucket then
  local data = redis.call('HMGET', KEYS[1], 'tokens', 'at')
  local stored, stamp = tonumber(data[1]), tonumber(data[2])
  if stored ~= nil and stamp ~= nil then
    tokens, at = stored, stamp
    if now > stamp then
      tokens = math.min(capacity, stored + (now - stamp) * rate)
      at = now
    end
  end
  if tokens < 1 then
    return {0, math.ceil((1 - tokens) / rate), 1}
  end
end
if use_window then
  redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', now - window)
  if redis.call('ZCARD', KEYS[2]) >= limit then
    local oldest = redis.call('ZRANGE', KEYS[2], 0, 0, 'WITHSCORES')
    return {0, math.max(1, window - (now - tonumber(oldest[2]))), 2}
  end
end
if use_bucket then
  redis.call('HSET', KEYS[1], 'tokens', tostring(tokens - 1), 'at', tostring(at))
  redis.call('PEXPIRE', KEYS[1], tonumber(ARGV[9]))
end
if use_window then
  redis.call('ZADD', KEYS[2], now, member)
  redis.call('PEXPIRE', KEYS[2], window)
end
return {1, 0, 0}
"""


class RateDecision:
    """A refusal: which limit, and how long until a call would be let through."""

    def __init__(self, scope: Literal["tenant", "subject"], retry_after_seconds: int) -> None:
        self.scope = scope
        self.retry_after_seconds = retry_after_seconds


def subject_part(subject_id: str) -> str:
    """The subject's part of its window's key: a hash of the id, so a key holds no identifier and an id of any
    length or alphabet makes a key of one shape."""
    return sha256_hex(subject_id.encode("utf-8", "surrogatepass"))[:32]


class ToolRateLimiter:
    def __init__(self, client: Redis, clock: Clock, *, id_factory: Callable[[str], str] = new_id) -> None:
        self._clock = clock
        self._new_id = id_factory
        self._script = client.register_script(_SCRIPT)

    async def check(
        self,
        tenant_id: str,
        tool_id: str,
        subject_id: str,
        *,
        per_tenant_per_minute: int | None,
        per_subject_per_hour: int | None,
    ) -> RateDecision | None:
        """Charge one call, or say why not. `None`: let through — also when Valkey cannot be reached."""
        if per_tenant_per_minute is None and per_subject_per_hour is None:
            return None
        capacity = per_tenant_per_minute or 0
        try:
            now_ms = int(self._clock.now().timestamp() * 1000)
            subject = subject_part(subject_id)
            allowed, wait_ms, scope = await self._script(
                keys=[
                    cache.key(tenant_id, "toolrate", tool_id),
                    cache.key(tenant_id, "toolrate", tool_id, "subject", subject),
                ],
                args=[
                    now_ms,
                    1 if per_tenant_per_minute is not None else 0,
                    capacity,
                    capacity / _MINUTE_MS,
                    1 if per_subject_per_hour is not None else 0,
                    per_subject_per_hour or 0,
                    # Members of the window are unique, so two calls in one millisecond are two calls.
                    f"{now_ms}:{self._new_id('tex')}",
                    _HOUR_MS,
                    _BUCKET_TTL_MS,
                ],
            )
        except Exception as exc:
            # Rate limiting protects capacity, not data (05 §9): whatever stops the check lets the call
            # through, counted — an unreachable Valkey, a key it refuses, an answer it did not mean to give.
            counters.inc(FAILOPEN_COUNTER)
            _log.warning(
                "tool_ratelimit.failopen", tenant_id=tenant_id, tool=tool_id, error=type(exc).__name__
            )
            return None
        try:
            if int(allowed) == 1:
                return None
            return RateDecision(
                "tenant" if int(scope) == 1 else "subject", max(1, math.ceil(int(wait_ms) / 1000))
            )
        except (TypeError, ValueError) as exc:
            counters.inc(FAILOPEN_COUNTER)
            _log.warning(
                "tool_ratelimit.failopen", tenant_id=tenant_id, tool=tool_id, error=type(exc).__name__
            )
            return None
