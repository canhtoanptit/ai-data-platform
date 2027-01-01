"""The limiter's arguments and its answers, with the script replaced (the script itself runs against Valkey in
`tests/integration/test_requests_api.py`)."""

from datetime import UTC, datetime
from typing import Any

import pytest
from redis.exceptions import ConnectionError as ValkeyConnectionError

from aep.api.ratelimit import FAILOPEN_COUNTER, RateLimited, RateLimiter
from aep.common.types import RateLimits
from aep.observability import counters
from tests.support.determinism import FixedClock

pytestmark = pytest.mark.unit


class FakeScript:
    def __init__(self, answer: tuple[int, int, int] | Exception) -> None:
        self.answer = answer
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, *, keys: list[str], args: list[Any]) -> tuple[int, int, int]:
        self.calls.append({"keys": keys, "args": args})
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class FakeClient:
    def __init__(self, script: FakeScript) -> None:
        self.script = script

    def register_script(self, source: str) -> FakeScript:
        assert "HMGET" in source and "PEXPIRE" in source
        return self.script


def limiter(answer: tuple[int, int, int] | Exception) -> tuple[RateLimiter, FakeScript]:
    script = FakeScript(answer)
    clock = FixedClock(datetime(2026, 12, 6, 0, 0, 0, tzinfo=UTC))
    return RateLimiter(FakeClient(script), clock), script  # type: ignore[arg-type]


async def test_the_script_gets_both_buckets_the_clock_and_the_limits() -> None:
    subject = "094a665b-68f5-4654-aec7-d3cffbb77d5e"
    guard, script = limiter((1, 0, 0))
    await guard.check(
        "acme", subject, RateLimits(requests_per_minute_per_user=30, requests_per_minute_per_tenant=600)
    )
    [call] = script.calls
    assert call["keys"] == [f"aep:acme:ratelimit:user:{subject}", "aep:acme:ratelimit:tenant"]
    now_ms = int(datetime(2026, 12, 6, tzinfo=UTC).timestamp() * 1000)
    assert call["args"] == [now_ms, 30, 30 / 60000, 600, 600 / 60000, 120000]


async def test_a_refusal_carries_how_long_to_wait_and_whose_bucket_was_empty() -> None:
    guard, _ = limiter((0, 1500, 1))
    with pytest.raises(RateLimited) as refused:
        await guard.check("acme", "sub", RateLimits())
    assert refused.value.code == "rate_limit.exceeded"
    assert refused.value.response_headers == {"Retry-After": "2"}  # 1.5 s, rounded up
    assert refused.value.details == {"scope": "user"}
    guard, _ = limiter((0, 61000, 2))
    with pytest.raises(RateLimited) as busy:
        await guard.check("acme", "sub", RateLimits())
    assert busy.value.details == {"scope": "tenant"} and busy.value.response_headers == {"Retry-After": "61"}
    guard, _ = limiter((0, 0, 1))
    with pytest.raises(RateLimited) as immediate:
        await guard.check("acme", "sub", RateLimits())
    assert immediate.value.response_headers == {"Retry-After": "1"}  # never "0"


@pytest.mark.parametrize(
    "failure", [ValkeyConnectionError("refused"), OSError("unreachable"), TimeoutError()]
)
async def test_an_unreachable_valkey_lets_the_request_through_and_counts(failure: Exception) -> None:
    guard, _ = limiter(failure)
    before = counters.value(FAILOPEN_COUNTER)
    await guard.check("acme", "sub", RateLimits())
    assert counters.value(FAILOPEN_COUNTER) == before + 1
