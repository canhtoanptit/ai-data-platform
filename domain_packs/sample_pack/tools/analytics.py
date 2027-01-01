"""The comparison tool of the sample pack (usecases/01 §1.3): a pure function of two revenue results.

It takes the results of two `sales_api.revenue` calls as they were returned - a plan binds each whole output
into it - and answers the change in total and per region. Each result is taken as given: its total is not
re-added from its rows. A percentage is of the earlier figure, rounded half up to one decimal place, and
`None` (JSON `null`) where the earlier figure is 0 - for the total and for a region alike. A region in only
one of the two results counts as 0 in the other. A region listed twice in one result, or two results in
different currencies, is `tool.business_rule`. Totals and revenues are never negative: the models and the
schemas refuse a negative one. It reads nothing and stores nothing.
"""

from decimal import ROUND_HALF_UP, Decimal

from pydantic import BaseModel, ConfigDict, Field

from aep.sdk.tools import ToolContext, ToolError, tool

_ONE_DECIMAL = Decimal("0.1")


class RegionRevenue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    region: str
    revenue: int = Field(ge=0)


class RevenueResult(BaseModel):
    """What `sales_api.revenue` returns."""

    model_config = ConfigDict(extra="forbid")
    period: str
    total: int = Field(ge=0)
    currency: str
    rows: list[RegionRevenue]


class CompareInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    previous: RevenueResult
    current: RevenueResult


class RegionChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    region: str
    absolute_change: int
    percent_change: float | None


class CompareOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    previous_period: str
    previous_total: int = Field(ge=0)
    current_period: str
    current_total: int = Field(ge=0)
    currency: str
    absolute_change: int
    percent_change: float | None
    by_region: list[RegionChange]
    interpretation: str


def percent(change: int, base: int) -> float | None:
    """`change` as a percentage of `base`, rounded half up to one decimal place; None when `base` is 0."""
    if base == 0:
        return None
    return float((Decimal(change) * 100 / Decimal(base)).quantize(_ONE_DECIMAL, rounding=ROUND_HALF_UP))


def _by_region(result: RevenueResult, which: str) -> dict[str, int]:
    regions: dict[str, int] = {}
    for row in result.rows:
        if row.region in regions:
            raise ToolError(
                "tool.business_rule",
                f"The {which} result lists a region twice.",
                details={"result": which},
            )
        regions[row.region] = row.revenue
    return regions


@tool(id="analytics.compare", version="2.3.0")
async def compare(args: CompareInput, ctx: ToolContext) -> CompareOutput:
    previous, current = args.previous, args.current
    if previous.currency != current.currency:
        raise ToolError("tool.business_rule", "The two results are in different currencies.")
    earlier = _by_region(previous, "previous")
    later = _by_region(current, "current")
    # The current result's regions in its order, then those only the previous result has, in its order.
    regions = [*later, *(region for region in earlier if region not in later)]
    by_region = [
        RegionChange(
            region=region,
            absolute_change=later.get(region, 0) - earlier.get(region, 0),
            percent_change=percent(later.get(region, 0) - earlier.get(region, 0), earlier.get(region, 0)),
        )
        for region in regions
    ]
    change = current.total - previous.total
    return CompareOutput(
        previous_period=previous.period,
        previous_total=previous.total,
        current_period=current.period,
        current_total=current.total,
        currency=current.currency,
        absolute_change=change,
        percent_change=percent(change, previous.total),
        by_region=by_region,
        interpretation=f"{current.period} compared with {previous.period}",
    )
