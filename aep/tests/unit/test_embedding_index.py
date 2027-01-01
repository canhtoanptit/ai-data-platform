"""`EmbeddingIndex` (05 §3.6): generic nearest neighbours over (key, text) pairs."""

import pytest

from aep.common.errors import PlatformError
from aep.models.embedding_index import BATCH_SIZE, EmbeddingIndex, VectorCache
from aep.models.fake import FakeModelGateway
from tests.support.determinism import FixedClock
from tests.support.models import make_call_ctx

pytestmark = pytest.mark.unit

ITEMS = [
    ("a", "what is the weather in hanoi today"),
    ("b", "when is the expense claim deadline"),
    ("c", "where is the hanoi office"),
]


def index(items: list[tuple[str, str]] = ITEMS) -> tuple[EmbeddingIndex, FakeModelGateway, FixedClock]:
    clock = FixedClock()
    return (
        EmbeddingIndex("embedding-default", items, clock=clock, cache=VectorCache()),
        FakeModelGateway(),
        clock,
    )


async def test_nearest_ranks_shared_words_first() -> None:
    idx, gateway, _ = index()
    found = await idx.nearest("weather hanoi", 3, gateway, make_call_ctx("intent"))
    assert found is not None
    assert found[0][0] == "a"
    scores = [score for _, _, score in found]
    assert scores == sorted(scores, reverse=True) and all(-1.0 <= s <= 1.0001 for s in scores)


async def test_keys_and_texts_round_trip() -> None:
    idx, gateway, _ = index()
    found = await idx.nearest("expense deadline", 3, gateway, make_call_ctx("intent"))
    assert found is not None
    assert {(key, text) for key, text, _ in found} == set(ITEMS)
    assert found[0][:2] == ("b", "when is the expense claim deadline")


async def test_empty_index_returns_empty_list() -> None:
    idx, gateway, _ = index([])
    assert await idx.nearest("anything", 5, gateway, make_call_ctx("intent")) == []
    assert gateway.embeddings == []  # nothing to search: nothing is embedded either


async def test_k_limits_the_answer() -> None:
    idx, gateway, _ = index()
    found = await idx.nearest("hanoi", 2, gateway, make_call_ctx("intent"))
    assert found is not None and len(found) == 2


async def test_the_query_is_embedded_as_a_query_with_the_callers_context() -> None:
    idx, gateway, _ = index()
    ctx = make_call_ctx("intent")
    await idx.nearest("hanoi", 1, gateway, ctx)
    *_, (texts, _, input_type) = gateway.embeddings
    assert texts == ["hanoi"] and input_type == "query"
    assert gateway.contexts[-1] == ctx


async def test_texts_are_embedded_in_batches_of_96() -> None:
    items = [(str(n), f"example number {n} about topic {n % 7}") for n in range(200)]
    idx, gateway, _ = index(items)
    await idx.build(gateway)
    assert [len(texts) for texts, _, _ in gateway.embeddings] == [
        BATCH_SIZE,
        BATCH_SIZE,
        200 - 2 * BATCH_SIZE,
    ]


async def test_a_repeated_text_is_embedded_once() -> None:
    idx, gateway, _ = index([("a", "same words"), ("b", "same words"), ("c", "other words")])
    await idx.build(gateway)
    assert sum(len(texts) for texts, _, _ in gateway.embeddings) == 2


async def test_a_failure_is_none_and_not_retried_for_a_minute() -> None:
    from tests.support.intents import SpyGateway

    clock = FixedClock()
    gateway = SpyGateway()
    idx = EmbeddingIndex("embedding-default", ITEMS, clock=clock, cache=VectorCache())
    gateway.fail_embeddings = PlatformError("model.unavailable")
    assert await idx.nearest("hanoi", 1, gateway, make_call_ctx("intent")) is None
    calls = len(gateway.trackers)
    clock.advance(seconds=59)
    assert await idx.nearest("hanoi", 1, gateway, make_call_ctx("intent")) is None
    assert len(gateway.trackers) == calls  # not even asked
    clock.advance(seconds=2)
    gateway.fail_embeddings = None
    found = await idx.nearest("hanoi", 1, gateway, make_call_ctx("intent"))
    assert found is not None and len(found) == 1


async def test_a_wrong_sized_answer_is_a_failure_not_a_crash() -> None:
    class Short(FakeModelGateway):
        async def embed(self, texts: list[str], *args: object, **kwargs: object) -> list[list[float]]:
            return []

    idx = EmbeddingIndex("embedding-default", ITEMS, clock=FixedClock(), cache=VectorCache())
    assert await idx.nearest("hanoi", 1, Short(), make_call_ctx("intent")) is None


async def test_the_cache_is_bounded() -> None:
    cache = VectorCache(limit=3)
    import numpy as np

    for n in range(5):
        cache.put(f"k{n}", np.zeros(2, dtype=np.float32))
    assert len(cache) == 3 and cache.get("k0") is None and cache.get("k4") is not None
