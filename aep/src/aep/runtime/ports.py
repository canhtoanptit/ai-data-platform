"""The stages of the request pipeline, as ports (05 §2.2, §4).

`RequestService` composes these and knows none of their implementations: the composition root wires them
(`aep.runtime.container`). Until a stage is built the root wires a **null implementation** that does the one
truthful thing a platform without that stage can do — `NullRouter` refuses, `NullExecutor` says nothing can
run — so the whole HTTP path, persistence and idempotency work and are tested before routing exists.

The two ports that depend on milestone 5 (`ConfirmationReplies`, `ProposalStore`) are in `aep.common.ports`,
because `aep.approvals` implements them and may not import `runtime`.
"""

from collections.abc import Mapping
from typing import Protocol

from aep.common.errors import ErrorInfo, PlatformError
from aep.common.i18n import t
from aep.common.request_models import RequestBody, RequestOutput
from aep.common.routing_types import IntentResult, Routed, RoutingDecision
from aep.common.types import JsonValue, RequestContext
from aep.memory.context_window import ConversationContext

NULL_DECISION_TABLE_VERSION = "null-router/1"


class Understanding(Protocol):
    """Turns a request's text into an `IntentResult` (02 §8.1). `ClassifierUnderstanding` implements it over
    the cascade of WP-2.3; a router takes it as its own dependency — `RequestService` itself never
    classifies."""

    async def understand(
        self, ctx: RequestContext, text: str, window: ConversationContext
    ) -> IntentResult: ...


class Router(Protocol):
    """`RoutingService.route` (05 §4.4): the execution mode of a request, decided by the table of 02 §8.4.

    `message` is the cleaned text of a text request (None for `invoke`); `window` is the conversation's
    context, empty when there is none. A decision is *data*: refusing is a decision, not an exception. What
    comes back is `Routed`: the decision, and what routing decided about the request besides it — its origin
    and taint, the clarification to keep or drop, the wording the answer offered — which `RequestService`
    stores before anything runs (05 §2.3). A structured call naming a capability that does not exist, or
    arguments that fail its schema, is the one case that raises: `capability.not_found`, `request.invalid`."""

    async def route(
        self, ctx: RequestContext, body: RequestBody, *, message: str | None, window: ConversationContext
    ) -> Routed: ...


class Executor(Protocol):
    """Runs what routing chose and returns its output. `arguments` are a structured call's own
    (`invoke.arguments`); a message's come from the decision's entities."""

    async def execute(
        self,
        ctx: RequestContext,
        decision: RoutingDecision,
        *,
        message: str | None,
        arguments: Mapping[str, JsonValue] | None = None,
    ) -> RequestOutput: ...


class Responder(Protocol):
    """Words what the platform says itself, in the caller's locale."""

    def refusal_text(self, ctx: RequestContext, decision: RoutingDecision) -> str: ...


class NullRouter:
    """Refuses every request: `capability.not_found`, reason `unknown_intent` (02 §8.4 row 2).

    The truthful behaviour of a platform with no routing yet. WP-2.4 replaces it. The one thing it does that a
    router does is the first thing the real one will: classify a text message (05 §4.4), through the
    `Understanding` port it is given — so a request is understood, and counted and logged as such, even while
    nothing can act on what was understood. Without one it classifies nothing.
    """

    def __init__(self, understanding: "Understanding | None" = None) -> None:
        self._understanding = understanding

    async def route(
        self, ctx: RequestContext, body: RequestBody, *, message: str | None, window: ConversationContext
    ) -> Routed:
        if message is not None and self._understanding is not None:
            await self._understanding.understand(ctx, message, window)
        refusal = PlatformError("capability.not_found", t("refuse.unsupported", ctx.locale)).to_error_info()
        decision = RoutingDecision(
            execution_mode="refuse_or_escalate",
            intent=None,
            intent_confidence=0.0,
            entities={},
            capability=None,
            capability_version=None,
            candidates=[],
            planner_required=False,
            approval_required=False,
            reason_codes=["unknown_intent"],
            refusal=refusal,
            decision_table_version=NULL_DECISION_TABLE_VERSION,
        )
        return Routed(decision=decision, origin=ctx.origin, taint=ctx.taint)


class NullExecutor:
    """Runs nothing: a decision that reaches it ends `failed`, `internal.error`, saying so. The container
    wires `RoutedExecutor` (WP-3.3); this is what a test of the pipeline's own stages uses when it wants a
    request to reach execution and stop there."""

    async def execute(
        self,
        ctx: RequestContext,
        decision: RoutingDecision,
        *,
        message: str | None,
        arguments: Mapping[str, JsonValue] | None = None,
    ) -> RequestOutput:
        raise PlatformError("internal.error", "execution is not available in this build")


class TemplateResponder:
    """The refusal's own text: what the decision's `ErrorInfo` says, already rendered in the caller's locale
    by whoever decided."""

    def refusal_text(self, ctx: RequestContext, decision: RoutingDecision) -> str:
        refusal: ErrorInfo | None = decision.refusal
        return refusal.message if refusal is not None else t("refuse.unsupported", ctx.locale)
