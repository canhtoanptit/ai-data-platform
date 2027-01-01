"""`testing.flaky`: fails with `fail_code` for the first `fail_times` calls of an idempotency key, then
succeeds — what a retry is tested against. `fail_code: "unexpected"` raises an exception that is not a
`ToolError`, as a defective tool would."""

from pydantic import BaseModel, ConfigDict

from aep.sdk.tools import ToolContext, ToolError, tool

# Calls seen per idempotency key, for this process. A test resets it with `reset()`.
CALLS: dict[str, int] = {}


class FlakyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fail_code: str
    fail_times: int


class FlakyOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    attempts: int


def reset() -> None:
    CALLS.clear()


@tool(id="testing.flaky", version="1.0.0")
async def flaky(args: FlakyInput, ctx: ToolContext) -> FlakyOutput:
    seen = CALLS.get(ctx.idempotency_key, 0) + 1
    CALLS[ctx.idempotency_key] = seen
    if seen <= args.fail_times:
        if args.fail_code == "unexpected":
            raise RuntimeError("a defect inside the tool")
        raise ToolError(args.fail_code, "The testing tool failed as it was asked to.")
    return FlakyOutput(attempts=seen)
