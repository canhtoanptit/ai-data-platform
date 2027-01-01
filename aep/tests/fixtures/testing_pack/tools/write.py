"""`testing.write` and `testing.write_slow`: side-effecting tools whose "system of record" is `WRITES`, a
list a test inspects and resets. `write_slow` writes, then sleeps past its one-second timeout: a write that
happened and was not answered."""

import asyncio

from pydantic import BaseModel, ConfigDict

from aep.sdk.tools import ToolContext, tool

# (idempotency key, text) of every write that happened, in order. A test resets it with `reset()`.
WRITES: list[tuple[str, str]] = []


class WriteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str
    explode: bool = False


class WriteOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    written: int


class SlowWriteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str
    seconds: float


def reset() -> None:
    WRITES.clear()


@tool(id="testing.write", version="1.0.0")
async def write(args: WriteInput, ctx: ToolContext) -> WriteOutput:
    WRITES.append((ctx.idempotency_key, args.text))
    if args.explode:
        # After the write: a defect whose outcome, for a side-effecting tool, is unknown.
        raise RuntimeError("a defect after the write")
    return WriteOutput(written=len(WRITES))


@tool(id="testing.write_slow", version="1.0.0")
async def write_slow(args: SlowWriteInput, ctx: ToolContext) -> WriteOutput:
    WRITES.append((ctx.idempotency_key, args.text))
    await asyncio.sleep(args.seconds)
    return WriteOutput(written=len(WRITES))
