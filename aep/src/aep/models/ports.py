"""The model gateway port (02 §15): every model call in the platform goes through `ModelGateway`.

Nothing outside `aep.models` imports an LLM SDK. A caller names a *profile*, never a provider model; the
gateway checks what may reach it, counts the call against the request's budget and records it.

The two helpers at the end serve every implementation of `structured`: the repair prompt and the one place
that turns a validation failure into text for it — the real gateway and the scripted one repair alike.
"""

from decimal import Decimal
from typing import Literal, Protocol, TypeVar

from pydantic import BaseModel, Field, ValidationError

from aep.common.types import Classification, ContractModel, JsonValue

T = TypeVar("T", bound=BaseModel)

Purpose = Literal[
    "intent", "plan", "agent", "respond", "summarize", "embed", "rerank", "guard", "eval", "query"
]
InputType = Literal["query", "document"]


class FunctionSpec(ContractModel):
    """A function a model may call: the OpenAI `tools[].function` shape."""

    name: str
    description: str = ""
    parameters: dict[str, JsonValue] = Field(default_factory=dict)


class ModelToolCall(ContractModel):
    """A call the *model* asks for. Not the gateway's `ToolCall` of 02 §11.4, which is a platform request.

    `malformed` (02 §15): the provider's text for the arguments was not one JSON object — not JSON, an array,
    or JSON holding a NaN or an infinity. `arguments` is then `{}`, the text is dropped, and the caller that
    can answer the model (the agent loop, 05 §8) does."""

    id: str
    name: str
    arguments: dict[str, JsonValue] = Field(default_factory=dict)
    malformed: bool = False


class ChatMessage(ContractModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str | None = None
    tool_calls: list[ModelToolCall] | None = None
    tool_call_id: str | None = None


class ChatRequest(ContractModel):
    profile: str  # a model profile name, never a provider model id
    messages: list[ChatMessage]
    tools: list[FunctionSpec] = Field(default_factory=list)
    tool_choice: Literal["auto", "required", "none"] | str = "auto"
    temperature: float = 0.0
    max_tokens: int | None = None
    response_schema: dict[str, JsonValue] | None = None  # JSON Schema for structured output
    timeout_seconds: float | None = None
    data_classification: Classification = "internal"


class ModelCallContext(ContractModel):
    tenant_id: str  # `_platform` for a call the platform makes on its own account (WP-2.3)
    request_id: str | None = None
    # Pseudonymous: sha256(tenant_id + ":" + subject_id)[:16], hex. A tenant id holds no colon, so two
    # different pairs never hash the same input.
    subject_ref: str
    purpose: Purpose
    capability_id: str | None = None
    agent_id: str | None = None
    agent_run_id: str | None = None
    prompt_id: str | None = None
    prompt_version: str | None = None
    workflow_id: str | None = None
    task_id: str | None = None


class TokenUsage(ContractModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: Decimal | None = None  # null when the gateway did not report one


class ChatResult(ContractModel):
    content: str | None
    tool_calls: list[ModelToolCall] = Field(default_factory=list)
    finish_reason: str
    provider_model: str
    usage: TokenUsage = Field(default_factory=TokenUsage)
    latency_ms: int = 0


class ModelGateway(Protocol):
    async def chat(self, request: ChatRequest, ctx: ModelCallContext) -> ChatResult: ...

    async def structured(self, request: ChatRequest, schema: type[T], ctx: ModelCallContext) -> T: ...

    async def embed(
        self,
        texts: list[str],
        profile: str,
        ctx: ModelCallContext,
        *,
        input_type: InputType = "document",
        data_classification: Classification,
    ) -> list[list[float]]: ...

    async def rerank(
        self,
        query: str,
        documents: list[str],
        profile: str,
        ctx: ModelCallContext,
        *,
        data_classification: Classification,
    ) -> list[float]: ...


def validation_errors(error: ValidationError) -> str:
    """Where and what, never the offending value: the text goes back to the model, and a value the model
    produced may be text from an outsider (06 §4)."""
    parts = ["/".join(str(p) for p in item["loc"]) + ": " + item["msg"] for item in error.errors()]
    return "; ".join(parts)[:1000]


def repair_messages(request: ChatRequest, reply: str | None, errors: str) -> list[ChatMessage]:
    """The messages of the one repair call (02 §15): the conversation so far, the reply that failed, and the
    fixed instruction as the final user message."""
    return [
        *request.messages,
        ChatMessage(role="assistant", content=reply or ""),
        ChatMessage(
            role="user",
            content=(
                f"Your previous reply did not match the schema: {errors}. Reply with corrected JSON only."
            ),
        ),
    ]
