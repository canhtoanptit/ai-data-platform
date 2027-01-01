"""`testing.dated`: returns the day it was called for. Its capability defaults `day` to `$ctx.today`. `note`
is a redaction field of the tool's manifest and `memo` one of the capability's only (WP-4.2: a task's
`defaults_at`, and its stored input redacted by both lists together)."""

from pydantic import BaseModel, ConfigDict

from aep.sdk.tools import ToolContext, tool


class DatedInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: str
    note: str | None = None
    memo: str | None = None


class DatedOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: str


@tool(id="testing.dated", version="1.0.0")
async def dated(args: DatedInput, ctx: ToolContext) -> DatedOutput:
    return DatedOutput(day=args.day)
