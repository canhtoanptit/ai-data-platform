"""`LiteLLMGateway`: the `ModelGateway` over the LiteLLM proxy, spoken to with the `openai` package as a plain
HTTP client (ADR-003, 05 §12.1). `litellm` itself is never installed here.

Every call, whatever it is for, takes the same steps: the profile is loaded; the call's data classification
is checked against the profile and the tenant (04 §9.3); the request's remaining budget is checked; the call
is made once, with no retry — retries are the platform's decision, not this client's; a `model_calls` row is
written whether the call worked or not; what it used is added to the request's budget.

The proxy's answer is trusted for nothing. A body that is not the object it should be — whatever the status:
LiteLLM answers an upstream 422 with HTTP 200 and `null` when `drop_params` is on (07 §3.2) — is an
upstream error, `model.unavailable`, never an empty answer. Text the provider wrote is never put in an error.

A tool call whose arguments are not one JSON object — not JSON (an empty text included), an array, or JSON
holding a NaN or an infinity, which Python's parser would otherwise admit — does not fail the reply: `chat`
returns it with `arguments = {}` and `malformed = True` (02 §15), so that the agent loop answers the model and
the model can try again; the text is dropped. `structured`, which has no such conversation, still raises
`model.output_invalid`.
"""

import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, cast

import httpx
import structlog
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    RateLimitError,
)
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from aep.common.budget import current_budget
from aep.common.clock import Clock
from aep.common.errors import PlatformError
from aep.common.types import Classification, JsonValue
from aep.models.ports import (
    ChatMessage,
    ChatRequest,
    ChatResult,
    InputType,
    ModelCallContext,
    ModelToolCall,
    T,
    TokenUsage,
    repair_messages,
    validation_errors,
)
from aep.models.profiles import (
    ModelProfile,
    ProfilePurpose,
    ProfileRepository,
    TenantPolicyReader,
    check_policy,
)
from aep.models.usage import CallRecorder, ModelCallRecord

_log = structlog.get_logger(__name__)

_COST_HEADER = "x-litellm-response-cost"
# The deployment that served the call, `<provider>/<model>`. LiteLLM 1.112.2 puts the *model group* in the
# body's `model` and answers a rerank with no model at all; this header is where the served model is (chat
# and embeddings; a rerank carries none).
_SERVED_HEADER = "x-litellm-model-name"
_BUDGET_ERROR_TYPES = ("budget_exceeded",)


class _Lenient(BaseModel):
    """What is read of the proxy's JSON: the fields used, validated, the rest ignored."""

    model_config = ConfigDict(extra="ignore")


def _refuse_constant(name: str) -> JsonValue:
    raise ValueError(name)


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):  # `1e999` parses as an infinity
        raise ValueError(text)
    return value


def _tool_arguments(text: str) -> dict[str, JsonValue] | None:
    """A tool call's arguments as the provider wrote them, when they are one JSON object with no NaN and no
    infinity (02 §15); None otherwise — the call is then `malformed`."""
    try:
        value = json.loads(text, parse_constant=_refuse_constant, parse_float=_finite)
    except (ValueError, RecursionError):
        return None
    return cast(dict[str, JsonValue], value) if isinstance(value, dict) else None


class _RawFunction(_Lenient):
    name: str
    arguments: str = "{}"


class _RawToolCall(_Lenient):
    id: str
    function: _RawFunction


class _RawMessage(_Lenient):
    content: str | None = None
    tool_calls: list[_RawToolCall] | None = None


class _RawChoice(_Lenient):
    message: _RawMessage
    finish_reason: str | None = None


class _PromptDetails(_Lenient):
    cached_tokens: int | None = None


class _RawUsage(_Lenient):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    prompt_tokens_details: _PromptDetails | None = None


class _RawCompletion(_Lenient):
    model: str
    choices: list[_RawChoice] = Field(min_length=1)
    usage: _RawUsage | None = None


class _RawEmbedding(_Lenient):
    index: int
    embedding: list[float]


class _RawEmbeddings(_Lenient):
    model: str
    data: list[_RawEmbedding]
    usage: _RawUsage | None = None


class _RawRank(_Lenient):
    index: int
    relevance_score: float


class _RerankTokens(_Lenient):
    input_tokens: int = 0
    output_tokens: int = 0


class _RerankMeta(_Lenient):
    tokens: _RerankTokens | None = None


