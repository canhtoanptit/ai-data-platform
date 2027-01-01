"""The agent runtime in a unit test (WP-4.4): a `CapabilityCaller` that answers per capability and records
every call, an `agent_runs` recorder in memory, the scripted model's turns, and the sample pack's briefing
agent.

`AgentCaller` answers each invoke from `outputs[capability_id]` — a dict is the output, a `PlatformError` is
raised, a list is consumed one entry per call (the last repeating) — and marks a result tainted when its
capability is in `tainted`. `gate` (an `asyncio.Event`) holds every invoke until it is set, so a test can see
how many calls run at once (`peak`). `may_invoke` allows what `allowed` holds (everything when it is None).

`turn(n)` is a predicate for `FakeModelGateway`: true for the request that follows `n` model turns — the count
of assistant messages it carries. `calls(...)` and `final(...)` are model replies.
"""

import asyncio
import random
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from aep.agents.langgraph_runtime import LangGraphAgentRuntime
from aep.agents.ports import AgentRunResult
from aep.common.capabilities import CapabilityCall, CapabilityResult, PreflightPassed, PreflightResult
from aep.common.errors import PlatformError
from aep.common.types import ActingAgent, JsonValue, RequestContext, UsageSummary
from aep.memory.context_window import ConversationContext
from aep.models.fake import FakeModelGateway, Predicate
from aep.models.ports import ChatRequest, ChatResult, ModelToolCall
from aep.registry.snapshot import RegistrySnapshot
from aep.registry.views import AgentView
from aep.storage.repositories.agent_runs import NewAgentRun
from tests.support.determinism import FixedClock
from tests.support.intents import SAMPLE_PACK
from tests.support.registry import registry_with

DEFAULTS_AT = datetime(2026, 1, 1, tzinfo=UTC)
WEATHER = {"location": "hanoi", "temperature_c": 24.0, "condition": "cloudy"}
SALES: dict[str, JsonValue] = {
    "period": "2026-Q3",
    "total": 1410000,
    "currency": "USD",
    "rows": [{"region": "north", "revenue": 560000}, {"region": "central", "revenue": 380000}],
}


def sample_registry() -> RegistrySnapshot:
    return registry_with(SAMPLE_PACK, enabled={"acme": ["sample_pack"]})


def briefing_agent(snapshot: RegistrySnapshot | None = None, **changes: Any) -> AgentView:
    agent = (snapshot or sample_registry()).agent("sample.briefing_agent")
    assert agent is not None
    return agent.model_copy(update=changes) if changes else agent


class AgentCaller:
    def __init__(
        self,
        outputs: Mapping[str, Any] | None = None,
        *,
        allowed: set[str] | None = None,
        tainted: Sequence[str] = (),
        gate: asyncio.Event | None = None,
        preflight_answer: PreflightResult | None = None,
    ) -> None:
        self.outputs: dict[str, Any] = dict(
            outputs or {"weather.current.read": WEATHER, "sales.revenue.read": SALES}
        )
        self.allowed = allowed
        self.tainted = set(tainted)
        self.gate = gate
        self.preflight_answer = preflight_answer
        self.preflights: list[tuple[CapabilityCall, RequestContext]] = []
        self.invoked: list[CapabilityCall] = []
        self.asked: list[tuple[list[str], ActingAgent]] = []
        self.running = 0
        self.peak = 0
        self._served: dict[str, int] = {}

    async def may_invoke(
        self, capability_ids: Sequence[str], ctx: RequestContext, *, acting_agent: ActingAgent
    ) -> frozenset[str]:
        self.asked.append((list(capability_ids), acting_agent))
        return frozenset(c for c in capability_ids if self.allowed is None or c in self.allowed)

    async def preflight(
        self, call: CapabilityCall, ctx: RequestContext, *, defaults_at: datetime | None = None
    ) -> PreflightResult:
        self.preflights.append((call, ctx))
        if self.preflight_answer is not None:
            return self.preflight_answer
        return PreflightPassed(
            capability_id=call.capability_id,
            capability_version="1.3.0",
            arguments=call.arguments,
            idempotency_key=f"idem_{call.task_id}",
            defaults_at=DEFAULTS_AT,
        )

    async def invoke(
        self,
        call: CapabilityCall,
        ctx: RequestContext,
        *,
        idempotency_key: str,
        approval_id: str | None = None,
        defaults_at: datetime | None = None,
    ) -> CapabilityResult:
        self.invoked.append(call)
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            if self.gate is not None:
                await self.gate.wait()
            else:
                await asyncio.sleep(0)
            outcome = self.outputs.get(call.capability_id, {"ok": True})
            if isinstance(outcome, list):
                served = self._served.get(call.capability_id, 0)
                self._served[call.capability_id] = served + 1
                outcome = outcome[min(served, len(outcome) - 1)]
            if isinstance(outcome, PlatformError):
                raise outcome
            return CapabilityResult(
                output=dict(outcome),
                output_ref=f"out_{call.task_id}",
                tainted=call.capability_id in self.tainted,
                usage=UsageSummary(tool_calls=1),  # as the invoker reports a tool's result
            )
        finally:
            self.running -= 1

    def invoked_ids(self) -> list[str]:
        return [call.capability_id for call in self.invoked]


class MemoryRuns:
    """`AgentRunRecorder` in memory: the row as it was started, and as it was finished."""

    def __init__(self) -> None:
        self.started_rows: list[NewAgentRun] = []
        self.finished_rows: list[AgentRunResult] = []

    async def started(self, run: NewAgentRun) -> None:
        self.started_rows.append(run)

    async def finished(self, tenant_id: str, result: AgentRunResult, finished_at: datetime) -> None:
        self.finished_rows.append(result)


class History:
    def __init__(self, window: ConversationContext) -> None:
        self.window = window
        self.loaded: list[str] = []

    async def load(self, conversation_id: str, ctx: RequestContext) -> ConversationContext:
        self.loaded.append(conversation_id)
        return self.window


def turn(n: int) -> Predicate:
    def predicate(request: ChatRequest) -> bool:
        return sum(1 for m in request.messages if m.role == "assistant") == n

    return predicate


def calls(*pairs: tuple[str, Mapping[str, JsonValue]], content: str | None = None) -> ChatResult:
    return ChatResult(
        content=content,
        tool_calls=[
            ModelToolCall(id=f"model_{i}", name=name, arguments=dict(arguments))
            for i, (name, arguments) in enumerate(pairs)
        ],
        finish_reason="tool_calls",
        provider_model="fake:general-reasoning",
    )


def final(answer: str = "Hanoi is 24°C and cloudy.", cited: Sequence[str] = ("call_1",)) -> ChatResult:
    return calls(("final_answer", {"answer": answer, "cited_calls": list(cited)}))


def text_reply(content: str) -> ChatResult:
    return ChatResult(content=content, finish_reason="stop", provider_model="fake:general-reasoning")


READ_BOTH = calls(
    ("weather__current__read", {"location": "hanoi"}), ("sales__revenue__read", {"period": "2026-Q3"})
)


def runtime(
    model: FakeModelGateway,
    caller: AgentCaller,
    *,
    snapshot: RegistrySnapshot | None = None,
    runs: MemoryRuns | None = None,
    history: History | None = None,
    context_limit: int = 12000,
) -> LangGraphAgentRuntime:
    return LangGraphAgentRuntime(
        models=model,
        caller=caller,
        registry=snapshot or sample_registry(),
        runs=runs or MemoryRuns(),
        clock=FixedClock(),
        rng=random.Random(7),
        context_limit=context_limit,
        history=history,
    )
