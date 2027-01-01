"""The mock model server (05 §12.4), driven through its ASGI app: no socket, no LiteLLM."""

import base64
import json
import math
import struct
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from aep.devtools.mock_llm import NO_FIXTURE_MESSAGE, FixtureError, create_app, load_fixtures
from aep.models.fake import hash_embedding, overlap_rerank

pytestmark = pytest.mark.unit

PLANNER = "<!-- prompt: platform.planner@2 -->\nPlan."
CLASSIFY = "<!-- prompt: platform.intent.classify@2 -->\nClassify."
JUDGE = "<!-- prompt: platform.knowledge.judge@1 -->\nJudge."


def write_fixtures(root: Path, pack: str, name: str, fixtures: list[dict[str, Any]]) -> None:
    directory = root / pack / "evaluations" / "fixtures" / "llm"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(yaml.safe_dump(fixtures), encoding="utf-8")


def chat(system: str | None, *user: str, model: str = "mock-general") -> dict[str, Any]:
    messages: list[dict[str, Any]] = [] if system is None else [{"role": "system", "content": system}]
    messages += [{"role": "user", "content": text} for text in user]
    return {"model": model, "messages": messages}


async def serve(root: Path | None) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(root)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://mock") as client:
        yield client


@pytest.fixture
async def mock(tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    write_fixtures(
        tmp_path,
        "pack_a",
        "01-plans.yaml",
        [
            {
                "id": "plan-compare-sales",
                "match": {"prompt": "platform.planner", "contains": ["Q2", "q3"], "absent": ["RESULT:"]},
                "respond": {"json": {"goal": "Compare Q2 and Q3 sales", "tasks": []}},
            },
            {
                "id": "plan-after-result",
                "match": {"prompt": "platform.planner", "contains": ["result:"]},
                "respond": {"text": "second step"},
            },
        ],
    )
    async for client in serve(tmp_path):
        yield client


async def post(client: httpx.AsyncClient, body: dict[str, Any]) -> httpx.Response:
    return await client.post("/v1/chat/completions", json=body)


def content(response: httpx.Response) -> str:
    assert response.status_code == 200, response.text
    reply = response.json()["choices"][0]["message"]["content"]
    assert isinstance(reply, str)
    return reply


async def test_health(mock: httpx.AsyncClient) -> None:
    assert (await mock.get("/health")).json() == {"status": "ok"}


async def test_fixture_match_by_prompt_and_contains(mock: httpx.AsyncClient) -> None:
    response = await post(mock, chat(PLANNER, "Compare sales for Q2 against Q3, please"))
    assert json.loads(content(response)) == {"goal": "Compare Q2 and Q3 sales", "tasks": []}
    body = response.json()
    assert body["object"] == "chat.completion"
    assert body["choices"][0]["finish_reason"] == "stop"
    # Another prompt id does not match; a missing string does not match.
    assert (
        await post(mock, chat(CLASSIFY, "Compare sales for Q2 against Q3"))
    ).status_code == 200  # intent default
    assert (await post(mock, chat(PLANNER, "Compare sales for Q2"))).status_code == 422


async def test_contains_looks_only_after_the_system_message(mock: httpx.AsyncClient) -> None:
    # "Q2" and "Q3" appear in the system message only: they do not count.
    system = PLANNER + " Compare Q2 and Q3."
    assert (await post(mock, chat(system, "hello"))).status_code == 422
    # Assistant and tool messages count as well as the user's.
    body = chat(PLANNER, "compare")
    body["messages"] += [
        {"role": "assistant", "content": "Q2 noted"},
        {"role": "tool", "tool_call_id": "c1", "content": "q3 figures"},
    ]
    assert content(await post(mock, body))


async def test_absent_prevents_match(mock: httpx.AsyncClient) -> None:
    first = chat(PLANNER, "Q2 and Q3")
    assert json.loads(content(await post(mock, first)))["goal"] == "Compare Q2 and Q3 sales"
    # A tool result appears: the first fixture lists it under `absent`, the second under `contains`.
    second = chat(PLANNER, "Q2 and Q3")
    second["messages"].append({"role": "tool", "tool_call_id": "c1", "content": "Result: 12"})
    assert content(await post(mock, second)) == "second step"


async def test_first_match_wins(tmp_path: Path) -> None:
    write_fixtures(
        tmp_path,
        "pack_b",
        "b.yaml",
        [{"id": "later-file", "match": {"contains": ["hello"]}, "respond": {"text": "from b"}}],
    )
    write_fixtures(
        tmp_path,
        "pack_a",
        "z.yaml",
        [
            {"id": "one", "match": {"contains": ["hello"]}, "respond": {"text": "first in file"}},
            {"id": "two", "match": {"contains": ["hello"]}, "respond": {"text": "second in file"}},
        ],
    )
    write_fixtures(
        tmp_path,
        "pack_a",
        "a.yaml",
        [{"id": "early", "match": {"contains": ["hello"]}, "respond": {"text": "a.yaml"}}],
    )
    assert [f.id for f in load_fixtures(tmp_path)] == ["early", "one", "two", "later-file"]  # path order
    async for client in serve(tmp_path):
        assert content(await post(client, chat(None, "Hello there"))) == "a.yaml"


def test_fixtures_from_several_directories_in_given_order(tmp_path: Path) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    write_fixtures(first, "pack_a", "z.yaml", [{"id": "z-first", "respond": {"text": "1"}}])
    write_fixtures(first, "pack_a", "a.yaml", [{"id": "a-first", "respond": {"text": "2"}}])
    write_fixtures(second, "pack_b", "a.yaml", [{"id": "second-dir", "respond": {"text": "3"}}])
    assert [f.id for f in load_fixtures([first, second])] == ["a-first", "z-first", "second-dir"]
    assert [f.id for f in load_fixtures([second, first])] == ["second-dir", "a-first", "z-first"]
    assert [f.id for f in load_fixtures(first)] == ["a-first", "z-first"]
    assert load_fixtures([]) == [] and load_fixtures(None) == []
    assert [f.id for f in load_fixtures([tmp_path / "absent", second])] == ["second-dir"]


async def test_intent_prompt_default_is_none(tmp_path: Path) -> None:
    async for client in serve(tmp_path):
        response = await post(client, chat(CLASSIFY, "something nobody scripted", model="mock-fast"))
    reply = json.loads(content(response))
    assert reply["intents"] == [] and reply["entities"] == {} and reply["parts"] == []
    assert reply["standalone"] == "something nobody scripted"
    assert reply["language"] == "en"  # every key of the classifier's output is present (05 §3.4)


async def test_unmatched_prompt_is_422_naming_prompt(mock: httpx.AsyncClient) -> None:
    response = await post(mock, chat("<!-- prompt: platform.respond@1 -->\nAnswer.", "anything"))
    assert response.status_code == 422
    message = response.json()["error"]["message"]
    assert NO_FIXTURE_MESSAGE in message and "platform.respond" in message
    assert "anything" not in message  # the prompt is named, the user's words are not echoed
    nameless = await post(mock, chat(None, "anything"))
    assert nameless.status_code == 422 and "(none)" in nameless.json()["error"]["message"]


async def test_tool_calls_wire_shape(tmp_path: Path) -> None:
    write_fixtures(
        tmp_path,
        "p",
        "t.yaml",
        [
            {
                "id": "call-weather",
                "match": {"contains": ["weather"]},
                "respond": {
                    "tool_calls": [{"name": "weather_lookup", "arguments": {"city": "Hanoi", "days": 2}}]
                },
            }
        ],
    )
    async for client in serve(tmp_path):
        response = await post(client, chat(None, "What is the weather?"))
    body = response.json()
    choice = body["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["content"] is None
    (call,) = choice["message"]["tool_calls"]
    assert call["type"] == "function" and call["id"]
    assert call["function"]["name"] == "weather_lookup"
    assert json.loads(call["function"]["arguments"]) == {"city": "Hanoi", "days": 2}  # a JSON string


async def test_usage_is_characters_over_four(mock: httpx.AsyncClient) -> None:
    body = chat(PLANNER, "x" * 40)
    body["messages"][1]["content"] += "Q2 Q3"
    usage = (await post(mock, body)).json()["usage"]
    prompt_chars = len(PLANNER) + len(body["messages"][1]["content"])
    reply_chars = len(json.dumps({"goal": "Compare Q2 and Q3 sales", "tasks": []}))
    assert usage == {
        "prompt_tokens": math.ceil(prompt_chars / 4),
        "completion_tokens": math.ceil(reply_chars / 4),
        "total_tokens": math.ceil(prompt_chars / 4) + math.ceil(reply_chars / 4),
    }


async def test_embeddings_shape(mock: httpx.AsyncClient) -> None:
    response = await mock.post(
        "/v1/embeddings", json={"model": "mock-embed", "input": ["weather in Hanoi", "Café"]}
    )
    body = response.json()
    assert body["object"] == "list"
    assert [d["index"] for d in body["data"]] == [0, 1]
    assert all(d["object"] == "embedding" and len(d["embedding"]) == 1024 for d in body["data"])
    assert body["data"][0]["embedding"] == hash_embedding("weather in Hanoi", 1024)
    assert body["data"][1]["embedding"] == hash_embedding("cafe", 1024)
    assert body["usage"]["prompt_tokens"] == body["usage"]["total_tokens"] > 0
    sized = await mock.post("/v1/embeddings", json={"model": "mock-embed", "input": "one", "dimensions": 16})
    assert len(sized.json()["data"][0]["embedding"]) == 16


async def test_embeddings_can_be_asked_for_in_base64(mock: httpx.AsyncClient) -> None:
    response = await mock.post(
        "/v1/embeddings",
        json={"model": "mock-embed", "input": "one", "dimensions": 8, "encoding_format": "base64"},
    )
    raw = base64.b64decode(response.json()["data"][0]["embedding"])
    assert list(struct.unpack("<8f", raw)) == pytest.approx(hash_embedding("one", 8), abs=1e-6)


@pytest.mark.parametrize("path", ["/v1/rerank", "/rerank"])
async def test_rerank_shape(mock: httpx.AsyncClient, path: str) -> None:
    documents = ["nothing", "weather in Hanoi", {"text": "Hanoi"}]
    response = await mock.post(
        path, json={"model": "mock-rerank", "query": "weather Hanoi", "documents": documents}
    )
    body = response.json()
    expected = overlap_rerank("weather Hanoi", ["nothing", "weather in Hanoi", "Hanoi"])
    by_index = {r["index"]: r["relevance_score"] for r in body["results"]}
    assert by_index == pytest.approx(dict(enumerate(expected)))
    assert [r["index"] for r in body["results"]] == [1, 2, 0]  # best first, as a reranker answers
    assert body["usage"]["total_tokens"] > 0
    top = await mock.post(path, json={"model": "m", "query": "weather", "documents": documents, "top_n": 1})
    assert [r["index"] for r in top.json()["results"]] == [1]


@pytest.mark.parametrize("model", ["mock-fast", "mock-judge", "anything-at-all"])
async def test_response_model_is_the_model_asked_for(mock: httpx.AsyncClient, model: str) -> None:
    chat_body = chat(PLANNER, "Q2 Q3", model=model)
    assert (await post(mock, chat_body)).json()["model"] == model
    embeddings = await mock.post("/v1/embeddings", json={"model": model, "input": "x"})
    assert embeddings.json()["model"] == model
    ranked = await mock.post("/v1/rerank", json={"model": model, "query": "x", "documents": ["x"]})
    assert ranked.json()["model"] == model


async def test_mock_judge_model_is_answered_from_a_fixture(tmp_path: Path) -> None:
    write_fixtures(
        tmp_path,
        "p",
        "judge.yaml",
        [
            {
                "id": "judge-fails-it",
                "match": {"prompt": "platform.knowledge.judge", "contains": ["unsupported claim"]},
                "respond": {"json": {"result": "fail"}},
            }
        ],
    )
    async for client in serve(tmp_path):
        failing = await post(client, chat(JUDGE, "the answer holds an unsupported claim", model="mock-judge"))
        assert json.loads(content(failing)) == {"result": "fail"}
        assert failing.json()["model"] == "mock-judge"
        unmatched = await post(
            client, chat("<!-- prompt: pack.evaluators.tone@1 -->\nJudge.", "fine", model="mock-judge")
        )
    assert unmatched.status_code == 422
    assert "pack.evaluators.tone" in unmatched.json()["error"]["message"]


async def test_malformed_bodies_are_400_not_a_crash(mock: httpx.AsyncClient) -> None:
    assert (await mock.post("/v1/chat/completions", content=b"not json")).status_code == 400
    assert (await mock.post("/v1/chat/completions", json={"messages": []})).status_code == 400  # no model
    assert (await mock.post("/v1/chat/completions", json={"model": "m", "messages": "x"})).status_code == 400
    assert (await mock.post("/v1/embeddings", json={"model": "m", "input": 5})).status_code == 400
    assert (await mock.post("/v1/rerank", json={"model": "m", "query": "q"})).status_code == 400


async def test_without_fixtures_every_prompt_but_the_classifier_is_unmatched() -> None:
    async for client in serve(None):
        assert (await post(client, chat(PLANNER, "x"))).status_code == 422
        assert (await post(client, chat(CLASSIFY, "x"))).status_code == 200


@pytest.mark.parametrize(
    "fixture",
    [
        {"id": "no-respond", "match": {}},
        {"id": "two-kinds", "respond": {"text": "a", "json": {}}},
        {"id": "unknown-key", "respond": {"text": "a"}, "extra": 1},
        {"id": "bad-match", "match": {"contains": "not a list"}, "respond": {"text": "a"}},
    ],
)
def test_a_malformed_fixture_stops_the_start_and_names_the_file(
    tmp_path: Path, fixture: dict[str, Any]
) -> None:
    write_fixtures(tmp_path, "broken_pack", "bad.yaml", [fixture])
    with pytest.raises(FixtureError, match="broken_pack"):
        create_app(tmp_path)


def test_a_fixture_file_must_be_a_list(tmp_path: Path) -> None:
    directory = tmp_path / "p" / "evaluations" / "fixtures" / "llm"
    directory.mkdir(parents=True)
    (directory / "x.yaml").write_text("id: not-a-list\n", encoding="utf-8")
    with pytest.raises(FixtureError):
        load_fixtures(tmp_path)
