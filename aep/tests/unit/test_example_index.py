"""`ExampleIndex` (05 §3.6): intent ids and polarity over an `EmbeddingIndex`, with the readings the
composite needs."""

import asyncio

import pytest

from aep.common.budget import BudgetTracker, budget_scope
from aep.common.errors import PlatformError
from aep.common.types import ExecutionBudget
from aep.intent.examples import ExampleIndex, ExampleIndexes, NearestResult, Neighbour
from aep.models.embedding_index import VectorCache
from aep.models.fake import FakeModelGateway
from tests.support.determinism import FixedClock
from tests.support.intents import SpyGateway, expense_intent, intent, weather_intent
from tests.support.models import make_call_ctx

pytestmark = pytest.mark.unit

INTENTS = [weather_intent(), expense_intent()]


def build(intents=INTENTS, cache: VectorCache | None = None, clock: FixedClock | None = None) -> ExampleIndex:  # type: ignore[no-untyped-def]
    return ExampleIndex(
        intents,
        clock=clock or FixedClock(),
        cache=VectorCache() if cache is None else cache,
    )


async def test_nearest_returns_same_intent_for_paraphrase() -> None:
    result = await build().nearest(
        "what is the weather in Hanoi tomorrow", FakeModelGateway(), make_call_ctx("intent")
    )
    assert result is not None
    top = result.neighbours[0]
    assert top.intent_id == "weather.current_conditions" and top.polarity == "positive"
    assert result.intents[0] == "weather.current_conditions"
    assert 0.0 < top.score <= 1.0001


async def test_other_wording_finds_the_other_intent() -> None:
    result = await build().nearest(
        "when is the expense claim deadline", FakeModelGateway(), make_call_ctx("intent")
    )
    assert result is not None and result.intents[0] == "expense.deadline"


async def test_negative_examples_are_indexed_with_polarity() -> None:
    result = await build().nearest(
        "What is the average rainfall in Hanoi in July?", FakeModelGateway(), make_call_ctx("intent")
    )
    assert result is not None
    assert (result.neighbours[0].intent_id, result.neighbours[0].polarity) == (
        "weather.current_conditions",
        "negative",
    )
    assert result.neighbours[0].score > 0.99
    # A negative example is not evidence for its intent.
    assert result.intents[0] == "weather.current_conditions"  # some positive neighbour is, but ranked after
    assert result.neighbours[0].text not in [n.text for n in result.neighbours if n.polarity == "positive"]


async def test_at_most_k_neighbours() -> None:
    result = await build().nearest("weather hanoi", FakeModelGateway(), make_call_ctx("intent"))
    assert result is not None and len(result.neighbours) == 8


async def test_vectors_cached_across_revisions() -> None:
    cache = VectorCache()
    gateway = FakeModelGateway()
    first = build(cache=cache)
    await first.build(gateway)
    embedded_first = sum(len(t) for t, _, _ in gateway.embeddings)
    more = [
        weather_intent(),
        expense_intent(),
        intent("hr.leave", examples=["How many leave days do I have?"]),
    ]
    gateway.embeddings.clear()
    await build(more, cache=cache).build(gateway)
    assert embedded_first == 8 + 1 + 2  # eight weather examples, one negative, two expense
    assert [t for texts, _, _ in gateway.embeddings for t in texts] == ["How many leave days do I have?"]


async def test_build_uses_system_context_not_request_budget() -> None:
    gateway = SpyGateway()
    request = BudgetTracker(ExecutionBudget(max_model_calls=2))
    async with budget_scope(request):
        await build().build(gateway)
        from aep.common.budget import current_budget

        assert current_budget() is request  # the request's tracker is back, untouched
    (tracker,) = {id(t) for t in gateway.trackers}
    assert tracker != id(request)
    ctx = gateway.contexts[0]
    assert (ctx.tenant_id, ctx.purpose, ctx.request_id) == ("_platform", "embed", None)
    assert request.model_calls == 0


