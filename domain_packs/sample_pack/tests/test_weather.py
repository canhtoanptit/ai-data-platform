"""The weather tool's own tests (08 §11.2): its contract, a known place and an unknown one."""

import pytest
from sample_pack.tools.weather import CurrentWeatherInput, current_weather

from aep.sdk.testing import FakeToolContext, assert_tool_contract
from aep.sdk.tools import ToolError

pytestmark = pytest.mark.unit


def test_contract_matches_manifest() -> None:
    # Fails if the Pydantic models and the JSON Schemas in the manifest have drifted apart.
    assert_tool_contract(current_weather, "tools/weather-current.yaml")


async def test_known_location() -> None:
    out = await current_weather(CurrentWeatherInput(location="hanoi"), FakeToolContext(tenant_id="acme"))
    assert out.temperature_c == 24.0


async def test_unknown_location_is_a_typed_error() -> None:
    with pytest.raises(ToolError) as err:
        await current_weather(CurrentWeatherInput(location="atlantis"), FakeToolContext(tenant_id="acme"))
    assert err.value.code == "tool.entity_not_found"
