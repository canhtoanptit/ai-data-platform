"""`testing.echo`: returns its text. Read-only, R0; `note` is a declared redaction field of the manifest."""

from pydantic import BaseModel, ConfigDict

from aep.sdk.tools import ToolContext, tool


class EchoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str
    note: str | None = None


class EchoOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str


@tool(id="testing.echo", version="1.0.0")
async def echo(args: EchoInput, ctx: ToolContext) -> EchoOutput:
    return EchoOutput(text=args.text)
