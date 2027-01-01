"""`DirectExecutor`: what the router's `direct_tool` mode runs (05 §7, 02 §8.4 row 7).

Preflight once, then invoke inside a retry loop. The loop asks `should_retry` after each failed attempt and
waits through the injected `Sleeper` for `delay_ms(...)`, jittered from the injected random source. Every
attempt carries the key of the first, which is how the gateway tells a retry from a second action (02 §11.5).

A call that needs approval or confirmation does not run here — the direct path cannot wait for a person — and
raises `workflow.durable_engine_unavailable`; WP-5.3 turns that case into a governed workflow. A preflight
that failed raises its own error.
"""

import random
from collections.abc import Mapping

import structlog

from aep.common.capabilities import CapabilityCall, CapabilityResult, PreflightFailed, PreflightPassed
from aep.common.errors import ErrorInfo, PlatformError
from aep.common.ports import CapabilityCaller
from aep.common.routing_types import RoutingDecision
from aep.common.types import JsonValue, RequestContext
from aep.observability import counters
from aep.orchestration.retry import NAMED_POLICIES, AsyncioSleeper, Sleeper, delay_ms, should_retry
from aep.registry.snapshot import CurrentSnapshot, RegistrySnapshot
from aep.registry.views import CapabilityView, IntentView

__all__ = ["DIRECT_TASK_ID", "DirectExecutor", "arguments_of"]

_log = structlog.get_logger(__name__)

DIRECT_TASK_ID = "direct"  # the task id of a capability answered without a plan (02 §11.5)
RETRIES_COUNTER = "aep_tool_retries_total"


def arguments_of(
    decision: RoutingDecision,
    intent: IntentView | None,
    given: Mapping[str, JsonValue] | None,
) -> dict[str, JsonValue]:
    """The literal arguments of a routed request: a structured call's own, or — for a message — each entity
    of the intent that names a capability input (`mapsTo`), else the entity's declared default. What is still
    absent is filled from `inputDefaults` by the invoker's preflight (05 §4.1 step 3)."""
    arguments: dict[str, JsonValue] = dict(given or {})
    if intent is None:
        return arguments
    for entity in intent.entities:
        target = entity.maps_to or entity.name
        held = decision.entities.get(entity.name)
        if held is not None:
            arguments.setdefault(target, held.value)
        elif entity.default is not None:
            arguments.setdefault(target, entity.default)
    return arguments


class DirectExecutor:
    def __init__(
        self,
        caller: CapabilityCaller,
        registry: CurrentSnapshot,
        *,
        sleeper: Sleeper | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._caller = caller
        self._registry = registry
        self._sleeper = sleeper or AsyncioSleeper()
        self._rng = rng or random.Random()

    async def run(
        self,
        decision: RoutingDecision,
        ctx: RequestContext,
        *,
        message: str | None,
        arguments: Mapping[str, JsonValue] | None = None,
    ) -> CapabilityResult:
        """`message` is the request's cleaned text, which goes on the call (a decision does not carry it);
        `arguments` are a structured call's own."""
        if decision.capability is None:
            raise PlatformError("internal.error", details={"reason": "decision_without_capability"})
        snapshot = await self._registry.current()
        capability = _capability(snapshot, decision)
        intent = _intent(snapshot, ctx, decision)
        call = CapabilityCall(
            capability_id=capability.capability_id,
            capability_version=decision.capability_version,
            arguments=arguments_of(decision, intent, arguments),
            scope_id=ctx.request_id,
            task_id=DIRECT_TASK_ID,
            message=message,
        )
        preflight = await self._caller.preflight(call, ctx)
        if isinstance(preflight, PreflightFailed):
            raise _raise(preflight.error)
        if not isinstance(preflight, PreflightPassed):
            # Waiting is not what a direct call does: nothing ran, and nothing was asked of anyone.
            raise PlatformError("workflow.durable_engine_unavailable")
        return await self._invoke(call, ctx, preflight, capability)

    async def _invoke(
        self, call: CapabilityCall, ctx: RequestContext, passed: PreflightPassed, capability: CapabilityView
    ) -> CapabilityResult:
        policy = NAMED_POLICIES[capability.retry_policy]
        attempt = 1
        while True:
            try:
                return await self._caller.invoke(
                    call, ctx, idempotency_key=passed.idempotency_key, defaults_at=passed.defaults_at
                )
            except PlatformError as exc:
                if not should_retry(
                    policy, exc, attempt, side_effect=capability.side_effect, idempotent=capability.idempotent
                ):
                    raise
                wait = delay_ms(policy, attempt, self._rng.random())
                _log.info("invoke.retry", capability=capability.capability_id, attempt=attempt, code=exc.code)
                counters.inc(RETRIES_COUNTER, tool=(capability.tool_ref or "").split("@")[0], code=exc.code)
                await self._sleeper.sleep(wait)
                attempt += 1


def _capability(snapshot: RegistrySnapshot, decision: RoutingDecision) -> CapabilityView:
    assert decision.capability is not None
    capability = snapshot.capability(decision.capability, decision.capability_version)
    if capability is None:
        raise PlatformError("capability.not_found")
    return capability


def _intent(snapshot: RegistrySnapshot, ctx: RequestContext, decision: RoutingDecision) -> IntentView | None:
    if decision.intent is None:
        return None
    return next((i for i in snapshot.intents_for(ctx.tenant_id) if i.intent_id == decision.intent), None)


def _raise(error: ErrorInfo) -> PlatformError:
    """A preflight's refusal, raised as the error it was (a denial keeps the decision it came from)."""
    return PlatformError(error.code, error.message, details=error.details)
