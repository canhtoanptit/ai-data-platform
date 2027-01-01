"""A mock OpenAI-compatible model server for the local stack and end-to-end tests (05 §12.4).

It sits **behind LiteLLM** as the upstream of every model profile when no provider key is configured, so the
platform's real gateway path — keys, budgets, callbacks — is exercised without a model.

- `/v1/chat/completions` answers from fixture files, `evaluations/fixtures/llm/*.yaml` under each
  `--fixtures` directory (given more than once if need be; one per pack): the prompt is the id in the header
  comment of the first system message, `contains` and `absent` are tested, case-insensitively, against the
  concatenated content of every message after it, and the first fixture to match answers — directories in the
  order given, files in name order, fixtures in file order. With none, the prompt `platform.intent.classify`
  gets "no intent" and any other gets HTTP 422 naming the prompt, so a missing fixture is loud. A judge is a
  chat model like any other (`mock-judge`).
- `/v1/embeddings` returns `hash_embedding` vectors, `/v1/rerank` and `/rerank` the `overlap_rerank` scores.
- Every response carries, as its `model`, the model the request asked for, so the gateway reports it as the
  provider's model and the served-model check finds no mismatch (02 §15).
- `usage` is realistic: characters divided by four, rounded up.

    python -m aep.devtools.mock_llm --port 8090 --fixtures /srv/domain_packs --fixtures /srv/extra_fixtures
"""

import argparse
import base64
import json
import math
import struct
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import uvicorn
import yaml
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from aep.models.fake import DEFAULT_DIMENSION, hash_embedding, overlap_rerank
from aep.models.prompts import header_prompt_id

# The upstream error LiteLLM passes on. A test looks for this text to prove a profile routes here.
NO_FIXTURE_MESSAGE = "no fixture matched"
INTENT_PROMPT = "platform.intent.classify"
FIXTURE_GLOB = "**/evaluations/fixtures/llm/*.yaml"
_STANDALONE_LIMIT = 300


class FixtureError(ValueError):
    """A fixture file the server cannot use: it names the file and the fixture, and stops the start."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Match(_Strict):
    prompt: str | None = None
    contains: list[str] = Field(default_factory=list)
    absent: list[str] = Field(default_factory=list)


class ToolCallReply(_Strict):
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class Respond(_Strict):
    json_: Any = Field(default=None, alias="json")
    text: str | None = None
    tool_calls: list[ToolCallReply] | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> "Respond":
        given = [
            self.json_ is not None,
            self.text is not None,
            self.tool_calls is not None,
        ]
        if sum(given) != 1:
            raise ValueError("respond takes exactly one of json, text, tool_calls")
        return self


class Fixture(_Strict):
    id: str
    match: Match = Field(default_factory=Match)
    respond: Respond


def load_fixtures(root: Path | Sequence[Path] | None) -> list[Fixture]:
    """Every fixture under `root` — one directory, several or none — in the order they are tried: the
    directories in the order given, the files of one in name order."""
    if root is None:
        return []
    roots = [root] if isinstance(root, Path) else list(root)
    fixtures: list[Fixture] = []
    for directory in roots:
        fixtures.extend(_load_directory(directory))
    return fixtures


def _load_directory(root: Path) -> list[Fixture]:
    if not root.is_dir():
        return []
    fixtures: list[Fixture] = []
    for path in sorted(root.glob(FIXTURE_GLOB)):
        try:
            document = yaml.safe_load(path.read_text(encoding="utf-8")) or []
            if not isinstance(document, list):
                raise FixtureError("a fixture file is a list of fixtures")
            for index, entry in enumerate(document):
                try:
                    fixtures.append(Fixture.model_validate(entry))
                except ValidationError as exc:
                    raise FixtureError(f"fixture #{index + 1}: {exc.errors()[0]['msg']}") from None
        except (FixtureError, yaml.YAMLError) as exc:
            raise FixtureError(f"{path}: {exc}") from None
    return fixtures


# --- reading a chat request -------------------------------------------------------------------------------


def _text(content: object) -> str:
    """The text of a message's `content`: a string, or the text parts of a list of parts."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            part["text"] for part in content if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
    return ""


