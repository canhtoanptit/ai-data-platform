"""`LiteLLMGateway` against a stand-in for the LiteLLM proxy (WP-2.2, 02 §15, 05 §12.1). No network."""

import inspect
import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any

import httpx
import pytest
import respx
from pydantic import BaseModel

from aep.common.budget import BudgetTracker, budget_scope
from aep.common.errors import PlatformError
from aep.common.types import ExecutionBudget
from aep.models.ports import ChatMessage, ChatRequest, FunctionSpec
from aep.models.profiles import TenantModelPolicy
from tests.support.determinism import FixedClock
from tests.support.models import (
    GATEWAY_URL,
    ListRecorder,
    StaticPolicy,
    completion,
    make_call_ctx,
    make_gateway,
    make_profile,
)

pytestmark = pytest.mark.unit

CHAT = f"{GATEWAY_URL}/chat/completions"
EMBEDDINGS = f"{GATEWAY_URL}/embeddings"
RERANK = f"{GATEWAY_URL}/rerank"


@pytest.fixture
def proxy() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as router:
        yield router


@asynccontextmanager
async def in_request(budget: ExecutionBudget | None = None) -> AsyncIterator[BudgetTracker]:
    async with budget_scope(budget or ExecutionBudget()) as tracker:
        yield tracker


def ask(profile: str = "fast-classifier", **overrides: Any) -> ChatRequest:
    values: dict[str, Any] = {
        "profile": profile,
        "messages": [
            ChatMessage(role="system", content="<!-- prompt: platform.test@1 -->\nBe brief."),
            ChatMessage(role="user", content="hello"),
        ],
    }
    return ChatRequest.model_validate(values | overrides)


def sent(route: respx.Route, call: int = 0) -> dict[str, Any]:
    body = json.loads(route.calls[call].request.content)
    assert isinstance(body, dict)
    return body


class Answer(BaseModel):
    city: str
    days: int


# --- what is sent ---


