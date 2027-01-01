"""A request pipeline with the real router, in a test (WP-2.4).

`RoutingHarness` wires what production wires — `RoutingService` over `ClassifierUnderstanding`, the policy
service recording on `aep_test` — with three differences a test chooses: the registry is a snapshot built in
memory (`registry_with`, no installer), the policy engine is `StaticPolicyDecisionPoint` (the same rules as
the Rego baseline, in Python), and the model is a scripted `FakeModelGateway`. Permissions are what the
packs' default role bindings grant to the roles the development users hold, as the installer would seed them.

It is for the `integration` marker: decisions, audit events and the request row really are written.
"""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from aep.common.ids import IdPrefix, new_id
from aep.common.ports import EntityResolver, NoConfirmationReplies, NoProposalStore
from aep.common.request_models import RequestBody, RequestResult
from aep.common.routing_types import RoutingDecision
from aep.common.types import TenantSettings
from aep.intent.composite import CompositeClassifier
from aep.intent.examples import ExampleIndexes
from aep.intent.model_classifier import ModelClassifier
from aep.memory.context_window import ContextWindow
from aep.models.fake import NO_INTENT_REPLY, FakeModelGateway, is_intent_prompt
from aep.policies.denials import AuditDecisionEventSink, DenialFolder
from aep.policies.service import DatabaseDecisionRecorder, PolicyService
from aep.policies.static import StaticPolicyDecisionPoint
from aep.registry.snapshot import RegistryCache, RegistrySnapshot
from aep.routing.entity_resolution import NullEntityResolver
from aep.routing.service import RoutingService
from aep.routing.thresholds import T_HIGH, T_LOW
from aep.runtime.container import Container
from aep.runtime.ports import NullExecutor, TemplateResponder
from aep.runtime.service import RequestService
from aep.runtime.understanding import ClassifierUnderstanding
from tests.support.context import make_ctx
from tests.support.determinism import FixedClock
from tests.support.policy import GrantedPermissions
from tests.support.registry import registry_with

ROUTING_PACK = Path(__file__).resolve().parents[1] / "fixtures" / "routing_pack"
SAMPLE_PACK = Path(__file__).resolve().parents[3] / "domain_packs" / "sample_pack"

# What the development users hold (04 §2.4): the roles that the packs' default bindings are written for.
ROLES = {
    "alice": ("employee", "collections_analyst", "procurement_requester", "data_steward"),
    "bob": ("employee", "collections_team_lead", "approver", "data_steward"),
    "heidi": ("employee",),
}


class StaticSource:
    """A `SnapshotSource` that always serves one snapshot."""

    def __init__(self, snapshot: RegistrySnapshot) -> None:
        self._snapshot = snapshot

    async def revision(self) -> int:
        return self._snapshot.revision

    async def load(self) -> RegistrySnapshot:
        return self._snapshot


class RoutingHarness:
    def __init__(
        self,
        container: Container,
        pack: Path | str,
        *,
        gateway: FakeModelGateway | None = None,
        resolver: EntityResolver | None = None,
        tenants: Sequence[str] = ("acme",),
    ) -> None:
        self.container = container
        self.clock: FixedClock = container.clock  # type: ignore[assignment]
        pack_id = Path(pack).name
        self.snapshot = registry_with(pack, enabled={tenant: [pack_id] for tenant in tenants})
        self.registry = RegistryCache(StaticSource(self.snapshot), self.clock)
        self.gateway = gateway or FakeModelGateway([(is_intent_prompt, NO_INTENT_REPLY)])
        self.resolver: EntityResolver = resolver or NullEntityResolver()
        permissions = GrantedPermissions()
        for tenant in tenants:
            for binding in self.snapshot.catalogue.default_bindings(pack_id):
                held = permissions.grants.get((tenant, binding.principal), frozenset())
                permissions.grant(tenant, binding.principal, {*held, binding.permission})
        self.permissions = permissions
        self.pdp = StaticPolicyDecisionPoint(env="test")

        async def residency(_tenant_id: str) -> str:
            return "any"

        self.policy = PolicyService(
            self.pdp,
            DatabaseDecisionRecorder(container.engines, container.audit),
            permissions,
            residency,
            container.settings,
            self.clock,
            folder=DenialFolder(AuditDecisionEventSink(container.audit, container.engines), self.clock),
        )
        classifier = CompositeClassifier(
            self.gateway,
            ExampleIndexes(self.clock),
            ModelClassifier(self.gateway),
            t_high=T_HIGH,
            t_low=T_LOW,
        )
        self.understanding = ClassifierUnderstanding(classifier, self.registry, t_low=T_LOW)
        self.router = RoutingService(
            self.registry, self.policy, self.understanding, self.resolver, self.clock
        )
        self.requests = RequestService(
            container.engines,
            self.clock,
            container.audit,
            router=self.router,
            executor=NullExecutor(),
            responder=TemplateResponder(),
            replies=NoConfirmationReplies(),
            proposals=NoProposalStore(),
            window=ContextWindow(container.engines, self.clock),
        )

    async def ask(
        self,
        text: str | None = None,
        *,
        user: str = "alice",
        conversation_id: str | None = None,
        invoke: Mapping[str, Any] | None = None,
        route_only: bool = True,
        tenant_settings: TenantSettings | None = None,
        channel: str = "api",
    ) -> RequestResult:
        principal = make_ctx(user, org="acme" if user == "heidi" else None).principal  # heidi is in two
        body = RequestBody.model_validate(
            {
                **({"invoke": dict(invoke)} if invoke is not None else {"input": {"text": text}}),
                **({"conversation_id": conversation_id} if conversation_id else {}),
                "options": {"route_only": route_only},
                "channel": channel,
            }
        )
        return await self.requests.submit(
            principal,
            body,
            tenant_settings=tenant_settings or await self.container.tenants.get("acme"),
            request_id=new_id(IdPrefix.REQUEST),
            trace_id="0" * 32,
            registry_revision=self.snapshot.revision,
            policy_revision="p1",
        )


def modes(result: RequestResult) -> tuple[str | None, list[str]]:
    assert result.routing is not None
    return result.routing.execution_mode, result.routing.reason_codes


def decision_of(stored_routing: Mapping[str, Any]) -> RoutingDecision:
    return RoutingDecision.model_validate(stored_routing)
