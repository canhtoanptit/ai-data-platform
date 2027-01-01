"""`RoutedExecutor`: runs a routing decision by its execution mode and words the answer (05 §2.2 step 9).

It is the platform's `Executor` (the port is in `aep.runtime.ports`). `direct_tool` and `single_agent` go
through the `DirectExecutor` — the invoker dispatches the capability by its execution type, an `agent` one to
the agent runtime (WP-4.4) — and the `ResponseRenderer`. An agent's answer that the renderer flagged
`ungrounded_numbers` is recorded as `guard.flagged` (`FlagRecorder`), the count and never the text. Every
other mode that can reach execution ends `failed` with `capability.unavailable`, each disappearing with the
work package that builds it.

What comes back is the output **and the taint the result adds** (`ExecutorResult`): a tainted result's
sources as the invoker named them (02 §20.7: `tool:<tool_id>`, or an agent run's own), else
`capability:<id>`. `RequestService` merges it into the request's taint before the ending is written, so the
assistant message of a direct or single-agent request that read untrusted content is marked as a planned
request's is (04 §7.2 "History does not launder").
"""

from collections.abc import Mapping
from typing import Final

from aep.common.capabilities import CapabilityResult
from aep.common.errors import PlatformError
from aep.common.routing_types import RoutingDecision
from aep.common.types import JsonValue, RequestContext, Taint
from aep.guardrails.numeric import UNGROUNDED_NUMBERS, FlagRecorder, GroundingFlag
from aep.orchestration.direct import DirectExecutor
from aep.registry.snapshot import CurrentSnapshot
from aep.response.renderer import ResponseRenderer, answer_misses
from aep.runtime.ports import ExecutorResult

# The modes this executor runs: one capability, through the invoker (05 §2.2).
_ONE_CAPABILITY: Final = frozenset({"direct_tool", "single_agent"})


class RoutedExecutor:
    """Runs a decision by its execution mode and words the answer (05 §2.2 step 9).

    `direct_tool` and `single_agent` go through the `DirectExecutor` and the `ResponseRenderer`. Every other
    mode that can reach execution — `retrieval`, `planned_multi_step`, `workflow`, `compound` — ends `failed`
    with `capability.unavailable`, each disappearing with the work package that builds it (WP-6.2, WP-4.3 and
    WP-4.5, WP-5.3)."""

    def __init__(
        self,
        direct: DirectExecutor,
        renderer: ResponseRenderer,
        registry: CurrentSnapshot,
        flags: FlagRecorder | None = None,
    ) -> None:
        self._direct = direct
        self._renderer = renderer
        self._registry = registry
        self._flags = flags

    async def execute(
        self,
        ctx: RequestContext,
        decision: RoutingDecision,
        *,
        message: str | None,
        arguments: Mapping[str, JsonValue] | None = None,
    ) -> ExecutorResult:
        if decision.execution_mode not in _ONE_CAPABILITY or decision.capability is None:
            raise PlatformError(
                "capability.unavailable", details={"reason": f"{decision.execution_mode}_not_available"}
            )
        result = await self._direct.run(decision, ctx, message=message, arguments=arguments)
        snapshot = await self._registry.current()
        capability = snapshot.capability(decision.capability, decision.capability_version)
        if capability is None:  # the decision named it a moment ago, in a snapshot this one replaced
            raise PlatformError("capability.not_found")
        output = self._renderer.render(capability, result, ctx)
        if UNGROUNDED_NUMBERS in output.warnings and self._flags is not None:
            # metric: aep_guard_findings_total{stage="output", guard="numeric_grounding"} (WP-6.4)
            await self._flags.record(
                GroundingFlag(
                    tenant_id=ctx.tenant_id,
                    request_id=ctx.request_id,
                    subject_id=ctx.principal.subject_id,
                    actor=list(ctx.actor_chain),
                    trace_id=ctx.trace_id,
                    capability_id=capability.capability_id,
                    answer="agent",
                    count=len(answer_misses(capability, result, output.text)),
                )
            )
        return ExecutorResult(output=output, taint=result_taint(result, capability.capability_id))


def result_taint(result: CapabilityResult, capability_id: str) -> Taint:
    """The taint a result adds to the request that ends with it: none for an untainted result; else
    untrusted content with the result's own sources, or the capability when its executor named none."""
    if not result.tainted:
        return Taint()
    sources = result.taint_sources or [f"capability:{capability_id}"]
    return Taint(untrusted_content=True, sources=list(dict.fromkeys(sources)))
