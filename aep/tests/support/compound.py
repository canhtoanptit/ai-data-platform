"""Routing a compound request in a unit test (WP-4.5): the real `RoutingService` over the real
`ClassifierUnderstanding`, with what a unit test must control in place of the rest.

- The classifier is `ScriptedClassifier`: it answers the whole message with one scripted result (the parts)
  and each part — a call with `allow_parts=False` — by the part's text; it keeps every call with the keyword
  arguments it was given, so "no history argument" and "never classified" are assertions.
- The policy engine is the static rendering of the baseline, its decisions recorded in memory
  (`tests.support.policy.static_policy`); permissions are what the pack's default role bindings grant.
- The resolver is `FakeEntityResolver`; the guard is `ScriptedGuard`, a verdict per part text.

No database, no model, no HTTP.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aep.common.ports import GuardVerdict
from aep.common.request_models import RequestBody
from aep.common.routing_types import (
    EntityOption,
    EntityValue,
    IntentCandidate,
    IntentResult,
    RequestPart,
    Routed,
)
from aep.common.settings import Settings
from aep.common.types import RequestContext, TenantSettings
from aep.memory.context_window import ConversationContext
from aep.registry.snapshot import RegistryCache, RegistrySnapshot
from aep.registry.views import CapabilityView, EntityTypeView, IntentView
from aep.routing.service import RoutingService
from aep.runtime.understanding import ClassifierUnderstanding
from tests.support.context import make_ctx
from tests.support.determinism import FixedClock
from tests.support.entities import FakeEntityResolver
from tests.support.policy import GrantedPermissions, MemoryDecisionRecorder, static_policy
from tests.support.registry import registry_with
from tests.support.routing import StaticSource

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
TESTING_PACK = FIXTURES / "testing_pack"


def value(type_id: str, normalised: Any, raw: str) -> EntityValue:
    return EntityValue(type=type_id, value=normalised, raw=raw)


def intent_result(
    intent: str | None = None,
    *,
    entities: Mapping[str, EntityValue] | None = None,
    unresolved: Mapping[str, str] | None = None,
    ambiguous: Mapping[str, list[EntityOption]] | None = None,
    parts: Sequence[RequestPart] = (),
    confidence: float = 0.95,
) -> IntentResult:
    """What a classifier returns: `intent` at `confidence` (none: no intent), its values, and the parts."""
    return IntentResult(
        candidates=[] if intent is None else [IntentCandidate(intent_id=intent, confidence=confidence)],
        entities=dict(entities or {}),
        unresolved_mentions=dict(unresolved or {}),
        ambiguous_mentions=dict(ambiguous or {}),
        language="en",
        parts=list(parts),
        classifier="rules" if intent is not None else "llm",
        classifier_version="test",
    )


def parts(*texts: str, depends: Sequence[int] = ()) -> list[RequestPart]:
    """The classifier's parts; `depends` the 1-based indexes that need the part before them."""
    return [RequestPart(text=t, depends_on_previous=i in depends) for i, t in enumerate(texts, start=1)]


class ScriptedClassifier:
    """An `IntentClassifier`: the whole message is answered with `message`, a part by its text in `by_part`;
    a part nobody scripted is "no intent"."""

    def __init__(self, message: IntentResult, by_part: Mapping[str, IntentResult] | None = None) -> None:
        self._message = message
        self._parts = dict(by_part or {})
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def classify(
        self,
        text: str,
        ctx: RequestContext,
        candidates: Sequence[IntentView],
        *,
        entity_types: Mapping[str, EntityTypeView] | None = None,
        capabilities: Mapping[str, CapabilityView] | None = None,
        **kwargs: Any,
    ) -> IntentResult:
        self.calls.append((text, dict(kwargs)))
        if kwargs.get("allow_parts", True):
            return self._message
        return self._parts.get(text, intent_result())

    def part_calls(self) -> list[tuple[str, dict[str, Any]]]:
        """The calls that classified a part (`allow_parts=False`), in the order they were made."""
        return [(text, kw) for text, kw in self.calls if kw.get("allow_parts", True) is False]


class ScriptedGuard:
    """A `TextGuard` double: the verdict scripted for a text, else `allow`. Every text it saw is kept."""

    def __init__(self, verdicts: Mapping[str, GuardVerdict] | None = None) -> None:
        self._verdicts = dict(verdicts or {})
        self.seen: list[str] = []

    def check(self, text: str, ctx: RequestContext) -> GuardVerdict:
        self.seen.append(text)
        return self._verdicts.get(text, "allow")


@dataclass
class CompoundRouter:
    router: RoutingService
    classifier: ScriptedClassifier
    resolver: FakeEntityResolver
    recorder: MemoryDecisionRecorder
    guard: ScriptedGuard
    snapshot: RegistrySnapshot
    contexts: list[RequestContext] = field(default_factory=list)

    async def route(
        self,
        message: str,
        *,
        window: ConversationContext | None = None,
        tenant_settings: TenantSettings | None = None,
        user: str = "alice",
    ) -> Routed:
        ctx = make_ctx(user, origin="text", tenant_settings=tenant_settings)
        self.contexts.append(ctx)
        body = RequestBody.model_validate({"input": {"text": message}})
        return await self.router.route(
            ctx, body, message=message, window=window or ConversationContext.empty()
        )


def compound_router(
    settings: Settings,
    classifier: ScriptedClassifier,
    *,
    pack: Path = TESTING_PACK,
    resolver: FakeEntityResolver | None = None,
    guard: ScriptedGuard | None = None,
    max_parts: int = 3,
    withhold: Sequence[str] = (),
) -> CompoundRouter:
    """The router over `pack`, enabled for `acme`, whose default role bindings are granted — except the
    permissions in `withhold`."""
    clock = FixedClock()
    pack_id = pack.name
    snapshot = registry_with(pack, enabled={"acme": [pack_id]})
    permissions = GrantedPermissions()
    for binding in snapshot.catalogue.default_bindings(pack_id):
        if binding.permission in withhold:
            continue
        held = permissions.grants.get(("acme", binding.principal), frozenset())
        permissions.grant("acme", binding.principal, {*held, binding.permission})
    policy, _, recorder = static_policy(settings, clock, permissions)
    cache = RegistryCache(StaticSource(snapshot), clock)
    resolver = resolver or FakeEntityResolver()
    guard = guard or ScriptedGuard()
    router = RoutingService(
        cache,
        policy,
        ClassifierUnderstanding(classifier, cache),
        resolver,
        clock,
        guard=guard,
        max_parts=max_parts,
    )
    return CompoundRouter(router, classifier, resolver, recorder, guard, snapshot)
