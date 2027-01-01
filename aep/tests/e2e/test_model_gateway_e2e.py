"""The model gateway through the running LiteLLM proxy to the mock model server (WP-2.2, 05 §12.4).

Needs `make stack-up && make aep-up`; a test whose service is unreachable skips and says so, as in the other
end-to-end tests. The platform side is the real one: `LiteLLMGateway` with the profiles the seed wrote to
`aep_test` and the real `UsageRecorder`; only the calls leave the process. No provider is involved.
"""

import json
import os
import socket
from collections.abc import AsyncIterator

import pytest

from aep.common.budget import budget_scope
from aep.common.errors import PlatformError
from aep.common.types import ExecutionBudget
from aep.models.fake import hash_embedding, overlap_rerank
from aep.models.litellm_gateway import LiteLLMGateway
from aep.models.ports import ChatMessage, ChatRequest
from aep.models.profiles import DatabaseProfileLoader, ProfileRepository
from aep.models.usage import UsageRecorder
from aep.storage.engine import Engines
from tests.support.db import admin_conn
from tests.support.determinism import FixedClock
from tests.support.models import StaticPolicy, make_call_ctx

pytestmark = pytest.mark.e2e

LITELLM_PORT = int(os.environ.get("LITELLM_PORT", "4001"))
LITELLM_MASTER_KEY = os.environ.get("LITELLM_MASTER_KEY", "sk-aep-dev-master")
CLASSIFY = "<!-- prompt: platform.intent.classify@2 -->\nClassify the message."


def require_litellm() -> None:
    try:
        socket.create_connection(("localhost", LITELLM_PORT), timeout=1).close()
    except OSError:
        pytest.skip(f"litellm unreachable on localhost:{LITELLM_PORT} — run `make stack-up && make aep-up`")


@pytest.fixture
async def gateway(engines: Engines) -> AsyncIterator[LiteLLMGateway]:
    require_litellm()
    clock = FixedClock()
    built = LiteLLMGateway(
        base_url=f"http://localhost:{LITELLM_PORT}/v1",
        api_key=LITELLM_MASTER_KEY,
        profiles=ProfileRepository(DatabaseProfileLoader(engines), clock),
        tenant_policy=StaticPolicy(),
        usage=UsageRecorder(engines),
        clock=clock,
    )
    yield built
    await built.aclose()


def classify(profile: str, text: str = "hello there") -> ChatRequest:
    return ChatRequest(
        profile=profile,
        messages=[ChatMessage(role="system", content=CLASSIFY), ChatMessage(role="user", content=text)],
    )


async def recorded(profile: str) -> list[tuple[str, str | None, str, int | None]]:
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select status, provider_model, purpose, input_tokens from runtime.model_calls"
            " where profile = %s order by created_at",
            [profile],
        )
        return [
            (str(r[0]), None if r[1] is None else str(r[1]), str(r[2]), r[3]) for r in await cursor.fetchall()
        ]


async def test_chat_through_litellm_to_mock(gateway: LiteLLMGateway) -> None:
    async with budget_scope(ExecutionBudget()) as budget:
        result = await gateway.chat(classify("general-reasoning"), make_call_ctx("intent"))
    # With no fixture, the classifier prompt gets "no intent" (05 §12.4).
    assert json.loads(result.content or "")["intents"] == []
    # LiteLLM reports the group in the body; the gateway reports the model that served it.
    assert result.provider_model == "mock-general"
    assert result.usage.input_tokens > 0 and result.usage.output_tokens > 0
    assert budget.model_calls == 1 and budget.input_tokens == result.usage.input_tokens
    assert await recorded("general-reasoning") == [
        ("ok", "mock-general", "intent", result.usage.input_tokens)
    ]


async def test_unmatched_prompt_through_litellm_is_unavailable_not_empty(gateway: LiteLLMGateway) -> None:
    request = ChatRequest(
        profile="fast-classifier",
        messages=[
            ChatMessage(role="system", content="<!-- prompt: platform.no_such_prompt@1 -->\nx"),
            ChatMessage(role="user", content="hello"),
        ],
    )
    async with budget_scope(ExecutionBudget()):
        with pytest.raises(PlatformError) as caught:
            await gateway.chat(request, make_call_ctx("respond"))
    assert caught.value.code == "model.unavailable"  # the mock's loud 422, never an empty answer
    assert [row[0] for row in await recorded("fast-classifier")] == ["error"]


async def test_embeddings_through_litellm(gateway: LiteLLMGateway) -> None:
    texts = ["weather in Hanoi", "Café"]
    async with budget_scope(ExecutionBudget()):
        vectors = await gateway.embed(
            texts, "embedding-default", make_call_ctx("embed"), data_classification="internal"
        )
    assert [len(v) for v in vectors] == [1024, 1024]
    for vector, text in zip(vectors, texts, strict=True):
        assert vector == pytest.approx(hash_embedding(text, 1024), abs=1e-6)
    (row,) = await recorded("embedding-default")
    assert row[:3] == ("ok", "mock-embed", "embed") and (row[3] or 0) > 0


async def test_rerank_through_litellm(gateway: LiteLLMGateway) -> None:
    documents = ["hanoi", "nothing at all", "weather in hanoi"]
    async with budget_scope(ExecutionBudget()):
        scores = await gateway.rerank(
            "weather hanoi",
            documents,
            "reranker-default",
            make_call_ctx("rerank"),
            data_classification="internal",
        )
    assert scores == pytest.approx(overlap_rerank("weather hanoi", documents))
    (row,) = await recorded("reranker-default")
    # LiteLLM names no model for a rerank, so none is recorded (it does for chat and embeddings).
    assert row[0] == "ok" and row[1] is None


async def test_judge_default_through_litellm_to_mock(gateway: LiteLLMGateway) -> None:
    async with budget_scope(ExecutionBudget()):
        result = await gateway.chat(classify("judge-default"), make_call_ctx("eval"))
    assert result.provider_model == "mock-judge"
    rows = await recorded("judge-default")
    assert [(status, model, purpose) for status, model, purpose, _ in rows] == [("ok", "mock-judge", "eval")]


async def test_configured_models_lists_the_six_groups_with_their_mock_models(gateway: LiteLLMGateway) -> None:
    assert await gateway.configured_models() == {
        "embedding-default": "mock-embed",
        "fast-classifier": "mock-fast",
        "general-reasoning": "mock-general",
        "high-accuracy-planner": "mock-planner",
        "judge-default": "mock-judge",
        "reranker-default": "mock-rerank",
    }


async def test_a_profile_with_no_model_group_is_unavailable_through_litellm(gateway: LiteLLMGateway) -> None:
    # `vision-document-understanding` is seeded and has no group in the mock configuration (400).
    async with budget_scope(ExecutionBudget()):
        with pytest.raises(PlatformError) as caught:
            await gateway.chat(classify("vision-document-understanding"), make_call_ctx("respond"))
    assert caught.value.code == "model.unavailable"
    assert "Invalid model name" not in caught.value.message
    assert [row[0] for row in await recorded("vision-document-understanding")] == ["error"]
