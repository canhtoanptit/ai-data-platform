"""`testing.slow`: sleeps `seconds`, then answers. Its manifest gives it one second."""

import asyncio

from pydantic import BaseModel, ConfigDict

from aep.sdk.tools import ToolContext, tool


class SlowInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seconds: float


class SlowOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slept: float


@tool(id="testing.slow", version="1.0.0")
async def slow(args: SlowInput, ctx: ToolContext) -> SlowOutput:
    await asyncio.sleep(args.seconds)
    return SlowOutput(slept=args.seconds)
