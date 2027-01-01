"""Stand-ins for a model: a scripted gateway for tests, and the two deterministic functions the mock model
server shares with it (05 §12.4).

`hash_embedding` and `overlap_rerank` are the single implementations: the fake gateway calls them in
process, `aep.devtools.mock_llm` calls them behind `/v1/embeddings` and `/v1/rerank`, so a vector a unit test
computes is the vector the local stack serves.
"""

import hashlib
import itertools
import json
import math
import re
from collections.abc import Callable, Mapping, Sequence

from pydantic import BaseModel, ValidationError

from aep.common.errors import PlatformError
from aep.common.text import fold
from aep.common.types import Classification, JsonValue
from aep.models.ports import (
    ChatMessage,
    ChatRequest,
    ChatResult,
    InputType,
    ModelCallContext,
    T,
    repair_messages,
    validation_errors,
)
from aep.models.prompts import header_prompt_id

DEFAULT_DIMENSION = 1024
_WORDS = re.compile(r"[^\W_]+")


def _words(text: str) -> list[str]:
    return _WORDS.findall(fold(text))


def hash_embedding(text: str, dim: int = DEFAULT_DIMENSION) -> list[float]:
    """A deterministic embedding from word unigrams and bigrams: each token is hashed to an index and a sign,
    the signed counts are summed and the vector is scaled to unit length. Texts that share words land close
    together — enough for retrieval tests to mean something and to be exactly reproducible.

    An empty text, and one whose tokens cancel out, is the fixed unit vector along the first axis.
    """
    if dim < 1:
        raise ValueError("dim must be at least 1")
    words = _words(text)
    tokens = words + [f"{a} {b}" for a, b in itertools.pairwise(words)]
    vector = [0.0] * dim
    for token in tokens:
        digest = hashlib.sha1(token.encode("utf-8"), usedforsecurity=False).digest()
        index = int.from_bytes(digest[:4], "big") % dim
        vector[index] += 1.0 if digest[4] & 1 else -1.0
    norm = math.sqrt(sum(x * x for x in vector))
    if norm == 0.0:
        vector[0] = 1.0
        return vector
    return [x / norm for x in vector]


def overlap_rerank(query: str, documents: Sequence[str]) -> list[float]:
    """A document's score is the share of the query's distinct word tokens (two characters or more) that
    it contains: in [0, 1], 0 for an empty query. Orders passages sensibly and lets a relevance gate be tried
    without a model."""
    wanted = {w for w in _words(query) if len(w) >= 2}
    if not wanted:
        return [0.0] * len(documents)
    return [len(wanted & {w for w in _words(d) if len(w) >= 2}) / len(wanted) for d in documents]


INTENT_PROMPT = "platform.intent.classify"
# What the classifier's reply looks like when it found nothing (05 §3.4): no intent, no entity, no stand-alone
# wording of its own (an empty one means "the message as typed"), no parts. The mock model server's default is
# the same, with the message as its stand-alone wording.
NO_INTENT_REPLY: dict[str, JsonValue] = {
    "intents": [],
    "entities": {},
    "standalone": "",
    "parts": [],
    "language": "en",
}


def is_intent_prompt(request: ChatRequest) -> bool:
    """Whether the request is the classifier's: the first system message's header names its prompt."""
    first = next((m for m in request.messages if m.role == "system"), None)
    return (
        first is not None and first.content is not None and header_prompt_id(first.content) == INTENT_PROMPT
    )


Predicate = Callable[[ChatRequest], bool]
# A string is the reply's text; a mapping or a model is serialised to JSON as the text; an exception is
# raised, so a test can script a provider failure.
Scripted = ChatResult | str | Mapping[str, JsonValue] | BaseModel | Exception


class FakeModelGateway:
    """A scripted `ModelGateway`. `script` is a list of `(predicate(request) -> bool, response)`; the first
    entry whose predicate is true answers. A request nothing matches raises `AssertionError` naming the
    prompt, so a test never passes by accident. Every request and context is kept for assertions.

    `structured` makes the same one repair call the real gateway makes, through `chat`, so a script can
    answer the repair separately. Budget, data policy and usage recording belong to `LiteLLMGateway`; the
    fake does none of them.
    """

    def __init__(
        self, script: Sequence[tuple[Predicate, Scripted]] = (), *, dimension: int = DEFAULT_DIMENSION
    ) -> None:
        self._script = list(script)
        self._dimension = dimension
        self.requests: list[ChatRequest] = []
        self.contexts: list[ModelCallContext] = []
        self.embeddings: list[tuple[list[str], str, InputType]] = []
        self.reranks: list[tuple[str, list[str], str]] = []

    def add(self, predicate: Predicate, response: Scripted) -> None:
        self._script.append((predicate, response))

    async def chat(self, request: ChatRequest, ctx: ModelCallContext) -> ChatResult:
        self.requests.append(request)
        self.contexts.append(ctx)
        for predicate, response in self._script:
            if predicate(request):
                return self._result(response, request)
        raise AssertionError(
            f"FakeModelGateway: no scripted response matches (prompt {_prompt_id(request, ctx)!r}, "
            f"profile {request.profile!r})"
        )

    async def structured(self, request: ChatRequest, schema: type[T], ctx: ModelCallContext) -> T:
        # As the real gateway: a schema the caller supplied is sent as it is (WP-4.3).
        if request.response_schema is None:
            request = request.model_copy(update={"response_schema": schema.model_json_schema()})
        errors = ""
        for attempt in (1, 2):
            result = await self.chat(request, ctx)
            try:
                return schema.model_validate_json(result.content or "")
            except ValidationError as exc:
                errors = validation_errors(exc)
            if attempt == 1:
                request = request.model_copy(
                    update={"messages": repair_messages(request, result.content, errors)}
                )
        raise PlatformError("model.output_invalid", details={"schema": schema.__name__})

    async def embed(
        self,
        texts: list[str],
        profile: str,
        ctx: ModelCallContext,
        *,
        input_type: InputType = "document",
        data_classification: Classification,
    ) -> list[list[float]]:
        # The type is recorded and otherwise ignored: `hash_embedding` is symmetric.
        self.embeddings.append((list(texts), profile, input_type))
        self.contexts.append(ctx)
        return [hash_embedding(t, self._dimension) for t in texts]

    async def rerank(
        self,
        query: str,
        documents: list[str],
        profile: str,
        ctx: ModelCallContext,
        *,
        data_classification: Classification,
    ) -> list[float]:
        self.reranks.append((query, list(documents), profile))
        self.contexts.append(ctx)
        return overlap_rerank(query, documents)

    @staticmethod
    def _result(response: Scripted, request: ChatRequest) -> ChatResult:
        if isinstance(response, Exception):
            raise response
        if isinstance(response, ChatResult):
            return response
        if isinstance(response, str):
            content = response
        elif isinstance(response, BaseModel):
            content = response.model_dump_json()
        else:
            content = json.dumps(response)
        return ChatResult(content=content, finish_reason="stop", provider_model=f"fake:{request.profile}")


def _prompt_id(request: ChatRequest, ctx: ModelCallContext) -> str | None:
    """The prompt named by the first system message's header; failing that, the one the caller says."""
    first: ChatMessage | None = next((m for m in request.messages if m.role == "system"), None)
    from_header = None if first is None or first.content is None else header_prompt_id(first.content)
    return from_header or ctx.prompt_id
