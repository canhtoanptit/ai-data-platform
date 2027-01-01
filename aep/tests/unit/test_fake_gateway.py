"""`FakeModelGateway`: scripted, loud about what it was not told, and honest about repairs (WP-2.2)."""

from collections.abc import Callable

import pytest
from pydantic import BaseModel

from aep.common.errors import PlatformError
from aep.models.fake import FakeModelGateway, hash_embedding, overlap_rerank
from aep.models.ports import ChatMessage, ChatRequest, ChatResult
from tests.support.models import make_call_ctx

pytestmark = pytest.mark.unit


class Plan(BaseModel):
    goal: str


def request(user: str = "hello", system: str = "<!-- prompt: platform.planner@2 -->\nPlan.") -> ChatRequest:
    return ChatRequest(
        profile="fast-classifier",
        messages=[ChatMessage(role="system", content=system), ChatMessage(role="user", content=user)],
    )


def says(text: str) -> Callable[[ChatRequest], bool]:
    return lambda r: text in (r.messages[-1].content or "")


async def test_first_matching_entry_answers_and_requests_are_kept() -> None:
    gateway = FakeModelGateway([(says("sales"), "sales answer"), (lambda r: True, "anything")])
    assert (await gateway.chat(request("sales?"), make_call_ctx())).content == "sales answer"
    assert (await gateway.chat(request("other"), make_call_ctx())).content == "anything"
    assert [r.messages[-1].content for r in gateway.requests] == ["sales?", "other"]
    assert len(gateway.contexts) == 2


async def test_an_unmatched_request_names_the_prompt() -> None:
    gateway = FakeModelGateway([(says("sales"), "x")])
    with pytest.raises(AssertionError, match=r"platform\.planner"):
        await gateway.chat(request("weather"), make_call_ctx())
    with pytest.raises(AssertionError, match=r"platform\.from_ctx"):
        await gateway.chat(
            request("weather", system="no header"), make_call_ctx(prompt_id="platform.from_ctx")
        )


async def test_responses_may_be_text_json_models_results_or_failures() -> None:
    result = ChatResult(content="whole", finish_reason="length", provider_model="m")
    gateway = FakeModelGateway(
        [
            (says("text"), "plain"),
            (says("json"), {"goal": "g"}),
            (says("model"), Plan(goal="m")),
            (says("result"), result),
            (says("fail"), PlatformError("model.unavailable")),
        ]
    )
    ctx = make_call_ctx()
    assert (await gateway.chat(request("text"), ctx)).content == "plain"
    assert (await gateway.chat(request("json"), ctx)).content == '{"goal": "g"}'
    assert (await gateway.chat(request("model"), ctx)).content == '{"goal":"m"}'
    assert await gateway.chat(request("result"), ctx) is result
    with pytest.raises(PlatformError, match=r"model\.unavailable"):
        await gateway.chat(request("fail"), ctx)


async def test_structured_validates_and_repairs_once() -> None:
    gateway = FakeModelGateway(
        [
            (
                lambda r: r.messages[-1].role == "user" and "did not match" in (r.messages[-1].content or ""),
                '{"goal": "fixed"}',
            ),
            (lambda r: True, '{"wrong": 1}'),
        ]
    )
    assert await gateway.structured(request(), Plan, make_call_ctx()) == Plan(goal="fixed")
    assert len(gateway.requests) == 2
    assert gateway.requests[0].response_schema is not None
    assert (
        gateway.requests[1].messages[-1].content.startswith("Your previous reply did not match the schema: ")
    )


async def test_structured_fails_after_one_repair() -> None:
    gateway = FakeModelGateway([(lambda r: True, "no json")])
    with pytest.raises(PlatformError) as caught:
        await gateway.structured(request(), Plan, make_call_ctx())
    assert caught.value.code == "model.output_invalid"
    assert len(gateway.requests) == 2


async def test_embed_and_rerank_are_the_deterministic_functions() -> None:
    gateway = FakeModelGateway(dimension=16)
    ctx = make_call_ctx("embed")
    vectors = await gateway.embed(
        ["weather", "cafe"], "embedding-default", ctx, input_type="query", data_classification="internal"
    )
    assert vectors == [hash_embedding("weather", 16), hash_embedding("Café", 16)]
    assert gateway.embeddings == [(["weather", "cafe"], "embedding-default", "query")]
    scores = await gateway.rerank(
        "weather hanoi", ["hanoi", "paris"], "reranker-default", ctx, data_classification="internal"
    )
    assert scores == overlap_rerank("weather hanoi", ["hanoi", "paris"]) == [0.5, 0.0]