class _Chat:
    def __init__(self, body: dict[str, Any]) -> None:
        messages = body.get("messages")
        if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
            raise ValueError("messages must be a list of objects")
        self.messages: list[dict[str, Any]] = messages
        system = next((i for i, m in enumerate(messages) if m.get("role") == "system"), None)
        self.prompt = None if system is None else header_prompt_id(_text(messages[system].get("content")))
        rest = messages if system is None else messages[system + 1 :]
        self.body_text = "\n".join(_text(m.get("content")) for m in rest).lower()
        self.input_chars = sum(len(_text(m.get("content"))) for m in messages)

    @property
    def last_user_text(self) -> str:
        users = [_text(m.get("content")) for m in self.messages if m.get("role") == "user"]
        return users[-1] if users else ""


def _matches(fixture: Fixture, chat: _Chat) -> bool:
    match = fixture.match
    if match.prompt is not None and match.prompt != chat.prompt:
        return False
    return all(s.lower() in chat.body_text for s in match.contains) and not any(
        s.lower() in chat.body_text for s in match.absent
    )


def _tokens(characters: int) -> int:
    return math.ceil(characters / 4)


def _no_intent(chat: _Chat) -> Respond:
    # What the classifier's output looks like when it found nothing (05 §3.4): no intent, no entity, the
    # message as its own standalone wording. The last user message is the message itself: the classifier sends
    # the candidates first and the person's words last (WP-2.3), and every key of `ModelIntentOutput` is here.
    reply = {
        "intents": [],
        "entities": {},
        "standalone": chat.last_user_text[:_STANDALONE_LIMIT],
        "parts": [],
        "language": "en",
    }
    return Respond.model_validate({"json": reply})


