"""The `Understanding` port, implemented over the classifier cascade (05 §3, §4.4).

This is where the registry meets the classifier: it reads the snapshot being served, hands the classifier the
tenant's enabled intents, entity types and capabilities, and turns the conversation window into the last two
turns the model may read. The classification is counted (`aep_intent_classifications_total`) and
written to the
log as one line of identifiers, labels and counts — never the message, a span of it, or an entity value
(rule 15).
"""

from collections.abc import Mapping

import structlog

from aep.common.routing_types import IntentResult
from aep.common.types import RequestContext
from aep.intent.ports import HistoryTurn, IntentClassifier
from aep.intent.thresholds import DEFAULT_T_LOW, HISTORY_TURNS
from aep.memory.context_window import ConversationContext
from aep.observability import counters
from aep.registry.snapshot import RegistryCache, RegistrySnapshot
from aep.registry.views import CapabilityView, EntityTypeView, IntentView

_log = structlog.get_logger(__name__)

CLASSIFICATIONS_COUNTER = "aep_intent_classifications_total"


def _history(window: ConversationContext) -> list[HistoryTurn]:
    return [
        HistoryTurn(role=m.role, text=m.content, tainted=m.tainted) for m in window.messages[-HISTORY_TURNS:]
    ]


class ClassifierUnderstanding:
    def __init__(
        self, classifier: IntentClassifier, registry: RegistryCache, *, t_low: float = DEFAULT_T_LOW
    ) -> None:
        self._classifier = classifier
        self._registry = registry
        self._t_low = t_low

    async def understand(self, ctx: RequestContext, text: str, window: ConversationContext) -> IntentResult:
        served, intents, entity_types, capabilities = await self._served(ctx)
        result = await self._classifier.classify(
            text,
            served,
            intents,
            entity_types=entity_types,
            capabilities=capabilities,
            history=_history(window),
        )
        self._record(ctx, result)
        return result

    async def understand_part(self, ctx: RequestContext, text: str) -> IntentResult:
        """One part of a compound request (02 §8.1, §8.7), classified as a message of its own by the same
        cascade: `allow_parts=False` — no compound hint, parts the model returns dropped — and no conversation
        at all, not even an empty one (a part stands alone). Counted and logged as any classification."""
        served, intents, entity_types, capabilities = await self._served(ctx)
        result = await self._classifier.classify(
            text,
            served,
            intents,
            entity_types=entity_types,
            capabilities=capabilities,
            allow_parts=False,
        )
        self._record(ctx, result)
        return result

    async def _served(
        self, ctx: RequestContext
    ) -> tuple[RequestContext, list[IntentView], Mapping[str, EntityTypeView], Mapping[str, CapabilityView]]:
        snapshot: RegistrySnapshot = await self._registry.current()
        # The index and the compiled patterns are keyed by revision, so the revision named must be the one the
        # content below came from, not the one the request started under.
        served = ctx.model_copy(update={"registry_revision": snapshot.revision})
        entity_types: Mapping[str, EntityTypeView] = {
            t.entity_type_id: t for t in snapshot.entity_types_for(ctx.tenant_id)
        }
        capabilities: Mapping[str, CapabilityView] = {
            c.capability_id: c for c in snapshot.capabilities_for(ctx.tenant_id)
        }
        return served, snapshot.intents_for(ctx.tenant_id), entity_types, capabilities

    def _record(self, ctx: RequestContext, result: IntentResult) -> None:
        top = result.candidates[0] if result.candidates else None
        if result.fallback:
            outcome = "fallback"
        elif top is None or top.confidence < self._t_low:
            outcome = "unknown"
        else:
            outcome = "accepted"
        counters.inc(CLASSIFICATIONS_COUNTER, classifier=result.classifier, outcome=outcome)
        _log.info(
            "request.understood",
            request_id=ctx.request_id,
            tenant_id=ctx.tenant_id,
            classifier=result.classifier,
            outcome=outcome,
            intent_id=None if top is None else top.intent_id,
            confidence=None if top is None else round(top.confidence, 3),
            candidates=len(result.candidates),
            entities=sorted(result.entities),
            unresolved=sorted(result.unresolved_mentions),
            ambiguous=sorted(result.ambiguous_mentions),
            parts=len(result.parts),
            degraded=result.degraded,
            fallback=result.fallback,
            safety_flags=result.safety_flags,
            language=result.language,
        )
