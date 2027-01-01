"""What a test of the planner and the planned path needs (WP-4.3): predicates that tell the planner's and the
summary's prompts apart, a scripted gateway that counts against the request's budget as the real one does,
the attempts in memory, and the sample pack's comparison as drafts and a routing decision."""

from collections.abc import Sequence
from typing import Any

from aep.common.budget import current_budget
from aep.common.routing_types import CandidateCapability, EntityValue, RoutingDecision
from aep.common.types import JsonValue, RequestContext
from aep.models.fake import FakeModelGateway, Predicate, Scripted
from aep.models.ports import ChatRequest, ChatResult, ModelCallContext
from aep.models.prompts import header_prompt_id
from aep.planning.planner import PlanAttempt

PLANNER_PROMPT = "platform.planner"
SUMMARY_PROMPT = "platform.respond.summary"


def prompt_of(request: ChatRequest) -> str | None:
    first = next((m for m in request.messages if m.role == "system"), None)
    return None if first is None or first.content is None else header_prompt_id(first.content)


def is_planner_prompt(request: ChatRequest) -> bool:
    return prompt_of(request) == PLANNER_PROMPT


def is_summary_prompt(request: ChatRequest) -> bool:
    return prompt_of(request) == SUMMARY_PROMPT


def is_revision(request: ChatRequest) -> bool:
    """A planner request that carries the previous attempt's issues."""
    return is_planner_prompt(request) and sum(1 for m in request.messages if m.role == "user") > 1


class ChargingGateway(FakeModelGateway):
    """The scripted gateway, which also checks and counts every chat call against the budget in scope, as
    `LiteLLMGateway` does (02 §3.5): what a test of "the planner's calls count" needs. A call made outside a
    budget scope is a test defect and fails; a call the budget refuses is not made (nor kept in `requests`).

    `plan_replies(*replies)` answers the planner's calls in turn — the first call the first reply, and so on,
    the last one repeating — whatever the prompt holds. `first(predicate, reply)` puts an entry before the
    script's own (the default classifier reply stays last)."""

    def __init__(self, script: Sequence[tuple[Predicate, Scripted]] = ()) -> None:
        super().__init__(script)
        self._plans: list[Scripted] = []
        self.planner_calls = 0

    def plan_replies(self, *replies: Scripted) -> None:
        self._plans = list(replies)
        self.planner_calls = 0

    def first(self, predicate: Predicate, reply: Scripted) -> None:
        self._script.insert(0, (predicate, reply))

    async def chat(self, request: ChatRequest, ctx: ModelCallContext) -> ChatResult:
        tracker = current_budget()
        tracker.before_model_call()
        try:
            if self._plans and is_planner_prompt(request):
                self.requests.append(request)
                self.contexts.append(ctx)
                reply = self._plans[min(self.planner_calls, len(self._plans) - 1)]
                self.planner_calls += 1
                return self._result(reply, request)
            return await super().chat(request, ctx)
        finally:
            tracker.record_model_call(input_tokens=10, output_tokens=5)

    def planner_requests(self) -> list[ChatRequest]:
        return [r for r in self.requests if is_planner_prompt(r)]

    def summary_requests(self) -> list[ChatRequest]:
        return [r for r in self.requests if is_summary_prompt(r)]


class MemoryAttempts:
    """An `AttemptRecorder` that keeps each attempt in a list."""

    def __init__(self) -> None:
        self.attempts: list[PlanAttempt] = []

    async def record(self, ctx: RequestContext, attempt: PlanAttempt) -> None:
        self.attempts.append(attempt)


def task(task_id: str, capability_id: str, **fields: Any) -> dict[str, JsonValue]:
    return {"task_id": task_id, "capability_id": capability_id, **fields}


def bind(task_id: str, path: str = "$") -> dict[str, JsonValue]:
    return {"task_id": task_id, "path": path}


def draft(*tasks: dict[str, JsonValue], **fields: Any) -> dict[str, JsonValue]:
    """A planner reply: a `PlanDraft` as JSON."""
    return {
        "goal": "Compare Q2 and Q3 sales",
        "execution_mode": "planned_multi_step",
        "tasks": list(tasks),
        "reasoning_summary": "Read each quarter, then compare.",
        **fields,
    }


def compare_draft(first: str = "2026-Q2", second: str = "2026-Q3", **fields: Any) -> dict[str, JsonValue]:
    """The fixture `plan-compare-sales` (M4 WP-4.3): two reads and the comparison bound to both."""
    return draft(
        task("task_q2", "sales.revenue.read", input={"period": first}),
        task("task_q3", "sales.revenue.read", input={"period": second}),
        task(
            "task_compare",
            "analytics.compare_periods",
            input_bindings={"previous": bind("task_q2"), "current": bind("task_q3")},
        ),
        **fields,
    )


SALES_CANDIDATES = ("sales.revenue.read", "analytics.compare_periods")


def candidate(capability_id: str, **fields: Any) -> CandidateCapability:
    base: dict[str, Any] = {
        "capability_id": capability_id,
        # The sample pack's versions (1.5.0; the comparison 2.3.0 — a changed output type in 2.0.0, 08 §14).
        "version": "2.3.0" if capability_id == "analytics.compare_periods" else "1.5.0",
        "execution_type": "tool",
        "score": 1.0,
        "authorized": True,
        "side_effect": False,
        "risk_tier": "R0",
        "approval_required": False,
    }
    return CandidateCapability.model_validate({**base, **fields})


def periods(*values: str, raw: str = "Q2 and Q3") -> EntityValue:
    return EntityValue(type="sample.fiscal_quarter", value=list(values), raw=raw, label=", ".join(values))


def plan_decision(
    *,
    intent: str = "sales.compare_periods",
    candidates: Sequence[CandidateCapability] | None = None,
    entities: dict[str, EntityValue] | None = None,
) -> RoutingDecision:
    """Decision-table row 12: a plan intent with its required values."""
    return RoutingDecision(
        execution_mode="planned_multi_step",
        intent=intent,
        intent_confidence=0.95,
        entities=entities if entities is not None else {"periods": periods("2026-Q2", "2026-Q3")},
        capability=None,
        capability_version=None,
        candidates=list(candidates) if candidates is not None else [candidate(c) for c in SALES_CANDIDATES],
        planner_required=True,
        approval_required=False,
        reason_codes=["plan_intent"],
        decision_table_version="test/1",
    )
