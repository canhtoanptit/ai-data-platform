"""What a test of the model gateway needs around it: profiles in memory, a tenant policy, a recorder that is a
list, a model reply in the wire shape, and a gateway built from them (WP-2.2). Nothing here touches a network
or a database; a test that wants the database passes its own `UsageRecorder`."""

from collections.abc import Mapping
from typing import Any

from aep.common.types import Classification
from aep.models.litellm_gateway import LiteLLMGateway
from aep.models.ports import ModelCallContext, Purpose
from aep.models.profiles import ModelProfile, ProfileRepository, TenantModelPolicy
from aep.models.usage import CallRecorder, ModelCallRecord
from tests.support.determinism import FixedClock

GATEWAY_URL = "http://gateway.test/v1"


def make_profile(
    name: str = "fast-classifier",
    *,
    purpose: str = "chat",
    gateway_model: str | None = None,
    classifications: tuple[Classification, ...] = ("public", "internal"),
    residencies: tuple[str, ...] = ("any",),
    default_params: Mapping[str, Any] | None = None,
    status: str = "active",
    provider_model: str | None = None,
) -> ModelProfile:
    return ModelProfile.model_validate(
        {
            "name": name,
            "gateway_model": gateway_model or name,
            "purpose": purpose,
            "allowed_classifications": list(classifications),
            "allowed_residencies": list(residencies),
            "default_params": dict(default_params or {}),
            "provider_model": provider_model,
            "status": status,
        }
    )


class InMemoryProfiles:
    def __init__(self, *profiles: ModelProfile) -> None:
        self.rows = {p.name: p for p in profiles}
        self.loads = 0

    async def load(self, name: str) -> ModelProfile | None:
        self.loads += 1
        return self.rows.get(name)


class StaticPolicy:
    def __init__(self, policies: Mapping[str, TenantModelPolicy | None] | None = None) -> None:
        self._policies = dict(policies or {})

    async def read(self, tenant_id: str) -> TenantModelPolicy | None:
        return self._policies.get(
            tenant_id, TenantModelPolicy(max_classification_external="restricted", data_residency="any")
        )


class ListRecorder:
    """A `CallRecorder` that keeps what it is given."""

    def __init__(self) -> None:
        self.rows: list[tuple[ModelCallContext, ModelCallRecord]] = []

    async def record(self, ctx: ModelCallContext, call: ModelCallRecord) -> str | None:
        self.rows.append((ctx, call))
        return f"mdl_{len(self.rows)}"


def make_gateway(
    *profiles: ModelProfile,
    policy: StaticPolicy | None = None,
    recorder: CallRecorder | None = None,
    clock: FixedClock | None = None,
    embedding_dim: int = 4,
) -> tuple[LiteLLMGateway, ProfileRepository, InMemoryProfiles]:
    clock = clock or FixedClock()
    source = InMemoryProfiles(*(profiles or (make_profile(),)))
    repository = ProfileRepository(source, clock)
    gateway = LiteLLMGateway(
        base_url=GATEWAY_URL,
        api_key="sk-test-gateway",
        profiles=repository,
        tenant_policy=policy or StaticPolicy(),
        usage=recorder or ListRecorder(),
        clock=clock,
        default_timeout_seconds=5.0,
        embedding_dim=embedding_dim,
    )
    return gateway, repository, source


def make_call_ctx(purpose: Purpose = "intent", tenant_id: str = "acme", **overrides: Any) -> ModelCallContext:
    values: dict[str, Any] = {
        "tenant_id": tenant_id,
        "request_id": "req_00000000000000000000000001",
        "subject_ref": "0123456789abcdef",
        "purpose": purpose,
    }
    return ModelCallContext.model_validate(values | overrides)


def completion(
    content: str | None = "ok",
    *,
    model: str = "mock-fast",
    tool_calls: list[dict[str, Any]] | None = None,
    prompt_tokens: int = 11,
    completion_tokens: int = 3,
    cached: int | None = None,
    finish_reason: str = "stop",
) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    usage: dict[str, Any] = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }
    if cached is not None:
        usage["prompt_tokens_details"] = {"cached_tokens": cached}
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "usage": usage,
    }
