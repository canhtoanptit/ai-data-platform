"""`BudgetTracker` and its scope (02 §3.5, 05 §2.2)."""

import asyncio
from decimal import Decimal

import pytest
from pydantic import ValidationError

from aep.common.budget import BudgetTracker, budget_scope, current_budget
from aep.common.errors import PlatformError
from aep.common.types import ExecutionBudget, TenantSettings, UsageSummary

pytestmark = pytest.mark.unit


def test_counters_become_the_usage_summary() -> None:
    tracker = BudgetTracker(ExecutionBudget())
    tracker.record_model_call(input_tokens=100, output_tokens=20, cached_tokens=5, cost_usd=Decimal("0.0021"))
    tracker.record_model_call(input_tokens=10, output_tokens=2, cost_usd=Decimal("0.0001"))
    tracker.record_tool_call()
    assert tracker.usage(latency_ms=84) == UsageSummary(
        model_calls=2,
        tool_calls=1,
        input_tokens=110,
        output_tokens=22,
        cached_tokens=5,
        cost_usd=Decimal("0.0022"),
        latency_ms=84,
    )
    assert tracker.usage().model_dump(mode="json")["cost_usd"] == "0.002200"  # 02 §3.9: six places
    assert BudgetTracker(ExecutionBudget()).usage().model_dump(mode="json")["cost_usd"] == "0.000000"


def test_seeded_from_a_workflows_counters() -> None:
    tracker = BudgetTracker(ExecutionBudget(), UsageSummary(model_calls=3, tool_calls=4, input_tokens=7))
    tracker.record_model_call()
    assert (tracker.model_calls, tracker.tool_calls, tracker.input_tokens) == (4, 4, 7)


@pytest.mark.parametrize(
    ("limit", "budget", "spend"),
    [
        ("max_model_calls", ExecutionBudget(max_model_calls=2), {}),
        ("max_tokens", ExecutionBudget(max_tokens=100), {"input_tokens": 60, "output_tokens": 40}),
        ("max_cost_usd", ExecutionBudget(max_cost_usd=Decimal("0.01")), {"cost_usd": Decimal("0.01")}),
    ],
)
def test_each_model_limit_refuses_the_next_call(
    limit: str, budget: ExecutionBudget, spend: dict[str, object]
) -> None:
    tracker = BudgetTracker(budget)
    tracker.before_model_call()  # nothing used yet
    tracker.record_model_call(**spend)  # type: ignore[arg-type]
    if limit == "max_model_calls":
        tracker.before_model_call()
        tracker.record_model_call()
    with pytest.raises(PlatformError) as refused:
        tracker.before_model_call()
    assert refused.value.code == "budget.exhausted"
    assert refused.value.details == {"limit": limit}


def test_the_tool_limit_and_shared_spend_limits() -> None:
    tracker = BudgetTracker(ExecutionBudget(max_tool_calls=1, max_tokens=50))
    tracker.before_tool_call()
    tracker.record_tool_call()
    with pytest.raises(PlatformError) as refused:
        tracker.before_tool_call()
    assert refused.value.details == {"limit": "max_tool_calls"}
    # The token and cost limits bind tool calls as well: what a tool does next is paid in the same budget.
    spent = BudgetTracker(ExecutionBudget(max_tokens=50))
    spent.record_model_call(input_tokens=50)
    with pytest.raises(PlatformError):
        spent.before_tool_call()


def test_no_scope_is_an_error() -> None:
    with pytest.raises(RuntimeError, match="no budget scope"):
        current_budget()


async def test_the_scope_makes_a_tracker_current_and_ends() -> None:
    async with budget_scope(ExecutionBudget(max_model_calls=1)) as tracker:
        assert current_budget() is tracker
        async with budget_scope(BudgetTracker(ExecutionBudget())) as inner:
            assert current_budget() is inner
        assert current_budget() is tracker
    with pytest.raises(RuntimeError):
        current_budget()


async def test_concurrent_requests_do_not_share_a_tracker() -> None:
    async def request(calls: int) -> int:
        async with budget_scope(ExecutionBudget()):
            for _ in range(calls):
                current_budget().record_model_call()
                await asyncio.sleep(0)  # let the other request run in between
            return current_budget().model_calls

    assert await asyncio.gather(request(3), request(5), request(1)) == [3, 5, 1]


@pytest.mark.parametrize("field", ["max_tasks", "max_parallel_tasks", "max_runtime_seconds"])
def test_a_budget_that_could_release_nothing_is_refused(field: str) -> None:
    """02 §3.5: these three are at least 1 — a run that may release nothing would only wait for its deadline.
    A tenant's per-request budget is one, so such a setting is refused with the settings' own error."""
    with pytest.raises(ValidationError):
        ExecutionBudget.model_validate({field: 0})
    with pytest.raises(ValidationError):
        TenantSettings.model_validate({"budget": {"per_request": {field: 0}}})
    assert getattr(ExecutionBudget.model_validate({field: 1}), field) == 1


@pytest.mark.parametrize(
    "field", ["max_agent_hops", "max_model_calls", "max_tool_calls", "max_tokens", "max_cost_usd"]
)
def test_a_count_may_be_zero_never_below(field: str) -> None:
    assert getattr(ExecutionBudget.model_validate({field: 0}), field) == 0  # nothing of that kind allowed
    with pytest.raises(ValidationError):
        ExecutionBudget.model_validate({field: -1})
