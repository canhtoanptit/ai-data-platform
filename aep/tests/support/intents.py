"""Intents, entity types and a classifier around them, built in a line each (WP-2.3).

The classifier reads the registry's views, so these build views directly: no pack on disk, no database. The
weather intent and its place gazetteer are the sample pack's, written out, because most tests want a case the
design document already uses.
"""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from aep.common.types import RequestContext, TenantSettings
from aep.intent.composite import CompositeClassifier
from aep.intent.examples import ExampleIndexes
from aep.intent.model_classifier import ModelClassifier
from aep.models.embedding_index import VectorCache
from aep.models.fake import NO_INTENT_REPLY, FakeModelGateway, is_intent_prompt
from aep.registry.views import CapabilityView, EntityTypeView, IntentEntityView, IntentView
from tests.support.context import make_ctx
from tests.support.determinism import FixedClock
from tests.support.registry import registry_with

SAMPLE_PACK = Path(__file__).resolve().parents[3] / "domain_packs" / "sample_pack"

LOCATION_MENTION = r"\b(?:in|at|over)\s+(?P<value>[\w\s]{2,40}?)(?:\s+(?:today|now)|[?.!]|$)"
LOCATIONS = {
    "hanoi": ["Hanoi", "Ha Noi", "HN"],
    "danang": ["Da Nang", "Danang"],
    "hcmc": ["Ho Chi Minh City", "Saigon", "HCMC"],
}


def entity(name: str, type_id: str, *, required: bool = False, many: bool = False) -> IntentEntityView:
    return IntentEntityView(name=name, type=type_id, required=required, many=many)


def intent(
    intent_id: str,
    *,
    title: str | None = None,
    description: str = "",
    examples: Sequence[str] = (),
    negative: Sequence[str] = (),
    patterns: Sequence[str] = (),
    exclude: Sequence[str] = (),
    entities: Sequence[IntentEntityView] = (),
    not_for: str | None = None,
    strategy: str = "single",
    capabilities: Sequence[str] = ("sample.read",),
) -> IntentView:
    return IntentView(
        intent_id=intent_id,
        version="1.0.0",
        pack_id="t",
        release_id="rel",
        status="active",
        title=title or intent_id,
        description=description or f"The user asks for {intent_id}.",
        strategy=strategy,
        capabilities=list(capabilities),
        examples=list(examples),
        negative_examples=list(negative),
        patterns=list(patterns),
        exclude_patterns=list(exclude),
        entities=list(entities),
        not_for=not_for,
    )


def entity_type(
    type_id: str,
    extractor: str,
    *,
    values: Mapping[str, Sequence[str]] | None = None,
    pattern: str | None = None,
    normalize: str | None = None,
    mentions: Sequence[str] = (),
    label: str | None = None,
    lookup: str | None = None,
) -> EntityTypeView:
    return EntityTypeView(
        entity_type_id=type_id,
        version="1.0.0",
        pack_id="t",
        release_id="rel",
        status="active",
        extractor=extractor,
        values={k: list(v) for k, v in (values or {}).items()},
        pattern=pattern,
        normalize=normalize,
        mention_patterns=list(mentions),
        label={"en": label or type_id},
        lookup_capability=lookup,
    )


def capability(
    capability_id: str, *, execution_type: str = "retrieval", side_effect: bool = False
) -> CapabilityView:
    return CapabilityView(
        capability_id=capability_id,
        version="1.0.0",
        pack_id="t",
        release_id="rel",
        status="active",
        title=capability_id,
        description="",
        domain="t",
        execution_type=execution_type,
        routable=True,
        permission="t.read",
        risk_tier="R1" if side_effect else "R0",
        side_effect=side_effect,
        classification="internal",
        contract_hash="0" * 64,
    )


def location_type(*, mentions: Sequence[str] = (LOCATION_MENTION,)) -> EntityTypeView:
    return entity_type("sample.location", "gazetteer", values=LOCATIONS, mentions=mentions, label="location")


def weather_intent(**overrides: Any) -> IntentView:
    fields: dict[str, Any] = {
        "title": "Current weather",
        "description": "The user asks for present weather at a place.",
        "not_for": "Climate statistics, historical averages or seasonal advice.",
        "examples": [
            "What is the weather in Hanoi today?",
            "What's it like outside in Hanoi?",
            "Is it raining in Da Nang right now?",
            "How hot is it in Saigon?",
            "Is Da Nang hot today?",
            "current temperature hanoi",
            "Will it rain in Saigon this afternoon?",
            "Do I need an umbrella in Hanoi today?",
        ],
        "negative": ["What is the average rainfall in Hanoi in July?"],
        "patterns": [r"\b(weather|forecast|temperature)\b"],
        "entities": [
            entity("location", "sample.location", required=True),
            entity("date_expression", "platform.date_expression"),
        ],
        "capabilities": ["weather.current.read"],
    }
    fields.update(overrides)
    return intent("weather.current_conditions", **fields)


def expense_intent() -> IntentView:
    return intent(
        "expense.deadline",
        title="Expense deadline",
        description="The user asks when expense claims are due.",
        examples=["When is the expense claim deadline?", "What is the deadline for submitting expenses?"],
        patterns=[r"\bexpense"],
    )


def sample_pack_views(tenant: str = "acme") -> tuple[list[IntentView], dict[str, EntityTypeView]]:
    """The sample pack's intents and entity types, read the way the runtime reads them: installed items
    through a registry snapshot."""
    snapshot = registry_with(SAMPLE_PACK, enabled={tenant: ["sample_pack"]})
    return snapshot.intents_for(tenant), {t.entity_type_id: t for t in snapshot.entity_types_for(tenant)}


class Harness:
    """A `CompositeClassifier` over a scripted gateway, with a vector cache of its own."""

    def __init__(
        self,
        gateway: FakeModelGateway | None = None,
        *,
        t_high: float = 0.80,
        t_low: float = 0.50,
        guard: Any = None,
        clock: FixedClock | None = None,
    ) -> None:
        self.clock = clock or FixedClock()
        self.gateway = gateway or FakeModelGateway([(is_intent_prompt, NO_INTENT_REPLY)])
        self.cache = VectorCache()
        self.indexes = ExampleIndexes(self.clock, self.cache)
        self.model = ModelClassifier(self.gateway, guard=guard)
        self.classifier = CompositeClassifier(
            self.gateway, self.indexes, self.model, t_high=t_high, t_low=t_low
        )

    def context(self, **settings: Any) -> RequestContext:
        routing = settings.pop("routing", None)
        tenant = TenantSettings.model_validate({"routing": routing} if routing else {})
        return make_ctx("alice", origin="text", tenant_settings=tenant).model_copy(
            update={"timezone": "Asia/Ho_Chi_Minh", "registry_revision": 1}
        )

    @property
    def chats(self) -> int:
        return len(self.gateway.requests)

    @property
    def embedded(self) -> int:
        return len(self.gateway.embeddings)


class SpyGateway(FakeModelGateway):
    """A fake gateway that can be made to fail, and notes which budget tracker each embedding was charged
    to."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fail_embeddings: Exception | None = None
        self.trackers: list[object] = []

    async def embed(self, texts: list[str], profile: str, ctx: Any, **kwargs: Any) -> list[list[float]]:
        from aep.common.budget import current_budget

        try:
            self.trackers.append(current_budget())
        except RuntimeError:  # no scope: a test that calls the index directly
            self.trackers.append(None)
        if self.fail_embeddings is not None:
            raise self.fail_embeddings
        return await super().embed(texts, profile, ctx, **kwargs)
