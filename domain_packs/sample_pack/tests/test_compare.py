"""The comparison tool's own tests (08 §11.2): its contract, the T03 figures, the arithmetic of usecases/01
§1.3 and the cases it refuses, and the template's wording of a percentage that does not exist."""

import json
from pathlib import Path
from typing import Any

import pytest
from jinja2 import StrictUndefined
from jinja2.sandbox import SandboxedEnvironment
from pydantic import ValidationError
from sample_pack.tools.analytics import CompareInput, CompareOutput, compare, percent
from sample_pack.tools.sales import RevenueInput, RevenueOutput, revenue

from aep.sdk.testing import FakeToolContext, assert_tool_contract
from aep.sdk.tools import ToolError

pytestmark = pytest.mark.unit

PACK = Path(__file__).resolve().parents[1]


def test_contract_matches_manifest() -> None:
    assert_tool_contract(compare, "tools/analytics-compare.yaml")


async def _quarter(period: str) -> dict[str, Any]:
    return (await revenue(RevenueInput(period=period), FakeToolContext(tenant_id="acme"))).model_dump()


def _result(period: str, total: int, *rows: tuple[str, int], currency: str = "USD") -> dict[str, Any]:
    return {
        "period": period,
        "total": total,
        "currency": currency,
        "rows": [{"region": region, "revenue": amount} for region, amount in rows],
    }


async def _compare(previous: dict[str, Any], current: dict[str, Any]) -> CompareOutput:
    args = CompareInput.model_validate({"previous": previous, "current": current})
    return await compare(args, FakeToolContext(tenant_id="acme"))


async def test_q3_against_q2() -> None:
    out = await _compare(await _quarter("2026-Q2"), await _quarter("2026-Q3"))
    assert out.absolute_change == 160_000
    assert out.percent_change == 12.8
    assert {r.region: (r.absolute_change, r.percent_change) for r in out.by_region} == {
        "north": (60_000, 12.0),
        "central": (30_000, 8.6),
        "south": (70_000, 17.5),
    }
    assert out.interpretation == "2026-Q3 compared with 2026-Q2"


def test_percent_is_of_the_earlier_figure_rounded_half_up_to_one_decimal() -> None:
    assert percent(1, 8) == 12.5
    assert percent(1, 16) == 6.3  # 6.25 rounds up
    assert percent(-1, 16) == -6.3
    assert percent(0, 5) == 0.0
    assert percent(5, 0) is None  # no percentage of nothing
    assert percent(0, 0) is None


async def test_an_earlier_total_of_zero_has_no_percentage() -> None:
    out = await _compare(_result("2026-Q1", 0), await _quarter("2026-Q3"))
    assert out.absolute_change == 1_410_000 and out.percent_change is None
    # Every region is new: each counts as 0 in the earlier result, so none has a percentage either.
    assert {r.region: (r.absolute_change, r.percent_change) for r in out.by_region} == {
        "north": (560_000, None),
        "central": (380_000, None),
        "south": (470_000, None),
    }
    assert json.loads(out.model_dump_json())["percent_change"] is None  # JSON null


async def test_a_region_in_only_one_result_counts_as_zero_in_the_other() -> None:
    previous = _result("2026-Q2", 300, ("north", 100), ("west", 200))
    current = _result("2026-Q3", 450, ("north", 150), ("east", 300))
    out = await _compare(previous, current)
    assert [(r.region, r.absolute_change, r.percent_change) for r in out.by_region] == [
        ("north", 50, 50.0),
        ("east", 300, None),  # new: 0 before, so no percentage
        ("west", -200, -100.0),  # gone: 0 now
    ]


async def test_a_region_whose_earlier_figure_is_zero_has_no_percentage() -> None:
    out = await _compare(
        _result("2026-Q2", 100, ("north", 100), ("south", 0)),
        _result("2026-Q3", 150, ("north", 100), ("south", 50)),
    )
    assert {r.region: r.percent_change for r in out.by_region} == {"north": 0.0, "south": None}
    assert out.percent_change == 50.0


async def test_totals_are_taken_as_given_not_re_added_from_the_rows() -> None:
    out = await _compare(
        _result("2026-Q2", 1_000, ("north", 10)),
        _result("2026-Q3", 1_500, ("north", 20)),
    )
    assert (out.previous_total, out.current_total, out.absolute_change, out.percent_change) == (
        1_000,
        1_500,
        500,
        50.0,
    )


@pytest.mark.parametrize("which", ["previous", "current"])
async def test_a_region_listed_twice_is_a_business_rule(which: str) -> None:
    twice = _result("2026-Q2", 300, ("north", 100), ("north", 200))
    once = _result("2026-Q3", 300, ("north", 300))
    previous, current = (twice, once) if which == "previous" else (once, twice)
    with pytest.raises(ToolError) as err:
        await _compare(previous, current)
    assert err.value.code == "tool.business_rule"
    assert err.value.details == {"result": which}


async def test_different_currencies_are_a_business_rule() -> None:
    other = {**(await _quarter("2026-Q2")), "currency": "EUR"}
    with pytest.raises(ToolError) as err:
        await _compare(other, await _quarter("2026-Q3"))
    assert err.value.code == "tool.business_rule"


@pytest.mark.parametrize(
    "previous",
    [_result("2026-Q2", -1, ("north", 0)), _result("2026-Q2", 1, ("north", -1))],
    ids=["total", "revenue"],
)
def test_totals_and_revenues_are_never_negative(previous: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        CompareInput.model_validate({"previous": previous, "current": _result("2026-Q3", 1, ("north", 1))})
    with pytest.raises(ValidationError):
        RevenueOutput.model_validate(previous)


def test_the_schemas_say_totals_and_revenues_are_never_negative() -> None:
    compare_in = json.loads((PACK / "schemas/compare-periods-input.json").read_text())
    for side in ("previous", "current"):
        result = compare_in["properties"][side]["properties"]
        assert result["total"]["minimum"] == 0
        assert result["rows"]["items"]["properties"]["revenue"]["minimum"] == 0
    compare_out = json.loads((PACK / "schemas/compare-periods-output.json").read_text())["properties"]
    assert compare_out["previous_total"]["minimum"] == 0 and compare_out["current_total"]["minimum"] == 0
    assert compare_out["percent_change"]["type"] == ["number", "null"]
    assert compare_out["by_region"]["items"]["properties"]["percent_change"]["type"] == ["number", "null"]
    revenue_out = json.loads((PACK / "schemas/sales-revenue-output.json").read_text())["properties"]
    assert revenue_out["total"]["minimum"] == 0
    assert revenue_out["rows"]["items"]["properties"]["revenue"]["minimum"] == 0


def _render(output: CompareOutput) -> str:
    # The platform's template environment (05 §13): sandboxed, no globals, an undefined name is an error.
    env = SandboxedEnvironment(autoescape=False, undefined=StrictUndefined)
    env.globals.clear()
    template = env.from_string((PACK / "templates/compare-periods.md.j2").read_text())
    return template.render(**output.model_dump(mode="json"))


async def test_the_template_words_both_answers() -> None:
    out = await _compare(await _quarter("2026-Q2"), await _quarter("2026-Q3"))
    assert _render(out) == (
        "Sales changed by 160000 USD (12.8%) from 2026-Q2 (1250000 USD) to 2026-Q3 (1410000 USD)."
    )
    none = await _compare(_result("2026-Q1", 0), await _quarter("2026-Q3"))
    text = _render(none)
    assert text == "Sales changed by 1410000 USD from 2026-Q1 (0 USD) to 2026-Q3 (1410000 USD)."
    assert "%" not in text and "None" not in text
