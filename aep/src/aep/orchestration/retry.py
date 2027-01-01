"""Retry policy (02 §10.5) and the wait a retry takes.

The policy and its two pure functions live in `aep.common.retry`, because the orchestration core calls them
and may import nothing outside `aep.common` (05 §1); they are re-exported here, where WP-3.3 put them. What
stays here is the one part that is not pure: the `Sleeper` the direct path waits through, injected so that a
test's retries take no time and their delays can be read.
"""

import asyncio
from typing import Protocol

from aep.common.retry import NAMED_POLICIES, NEVER_RETRIED, RetryPolicy, delay_ms, should_retry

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