def _completion(model: str, chat: _Chat, reply: Respond, counter: int) -> dict[str, Any]:
    message: dict[str, Any]
    finish = "stop"
    if reply.tool_calls is not None:
        finish = "tool_calls"
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": f"call_mock_{counter}_{i}",
                    "type": "function",
                    "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
                }
                for i, call in enumerate(reply.tool_calls)
            ],
        }
        output_chars = sum(
            len(c["function"]["arguments"]) + len(c["function"]["name"]) for c in message["tool_calls"]
        )
    else:
        content = reply.text if reply.text is not None else json.dumps(reply.json_, ensure_ascii=False)
        message = {"role": "assistant", "content": content}
        output_chars = len(content)
    prompt_tokens, completion_tokens = _tokens(chat.input_chars), _tokens(output_chars)
    return {
        "id": f"chatcmpl-mock-{counter}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def _error(status: int, message: str, kind: str = "invalid_request_error") -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"message": message, "type": kind}})


async def _json_body(request: Request) -> dict[str, Any] | None:
    try:
        body = await request.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _model_name(body: dict[str, Any]) -> str | None:
    model = body.get("model")
    return model if isinstance(model, str) and model else None


def _encode(vector: list[float], encoding: Literal["float", "base64"]) -> list[float] | str:
    if encoding == "float":
        return vector
    return base64.b64encode(struct.pack(f"<{len(vector)}f", *vector)).decode("ascii")


def create_app(fixtures_dir: Path | Sequence[Path] | None = None) -> FastAPI:
    """Build the server. Fixtures are read once, here: a malformed file stops the start."""
    app = FastAPI(title="aep mock model server", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.fixtures_dir = fixtures_dir
    fixtures = load_fixtures(fixtures_dir)
    app.state.fixtures = fixtures
    served = {"count": 0}

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request) -> JSONResponse:
        body = await _json_body(request)
        model = None if body is None else _model_name(body)
        if body is None or model is None:
            return _error(400, "the body must be a JSON object with a model")
        try:
            chat = _Chat(body)
        except ValueError as exc:
            return _error(400, str(exc))
        reply = next((f.respond for f in fixtures if _matches(f, chat)), None)
        if reply is None and chat.prompt == INTENT_PROMPT:
            reply = _no_intent(chat)
        if reply is None:
            # 422 rather than 404: the route exists and the request was understood; nothing scripted
            # answers it.
            return _error(422, f"{NO_FIXTURE_MESSAGE} for prompt {chat.prompt or '(none)'}")
        served["count"] += 1
        return JSONResponse(_completion(model, chat, reply, served["count"]))

    @app.post("/v1/embeddings")
    async def embeddings(request: Request) -> JSONResponse:
        body = await _json_body(request)
        model = None if body is None else _model_name(body)
        if body is None or model is None:
            return _error(400, "the body must be a JSON object with a model")
        raw = body.get("input")
        texts = [raw] if isinstance(raw, str) else raw
        if not isinstance(texts, list) or not all(isinstance(t, str) for t in texts):
            return _error(400, "input must be a string or a list of strings")
        dimensions = body.get("dimensions")
        dim = dimensions if isinstance(dimensions, int) and dimensions > 0 else DEFAULT_DIMENSION
        encoding: Literal["float", "base64"] = (
            "base64" if body.get("encoding_format") == "base64" else "float"
        )
        tokens = _tokens(sum(len(t) for t in texts))
        return JSONResponse(
            {
                "object": "list",
                "model": model,
                "data": [
                    {
                        "object": "embedding",
                        "index": i,
                        "embedding": _encode(hash_embedding(t, dim), encoding),
                    }
                    for i, t in enumerate(texts)
                ],
                "usage": {"prompt_tokens": tokens, "total_tokens": tokens},
            }
        )

    async def rerank(request: Request) -> JSONResponse:
        body = await _json_body(request)
        model = None if body is None else _model_name(body)
        query = None if body is None else body.get("query")
        documents = None if body is None else body.get("documents")
        if body is None or model is None or not isinstance(query, str) or not isinstance(documents, list):
            return _error(400, "the body must carry model, query and documents")
        texts = [
            d if isinstance(d, str) else d.get("text") if isinstance(d, dict) else None for d in documents
        ]
        if not all(isinstance(t, str) for t in texts):
            return _error(400, "every document is a string or an object with a text")
        scores = overlap_rerank(query, [str(t) for t in texts])
        ranked = sorted(
            range(len(scores)), key=lambda i: (-scores[i], i)
        )  # as a reranker answers: best first
        top_n = body.get("top_n")
        if isinstance(top_n, int) and top_n > 0:
            ranked = ranked[:top_n]
        tokens = _tokens(len(query) + sum(len(str(t)) for t in texts))
        return JSONResponse(
            {
                "id": "rerank-mock",
                "object": "rerank",
                "model": model,
                "results": [{"index": i, "relevance_score": scores[i]} for i in ranked],
                "usage": {"prompt_tokens": tokens, "total_tokens": tokens},
            }
        )

    # LiteLLM forwards a rerank to `<api_base>/rerank`, and a direct client may use either path.
    app.add_api_route("/v1/rerank", rerank, methods=["POST"])
    app.add_api_route("/rerank", rerank, methods=["POST"])

    return app


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="python -m aep.devtools.mock_llm", description="A mock OpenAI-compatible model server."
    )
    # All interfaces by default: it runs in a container, reached by LiteLLM through the compose network.
    parser.add_argument("--host", default="0.0.0.0", help="address to bind (default: all interfaces)")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument(
        "--fixtures",
        type=Path,
        action="append",
        default=None,
        help="a directory holding packs; may be given more than once, read in the order given",
    )
    args = parser.parse_args(argv)
    uvicorn.run(create_app(args.fixtures), host=args.host, port=args.port, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
