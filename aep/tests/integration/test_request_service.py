"""`RequestService` with stages of a test's own: what the pipeline stores when a stage does something other
than refuse (05 §2.2 steps 9-10)."""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.budget import current_budget
from aep.common.errors import PlatformError
from aep.common.ids import IdPrefix, new_id
from aep.common.ports import ConsumedProposal, ProposalStore
from aep.common.request_models import RequestBody, RequestOutput, RequestResult
from aep.common.routing_types import Routed, RoutingDecision
from aep.common.types import ExecutionBudget, JsonValue, RequestContext, Taint
from aep.memory.context_window import ContextWindow, ConversationContext
from aep.runtime.container import Container
from aep.runtime.ports import ExecutorResult, NullRouter, TemplateResponder
from aep.runtime.service import RequestService
from tests.integration.test_requests_api import count, rows
from tests.support.context import make_ctx
from tests.support.determinism import FixedClock

pytestmark = pytest.mark.integration


def decision(mode: str = "direct_tool", **fields: object) -> RoutingDecision:
    base: dict[str, object] = {
        "execution_mode": mode,
        "intent": "weather.current_conditions",
        "intent_confidence": 0.95,
        "entities": {},
        "capability": "weather.current.read",
        "capability_version": "1.0.0",
        "candidates": [],
        "planner_required": False,
        "approval_required": False,
        "reason_codes": ["single_capability", "read_only"],
        "decision_table_version": "test/1",
    }
    return RoutingDecision.model_validate({**base, **fields})


@dataclass
class ScriptedRouter:
    result: RoutingDecision | Exception | None = None
    delay: float = 0.0
    seen: list[ConversationContext] = field(default_factory=list)

    async def route(
        self, ctx: RequestContext, body: RequestBody, *, message: str | None, window: ConversationContext
    ) -> Routed:
        self.seen.append(window)
        if self.delay:
            await asyncio.sleep(self.delay)
        if isinstance(self.result, Exception):
            raise self.result
        decision = (
            self.result or (await NullRouter().route(ctx, body, message=message, window=window)).decision
        )
        return Routed(decision=decision, origin=ctx.origin, taint=ctx.taint)


@dataclass
class ScriptedExecutor:
    output: RequestOutput | Exception
    calls: int = 0

    async def execute(
        self,
        ctx: RequestContext,
        decision: RoutingDecision,
        *,
        message: str | None,
        arguments: Mapping[str, JsonValue] | None = None,
    ) -> ExecutorResult:
        self.calls += 1
        current_budget().record_tool_call()
        if isinstance(self.output, Exception):
            raise self.output
        return ExecutorResult(self.output)


def service_with(
    container: Container,
    router: ScriptedRouter,
    executor: ScriptedExecutor | None = None,
    proposals: ProposalStore | None = None,
) -> RequestService:
    from aep.runtime.ports import NullExecutor

    return RequestService(
        container.engines,
        container.clock,
        container.audit,
        router=router,
        executor=executor or NullExecutor(),
        responder=TemplateResponder(),
        replies=container.requests._replies,
        proposals=proposals or container.requests._proposals,
        window=ContextWindow(container.engines, container.clock),
    )


async def submit(
    container: Container,
    service: RequestService,
    text: str = "what is the weather",
    *,
    invoke: dict[str, object] | None = None,
    key: str | None = None,
    user: str = "alice",
    conversation_id: str | None = None,
    budget: ExecutionBudget | None = None,
) -> RequestResult:
    principal = make_ctx(user).principal
    body = RequestBody.model_validate(
        {
            **({"invoke": invoke} if invoke is not None else {"input": {"text": text}}),
            **({"conversation_id": conversation_id} if conversation_id else {}),
        }
    )
    return await service.submit(
        principal,
        body,
        tenant_settings=await container.tenants.get("acme"),
        request_id=new_id(IdPrefix.REQUEST),
        trace_id="0" * 32,
        registry_revision=3,
        policy_revision="p1",
        platform_budget=budget,
        idempotency_key=key,
    )


