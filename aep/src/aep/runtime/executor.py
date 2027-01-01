"""`RoutedExecutor`: runs a routing decision by its execution mode and words the answer (05 §2.2 step 9).

It is the platform's `Executor` (the port is in `aep.runtime.ports`). `direct_tool` goes through the
`DirectExecutor` and the `ResponseRenderer`; every other mode that can reach execution ends `failed` with
`capability.unavailable`, each disappearing with the work package that builds it.
"""

from collections.abc import Mapping

from aep.common.errors import PlatformError
from aep.common.request_models import RequestOutput
from aep.common.routing_types import RoutingDecision
from aep.common.types import JsonValue, RequestContext
from aep.orchestration.direct import DirectExecutor
from aep.registry.snapshot import CurrentSnapshot
from aep.response.renderer import ResponseRenderer


class RoutedExecutor:
    """Runs a decision by its execution mode and words the answer (05 §2.2 step 9).

    `direct_tool` goes through the `DirectExecutor` and the `ResponseRenderer`. Every other mode that can
    reach execution — `retrieval`, `single_agent`, `planned_multi_step`, `workflow`, `compound` — ends
    `failed` with `capability.unavailable`, each disappearing with the work package that builds it (WP-6.2,
    WP-4.4, WP-4.3 and WP-4.5, WP-5.3)."""

    def __init__(self, direct: DirectExecutor, renderer: ResponseRenderer, registry: CurrentSnapshot) -> None:
        self._direct = direct
        self._renderer = renderer
        self._registry = registry

    async def execute(
        self,
        ctx: RequestContext,
        decision: RoutingDecision,
        *,
        message: str | None,
        arguments: Mapping[str, JsonValue] | None = None,
    ) -> RequestOutput:
        if decision.execution_mode != "direct_tool" or decision.capability is None:
            raise PlatformError(
                "capability.unavailable", details={"reason": f"{decision.execution_mode}_not_available"}
            )
        result = await self._direct.run(decision, ctx, message=message, arguments=arguments)
        snapshot = await self._registry.current()
        capability = snapshot.capability(decision.capability, decision.capability_version)
        if capability is None:  # the decision named it a moment ago, in a snapshot this one replaced
            raise PlatformError("capability.not_found")
        return self._renderer.render(capability, result, ctx)
