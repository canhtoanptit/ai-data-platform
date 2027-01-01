"""Retry policy (02 §10.5): pure, no clock, no sleep."""

import pytest

from aep.common.errors import ERROR_CATALOGUE, PlatformError
from aep.orchestration.retry import NAMED_POLICIES, NEVER_RETRIED, RetryPolicy, delay_ms, should_retry

pytestmark = pytest.mark.unit

TRANSIENT = NAMED_POLICIES["transient-only"]


@pytest.mark.parametrize("attempt", [1, 2, 3, 4, 5])
@pytest.mark.parametrize("jitter_u", [0.0, 0.5, 0.999])
def test_delay_formula(attempt: int, jitter_u: float) -> None:
    policy = RetryPolicy(initial_interval_ms=500, backoff_coefficient=2.0, max_interval_ms=8_000, jitter=0.2)
    base = min(8_000, 500 * 2 ** (attempt - 1))
    expected = base * (1 + 0.2 * (2 * jitter_u - 1))
    assert delay_ms(policy, attempt, jitter_u) == pytest.approx(expected)


def test_delay_capped() -> None:
    policy = RetryPolicy()
    # Twelve doublings would be two million milliseconds; the cap holds, and jitter moves it by 20 % at most.
    assert delay_ms(policy, 12, 0.5) == pytest.approx(8_000)
    assert delay_ms(policy, 12, 1.0) == pytest.approx(8_000 * 1.2)
    assert delay_ms(policy, 12, 0.0) == pytest.approx(8_000 * 0.8)


def test_never_retried_categories() -> None:
    """Whatever a policy lists, an error of these categories is the same answer the next time."""
    codes = [code for code, spec in ERROR_CATALOGUE.items() if spec.category in NEVER_RETRIED]
    assert {"tool.input_invalid", "tool.business_rule", "budget.exhausted", "tool.output_invalid"} <= set(
        codes
    )
    greedy = RetryPolicy(max_attempts=5, retry_on=frozenset(codes))
    for code in codes:
        assert not should_retry(greedy, code, 1, side_effect=False, idempotent=True), code


def test_only_listed_codes_retry() -> None:
    assert should_retry(TRANSIENT, "tool.upstream_unavailable", 1, side_effect=False, idempotent=True)
    assert should_retry(TRANSIENT, PlatformError("tool.timeout"), 1, side_effect=False, idempotent=True)
    # Not listed: an upstream's own error, an unknown code, and any code under the `none` policy.
    assert not should_retry(TRANSIENT, "tool.upstream_error", 1, side_effect=False, idempotent=True)
    assert not should_retry(TRANSIENT, "no.such.code", 1, side_effect=False, idempotent=True)
    assert not should_retry(
        NAMED_POLICIES["none"], "tool.upstream_unavailable", 1, side_effect=False, idempotent=True
    )


def test_non_idempotent_side_effect_never_retried() -> None:
    for code in ("tool.upstream_unavailable", "tool.timeout", "tool.outcome_unknown"):
        assert not should_retry(TRANSIENT, code, 1, side_effect=True, idempotent=False), code
    # An idempotent write is retried like a read, with the same key; so is an unknown outcome of one.
    assert should_retry(TRANSIENT, "tool.outcome_unknown", 1, side_effect=True, idempotent=True)
    # A read is retried whether or not it says it is idempotent: repeating it changes nothing.
    assert should_retry(TRANSIENT, "tool.timeout", 1, side_effect=False, idempotent=False)


def test_max_attempts() -> None:
    assert should_retry(TRANSIENT, "tool.timeout", 1, side_effect=False, idempotent=True)
    assert should_retry(TRANSIENT, "tool.timeout", 2, side_effect=False, idempotent=True)
    assert not should_retry(TRANSIENT, "tool.timeout", 3, side_effect=False, idempotent=True)
    assert not should_retry(NAMED_POLICIES["none"], "tool.timeout", 1, side_effect=False, idempotent=True)