async def test_an_answer_is_stored_with_its_usage(container: Container) -> None:
    output = RequestOutput(text="Hanoi is 24C.", interpretation="Current weather in Hanoi")
    executor = ScriptedExecutor(output)
    result = await submit(container, service_with(container, ScriptedRouter(decision()), executor))
    assert result.status == "completed" and result.output == output and result.error is None
    assert result.routing is not None and result.routing.capability == "weather.current.read"
    assert result.usage.tool_calls == 1 and result.completed_at is not None
    [request] = await rows(
        "select status, result, usage, registry_revision, policy_revision from runtime.requests"
    )
    assert request["status"] == "completed" and request["result"]["text"] == "Hanoi is 24C."
    assert request["usage"]["tool_calls"] == 1
    assert (request["registry_revision"], request["policy_revision"]) == (3, "p1")
    _, assistant = await rows(
        "select content, content_meta from runtime.messages order by created_at, message_id"
    )
    assert assistant["content"] == "Hanoi is 24C."
    assert assistant["content_meta"] == {"status": "completed", "interpretation": "Current weather in Hanoi"}
    [done] = await rows(
        "select outcome, details from audit.audit_events where event_type = 'request.completed'"
    )
    assert done["outcome"] == "success" and done["details"]["execution_mode"] == "direct_tool"
    assert done["details"]["tool_calls"] == 1 and "Hanoi" not in str(done["details"])


async def test_a_run_past_its_time_limit_ends_failed(container: Container) -> None:
    router = ScriptedRouter(delay=30)
    result = await submit(
        container, service_with(container, router), budget=ExecutionBudget(max_runtime_seconds=1)
    )
    assert result.status == "failed" and result.error is not None
    assert result.error.code == "workflow.deadline_exceeded"
    [request] = await rows("select status, error, completed_at from runtime.requests")
    assert request["status"] == "failed" and request["completed_at"] is not None
    assert request["error"]["code"] == "workflow.deadline_exceeded"
    [done] = await rows("select outcome from audit.audit_events where event_type = 'request.completed'")
    assert done["outcome"] == "failure"


async def test_a_bug_in_a_stage_is_stored_as_failed_and_still_raises(container: Container) -> None:
    router = ScriptedRouter(RuntimeError("secret detail that must not be stored"))
    with pytest.raises(RuntimeError):
        await submit(container, service_with(container, router))
    [request] = await rows("select status, error from runtime.requests")
    assert request["status"] == "failed" and request["error"]["code"] == "internal.error"
    assert "secret" not in str(request["error"])  # the exception's own text is never kept
    assert await count("runtime.messages", "role = 'assistant'") == 1


async def test_a_platform_error_from_a_stage_is_the_requests_error(container: Container) -> None:
    router = ScriptedRouter(decision())
    executor = ScriptedExecutor(PlatformError("budget.exhausted", details={"limit": "max_tool_calls"}))
    result = await submit(container, service_with(container, router, executor))
    assert result.status == "failed" and result.error is not None and result.error.code == "budget.exhausted"
    assert result.usage.tool_calls == 1  # what was counted before the failure is kept
    assert result.output is None


async def test_a_decision_that_nothing_can_run_fails_closed(container: Container) -> None:
    """Until the executor exists (WP-3.3) a routed request fails saying so, never empty."""
    result = await submit(container, service_with(container, ScriptedRouter(decision("workflow"))))
    assert result.status == "failed" and result.error is not None
    assert (result.error.code, result.error.message) == (
        "internal.error",
        "execution is not available in this build",
    )
    [request] = await rows("select routing from runtime.requests")
    assert request["routing"]["execution_mode"] == "workflow"  # the decision was stored before anything ran


async def test_the_router_is_given_the_conversation_so_far(container: Container, clock: FixedClock) -> None:
    router = ScriptedRouter()
    service = service_with(container, router)
    first = await submit(container, service, "first question")
    clock.advance(seconds=5)
    await submit(container, service, "and a second", conversation_id=first.conversation_id)
    assert router.seen[0].messages == []  # a new conversation has no history
    assert [m.content for m in router.seen[1].messages if m.role == "user"] == ["first question"]
    assert [m.role for m in router.seen[1].messages] == ["user", "assistant"]


async def test_each_request_has_its_own_budget(container: Container) -> None:
    executor = ScriptedExecutor(RequestOutput(text="ok"))
    service = service_with(container, ScriptedRouter(decision()), executor)
    results = await asyncio.gather(*(submit(container, service, f"q{n}") for n in range(5)))
    assert [r.usage.tool_calls for r in results] == [1] * 5 and executor.calls == 5


