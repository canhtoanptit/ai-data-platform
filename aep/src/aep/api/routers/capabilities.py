"""Discovery (02 §6): what the caller may use, in the caller's tenant — and nothing else.

A capability is listed only if **all** hold: the item is `active`; it is `routable`; its pack is enabled for
the caller's tenant at the pack's active release and the tenant has not switched the capability off; and the
policy engine allows the caller `capability.invoke` on it (WP-3.1) — which holds, among its rules, the
caller's `authorization.permission`. Anything else is absent from the list and `404 resource.not_found` by
id — never `403`, which would confirm that it exists (scenario S07). The two scopes are the tenant's and the
subject's, and neither is a mark on an entry: an entry the caller may not use is not in the answer at all.

The tenant's scope is the registry snapshot's, read first; the engine is asked only about what is in it. A
list is filtered by **checks** (`PolicyService.check`, 02 §12.5): one question per capability, at most
`IN_FLIGHT` at a time, in the snapshot's order, nothing stored or audited — a list of two hundred capabilities
writes no row. The read of one capability by id is a recorded decision. A decision point that cannot answer
makes the whole answer `503 policy.unavailable` — never a list built without it. An `allow` that carries an
approval or confirmation obligation still lists the capability: it may be used, once approved or confirmed.

Agents are shown on the same two scopes: an agent is listed when a capability the caller may use runs it.
"""

import asyncio
from typing import Final

from fastapi import APIRouter

from aep.api.body import StrictJsonRoute
from aep.api.deps import ContainerDep, CtxDep
from aep.common.errors import PlatformError
from aep.common.types import ContractModel, JsonValue, RequestContext
from aep.policies.models import PolicyResource
from aep.policies.resources import capability_resource
from aep.policies.service import PolicyService
from aep.registry.snapshot import RegistrySnapshot
from aep.registry.views import CapabilityView

router = APIRouter(prefix="/v1", tags=["discovery"], route_class=StrictJsonRoute)


class CapabilityItem(ContractModel):
    capability_id: str
    version: str
    title: str
    description: str
    domain: str
    execution_type: str
    risk_tier: str
    side_effect: bool
    tags: list[str]
    input_schema: dict[str, JsonValue] | None
    output_schema: dict[str, JsonValue] | None


class AgentItem(ContractModel):
    agent_id: str
    version: str
    title: str
    description: str
    purpose: str


def _candidates(snapshot: RegistrySnapshot, ctx: RequestContext) -> list[CapabilityView]:
    """The tenant's scope: active, routable, of a pack enabled for the tenant and not switched off by it."""
    return [capability for capability in snapshot.capabilities_for(ctx.tenant_id) if capability.routable]


IN_FLIGHT: Final = 8


def _resource(capability: CapabilityView) -> PolicyResource:
    # In the tenant's snapshot means enabled for it; the engine still reads `enabled_for_tenant` and `status`.
    # `reaches_outside=False`: discovery has no tool to look at — whether the tool behind a capability can
    # reach a host outside the enterprise is computed by the invoker and the gateway (02 §20.8), and the
    # rules it feeds (`agent.external_after_untrusted`, the taint approval) concern a run, which a listing is
    # not; the capability's own declaration still counts.
    return capability_resource(capability, enabled=True, reaches_outside=False)


async def visible_capabilities(
    snapshot: RegistrySnapshot, ctx: RequestContext, policy: PolicyService
) -> list[CapabilityView]:
    """What the caller may discover, in the snapshot's order: one check per candidate, `IN_FLIGHT` at most at
    a time. A failing check fails the whole list (the others are cancelled)."""
    candidates = _candidates(snapshot, ctx)
    gate = asyncio.Semaphore(IN_FLIGHT)

    async def allowed(capability: CapabilityView) -> bool:
        async with gate:
            return (await policy.check("capability.invoke", _resource(capability), ctx)).allow

    try:
        async with asyncio.TaskGroup() as group:
            answers = [group.create_task(allowed(c)) for c in candidates]
    except ExceptionGroup as failed:  # the first failure as itself: `policy.unavailable` stays a 503
        raise failed.exceptions[0] from None
    return [c for c, answer in zip(candidates, answers, strict=True) if answer.result()]


def _item(capability: CapabilityView) -> CapabilityItem:
    return CapabilityItem(
        capability_id=capability.capability_id,
        version=capability.version,
        title=capability.title,
        description=capability.description,
        domain=capability.domain,
        execution_type=capability.execution_type,
        risk_tier=capability.risk_tier,
        side_effect=capability.side_effect,
        tags=capability.tags,
        input_schema=capability.input_schema,
        output_schema=capability.output_schema,
    )


@router.get("/capabilities")
async def list_capabilities(
    ctx: CtxDep,
    container: ContainerDep,
    domain: str | None = None,
    tag: str | None = None,
    q: str | None = None,
) -> list[CapabilityItem]:
    snapshot = await container.registry.cache.current()
    found = await visible_capabilities(snapshot, ctx, container.policy)
    if domain is not None:
        found = [c for c in found if c.domain == domain]
    if tag is not None:
        found = [c for c in found if tag in c.tags]
    if q:
        needle = q.casefold()
        found = [
            c
            for c in found
            if needle in c.capability_id.casefold()
            or needle in c.title.casefold()
            or needle in c.description.casefold()
        ]
    return [_item(c) for c in found]


@router.get("/capabilities/{capability_id}")
async def get_capability(capability_id: str, ctx: CtxDep, container: ContainerDep) -> CapabilityItem:
    snapshot = await container.registry.cache.current()
    for capability in _candidates(snapshot, ctx):
        if capability.capability_id == capability_id:
            # A named capability: a recorded decision, not a check.
            decision = await container.policy.authorize("capability.invoke", _resource(capability), ctx)
            if decision.allow:
                return _item(capability)
    raise PlatformError("resource.not_found")


@router.get("/agents")
async def list_agents(ctx: CtxDep, container: ContainerDep) -> list[AgentItem]:
    snapshot = await container.registry.cache.current()
    reachable = {
        ref.split("@")[0]
        for c in await visible_capabilities(snapshot, ctx, container.policy)
        if (ref := c.agent_ref) is not None
    }
    return [
        AgentItem(
            agent_id=agent.agent_id,
            version=agent.version,
            title=agent.title,
            description=agent.description,
            purpose=agent.purpose,
        )
        for agent in snapshot.agents_for(ctx.tenant_id)
        if agent.agent_id in reachable
    ]