class _RawReranking(_Lenient):
    model: str | None = None
    results: list[_RawRank]
    usage: _RawUsage | None = None
    # What LiteLLM answers for a rerank: the counts are in `meta`, not in `usage`.
    meta: _RerankMeta | None = None


class _RawDeploymentParams(_Lenient):
    model: str


class _RawDeployment(_Lenient):
    model_name: str
    litellm_params: _RawDeploymentParams


class _RawModelInfo(_Lenient):
    data: list[_RawDeployment]


@dataclass(frozen=True)
class _Outcome[R]:
    result: R
    usage: TokenUsage
    provider_model: str | None


def _unavailable(reason: str) -> PlatformError:
    # `reason` is ours (a fixed word), never the provider's text.
    return PlatformError("model.unavailable", details={"reason": reason})


def _cost(headers: httpx.Headers) -> Decimal | None:
    raw = headers.get(_COST_HEADER)
    if raw is None:
        return None
    try:
        cost = Decimal(raw)
    except InvalidOperation:
        return None
    return cost if cost.is_finite() and cost >= 0 else None


def _served_model(headers: httpx.Headers, reported: str | None) -> str | None:
    """The model that answered, as the pin of a profile names it: the deployment's name without its provider
    prefix (`openai/mock-fast` is pinned as `mock-fast`); failing that, what the body reported; else
    unknown."""
    named: str | None = headers.get(_SERVED_HEADER)
    if named:
        return named.split("/", 1)[1] if "/" in named else named
    return reported


def _is_budget_error(exc: APIStatusError) -> bool:
    body = exc.body
    if isinstance(body, Mapping) and isinstance(body.get("error"), Mapping):
        body = body["error"]
    return isinstance(body, Mapping) and any(str(body.get("type", "")) == t for t in _BUDGET_ERROR_TYPES)


def _logistic(x: float) -> float:
    # Stable for large magnitudes: exp is only ever taken of a non-positive number.
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    e = math.exp(x)
    return e / (1.0 + e)


