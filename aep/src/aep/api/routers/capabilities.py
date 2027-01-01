"""Discovery (02 §6): what the caller may use, in the caller's tenant — and nothing else.

A capability is listed only if **all** hold: the item is `active`; it is `routable`; its pack is enabled for
the caller's tenant at the pack's active release and the tenant has not switched the capability off; and the
caller holds its `authorization.permission`. Anything else is absent from the list and `404
resource.not_found` by id — never `403`, which would confirm that it exists (scenario S07). The two scopes
are the tenant's and the subject's, and neither is a mark on an entry: an entry the caller may not use is
not in the answer at all. (WP-3.1 replaces the permission check with the policy decision without changing
this contract.)

Agents are shown on the same two scopes: an agent is listed when a capability the caller may use runs it.
"""

from fastapi import APIRouter

from aep.api.body import StrictJsonRoute
from aep.api.deps import ContainerDep, CtxDep
from aep.common.errors import PlatformError
from aep.common.types import ContractModel, JsonValue, RequestContext
from aep.policies.scopes import has_permission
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


def visible_capabilities(snapshot: RegistrySnapshot, ctx: RequestContext) -> list[CapabilityView]:
    """The one definition of "the caller may discover this" — the list and the by-id read both use it."""
    permissions = ctx.principal.permissions
    return [
        capability
        for capability in snapshot.capabilities_for(ctx.tenant_id)
        if capability.routable and has_permission(permissions, capability.permission)
    ]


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
    found = visible_capabilities(snapshot, ctx)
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
    for capability in visible_capabilities(snapshot, ctx):
        if capability.capability_id == capability_id:
            return _item(capability)
    raise PlatformError("resource.not_found")


@router.get("/agents")
async def list_agents(ctx: CtxDep, container: ContainerDep) -> list[AgentItem]:
    snapshot = await container.registry.cache.current()
    reachable = {
        ref.split("@")[0] for c in visible_capabilities(snapshot, ctx) if (ref := c.agent_ref) is not None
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
