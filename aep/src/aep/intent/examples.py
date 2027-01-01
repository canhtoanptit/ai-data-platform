"""`ExampleIndex`: the intents' examples, searchable by meaning (05 §3.6).

All the work — embedding, the vector cache, the matrix, failure handling — is `EmbeddingIndex`'s and generic;
this adds what is about intents: which intent a neighbour belongs to, whether it is a positive or a negative
example, and the two readings of a result the composite needs ("unanimous" and "degraded", 05 §3.5).

One `ExampleIndex` per tenant and registry revision, built on the first request that needs it.
`ExampleIndexes`
keeps the two newest per tenant: the revision a request started under, and the one that replaced it.
"""

from collections import OrderedDict
from collections.abc import Sequence
from typing import Literal

from aep.common.clock import Clock
from aep.common.types import ContractModel
from aep.intent.thresholds import K_NEIGHBOURS, S_ACCEPT, S_SUPPORT
from aep.models.embedding_index import DEFAULT_CACHE, EmbeddingIndex, VectorCache
from aep.models.ports import ModelCallContext, ModelGateway
from aep.registry.views import IntentView

PROFILE = "embedding-default"
Polarity = Literal["positive", "negative"]
_KEEP_PER_TENANT = 2


class Neighbour(ContractModel):
    intent_id: str
    polarity: Polarity
    text: str
    score: float


class NearestResult(ContractModel):
    neighbours: list[Neighbour]  # the K_NEIGHBOURS nearest examples, best first

    @property
    def intents(self) -> list[str]:
        """The distinct intents of the positive neighbours, in rank order."""
        seen: list[str] = []
        for n in self.neighbours:
            if n.polarity == "positive" and n.intent_id not in seen:
                seen.append(n.intent_id)
        return seen

    def _supporting(self) -> list[Neighbour]:
        return [n for n in self.neighbours[:3] if n.score >= S_SUPPORT]

    def unanimous(self) -> str | None:
        """The intent a similarity-only acceptance may name, or None: the nearest example is at least
        `S_ACCEPT`; every one of the three nearest with similarity at least `S_SUPPORT` is a positive example
        of one intent; and no negative example of that intent is among the three."""
        top = self.neighbours[:1]
        if not top or top[0].score < S_ACCEPT or top[0].polarity != "positive":
            return None
        intent_id = top[0].intent_id
        if any(n.polarity != "positive" or n.intent_id != intent_id for n in self._supporting()):
            return None
        if any(n.polarity == "negative" and n.intent_id == intent_id for n in self.neighbours[:3]):
            return None
        return intent_id

    def degraded_intent(self) -> str | None:
        """What the examples alone say when the classifier model is unavailable: the intent that all of the
        three nearest examples at or above `S_SUPPORT` are positive examples of, if there is one."""
        support = self._supporting()
        if not support or any(n.polarity != "positive" for n in support):
            return None
        intents = {n.intent_id for n in support}
        return support[0].intent_id if len(intents) == 1 else None


class ExampleIndex:
    def __init__(
        self,
        intents: Sequence[IntentView],
        *,
        clock: Clock,
        cache: VectorCache | None = None,
        profile: str = PROFILE,
    ) -> None:
        # The key says which intent and which polarity; the position keeps two examples apart.
        self._owner: dict[str, tuple[str, Polarity]] = {}
        sides: tuple[Polarity, Polarity] = ("positive", "negative")
        items: list[tuple[str, str]] = []
        for intent in intents:
            for polarity, texts in zip(sides, (intent.examples, intent.negative_examples), strict=True):
                for text in texts:
                    key = f"{len(items)}"
                    self._owner[key] = (intent.intent_id, polarity)
                    items.append((key, text))
        shared = DEFAULT_CACHE if cache is None else cache
        self._index = EmbeddingIndex(profile, items, clock=clock, cache=shared)

    @property
    def size(self) -> int:
        return len(self._owner)

    async def build(self, gateway: ModelGateway) -> None:
        await self._index.build(gateway)

    async def nearest(
        self, text: str, gateway: ModelGateway, ctx: ModelCallContext, k: int = K_NEIGHBOURS
    ) -> NearestResult | None:
        """The nearest examples to `text`, or None when similarity is unavailable."""
        found = await self._index.nearest(text, k, gateway, ctx)
        if found is None:
            return None
        return NearestResult(
            neighbours=[
                Neighbour(
                    intent_id=self._owner[key][0], polarity=self._owner[key][1], text=example, score=score
                )
                for key, example, score in found
            ]
        )


class ExampleIndexes:
    """The indexes of the process: `for_revision` returns the one for (tenant, revision), making it if need
    be. Making is synchronous and cheap — nothing is embedded until a request needs a result — so two requests
    that arrive together get the same object, and its own lock makes them embed once."""

    def __init__(self, clock: Clock, cache: VectorCache | None = None) -> None:
        self._clock = clock
        self._cache = cache
        self._indexes: OrderedDict[tuple[str, int], ExampleIndex] = OrderedDict()

    def for_revision(self, tenant_id: str, revision: int, intents: Sequence[IntentView]) -> ExampleIndex:
        key = (tenant_id, revision)
        found = self._indexes.get(key)
        if found is not None:
            self._indexes.move_to_end(key)
            return found
        index = ExampleIndex(intents, clock=self._clock, cache=self._cache)
        self._indexes[key] = index
        mine = [k for k in self._indexes if k[0] == tenant_id]
        for stale in sorted(mine, key=lambda k: k[1])[:-_KEEP_PER_TENANT]:
            del self._indexes[stale]
        return index
