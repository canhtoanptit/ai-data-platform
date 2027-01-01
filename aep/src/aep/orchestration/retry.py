"""Retry policy (02 §10.5): pure functions, no clock, no sleep, no randomness of their own.

The caller supplies the jitter draw (`jitter_u`, uniform in [0, 1]) and sleeps through its own `Sleeper`, so a
test runs instantly and a retry's delay is exactly what the formula says.
"""

import asyncio
from typing import Final, Protocol

from pydantic import Field

from aep.common.errors import ERROR_CATALOGUE, ErrorCategory, ErrorInfo, PlatformError
from aep.common.types import ContractModel

__all__ = [
    "NAMED_POLICIES",
    "NEVER_RETRIED",
    "AsyncioSleeper",
    "RetryPolicy",
    "Sleeper",
    "delay_ms",
    "should_retry",
]


class Sleeper(Protocol):
    """Where a retry waits: injected, so a test's retries take no time and their delays can be read."""

    async def sleep(self, milliseconds: float) -> None: ...


class AsyncioSleeper:
    async def sleep(self, milliseconds: float) -> None:
        await asyncio.sleep(milliseconds / 1000.0)


class RetryPolicy(ContractModel):
    max_attempts: int = Field(1, ge=1)
    initial_interval_ms: int = Field(500, ge=0)
    backoff_coefficient: float = Field(2.0, ge=1.0)
    max_interval_ms: int = Field(8_000, ge=0)
    jitter: float = Field(0.2, ge=0.0, le=1.0)
    retry_on: frozenset[str] = frozenset()  # error codes


NAMED_POLICIES: Final[dict[str, RetryPolicy]] = {
    "none": RetryPolicy(),
    "transient-only": RetryPolicy(
        max_attempts=3,
        retry_on=frozenset(
            {
                "tool.timeout",
                "tool.upstream_unavailable",
                "tool.rate_limited",
                "tool.outcome_unknown",
                "model.unavailable",
                "model.rate_limited",
                "knowledge.unavailable",
            }
        ),
    ),
}

# Whatever a policy's `retry_on` says, an error of one of these categories is the same answer the next time.
NEVER_RETRIED: Final = frozenset(
    {
        ErrorCategory.VALIDATION,
        ErrorCategory.AUTHENTICATION,
        ErrorCategory.AUTHORIZATION,
        ErrorCategory.POLICY,
        ErrorCategory.SCHEMA,
        ErrorCategory.BUSINESS_RULE,
        ErrorCategory.BUDGET,
    }
)


def delay_ms(policy: RetryPolicy, attempt: int, jitter_u: float) -> float:
    """The wait after failed attempt `attempt` (1-based):
    `min(max_interval, initial * coefficient^(attempt-1)) * (1 + jitter * (2u - 1))`."""
    base = min(
        float(policy.max_interval_ms),
        policy.initial_interval_ms * policy.backoff_coefficient ** (attempt - 1),
    )
    return base * (1.0 + policy.jitter * (2.0 * jitter_u - 1.0))


def should_retry(
    policy: RetryPolicy,
    error: PlatformError | ErrorInfo | str,
    attempt: int,
    *,
    side_effect: bool,
    idempotent: bool,
) -> bool:
    """Whether failed attempt number `attempt` (1-based) is followed by another.

    Decided from the error code, the policy's `retry_on` and the task's facts — not from the catalogue's
    `retryable` column, which is advice to API callers. A side-effecting task that is not idempotent is never
    retried automatically. An unknown outcome (`tool.outcome_unknown`) of an idempotent write is retried like
    any transient failure, with the same idempotency key; the look-up a non-idempotent, reconcilable write
    gets instead (02 §10.5 rule 2) is the engine's, so here it is not retried.
    """
    code = error if isinstance(error, str) else error.code
    if attempt >= policy.max_attempts:
        return False
    spec = ERROR_CATALOGUE.get(code)
    if spec is not None and spec.category in NEVER_RETRIED:
        return False
    if code not in policy.retry_on:
        return False
    return not (side_effect and not idempotent)
