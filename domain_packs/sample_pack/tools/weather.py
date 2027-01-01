"""The weather tool of the sample pack (08 §11.1): fixed observations, no network, no credential."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

from aep.sdk.tools import ToolContext, ToolError, tool

_OBSERVATIONS = {
    "hanoi": {"temperature_c": 24.0, "condition": "cloudy"},
    "danang": {"temperature_c": 27.5, "condition": "sunny"},
    "hcmc": {"temperature_c": 31.0, "condition": "rain"},
}


class CurrentWeatherInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    location: str
    units: Literal["metric", "imperial"] = "metric"
    date: str | None = None


class CurrentWeatherOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    location: str
    temperature_c: float
    condition: Literal["sunny", "cloudy", "rain", "storm"]
    observed_at: datetime
    provider: str


@tool(id="weather_provider.current", version="1.1.0")
async def current_weather(args: CurrentWeatherInput, ctx: ToolContext) -> CurrentWeatherOutput:
    observation = _OBSERVATIONS.get(args.location)
    if observation is None:
        # An expected, typed failure. The platform turns it into a clarification
        # or a plain "not found" - never into an invented answer.
        raise ToolError(
            "tool.entity_not_found",
            f"No observation for location '{args.location}'.",
            details={"entity": "location", "value": args.location},
        )
    return CurrentWeatherOutput(location=args.location, observed_at=ctx.now(), provider="mock", **observation)