class LiteLLMGateway:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        profiles: ProfileRepository,
        tenant_policy: TenantPolicyReader,
        usage: CallRecorder,
        clock: Clock,
        default_timeout_seconds: float = 30.0,
        embedding_dim: int = 1024,
    ) -> None:
        # No retries: a second attempt is for the caller to decide, with its budget in view.
        self._proxy = AsyncOpenAI(
            base_url=base_url, api_key=api_key, max_retries=0, timeout=default_timeout_seconds
        )
        self._profiles = profiles
        self._policy = tenant_policy
        self._usage = usage
        self._clock = clock
        self._default_timeout = default_timeout_seconds
        self._embedding_dim = embedding_dim

    async def aclose(self) -> None:
        await self._proxy.close()

    # --- the port ---------------------------------------------------------------------------------------

    async def chat(self, request: ChatRequest, ctx: ModelCallContext) -> ChatResult:
        profile = await self._admit(request.profile, ("chat", "vision"), request.data_classification, ctx)
        body = self._chat_body(request, profile, ctx)
        outcome = await self._call(
            profile,
            ctx,
            "/chat/completions",
            body,
            self._timeout(request.timeout_seconds, profile),
            self._parse_chat,
        )
        update: dict[str, Any] = {"usage": outcome.usage}
        if outcome.provider_model is not None:
            update["provider_model"] = outcome.provider_model
        return outcome.result.model_copy(update=update)

    async def structured(self, request: ChatRequest, schema: type[T], ctx: ModelCallContext) -> T:
        """Validate the reply against `schema`; on a failure make exactly one repair call that carries the
        errors. A second failure is `model.output_invalid`. A reply is never handed on unvalidated.

        The schema sent is the request's own `response_schema` when the caller supplied one — a narrower
        rendering of `schema`, such as the planner's with its capability ids as an `enum` (WP-4.3) — and
        otherwise the one `schema` generates. The reply is validated against `schema` either way."""
        if request.response_schema is None:
            request = request.model_copy(update={"response_schema": schema.model_json_schema()})
        result = await self.chat(request, ctx)
        try:
            return schema.model_validate_json(result.content or "")
        except ValidationError as exc:
            errors = validation_errors(exc)
        repair = request.model_copy(update={"messages": repair_messages(request, result.content, errors)})
        result = await self.chat(repair, ctx)
        try:
            return schema.model_validate_json(result.content or "")
        except ValidationError:
            raise PlatformError("model.output_invalid", details={"schema": schema.__name__}) from None

    async def embed(
        self,
        texts: list[str],
        profile: str,
        ctx: ModelCallContext,
        *,
        input_type: InputType = "document",
        data_classification: Classification,
    ) -> list[list[float]]:
        if not texts:
            return []
        row = await self._admit(profile, ("embedding",), data_classification, ctx)
        # A model that encodes a question and a passage differently needs its prefix; `bge-m3` needs neither.
        prefix = row.default_params.get(f"{input_type}_prefix")
        sent = [f"{prefix}{t}" for t in texts] if isinstance(prefix, str) and prefix else list(texts)
        body: dict[str, JsonValue] = {
            "model": row.gateway_model,
            "input": list(sent),
            "encoding_format": "float",
            "user": ctx.subject_ref,
        }
        outcome = await self._call(
            row, ctx, "/embeddings", body, self._timeout(None, row), self._embeddings_parser(len(texts))
        )
        return outcome.result

    async def rerank(
        self,
        query: str,
        documents: list[str],
        profile: str,
        ctx: ModelCallContext,
        *,
        data_classification: Classification,
    ) -> list[float]:
        if not documents:
            return []
        row = await self._admit(profile, ("rerank",), data_classification, ctx)
        body: dict[str, JsonValue] = {
            "model": row.gateway_model,
            "query": query,
            "documents": list(documents),
        }
        outcome = await self._call(
            row, ctx, "/rerank", body, self._timeout(None, row), self._rerank_parser(len(documents))
        )
        return outcome.result

    async def configured_models(self) -> dict[str, str]:
        """What the proxy says each model group is configured with: group -> model, the provider prefix
        dropped (`openai/mock-fast` is `mock-fast`), from `GET /v1/model/info`. A group listed more than once
        (load balancing or failover inside a profile, 07 §3.3) maps to its distinct models, sorted and joined
        with `,`, so the answer is the same whatever order the proxy lists them in and never hides a second
        model. Unreachable, refused or malformed is `model.unavailable`. No budget, no `model_calls` row: this
        is a question about configuration, not a model call."""
        response = await self._send("/model/info", None, {}, self._default_timeout)
        try:
            info = _RawModelInfo.model_validate(self._json(response))
        except ValidationError:
            raise _unavailable("not_model_info") from None
        found: dict[str, set[str]] = {}
        for entry in info.data:
            model = entry.litellm_params.model
            found.setdefault(entry.model_name, set()).add(model.split("/", 1)[1] if "/" in model else model)
        return {group: ",".join(sorted(models)) for group, models in sorted(found.items())}

    # --- before a call ----------------------------------------------------------------------------------

    async def _admit(
        self,
        name: str,
        purposes: tuple[ProfilePurpose, ...],
        classification: Classification,
        ctx: ModelCallContext,
    ) -> ModelProfile:
        """The profile, if this call may be made: the right kind of profile, data it may receive, budget left.
        Nothing is sent, and no row is written, for a call that is refused here."""
        profile = await self._profiles.get(name)
        if profile.purpose not in purposes:
            # A caller asking an embedding profile to chat is a bug in the caller, not a policy decision.
            raise PlatformError(
                "internal.error",
                f"Model profile {name!r} is a {profile.purpose} profile.",
                details={"profile": name},
            )
        check_policy(profile, classification, await self._policy.read(ctx.tenant_id))
        current_budget().before_model_call()
        return profile

    def _timeout(self, requested: float | None, profile: ModelProfile) -> float:
        if requested is not None:
            return requested
        configured = profile.default_params.get("timeout_s")
        if isinstance(configured, int | float) and not isinstance(configured, bool) and configured > 0:
            return float(configured)
        return self._default_timeout

    # --- making the call --------------------------------------------------------------------------------

    async def _call[R](
        self,
        profile: ModelProfile,
        ctx: ModelCallContext,
        path: str,
        body: Mapping[str, JsonValue],
        timeout_seconds: float,
        parse: Callable[[object], _Outcome[R]],
    ) -> _Outcome[R]:
        started = self._clock.now()
        try:
            response = await self._post(path, body, self._headers(ctx), timeout_seconds)
            outcome = parse(self._json(response))
            cost = _cost(response.headers)
        except PlatformError as exc:
            await self._finish_error(profile, ctx, started, exc)
            raise
        usage = outcome.usage.model_copy(update={"cost_usd": cost})
        served = _served_model(response.headers, outcome.provider_model)
        await self._usage.record(
            ctx,
            ModelCallRecord(
                profile=profile.name,
                status="ok",
                latency_ms=self._elapsed_ms(started),
                provider_model=served,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cached_tokens=usage.cached_tokens,
                cost_usd=cost,
            ),
        )
        current_budget().record_model_call(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cached_tokens=usage.cached_tokens,
            cost_usd=cost or Decimal("0"),
        )
        return _Outcome(outcome.result, usage, served)

    async def _finish_error(
        self, profile: ModelProfile, ctx: ModelCallContext, started: Any, error: PlatformError
    ) -> None:
        # A call that failed was still made: it takes a place in the budget, so a loop of failures ends.
        await self._usage.record(
            ctx,
            ModelCallRecord(
                profile=profile.name,
                status="error",
                latency_ms=self._elapsed_ms(started),
                error_code=error.code,
            ),
        )
        current_budget().record_model_call()

    def _elapsed_ms(self, started: Any) -> int:
        return max(0, int((self._clock.now() - started).total_seconds() * 1000))

    async def _post(
        self, path: str, body: Mapping[str, JsonValue], headers: dict[str, str], timeout_seconds: float
    ) -> httpx.Response:
        return await self._send(path, body, headers, timeout_seconds)

    async def _send(
        self,
        path: str,
        body: Mapping[str, JsonValue] | None,
        headers: dict[str, str],
        timeout_seconds: float,
    ) -> httpx.Response:
        """One request to the proxy (a POST with a body, a GET without), every failure a `PlatformError`."""
        options: Any = {"headers": headers, "timeout": timeout_seconds}
        try:
            if body is None:
                return cast(
                    httpx.Response, await self._proxy.get(path, cast_to=httpx.Response, options=options)
                )
            return cast(
                httpx.Response,
                await self._proxy.post(path, cast_to=httpx.Response, body=dict(body), options=options),
            )
        except RateLimitError:
            raise PlatformError("model.rate_limited") from None
        except APITimeoutError:
            raise _unavailable("timeout") from None
        except APIConnectionError:
            raise _unavailable("connection") from None
        except APIStatusError as exc:
            if 400 <= exc.status_code < 500 and _is_budget_error(exc):
                raise PlatformError("budget.exhausted", details={"limit": "gateway"}) from None
            raise _unavailable(f"status_{exc.status_code}") from None
        except PlatformError:
            raise
        except Exception as exc:
            _log.error("model.call_failed", error=type(exc).__name__)
            raise _unavailable("transport") from None

    @staticmethod
    def _json(response: httpx.Response) -> object:
        try:
            return cast(object, response.json())
        except ValueError:
            raise _unavailable("not_json") from None

    @staticmethod
    def _headers(ctx: ModelCallContext) -> dict[str, str]:
        tags = [f"tenant:{ctx.tenant_id}", f"purpose:{ctx.purpose}"]
        if ctx.capability_id:
            tags.append(f"capability:{ctx.capability_id}")
        headers = {
            "x-litellm-tags": ",".join(tags),
            "x-litellm-spend-logs-metadata": json.dumps(
                {"request_id": ctx.request_id, "tenant_id": ctx.tenant_id, "workflow_id": ctx.workflow_id},
                separators=(",", ":"),
            ),
        }
        if ctx.request_id:
            headers["x-litellm-trace-id"] = ctx.request_id
        return headers

    # --- the bodies and what comes back -----------------------------------------------------------------

    @staticmethod
    def _chat_body(
        request: ChatRequest, profile: ModelProfile, ctx: ModelCallContext
    ) -> dict[str, JsonValue]:
        body: dict[str, JsonValue] = {
            "model": profile.gateway_model,
            "messages": [_message(m) for m in request.messages],
            "temperature": request.temperature,
            "user": ctx.subject_ref,
        }
        max_tokens = request.max_tokens
        if max_tokens is None:
            configured = profile.default_params.get("max_tokens")
            if isinstance(configured, int) and not isinstance(configured, bool):
                max_tokens = configured
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        if request.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
                }
                for t in request.tools
            ]
            choice = request.tool_choice
            body["tool_choice"] = (
                choice
                if choice in ("auto", "required", "none")
                else {"type": "function", "function": {"name": choice}}
            )
        if request.response_schema is not None:
            title = request.response_schema.get("title")
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": title if isinstance(title, str) else "response",
                    "schema": request.response_schema,
                    "strict": True,
                },
            }
        return body

    @staticmethod
    def _parse_chat(raw: object) -> _Outcome[ChatResult]:
        try:
            completion = _RawCompletion.model_validate(raw)
        except ValidationError:
            raise _unavailable("not_a_completion") from None
        choice = completion.choices[0]
        calls: list[ModelToolCall] = []
        for raw_call in choice.message.tool_calls or []:
            arguments = _tool_arguments(raw_call.function.arguments)
            calls.append(
                ModelToolCall(
                    id=raw_call.id,
                    name=raw_call.function.name,
                    arguments=arguments if arguments is not None else {},
                    malformed=arguments is None,
                )
            )
        usage = _usage(completion.usage)
        result = ChatResult(
            content=choice.message.content,
            tool_calls=calls,
            finish_reason=choice.finish_reason or "stop",
            provider_model=completion.model,
            usage=usage,
        )
        return _Outcome(result, usage, completion.model)

    def _embeddings_parser(self, expected: int) -> Callable[[object], _Outcome[list[list[float]]]]:
        dimension = self._embedding_dim

        def parse(raw: object) -> _Outcome[list[list[float]]]:
            try:
                parsed = _RawEmbeddings.model_validate(raw)
            except ValidationError:
                raise _unavailable("not_embeddings") from None
            ordered = sorted(parsed.data, key=lambda item: item.index)
            if [item.index for item in ordered] != list(range(expected)):
                raise _unavailable("embedding_count")
            if any(len(item.embedding) != dimension for item in ordered):
                # The platform's index holds one dimension; a model that answers another cannot be used.
                raise _unavailable("embedding_dimension")
            return _Outcome([item.embedding for item in ordered], _usage(parsed.usage), parsed.model)

        return parse

    @staticmethod
    def _rerank_parser(expected: int) -> Callable[[object], _Outcome[list[float]]]:
        def parse(raw: object) -> _Outcome[list[float]]:
            try:
                parsed = _RawReranking.model_validate(raw)
            except ValidationError:
                raise _unavailable("not_a_reranking") from None
            scores: dict[int, float] = {}
            for item in parsed.results:
                if (
                    not 0 <= item.index < expected
                    or item.index in scores
                    or not math.isfinite(item.relevance_score)
                ):
                    raise _unavailable("rerank_results")
                scores[item.index] = item.relevance_score
            if len(scores) != expected:
                raise _unavailable("rerank_results")
            ordered = [scores[i] for i in range(expected)]
            # Callers compare scores with stored thresholds (02 §14.7), so the range is part of the contract.
            if any(not 0.0 <= s <= 1.0 for s in ordered):
                ordered = [_logistic(s) for s in ordered]
            usage = _usage(parsed.usage)
            if parsed.usage is None and parsed.meta is not None and parsed.meta.tokens is not None:
                usage = TokenUsage(
                    input_tokens=parsed.meta.tokens.input_tokens,
                    output_tokens=parsed.meta.tokens.output_tokens,
                )
            return _Outcome(ordered, usage, parsed.model)

        return parse


def _usage(raw: _RawUsage | None) -> TokenUsage:
    if raw is None:
        return TokenUsage()
    cached = 0 if raw.prompt_tokens_details is None else raw.prompt_tokens_details.cached_tokens or 0
    # A rerank model reports its input as `total_tokens` alone.
    return TokenUsage(
        input_tokens=raw.prompt_tokens or raw.total_tokens,
        output_tokens=raw.completion_tokens,
        cached_tokens=cached,
    )


def _message(message: ChatMessage) -> dict[str, JsonValue]:
    out: dict[str, JsonValue] = {"role": message.role, "content": message.content}
    if message.tool_calls:
        out["tool_calls"] = [
            {
                "id": c.id,
                "type": "function",
                "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
            }
            for c in message.tool_calls
        ]
    if message.tool_call_id is not None:
        out["tool_call_id"] = message.tool_call_id
    return out