async def test_sends_profile_as_model(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway(make_profile("fast-classifier", gateway_model="fast-group"))
    route = proxy.post(CHAT).respond(200, json=completion("hi"))
    async with in_request():
        result = await gateway.chat(ask(), make_call_ctx())
    assert sent(route)["model"] == "fast-group"  # the gateway's model group, never a provider model
    assert route.calls[0].request.headers["authorization"] == "Bearer sk-test-gateway"
    assert result.content == "hi"
    assert result.provider_model == "mock-fast"
    assert (result.usage.input_tokens, result.usage.output_tokens) == (11, 3)


async def test_sends_attribution_headers_and_user(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway()
    route = proxy.post(CHAT).respond(200, json=completion())
    ctx = make_call_ctx("plan", capability_id="weather.forecast", workflow_id="wf_1")
    async with in_request():
        await gateway.chat(ask(), ctx)
    request = route.calls[0].request
    assert sent(route)["user"] == "0123456789abcdef"
    assert request.headers["x-litellm-tags"] == "tenant:acme,purpose:plan,capability:weather.forecast"
    assert request.headers["x-litellm-trace-id"] == "req_00000000000000000000000001"
    assert json.loads(request.headers["x-litellm-spend-logs-metadata"]) == {
        "request_id": "req_00000000000000000000000001",
        "tenant_id": "acme",
        "workflow_id": "wf_1",
    }


async def test_sends_tools_and_returns_the_models_tool_calls(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway()
    call = {"id": "call_1", "type": "function", "function": {"name": "lookup", "arguments": '{"q": "x"}'}}
    route = proxy.post(CHAT).respond(
        200, json=completion(None, tool_calls=[call], finish_reason="tool_calls")
    )
    request = ask(tools=[FunctionSpec(name="lookup", parameters={"type": "object"})], tool_choice="lookup")
    async with in_request():
        result = await gateway.chat(request, make_call_ctx())
    body = sent(route)
    assert body["tools"][0]["function"]["name"] == "lookup"
    assert body["tool_choice"] == {"type": "function", "function": {"name": "lookup"}}
    assert result.finish_reason == "tool_calls"
    assert [(c.id, c.name, c.arguments) for c in result.tool_calls] == [("call_1", "lookup", {"q": "x"})]


async def test_malformed_tool_arguments_are_marked(proxy: respx.MockRouter) -> None:
    """02 §15: arguments that are not one JSON object — not JSON, an array, a NaN or an infinity — give a call
    marked `malformed` with empty arguments; the reply is not refused, and the text is not kept."""
    recorder = ListRecorder()
    gateway, _, _ = make_gateway(recorder=recorder)
    written = ["{not json", '["hanoi"]', '{"q": NaN}', '{"q": -Infinity}', '{"q": 1e999}', "", '"x"']
    calls = [
        {"id": f"call_{n}", "type": "function", "function": {"name": "lookup", "arguments": text}}
        for n, text in enumerate(written)
    ]
    calls.append(
        {"id": "call_ok", "type": "function", "function": {"name": "lookup", "arguments": '{"q": 1.5}'}}
    )
    proxy.post(CHAT).respond(200, json=completion(None, tool_calls=calls, finish_reason="tool_calls"))
    async with in_request():
        result = await gateway.chat(ask(), make_call_ctx())
    assert [(c.arguments, c.malformed) for c in result.tool_calls] == [
        *[({}, True)] * len(written),
        ({"q": 1.5}, False),
    ]
    assert "NaN" not in result.model_dump_json() and "hanoi" not in result.model_dump_json()
    assert [(row.status, row.error_code) for _, row in recorder.rows] == [("ok", None)]


async def test_structured_is_unchanged_by_malformed_tool_arguments(proxy: respx.MockRouter) -> None:
    """`structured` has no conversation to answer in: an answer that is not valid JSON is still refused."""
    gateway, _, _ = make_gateway()
    proxy.post(CHAT).respond(200, json=completion('{"city": "Hanoi", "days": NaN}'))
    async with in_request():
        with pytest.raises(PlatformError) as caught:
            await gateway.structured(ask(), Answer, make_call_ctx())
    assert caught.value.code == "model.output_invalid"


async def test_profile_parameters_apply_unless_the_request_sets_them(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway(make_profile(default_params={"max_tokens": 64, "timeout_s": 7}))
    route = proxy.post(CHAT).respond(200, json=completion())
    async with in_request():
        await gateway.chat(ask(), make_call_ctx())
        await gateway.chat(ask(max_tokens=10), make_call_ctx())
    assert sent(route, 0)["max_tokens"] == 64
    assert sent(route, 1)["max_tokens"] == 10


# --- what comes back that is not an answer ---


async def test_maps_429_to_rate_limited(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway()
    proxy.post(CHAT).respond(429, json={"error": {"message": "slow down"}})
    async with in_request():
        with pytest.raises(PlatformError) as caught:
            await gateway.chat(ask(), make_call_ctx())
    assert caught.value.code == "model.rate_limited"


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ReadTimeout("slow"),
        httpx.ConnectError("refused"),
        httpx.Response(500, json={"error": {"message": "boom"}}),
        httpx.Response(503, text="unavailable"),
        httpx.Response(422, json={"error": {"message": "no fixture matched"}}),
        httpx.Response(404, json={"error": {"message": "unknown model"}}),
    ],
)
async def test_maps_timeout_and_5xx_to_unavailable(
    proxy: respx.MockRouter, failure: Exception | httpx.Response
) -> None:
    gateway, _, _ = make_gateway()
    route = proxy.post(CHAT)
    if isinstance(failure, Exception):
        route.mock(side_effect=failure)
    else:
        route.mock(return_value=failure)
    async with in_request():
        with pytest.raises(PlatformError) as caught:
            await gateway.chat(ask(), make_call_ctx())
    assert caught.value.code == "model.unavailable"
    assert route.call_count == 1  # no retry: that is the platform's decision


@pytest.mark.parametrize("body", [None, {}, [], {"choices": []}, {"model": "m", "choices": [{}]}, "text"])
async def test_non_completion_200_is_unavailable(proxy: respx.MockRouter, body: object) -> None:
    # LiteLLM answers an upstream 422 with HTTP 200 and `null` when drop_params is on (07 §3.2).
    proxy.post(CHAT).respond(200, json=body)
    recorder = ListRecorder()
    gateway, _, _ = make_gateway(recorder=recorder)
    async with in_request():
        with pytest.raises(PlatformError) as caught:
            await gateway.chat(ask(), make_call_ctx())
    assert caught.value.code == "model.unavailable"
    assert [(row.status, row.error_code) for _, row in recorder.rows] == [("error", "model.unavailable")]


async def test_200_that_is_not_json_is_unavailable(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway()
    proxy.post(CHAT).respond(200, content=b"<html>proxy error</html>")
    async with in_request():
        with pytest.raises(PlatformError) as caught:
            await gateway.chat(ask(), make_call_ctx())
    assert caught.value.code == "model.unavailable"


async def test_gateway_budget_error_is_budget_exhausted(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway()
    proxy.post(CHAT).respond(
        400,
        json={"error": {"message": "Budget has been exceeded!", "type": "budget_exceeded", "code": "400"}},
    )
    async with in_request():
        with pytest.raises(PlatformError) as caught:
            await gateway.chat(ask(), make_call_ctx())
    assert caught.value.code == "budget.exhausted"
    assert "Budget has been exceeded" not in json.dumps(caught.value.details) + caught.value.message


async def test_unknown_model_group_is_unavailable(proxy: respx.MockRouter) -> None:
    # What LiteLLM answers for a profile whose group the gateway does not have (the mock has none for
    # `vision-document-understanding`).
    provider_text = "Invalid model name passed in model=secret-group-xyz. Call `/v1/models` to view available"
    recorder = ListRecorder()
    gateway, _, _ = make_gateway(
        make_profile("vision-document-understanding", purpose="vision"), recorder=recorder
    )
    proxy.post(CHAT).respond(
        400,
        json={
            "error": {"message": provider_text, "type": "invalid_request_error", "param": None, "code": "400"}
        },
    )
    async with in_request() as tracker:
        with pytest.raises(PlatformError) as caught:
            await gateway.chat(ask("vision-document-understanding"), make_call_ctx())
    error = caught.value
    assert error.code == "model.unavailable"
    exposed = " ".join([str(error), error.message, json.dumps(error.details)])
    assert "secret-group-xyz" not in exposed and "Invalid model name" not in exposed
    assert [(row.status, row.error_code) for _, row in recorder.rows] == [("error", "model.unavailable")]
    assert tracker.model_calls == 1


async def test_other_400_is_unavailable(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway()
    proxy.post(CHAT).respond(400, json={"error": {"message": "bad param", "type": "invalid_request_error"}})
    async with in_request():
        with pytest.raises(PlatformError) as caught:
            await gateway.chat(ask(), make_call_ctx())
    assert caught.value.code == "model.unavailable"


async def test_provider_message_not_exposed(proxy: respx.MockRouter) -> None:
    secret = "sk-ant-LEAKED-provider-detail the account acme-prod is over quota"
    gateway, _, _ = make_gateway()
    proxy.post(CHAT).respond(500, json={"error": {"message": secret, "type": "provider_error"}})
    async with in_request():
        with pytest.raises(PlatformError) as caught:
            await gateway.chat(ask(), make_call_ctx())
    error = caught.value
    exposed = " ".join([str(error), error.message, json.dumps(error.details), repr(error)])
    assert "LEAKED" not in exposed
    assert "acme-prod" not in exposed


# --- structured output ---


async def test_structured_valid_first_time(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway()
    route = proxy.post(CHAT).respond(200, json=completion('{"city": "Hanoi", "days": 3}'))
    async with in_request():
        answer = await gateway.structured(ask(), Answer, make_call_ctx())
    assert answer == Answer(city="Hanoi", days=3)
    assert route.call_count == 1
    format_ = sent(route)["response_format"]
    assert format_["type"] == "json_schema"
    assert format_["json_schema"]["name"] == "Answer"
    assert format_["json_schema"]["strict"] is True
    assert format_["json_schema"]["schema"]["properties"]["days"]["type"] == "integer"


async def test_structured_repairs_once(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway()
    route = proxy.post(CHAT).mock(
        side_effect=[
            httpx.Response(200, json=completion('{"city": "Hanoi", "days": "many"}')),
            httpx.Response(200, json=completion('{"city": "Hanoi", "days": 3}')),
        ]
    )
    async with in_request() as tracker:
        answer = await gateway.structured(ask(), Answer, make_call_ctx())
    assert answer == Answer(city="Hanoi", days=3)
    assert route.call_count == 2
    messages = sent(route, 1)["messages"]
    assert messages[-2] == {"role": "assistant", "content": '{"city": "Hanoi", "days": "many"}'}
    final = messages[-1]
    assert final["role"] == "user"
    assert final["content"].startswith("Your previous reply did not match the schema: ")
    assert final["content"].endswith(". Reply with corrected JSON only.")
    assert "days" in final["content"]
    assert tracker.model_calls == 2  # the repair is a call, counted and recorded like any other


async def test_structured_fails_after_one_repair(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway()
    route = proxy.post(CHAT).respond(200, json=completion("not json at all"))
    async with in_request():
        with pytest.raises(PlatformError) as caught:
            await gateway.structured(ask(), Answer, make_call_ctx())
    assert caught.value.code == "model.output_invalid"
    assert route.call_count == 2  # exactly one repair, never a second


# --- what may be sent, and how much ---


async def test_classification_not_allowed_for_profile(proxy: respx.MockRouter) -> None:
    route = proxy.post(CHAT).respond(200, json=completion())
    recorder = ListRecorder()
    gateway, _, _ = make_gateway(make_profile(classifications=("public", "internal")), recorder=recorder)
    async with in_request() as tracker:
        with pytest.raises(PlatformError) as caught:
            await gateway.chat(ask(data_classification="confidential"), make_call_ctx())
    assert caught.value.code == "model.policy_violation"
    assert caught.value.details["reason"] == "classification_not_allowed_for_profile"
    assert route.call_count == 0  # no other profile is tried, nothing is sent
    assert recorder.rows == []
    assert tracker.model_calls == 0


async def test_classification_above_the_tenants_ceiling(proxy: respx.MockRouter) -> None:
    profile = make_profile(classifications=("public", "internal", "confidential"))
    policy = StaticPolicy(
        {"acme": TenantModelPolicy(max_classification_external="internal", data_residency="any")}
    )
    gateway, _, _ = make_gateway(profile, policy=policy)
    route = proxy.post(CHAT).respond(200, json=completion())
    async with in_request():
        with pytest.raises(PlatformError) as caught:
            await gateway.chat(ask(data_classification="confidential"), make_call_ctx())
        await gateway.chat(ask(data_classification="internal"), make_call_ctx())
    assert caught.value.details["reason"] == "classification_above_tenant_ceiling"
    assert route.call_count == 1


@pytest.mark.parametrize(
    ("residency", "profile_residencies", "allowed"),
    [
        ("any", ("any",), True),  # tenant without a requirement, profile without a restriction
        ("any", ("eu", "us"), True),  # a tenant with no requirement passes a restricted profile
        ("eu", ("any",), True),
        ("eu", ("eu", "us"), True),  # the tenant's region is listed
        ("us", ("eu",), False),  # another region
    ],
)
async def test_residency_part_of_the_policy(
    proxy: respx.MockRouter, residency: str, profile_residencies: tuple[str, ...], allowed: bool
) -> None:
    policy = StaticPolicy(
        {"acme": TenantModelPolicy(max_classification_external="internal", data_residency=residency)}
    )
    gateway, _, _ = make_gateway(make_profile(residencies=profile_residencies), policy=policy)
    route = proxy.post(CHAT).respond(200, json=completion())
    async with in_request():
        if allowed:
            await gateway.chat(ask(), make_call_ctx())
            assert route.call_count == 1
        else:
            with pytest.raises(PlatformError) as caught:
                await gateway.chat(ask(), make_call_ctx())
            assert caught.value.code == "model.policy_violation"
            assert caught.value.details["reason"] == "residency_not_allowed"
            assert route.call_count == 0


async def test_the_platforms_own_account_has_no_tenant_ceiling(proxy: respx.MockRouter) -> None:
    profile = make_profile(classifications=("public", "internal", "confidential"))
    gateway, _, _ = make_gateway(profile, policy=StaticPolicy({"_platform": None}))
    proxy.post(CHAT).respond(200, json=completion())
    async with in_request():
        await gateway.chat(
            ask(data_classification="confidential"), make_call_ctx("guard", tenant_id="_platform")
        )


@pytest.mark.parametrize("status", ["disabled", "missing"])
async def test_unknown_or_disabled_profile_is_a_policy_violation(
    proxy: respx.MockRouter, status: str
) -> None:
    profiles = [] if status == "missing" else [make_profile(status="disabled")]
    gateway, _, _ = make_gateway(*profiles, make_profile("other"))
    route = proxy.post(CHAT).respond(200, json=completion())
    async with in_request():
        with pytest.raises(PlatformError) as caught:
            await gateway.chat(ask(), make_call_ctx())
    assert caught.value.code == "model.policy_violation"
    assert route.call_count == 0


async def test_a_profile_of_the_wrong_kind_is_a_bug_not_a_call(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway(make_profile("embedding-default", purpose="embedding"))
    route = proxy.post(CHAT).respond(200, json=completion())
    async with in_request():
        with pytest.raises(PlatformError) as caught:
            await gateway.chat(ask("embedding-default"), make_call_ctx())
    assert caught.value.code == "internal.error"
    assert route.call_count == 0


async def test_budget_exhausted_before_call(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway()
    route = proxy.post(CHAT).respond(200, json=completion())
    async with in_request(ExecutionBudget(max_model_calls=1)) as tracker:
        await gateway.chat(ask(), make_call_ctx())
        with pytest.raises(PlatformError) as caught:
            await gateway.chat(ask(), make_call_ctx())
    assert caught.value.code == "budget.exhausted"
    assert caught.value.details["limit"] == "max_model_calls"
    assert route.call_count == 1
    assert tracker.model_calls == 1


async def test_tokens_and_cost_are_added_to_the_budget(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway()
    proxy.post(CHAT).respond(200, json=completion(cached=4), headers={"x-litellm-response-cost": "0.0004200"})
    async with in_request(ExecutionBudget(max_tokens=20)) as tracker:
        result = await gateway.chat(ask(), make_call_ctx())
        assert (tracker.input_tokens, tracker.output_tokens, tracker.cached_tokens) == (11, 3, 4)
        assert tracker.cost_usd == Decimal("0.00042")
        assert result.usage.cost_usd == Decimal("0.0004200")
        await gateway.chat(ask(), make_call_ctx())  # 14 of 20 tokens used: still allowed
        with pytest.raises(PlatformError) as caught:
            await gateway.chat(ask(), make_call_ctx())  # 28 used: the limit is passed
    assert caught.value.details["limit"] == "max_tokens"


async def test_no_budget_scope_is_a_bug(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway()
    route = proxy.post(CHAT).respond(200, json=completion())
    with pytest.raises(RuntimeError):
        await gateway.chat(ask(), make_call_ctx())
    assert route.call_count == 0


async def test_usage_recorded_on_success_and_failure(proxy: respx.MockRouter) -> None:
    recorder = ListRecorder()
    gateway, _, _ = make_gateway(recorder=recorder)
    proxy.post(CHAT).mock(
        side_effect=[
            httpx.Response(200, json=completion(cached=2), headers={"x-litellm-response-cost": "0.001"}),
            httpx.Response(500, json={"error": {"message": "boom"}}),
            httpx.Response(429, json={"error": {"message": "slow"}}),
        ]
    )
    ctx = make_call_ctx("respond", prompt_id="platform.test", prompt_version="1", task_id="task_1")
    async with in_request() as tracker:
        await gateway.chat(ask(), ctx)
        for _ in range(2):
            with pytest.raises(PlatformError):
                await gateway.chat(ask(), ctx)
    ok, unavailable, limited = recorder.rows
    assert ok[0] == ctx
    assert ok[1].model_dump(exclude={"latency_ms"}) == {
        "profile": "fast-classifier",
        "status": "ok",
        "provider_model": "mock-fast",
        "input_tokens": 11,
        "output_tokens": 3,
        "cached_tokens": 2,
        "cost_usd": Decimal("0.001"),
        "error_code": None,
    }
    assert (unavailable[1].status, unavailable[1].error_code) == ("error", "model.unavailable")
    assert (limited[1].status, limited[1].error_code) == ("error", "model.rate_limited")
    assert tracker.model_calls == 3  # a failed call was made, and counts


async def test_latency_is_measured_with_the_injected_clock(proxy: respx.MockRouter) -> None:
    clock = FixedClock()
    recorder = ListRecorder()
    gateway, _, _ = make_gateway(recorder=recorder, clock=clock)

    def slow(request: httpx.Request) -> httpx.Response:
        clock.advance(milliseconds=250)
        return httpx.Response(200, json=completion())

    proxy.post(CHAT).mock(side_effect=slow)
    async with in_request():
        await gateway.chat(ask(), make_call_ctx())
    assert recorder.rows[0][1].latency_ms == 250


async def test_the_recorded_row_holds_no_text(proxy: respx.MockRouter) -> None:
    recorder = ListRecorder()
    gateway, _, _ = make_gateway(recorder=recorder)
    proxy.post(CHAT).respond(200, json=completion("a secret reply"))
    async with in_request():
        await gateway.chat(
            ask(messages=[ChatMessage(role="user", content="a secret question")]), make_call_ctx()
        )
    dumped = json.dumps([row.model_dump(mode="json") for _, row in recorder.rows])
    assert "secret" not in dumped


async def test_profiles_are_cached_for_sixty_seconds(proxy: respx.MockRouter) -> None:
    clock = FixedClock()
    gateway, _, source = make_gateway(clock=clock)
    proxy.post(CHAT).respond(200, json=completion())
    async with in_request():
        await gateway.chat(ask(), make_call_ctx())
        await gateway.chat(ask(), make_call_ctx())
        assert source.loads == 1
        source.rows["fast-classifier"] = make_profile(gateway_model="changed")
        clock.advance(seconds=61)
        await gateway.chat(ask(), make_call_ctx())
    assert source.loads == 2
    assert json.loads(proxy.calls[-1].request.content)["model"] == "changed"


# --- embeddings ---


def embeddings_body(
    vectors: list[list[float]], model: str = "mock-embed", *, shuffled: bool = False
) -> dict[str, Any]:
    data = [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vectors)]
    return {
        "object": "list",
        "model": model,
        "data": list(reversed(data)) if shuffled else data,
        "usage": {"prompt_tokens": 7, "total_tokens": 7},
    }


async def test_embed_default_input_type_is_document(proxy: respx.MockRouter) -> None:
    profile = make_profile(
        "embedding-default",
        purpose="embedding",
        default_params={"query_prefix": "query: ", "document_prefix": "passage: "},
    )
    gateway, _, _ = make_gateway(profile)
    route = proxy.post(EMBEDDINGS).respond(200, json=embeddings_body([[1, 0, 0, 0]]))
    async with in_request():
        await gateway.embed(
            ["a text"], "embedding-default", make_call_ctx("embed"), data_classification="internal"
        )
    assert sent(route)["input"] == ["passage: a text"]


async def test_embed_applies_query_prefix_from_profile(proxy: respx.MockRouter) -> None:
    profile = make_profile(
        "embedding-default",
        purpose="embedding",
        default_params={"query_prefix": "query: ", "document_prefix": "passage: "},
    )
    gateway, _, _ = make_gateway(profile)
    route = proxy.post(EMBEDDINGS).respond(200, json=embeddings_body([[1, 0, 0, 0], [0, 1, 0, 0]]))
    async with in_request():
        vectors = await gateway.embed(
            ["one", "two"],
            "embedding-default",
            make_call_ctx("embed"),
            data_classification="internal",
            input_type="query",
        )
    assert sent(route)["input"] == ["query: one", "query: two"]
    assert vectors == [[1, 0, 0, 0], [0, 1, 0, 0]]


async def test_embed_without_prefixes_sends_text_unchanged(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway(make_profile("embedding-default", purpose="embedding"))
    route = proxy.post(EMBEDDINGS).respond(200, json=embeddings_body([[1, 0, 0, 0]]))
    async with in_request():
        await gateway.embed(
            ["plain"],
            "embedding-default",
            make_call_ctx("embed"),
            data_classification="internal",
            input_type="query",
        )
        await gateway.embed(
            ["plain"], "embedding-default", make_call_ctx("embed"), data_classification="internal"
        )
    assert [sent(route, i)["input"] for i in (0, 1)] == [["plain"], ["plain"]]
    assert sent(route)["model"] == "embedding-default"
    assert route.calls[0].request.headers["x-litellm-tags"] == "tenant:acme,purpose:embed"


async def test_embed_returns_vectors_in_input_order_and_records_usage(proxy: respx.MockRouter) -> None:
    recorder = ListRecorder()
    gateway, _, _ = make_gateway(make_profile("embedding-default", purpose="embedding"), recorder=recorder)
    proxy.post(EMBEDDINGS).respond(200, json=embeddings_body([[1, 0, 0, 0], [0, 1, 0, 0]], shuffled=True))
    async with in_request() as tracker:
        vectors = await gateway.embed(
            ["a", "b"], "embedding-default", make_call_ctx("embed"), data_classification="internal"
        )
    assert vectors == [[1, 0, 0, 0], [0, 1, 0, 0]]
    assert recorder.rows[0][1].input_tokens == 7
    assert recorder.rows[0][1].provider_model == "mock-embed"
    assert tracker.model_calls == 1 and tracker.input_tokens == 7


async def test_embed_rejects_a_wrong_dimension_or_count(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway(make_profile("embedding-default", purpose="embedding"), embedding_dim=4)
    route = proxy.post(EMBEDDINGS)
    async with in_request():
        route.respond(200, json=embeddings_body([[1, 0, 0]]))
        with pytest.raises(PlatformError) as wrong_dimension:
            await gateway.embed(
                ["a"], "embedding-default", make_call_ctx("embed"), data_classification="internal"
            )
        route.respond(200, json=embeddings_body([[1, 0, 0, 0]]))
        with pytest.raises(PlatformError) as wrong_count:
            await gateway.embed(
                ["a", "b"], "embedding-default", make_call_ctx("embed"), data_classification="internal"
            )
    assert wrong_dimension.value.code == wrong_count.value.code == "model.unavailable"


async def test_embed_of_nothing_makes_no_call(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway(make_profile("embedding-default", purpose="embedding"))
    route = proxy.post(EMBEDDINGS).respond(200, json=embeddings_body([]))
    async with in_request() as tracker:
        assert (
            await gateway.embed(
                [], "embedding-default", make_call_ctx("embed"), data_classification="internal"
            )
            == []
        )
    assert route.call_count == 0 and tracker.model_calls == 0


async def test_confidential_embed_on_a_profile_cleared_for_public_and_internal(
    proxy: respx.MockRouter,
) -> None:
    profile = make_profile("embedding-default", purpose="embedding", classifications=("public", "internal"))
    recorder = ListRecorder()
    gateway, _, _ = make_gateway(profile, recorder=recorder)
    route = proxy.post(EMBEDDINGS).respond(200, json=embeddings_body([[1, 0, 0, 0]]))
    async with in_request() as tracker:
        with pytest.raises(PlatformError) as caught:
            await gateway.embed(
                ["a"], "embedding-default", make_call_ctx("embed"), data_classification="confidential"
            )
    assert caught.value.code == "model.policy_violation"
    assert caught.value.details["reason"] == "classification_not_allowed_for_profile"
    assert route.call_count == 0 and recorder.rows == [] and tracker.model_calls == 0


def test_classification_is_a_required_keyword_of_embed_and_rerank() -> None:
    gateway, _, _ = make_gateway()
    for method in (gateway.embed, gateway.rerank):
        parameter = inspect.signature(method).parameters["data_classification"]
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
        assert parameter.default is inspect.Parameter.empty


async def test_embed_checks_the_data_policy_too(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway(make_profile("embedding-default", purpose="embedding"))
    route = proxy.post(EMBEDDINGS).respond(200, json=embeddings_body([[1, 0, 0, 0]]))
    async with in_request():
        with pytest.raises(PlatformError) as caught:
            await gateway.embed(
                ["a"], "embedding-default", make_call_ctx("embed"), data_classification="restricted"
            )
    assert caught.value.code == "model.policy_violation"
    assert route.call_count == 0


# --- reranking ---


def rerank_body(scores: dict[int, float]) -> dict[str, Any]:
    ordered = sorted(scores.items(), key=lambda item: -item[1])  # a reranker answers best first
    return {
        "model": "mock-rerank",
        "results": [{"index": i, "relevance_score": s} for i, s in ordered],
        "usage": {"total_tokens": 9},
    }


async def test_rerank_returns_scores_in_input_order(proxy: respx.MockRouter) -> None:
    recorder = ListRecorder()
    gateway, _, _ = make_gateway(make_profile("reranker-default", purpose="rerank"), recorder=recorder)
    route = proxy.post(RERANK).respond(200, json=rerank_body({0: 0.1, 1: 0.9, 2: 0.5}))
    async with in_request():
        scores = await gateway.rerank(
            "q", ["a", "b", "c"], "reranker-default", make_call_ctx("rerank"), data_classification="internal"
        )
    assert scores == [0.1, 0.9, 0.5]
    assert sent(route) == {"model": "reranker-default", "query": "q", "documents": ["a", "b", "c"]}
    assert recorder.rows[0][1].input_tokens == 9
    assert recorder.rows[0][1].provider_model == "mock-rerank"


async def test_rerank_logits_are_squashed_to_unit_interval(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway(make_profile("reranker-default", purpose="rerank"))
    proxy.post(RERANK).respond(200, json=rerank_body({0: -3.0, 1: 4.5, 2: 0.0, 3: 800.0, 4: -800.0}))
    async with in_request():
        scores = await gateway.rerank(
            "q", list("abcde"), "reranker-default", make_call_ctx("rerank"), data_classification="internal"
        )
    assert all(0.0 <= s <= 1.0 for s in scores)
    assert scores[2] == pytest.approx(0.5)
    assert scores[1] > scores[2] > scores[0]  # the order the logits had
    assert scores[3] == pytest.approx(1.0) and scores[4] == pytest.approx(0.0)


async def test_rerank_scores_already_in_range_are_not_squashed(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway(make_profile("reranker-default", purpose="rerank"))
    proxy.post(RERANK).respond(200, json=rerank_body({0: 0.0, 1: 1.0}))
    async with in_request():
        scores = await gateway.rerank(
            "q", ["a", "b"], "reranker-default", make_call_ctx("rerank"), data_classification="internal"
        )
    assert scores == [0.0, 1.0]


@pytest.mark.parametrize(
    "results",
    [
        [{"index": 0, "relevance_score": 0.5}],  # one missing
        [{"index": 0, "relevance_score": 0.5}, {"index": 0, "relevance_score": 0.4}],  # one twice
        [{"index": 0, "relevance_score": 0.5}, {"index": 5, "relevance_score": 0.4}],  # out of range
    ],
)
async def test_rerank_results_must_cover_the_documents(
    proxy: respx.MockRouter, results: list[dict[str, Any]]
) -> None:
    gateway, _, _ = make_gateway(make_profile("reranker-default", purpose="rerank"))
    proxy.post(RERANK).respond(200, json={"model": "mock-rerank", "results": results})
    async with in_request():
        with pytest.raises(PlatformError) as caught:
            await gateway.rerank(
                "q", ["a", "b"], "reranker-default", make_call_ctx("rerank"), data_classification="internal"
            )
    assert caught.value.code == "model.unavailable"


async def test_rerank_without_a_model_group_is_unavailable(proxy: respx.MockRouter) -> None:
    # A deployment with no reranker: the gateway answers an error and retrieval goes without (05 §10.4).
    gateway, _, _ = make_gateway(make_profile("reranker-default", purpose="rerank"))
    proxy.post(RERANK).respond(400, json={"error": {"message": "no such model group"}})
    async with in_request():
        with pytest.raises(PlatformError) as caught:
            await gateway.rerank(
                "q", ["a"], "reranker-default", make_call_ctx("rerank"), data_classification="internal"
            )
    assert caught.value.code == "model.unavailable"


async def test_rerank_of_nothing_makes_no_call(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway(make_profile("reranker-default", purpose="rerank"))
    route = proxy.post(RERANK).respond(200, json=rerank_body({}))
    async with in_request():
        assert (
            await gateway.rerank(
                "q", [], "reranker-default", make_call_ctx("rerank"), data_classification="internal"
            )
            == []
        )
    assert route.call_count == 0


# --- which model answered ---


async def test_served_model_is_the_deployment_the_proxy_names(proxy: respx.MockRouter) -> None:
    # LiteLLM 1.112.2 reports the model *group* in the body; the deployment is in a header (07 §3.2).
    recorder = ListRecorder()
    gateway, _, _ = make_gateway(recorder=recorder)
    proxy.post(CHAT).respond(
        200,
        json=completion("hi", model="fast-classifier"),
        headers={"x-litellm-model-name": "openai/mock-fast"},
    )
    async with in_request():
        result = await gateway.chat(ask(), make_call_ctx())
    assert result.provider_model == "mock-fast"
    assert recorder.rows[0][1].provider_model == "mock-fast"


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("anthropic/claude-sonnet-5-5", "claude-sonnet-5-5"),
        ("huggingface/meta-llama/Llama-3", "meta-llama/Llama-3"),
        ("bare-model", "bare-model"),
        (None, "what-the-body-said"),
    ],
)
async def test_served_model_prefix_and_fallback(
    proxy: respx.MockRouter, header: str | None, expected: str
) -> None:
    gateway, _, _ = make_gateway()
    headers = {} if header is None else {"x-litellm-model-name": header}
    proxy.post(CHAT).respond(200, json=completion("hi", model="what-the-body-said"), headers=headers)
    async with in_request():
        assert (await gateway.chat(ask(), make_call_ctx())).provider_model == expected


async def test_rerank_reports_no_model_when_the_proxy_names_none(proxy: respx.MockRouter) -> None:
    recorder = ListRecorder()
    gateway, _, _ = make_gateway(make_profile("reranker-default", purpose="rerank"), recorder=recorder)
    body = {
        "results": [{"index": 0, "relevance_score": 0.5}],
        "meta": {"tokens": {"input_tokens": 4, "output_tokens": 0}},
    }
    proxy.post(RERANK).respond(200, json=body)
    async with in_request():
        assert await gateway.rerank(
            "q", ["a"], "reranker-default", make_call_ctx("rerank"), data_classification="internal"
        ) == [0.5]
    assert recorder.rows[0][1].provider_model is None
    assert recorder.rows[0][1].input_tokens == 4  # LiteLLM keeps a rerank's counts in `meta`


# --- what the proxy is configured with ---


MODEL_INFO = f"{GATEWAY_URL}/model/info"


def deployment(group: str, model: str) -> dict[str, Any]:
    return {
        "model_name": group,
        "litellm_params": {"model": model, "api_key": "x"},
        "model_info": {"id": "h"},
    }


async def test_configured_models_drops_the_provider_prefix(proxy: respx.MockRouter) -> None:
    gateway, _, _ = make_gateway()
    route = proxy.get(MODEL_INFO).respond(
        200,
        json={
            "data": [
                deployment("reranker-default", "infinity/mock-rerank"),
                deployment("fast-classifier", "openai/mock-fast"),
                deployment("bare", "no-prefix"),
            ]
        },
    )
    assert await gateway.configured_models() == {
        "bare": "no-prefix",
        "fast-classifier": "mock-fast",
        "reranker-default": "mock-rerank",
    }
    assert route.calls[0].request.headers["authorization"] == "Bearer sk-test-gateway"


async def test_configured_models_reports_every_model_of_a_group_in_a_fixed_order(
    proxy: respx.MockRouter,
) -> None:
    gateway, _, _ = make_gateway()
    first = [
        deployment("g", "openai/zeta"),
        deployment("g", "anthropic/alpha"),
        deployment("g", "openai/zeta"),
    ]
    proxy.get(MODEL_INFO).respond(200, json={"data": first})
    assert await gateway.configured_models() == {"g": "alpha,zeta"}  # distinct, sorted, joined with a comma
    proxy.get(MODEL_INFO).respond(200, json={"data": list(reversed(first))})
    assert await gateway.configured_models() == {"g": "alpha,zeta"}  # whatever order the proxy lists them in


@pytest.mark.parametrize("body", [None, [], {}, {"data": "x"}, {"data": [{"model_name": "g"}]}, "text"])
async def test_configured_models_malformed_answer_is_unavailable(
    proxy: respx.MockRouter, body: object
) -> None:
    gateway, _, _ = make_gateway()
    proxy.get(MODEL_INFO).respond(200, json=body)
    with pytest.raises(PlatformError) as caught:
        await gateway.configured_models()
    assert caught.value.code == "model.unavailable"


@pytest.mark.parametrize(
    "failure",
    [
        httpx.Response(401, json={"error": {"message": "bad key"}}),
        httpx.ReadTimeout("slow"),
        httpx.ConnectError("x"),
    ],
)
async def test_configured_models_refused_or_unreachable_is_unavailable(
    proxy: respx.MockRouter, failure: Exception | httpx.Response
) -> None:
    gateway, _, _ = make_gateway()
    route = proxy.get(MODEL_INFO)
    if isinstance(failure, Exception):
        route.mock(side_effect=failure)
    else:
        route.mock(return_value=failure)
    with pytest.raises(PlatformError) as caught:
        await gateway.configured_models()
    assert caught.value.code == "model.unavailable"
    assert "bad key" not in str(caught.value)