async def test_routing_decides_origin_and_taint_before_anything_runs(container: Container) -> None:
    """The row carries what the request started with, written with the routing decision (05 §2.3)."""
    result = await submit(container, service_with(container, ScriptedRouter()))
    [request] = await rows("select origin, initial_taint from runtime.requests")
    assert request["origin"] == "text" and Taint.model_validate(request["initial_taint"]) == Taint()
    assert result.status == "refused"


# --- the proposal is spent inside the accepting transaction (02 §13.7, WP-5.8) ------------------------------


class FakeProposals:
    """A store for tests: records each call, and — on the connection it is given — whether the request row
    it is spending for is already visible there (only true inside the accepting transaction)."""

    def __init__(self, proposal: ConsumedProposal | PlatformError) -> None:
        self.proposal = proposal
        self.calls: list[dict[str, object]] = []

    async def consume(
        self, conn: AsyncConnection, *, tenant_id: str, subject_id: str, proposal_id: str, request_id: str
    ) -> ConsumedProposal:
        seen = (
            await conn.execute(
                text("select count(*) from runtime.requests where request_id = :r"), {"r": request_id}
            )
        ).scalar_one()
        self.calls.append({"tenant_id": tenant_id, "proposal_id": proposal_id, "row_visible": seen == 1})
        if isinstance(self.proposal, PlatformError):
            raise self.proposal
        return self.proposal


PROPOSED = ConsumedProposal(
    capability_id="orders.create",
    arguments={"sku": "A-1", "quantity": 2},
    taint=Taint(untrusted_content=True, sources=["knowledge:handbook"]),
)


async def test_a_spent_proposal_gives_the_request_its_call_and_taint_in_one_transaction(
    container: Container,
) -> None:
    store = FakeProposals(PROPOSED)
    service = service_with(container, ScriptedRouter(), proposals=store)
    result = await submit(container, service, invoke={"proposal_id": "pa_01"})
    assert len(store.calls) == 1 and store.calls[0]["row_visible"] is True
    [request] = await rows("select origin, initial_taint, input_meta, conversation_id from runtime.requests")
    assert request["origin"] == "proposal"
    assert request["input_meta"]["invoke"] == {
        "proposal_id": "pa_01",
        "capability_id": "orders.create",
        "arguments": {"sku": "A-1", "quantity": 2},
    }
    assert Taint.model_validate(request["initial_taint"]) == PROPOSED.taint
    [user, _] = await rows(
        "select content, content_meta from runtime.messages order by created_at, message_id"
    )
    assert user["content"] == "invoke: orders.create"
    assert result.conversation_id == request["conversation_id"]


async def test_a_proposal_that_cannot_be_spent_leaves_nothing_behind(container: Container) -> None:
    store = FakeProposals(PlatformError("conflict.state", details={"reason": "already_used"}))
    service = service_with(container, ScriptedRouter(), proposals=store)
    with pytest.raises(PlatformError) as refused:
        await submit(container, service, invoke={"proposal_id": "pa_01"}, key="k")
    assert refused.value.code == "conflict.state"
    assert len(store.calls) == 1
    assert await count("runtime.requests") == 0
    assert await count("runtime.conversations") == 0 and await count("runtime.messages") == 0
    assert await count("audit.audit_events", "event_type = 'request.received'") == 0


async def test_a_repeat_of_the_same_key_never_spends_the_proposal_again(container: Container) -> None:
    store = FakeProposals(PROPOSED)
    service = service_with(container, ScriptedRouter(), proposals=store)
    first = await submit(container, service, invoke={"proposal_id": "pa_01"}, key="same")
    again = await submit(container, service, invoke={"proposal_id": "pa_01"}, key="same")
    assert len(store.calls) == 1
    assert again.request_id == first.request_id and again.status == first.status
    assert await count("runtime.requests") == 1


async def test_ten_concurrent_posts_with_one_key_spend_the_proposal_once(container: Container) -> None:
    store = FakeProposals(PROPOSED)
    service = service_with(container, ScriptedRouter(), proposals=store)
    results = await asyncio.gather(
        *(submit(container, service, invoke={"proposal_id": "pa_01"}, key="race") for _ in range(10))
    )
    assert len({r.request_id for r in results}) == 1
    assert len(store.calls) == 1
    assert await count("runtime.requests") == 1
