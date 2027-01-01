"""`ToolSpy`: an adapter around the real one that records every entry into a tool (WP-3.2), so "the tool was
never called" is something a test asserts rather than infers from a missing side effect.

    spy = ToolSpy(PythonToolAdapter(packs_dir))
    gateway = build_gateway(..., adapters={"python": spy})
    ...
    assert spy.entries == []            # refused before step 10
    assert spy.called("testing.write") == 1

An entry is recorded when the gateway hands the call to the adapter — step 10 — before the tool runs, so a
tool that fails or times out still counts as entered.
"""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field

from aep.common.types import JsonValue
from aep.registry.views import ToolView
from aep.sdk.tools import ToolContext
from aep.tools.adapters.base import ToolAdapter


@dataclass(frozen=True)
class Entry:
    tool_id: str
    arguments: dict[str, JsonValue]
    idempotency_key: str


@dataclass
class ToolSpy:
    inner: ToolAdapter
    entries: list[Entry] = field(default_factory=list)
    # Set at each entry: `await spy.entered.wait()` is "the tool is running now" (clear it to wait again).
    entered: asyncio.Event = field(default_factory=asyncio.Event)
    # A tool named here waits, once entered, until its event is set (WP-4.2): "a task that is still running"
    # without a real sleep — it ends when the test sets the event, is cancelled, or reaches its time limit.
    gates: dict[str, asyncio.Event] = field(default_factory=dict)

    async def run(
        self, tool: ToolView, arguments: Mapping[str, JsonValue], tool_ctx: ToolContext
    ) -> dict[str, JsonValue]:
        self.entries.append(Entry(tool.tool_id, dict(arguments), tool_ctx.idempotency_key))
        self.entered.set()
        gate = self.gates.get(tool.tool_id)
        if gate is not None:
            await gate.wait()
        return await self.inner.run(tool, arguments, tool_ctx)

    def called(self, tool_id: str) -> int:
        return sum(1 for entry in self.entries if entry.tool_id == tool_id)

    def reset(self) -> None:
        self.entries.clear()
        self.entered.clear()
        self.gates.clear()
