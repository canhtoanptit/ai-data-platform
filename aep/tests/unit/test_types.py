from decimal import Decimal

import pytest
from pydantic import ValidationError

from aep.common.clock import SystemClock, format_timestamp
from aep.common.types import Actor, ExecutionBudget, Taint, UsageSummary
from tests.support.determinism import FixedClock

pytestmark = pytest.mark.unit


def test_models_forbid_unknown_fields_and_are_frozen() -> None:
    with pytest.raises(ValidationError):
        Actor(type="user", id="u1", unexpected=1)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        Actor(type="robot", id="u1")  # type: ignore[arg-type]
    actor = Actor(type="agent", id="collections.analyst_agent", version="1.0.0")
    with pytest.raises(ValidationError):
        actor.id = "other"  # type: ignore[misc]


def test_budget_defaults_and_usage_serialisation() -> None:
    assert ExecutionBudget().max_cost_usd == Decimal("0.50")
    usage = UsageSummary(model_calls=2, cost_usd=Decimal("0.004120"))
    assert usage.model_dump(mode="json")["cost_usd"] == "0.004120"
    assert Taint().untrusted_content is False


def test_clocks() -> None:
    clock = FixedClock()
    assert format_timestamp(clock.now()) == "2026-12-06T09:15:30.123Z"
    clock.advance(seconds=90)
    assert format_timestamp(clock.now()) == "2026-12-06T09:17:00.123Z"
    assert SystemClock().now().tzinfo is not None
    with pytest.raises(ValueError):
        format_timestamp(clock.now().replace(tzinfo=None))
