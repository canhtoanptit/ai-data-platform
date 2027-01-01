"""`LiteLLMGateway` with the real profile table and `runtime.model_calls`, the proxy stood in for by respx
(WP-2.2, 03 §5): where the row of a call lands, and what it holds."""

import json
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
import respx

from aep.common.budget import budget_scope
from aep.common.errors import PlatformError
from aep.common.types import ExecutionBudget
from aep.models.litellm_gateway import LiteLLMGateway
from aep.models.ports import ChatMessage, ChatRequest
from aep.models.profiles import DatabaseProfileLoader, ProfileRepository
from aep.models.usage import UsageRecorder
from aep.storage.engine import Engines
from aep.storage.session import tenant_session
from tests.support.db import admin_conn
from tests.support.determinism import FixedClock
from tests.support.models import GATEWAY_URL, StaticPolicy, completion, make_call_ctx

pytestmark = pytest.mark.integration

CHAT = f"{GATEWAY_URL}/chat/completions"


@pytest.fixture
def proxy() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as router:
        yield router


@pytest.fixture
async def gateway(engines: Engines) -> AsyncIterator[LiteLLMGateway]:
    clock = FixedClock()
    built = LiteLLMGateway(
        base_url=GATEWAY_URL,
        api_key="sk-test-gateway",
        profiles=ProfileRepository(DatabaseProfileLoader(engines), clock),
        tenant_policy=StaticPolicy(),
        usage=UsageRecorder(engines),
        clock=clock,
    )
    yield built
    await built.aclose()


def ask(text: str = "a private question") -> ChatRequest:
    return ChatRequest(profile="fast-classifier", messages=[ChatMessage(role="user", content=text)])


async def rows(where: str = "true") -> list[dict[str, Any]]:
    async with admin_conn() as conn:
        cursor = await conn.execute(f"select * from runtime.model_calls where {where} order by created_at")
        names = [column.name for column in cursor.description or []]
        return [dict(zip(names, row, strict=True)) for row in await cursor.fetchall()]


async def test_system_context_call_is_recorded_under_platform(
    gateway: LiteLLMGateway, proxy: respx.MockRouter
) -> None:
    proxy.post(CHAT).respond(200, json=completion("done", model="mock-fast"))
    ctx = make_call_ctx(
        "guard", tenant_id="_platform", request_id=None, prompt_id="platform.guard", prompt_version="1"
    )
    async with budget_scope(ExecutionBudget()):
        await gateway.chat(ask(), ctx)
    (row,) = await rows()
    assert row["tenant_id"] == "_platform"
    assert (row["purpose"], row["profile"], row["provider_model"]) == (
        "guard",
        "fast-classifier",
        "mock-fast",
    )
    assert (row["prompt_id"], row["prompt_version"], row["status"]) == ("platform.guard", "1", "ok")
    assert row["request_id"] is None and row["model_call_id"].startswith("mdl_")


async def test_tenant_call_is_recorded_under_its_tenant_and_holds_no_text(
    gateway: LiteLLMGateway, proxy: respx.MockRouter, engines: Engines
) -> None:
    proxy.post(CHAT).respond(
        200, json=completion("a private answer"), headers={"x-litellm-response-cost": "0.000123"}
    )
    ctx = make_call_ctx("respond", capability_id="weather.forecast", task_id="task_1", agent_run_id="run_01")
    async with budget_scope(ExecutionBudget()):
        await gateway.chat(ask(), ctx)
    (row,) = await rows()
    assert row["tenant_id"] == "acme"
    assert (row["input_tokens"], row["output_tokens"], row["cached_tokens"]) == (11, 3, 0)
    assert str(row["cost_usd"]) == "0.000123"
    assert (row["task_id"], row["agent_run_id"], row["request_id"]) == ("task_1", "run_01", ctx.request_id)
    assert row["content_ref"] is None and row["content_expires_at"] is None
    assert "private" not in json.dumps(row, default=str)

    # Row security: another tenant's session sees nothing of it.
    async with tenant_session(engines, "globex") as conn:
        assert (await conn.exec_driver_sql("select count(*) from runtime.model_calls")).scalar_one() == 0
    async with tenant_session(engines, "acme") as conn:
        assert (await conn.exec_driver_sql("select count(*) from runtime.model_calls")).scalar_one() == 1


async def test_a_failed_call_is_recorded_with_its_code(
    gateway: LiteLLMGateway, proxy: respx.MockRouter
) -> None:
    proxy.post(CHAT).respond(429, json={"error": {"message": "slow"}})
    async with budget_scope(ExecutionBudget()):
        with pytest.raises(PlatformError):
            await gateway.chat(ask(), make_call_ctx())
    (row,) = await rows()
    assert (row["status"], row["error_code"], row["provider_model"], row["input_tokens"]) == (
        "error",
        "model.rate_limited",
        None,
        None,
    )


async def test_a_refused_call_writes_no_row(gateway: LiteLLMGateway, proxy: respx.MockRouter) -> None:
    route = proxy.post(CHAT).respond(200, json=completion())
    async with budget_scope(ExecutionBudget()):
        with pytest.raises(PlatformError):
            await gateway.chat(
                ask().model_copy(update={"data_classification": "restricted"}), make_call_ctx()
            )
    assert route.call_count == 0
    assert await rows() == []