async def test_the_query_is_charged_to_the_request() -> None:
    gateway = SpyGateway()
    request = BudgetTracker(ExecutionBudget())
    ctx = make_call_ctx("intent")
    async with budget_scope(request):
        await build().nearest("weather", gateway, ctx)
    assert gateway.trackers[-1] is request
    assert gateway.contexts[-1] == ctx


async def test_unavailable_gateway_returns_none_and_retries_later() -> None:
    clock = FixedClock()
    gateway = SpyGateway()
    index = build(clock=clock)
    gateway.fail_embeddings = PlatformError("model.unavailable")
    assert await index.nearest("weather", gateway, make_call_ctx("intent")) is None
    gateway.fail_embeddings = None
    assert await index.nearest("weather", gateway, make_call_ctx("intent")) is None  # inside the minute
    clock.advance(seconds=61)
    assert await index.nearest("weather", gateway, make_call_ctx("intent")) is not None


async def test_a_requests_own_budget_running_out_is_not_swallowed() -> None:
    gateway = SpyGateway()
    gateway.fail_embeddings = PlatformError("budget.exhausted")
    with pytest.raises(PlatformError):
        await build().nearest("weather", gateway, make_call_ctx("intent"))


async def test_concurrent_first_requests_embed_once() -> None:
    gateway = FakeModelGateway()
    index = build()
    results = await asyncio.gather(
        *(index.nearest(f"weather in hanoi {n}", gateway, make_call_ctx("intent")) for n in range(6))
    )
    assert all(r is not None for r in results)
    documents = [texts for texts, _, kind in gateway.embeddings if kind == "document"]
    assert len(documents) == 1 and len(documents[0]) == 11
    assert len([1 for _, _, kind in gateway.embeddings if kind == "query"]) == 6


async def test_a_tenant_keeps_its_two_newest_indexes() -> None:
    indexes = ExampleIndexes(FixedClock(), VectorCache())
    one = indexes.for_revision("acme", 1, INTENTS)
    assert indexes.for_revision("acme", 1, INTENTS) is one
    indexes.for_revision("acme", 2, INTENTS)
    indexes.for_revision("acme", 3, INTENTS)
    assert indexes.for_revision("acme", 1, INTENTS) is not one  # dropped, made again
    other = indexes.for_revision("globex", 1, INTENTS)
    assert indexes.for_revision("globex", 1, INTENTS) is other


def near(*pairs: tuple[str, str, float]) -> NearestResult:
    return NearestResult(
        neighbours=[Neighbour(intent_id=i, polarity=p, text="x", score=s) for i, p, s in pairs]  # type: ignore[arg-type]
    )


class TestReadings:
    def test_unanimous_needs_the_nearest_at_accept_level(self) -> None:
        assert (
            near(("a", "positive", 0.95), ("a", "positive", 0.80), ("a", "positive", 0.60)).unanimous() == "a"
        )
        assert near(("a", "positive", 0.90), ("a", "positive", 0.80)).unanimous() is None  # below S_ACCEPT

    def test_unanimous_fails_when_a_supporting_neighbour_is_another_intent(self) -> None:
        assert near(("a", "positive", 0.95), ("b", "positive", 0.80)).unanimous() is None

    def test_a_weak_neighbour_of_another_intent_does_not_count(self) -> None:
        assert near(("a", "positive", 0.95), ("b", "positive", 0.40)).unanimous() == "a"

    def test_a_negative_neighbour_of_that_intent_blocks_it(self) -> None:
        assert near(("a", "positive", 0.95), ("a", "negative", 0.30)).unanimous() is None
        assert near(("a", "positive", 0.95), ("a", "negative", 0.80)).unanimous() is None

    def test_a_negative_nearest_is_never_accepted(self) -> None:
        assert near(("a", "negative", 0.99), ("a", "positive", 0.9)).unanimous() is None

    def test_degraded_needs_no_accept_level(self) -> None:
        assert near(("a", "positive", 0.80), ("a", "positive", 0.76)).degraded_intent() == "a"
        assert near(("a", "positive", 0.80), ("b", "positive", 0.76)).degraded_intent() is None
        assert near(("a", "positive", 0.70)).degraded_intent() is None
        assert near(("a", "positive", 0.80), ("a", "negative", 0.76)).degraded_intent() is None
