"""The sales tool's own tests (08 §11.2): its contract, the two quarters the sample data holds, any other."""

import pytest
from sample_pack.tools.sales import RevenueInput, revenue

from aep.sdk.testing import FakeToolContext, assert_tool_contract
from aep.sdk.tools import ToolError

pytestmark = pytest.mark.unit


def test_contract_matches_manifest() -> None:
    assert_tool_contract(revenue, "tools/sales-revenue.yaml")


async def test_second_and_third_quarter() -> None:
    q2 = await revenue(RevenueInput(period="2026-Q2"), FakeToolContext(tenant_id="acme"))
    q3 = await revenue(RevenueInput(period="2026-Q3"), FakeToolContext(tenant_id="acme"))
    assert (q2.total, q3.total) == (1_250_000, 1_410_000)
    assert [r.region for r in q2.rows] == ["north", "central", "south"]
    assert sum(r.revenue for r in q3.rows) == q3.total
    assert q2.currency == "USD"


async def test_a_quarter_without_data_is_a_typed_error() -> None:
    with pytest.raises(ToolError) as err:
        await revenue(RevenueInput(period="2026-Q4"), FakeToolContext(tenant_id="acme"))
    assert err.value.code == "tool.entity_not_found"
    assert "2026-Q4" not in str(err.value.details)  # the details name what was missing, not the value


def test_a_period_that_is_not_a_quarter_is_refused_by_the_input_model() -> None:
    with pytest.raises(ValueError):
        RevenueInput(period="Q2")
