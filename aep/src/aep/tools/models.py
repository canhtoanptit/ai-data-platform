"""The gateway's call and result (02 §11.3-§11.4). Defined in `aep.common.tools`, which the `ApprovalVerifier`
port needs below this layer; re-exported here, where the rest of `aep.tools` speaks of them."""

from aep.common.tools import ToolCall, ToolResult

__all__ = ["ToolCall", "ToolResult"]
