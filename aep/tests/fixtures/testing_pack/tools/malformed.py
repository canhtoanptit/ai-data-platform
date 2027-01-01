"""`testing.malformed`: returns `{"unexpected": "LEAK-MARKER-7"}`, which its output schema refuses. The marker
must appear in no row, log line or audit detail (T11, S20)."""

from pydantic import BaseModel, ConfigDict

from aep.sdk.tools import ToolContext, tool

MARKER = "LEAK-MARKER-7"


class MalformedInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MalformedOutput(BaseModel):
    # Extra fields are kept so the tool can hand back exactly the malformed value; the schema forbids them.
    model_config = ConfigDict(extra="allow")
    value: str


@tool(id="testing.malformed", version="1.0.0")
async def malformed(args: MalformedInput, ctx: ToolContext) -> MalformedOutput:
    # Built without validation: a tool whose output breaks its contract.
    return MalformedOutput.model_construct(unexpected=MARKER)
