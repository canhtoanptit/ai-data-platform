"""The classifier's port (02 §8.1).

`IntentResult` and its nested types live in `aep.common.routing_types` — they cross the `runtime` ports — and
are re-exported here, so the rest of the platform imports them from the module that owns the behaviour.
"""

from collections.abc import Mapping, Sequence
from typing import Protocol

from aep.common.routing_types import (
    EntityOption,
    EntityValue,
    IntentCandidate,
    IntentResult,
    RequestPart,
)
from aep.common.types import ContractModel, RequestContext
from aep.registry.views import CapabilityView, EntityTypeView, IntentView

__all__ = [
    "EntityOption",
    "EntityValue",
    "HistoryTurn",
    "IntentCandidate",
    "IntentClassifier",
    "IntentResult",
    "RequestPart",
]


class HistoryTurn(ContractModel):
    """One earlier turn of the conversation, as the model classifier may read it (05 §3.5, "follow-up
    handling"). The runtime builds these from its conversation window; this package may not import
    `aep.memory`, so the shape it needs is its own."""

    role: str  # 'user' or 'assistant'
    text: str
    tainted: bool = (
        False  # a model wrote it after reading a document (05 §2.3): shown marked, never as trusted
    )


class IntentClassifier(Protocol):
    """Classify a message among `candidates`, the tenant's enabled intents — a classifier cannot return an id
    outside that list. `entity_types` are the tenant's entity types by id; `capabilities` the tenant's enabled
    capabilities by id, which the fallback intent's usability check reads (05 §3.5). `history` is the
    last turns of the
    conversation; it is ignored, with the compound hint, when `allow_parts` is False (that is how one
    part of a
    compound request is classified, 02 §8.7)."""

    async def classify(
        self,
        text: str,
        ctx: RequestContext,
        candidates: Sequence[IntentView],
        *,
        entity_types: Mapping[str, EntityTypeView] | None = None,
        capabilities: Mapping[str, CapabilityView] | None = None,
        history: Sequence[HistoryTurn] = (),
        allow_parts: bool = True,
    ) -> IntentResult: ...
