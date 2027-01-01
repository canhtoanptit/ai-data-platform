"""`ScriptedCaller`: a `CapabilityCaller` that answers as told (WP-3.3), for the ways a call can go that no
real tool in a test pack goes — and for tests of what sits above the invoker (the entity resolver, the
direct path) that need no database.

`invoked` lists one entry per attempt. `outcomes` is what each attempt answers, in order, the last one
repeating: a `PlatformError` is raised, anything else is the output of a successful `CapabilityResult`.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from aep.common.capabilities import (
    CapabilityCall,
    CapabilityResult,
    PreflightPassed,
    PreflightResult,
)
from aep.common.entities import LookupEntitySpec
from aep.common.errors import PlatformError
from aep.common.types import ActingAgent, RequestContext

DEFAULTS_AT = datetime(2026, 1, 1, tzinfo=UTC)


class ScriptedCaller:
    def __init__(
        self,
        *,
        preflight: PreflightResult | None = None,
        output: Any = None,
        error: str | None = None,
        outcomes: list[Any] | None = None,
    ) -> None:
        self.passed = preflight or PreflightPassed(
            capability_id="c",
            capability_version="1.0.0",
            arguments={},
            idempotency_key="idem_x",
            defaults_at=DEFAULTS_AT,
        )
        self.outcomes: list[Any] = outcomes or ([PlatformError(error)] if error else [output])
        self.calls: list[CapabilityCall] = []  # what preflight was asked
        self.invoked: list[str] = []  # the key of each attempt

    async def preflight(
        self, call: CapabilityCall, ctx: RequestContext, *, defaults_at: datetime | None = None
    ) -> PreflightResult:
        self.calls.append(call)
        return self.passed

    async def invoke(
        self,
        call: CapabilityCall,
        ctx: RequestContext,
        *,
        idempotency_key: str,
        approval_id: str | None = None,
        defaults_at: datetime | None = None,
    ) -> CapabilityResult:
        self.invoked.append(idempotency_key)
        outcome = self.outcomes[min(len(self.invoked), len(self.outcomes)) - 1]
        if isinstance(outcome, PlatformError):
            raise outcome
        return CapabilityResult(output=outcome, output_ref="out_1", tainted=False)

    async def may_invoke(
        self, capability_ids: Sequence[str], ctx: RequestContext, *, acting_agent: ActingAgent
    ) -> frozenset[str]:
        return frozenset(capability_ids)


LOOKUP_SPEC = LookupEntitySpec(
    entity_type_id="t.thing",
    capability="t.search",
    query_argument="q",
    results_path="/items",
    value_field="id",
    label_field="name",
)
