"""What the gateway asks of every adapter (05 §9): run this tool with these arguments in this context.

An adapter returns the tool's output as JSON or raises. What it raises is the gateway's to classify (02 §11.4
step 10): a `ToolError` (or a `PlatformError` of the `tool.*` codes) keeps its code, a timeout, an
`httpx.TransportError` and anything else are read by whether the tool writes. An adapter never turns a
failure into an output and never decides what a failure means for the row.
"""

from collections.abc import Mapping
from typing import Protocol

from aep.common.types import JsonValue
from aep.registry.views import ToolView
from aep.sdk.tools import ToolContext

__all__ = ["ToolAdapter"]


class ToolAdapter(Protocol):
    async def run(
        self, tool: ToolView, arguments: Mapping[str, JsonValue], tool_ctx: ToolContext
    ) -> dict[str, JsonValue]: ...
