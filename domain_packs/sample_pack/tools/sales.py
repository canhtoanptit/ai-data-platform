"""The sales tool of the sample pack (usecases/01 §1.3): a fixed revenue table, no network, no credential.

The sample data is fixed for 2026 and holds two quarters. Any other period is an expected, typed failure
(`tool.entity_not_found`) - which is also how a plan step that fails for good is exercised.
"""

from pydantic import BaseModel, ConfigDict, Field

from aep.sdk.tools import ToolContext, ToolError, tool

CURRENCY = "USD"
# period -> region -> revenue, in whole currency units. The totals are the regions' sums.
_REVENUE: dict[str, dict[str, int]] = {
    "2026-Q2": {"north": 500_000, "central": 350_000, "south": 400_000},
    "2026-Q3": {"north": 560_000, "central": 380_000, "south": 470_000},
}


class RevenueInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    period: str = Field(pattern=r"^[0-9]{4}-Q[1-4]$")


class RegionRevenue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    region: str
    revenue: int = Field(ge=0)


class RevenueOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    period: str
    total: int = Field(ge=0)
    currency: str
    rows: list[RegionRevenue]


@tool(id="sales_api.revenue", version="1.5.0")
async def revenue(args: RevenueInput, ctx: ToolContext) -> RevenueOutput:
    regions = _REVENUE.get(args.period)
    if regions is None:
        raise ToolError(
            "tool.entity_not_found",
            f"No revenue is recorded for period '{args.period}'.",
            details={"entity": "period"},
        )
    rows = [RegionRevenue(region=name, revenue=amount) for name, amount in regions.items()]
    return RevenueOutput(period=args.period, total=sum(regions.values()), currency=CURRENCY, rows=rows)
