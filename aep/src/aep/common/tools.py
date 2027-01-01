"""What the tool gateway is asked and what it answers (02 §11.3-§11.4).

In `common`, not in `tools`, because the `ApprovalVerifier` port (`aep.common.ports`) names `ToolCall` and
`common` may import nothing above it; `aep.tools.models` re-exports both.
"""

from typing import Literal

from pydantic import Field

from aep.common.types import ContractModel, JsonValue

__all__ = ["ToolCall", "ToolResult"]


class ToolCall(ContractModel):
    """One call of a tool, built by the capability invoker (WP-3.3) and by nothing else."""

    tool_id: str
    tool_major: int  # from the capability's `toolRef: <id>@<major>`
    capability_id: str
    capability_version: str
    arguments: dict[str, JsonValue]  # the capability's resolved arguments, passed through unchanged
    idempotency_key: str  # 02 §11.5
    approval_id: str | None = None
    workflow_id: str | None = None
    task_id: str | None = None
    agent_run_id: str | None = None
    compensation: bool = False  # true only for an `undo_` task created by the core (05 §6.6)


class ToolResult(ContractModel):
    """A call that succeeded. A failure is a `PlatformError`, never a `ToolResult`."""

    tool_execution_id: str
    status: Literal["succeeded", "deduplicated", "reconciled"]  # reconciled: found in the system of record
    output: dict[str, JsonValue]  # validated against the output schema
    output_ref: str  # runtime.task_outputs
    tainted: bool  # the manifest says `outputTrust: untrusted` (02 §20.7)
    flagged: bool = False  # the tool_output stage found hidden text or a likely instruction (WP-6.4)
    duration_ms: int = Field(ge=0)
    attempt: int = Field(ge=1)
