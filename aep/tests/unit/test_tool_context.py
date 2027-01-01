"""`PlatformToolContext` (02 §11.2, WP-3.2): each door narrowed to what the manifest declares; and the
rate limiter's fail-open path, which needs no Valkey to prove."""

from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog
from redis.asyncio import Redis

from aep.common.errors import PlatformError
from aep.common.hosts import DeploymentHosts
from aep.common.secrets import EnvSecretResolver
from aep.common.types import Actor
from aep.observability import counters
from aep.registry.views import ToolView
from aep.sdk.tools import ToolError
from aep.tools.context import PlatformToolContext
from aep.tools.egress import EgressTransport
from aep.tools.models import ToolCall, ToolResult
from aep.tools.ratelimit import FAILOPEN_COUNTER, ToolRateLimiter
from tests.support.context import make_ctx
from tests.support.determinism import FixedClock
from tests.support.registry import registry_with

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
OPERATOR = DeploymentHosts(first_party_hosts=["api"], internal_hosts=["localhost"])
# Values set for references of other scopes, so a refusal cannot be mistaken for a missing variable.
OTHER_SCOPES = {
    "AEP_SECRET_PACK_OTHER_PACK__API_KEY": "made-up-other-pack",
    "AEP_SECRET_TENANT_ACME__API_KEY": "made-up-tenant",
    "AEP_SECRET_PLATFORM__API_KEY": "made-up-platform",
}
VALUE = "made-up-api-key-0003"


def http_tool(**update: Any) -> ToolView:
    snapshot = registry_with(FIXTURES / "testing_pack", trust_tier="trusted_in_process")
    tool = snapshot.tool("testing.http_get", 1)
    assert tool is not None
    return tool.model_copy(update=update)


class Issuer:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.minted: list[dict[str, Any]] = []

    def mint(self, **kw: Any) -> str:
        if self.fail:
            raise PlatformError(
                "tool.upstream_unavailable", details={"reason": "transaction_tokens_unavailable"}
            )
        self.minted.append(kw)
        return "token-for-" + kw["audience"]


def context(
    tool: ToolView | None = None, *, issuer: Issuer | None = None, egress: Any = None
) -> PlatformToolContext:
    clock = FixedClock()
    ctx = make_ctx()
    made: list[dict[str, Any]] = []

    def factory(allowed: Any, **kw: Any) -> httpx.AsyncClient:
        made.append({"allowed": list(allowed), **kw})
        return httpx.AsyncClient()

    instance = PlatformToolContext(
        tool=tool or http_tool(),
        ctx=ctx,
        actor_chain=[*ctx.actor_chain, Actor(type="tool", id="testing.http_get", version="1.0.0")],
        capability_id="testing.http_get.run",
        tool_execution_id="tex_1",
        idempotency_key="idem_1",
        config={"region": "eu", "nested": {"a": 1}},
        deadline=clock.now() + timedelta(seconds=5),
        seconds=5.0,
        clock=clock,
        secrets=EnvSecretResolver({"AEP_SECRET_PACK_TESTING_PACK__API_KEY": VALUE, **OTHER_SCOPES}),
        tokens=issuer or Issuer(),
        egress=egress or factory,
        hosts=OPERATOR,
        proxy="http://proxy.internal:3128",
        max_bytes=1234,
        connector_headers={"X-Api-Key": VALUE},
    )
    instance.made = made  # type: ignore[attr-defined]
    return instance


async def test_facts_of_the_call() -> None:
    tool_ctx = context()
    assert (tool_ctx.tenant_id, tool_ctx.idempotency_key, tool_ctx.locale, tool_ctx.timezone) == (
        "acme",
        "idem_1",
        "en",
        "UTC",
    )
    assert tool_ctx.request_id.startswith("req_") and tool_ctx.now() == FixedClock().now()
    assert tool_ctx.deadline == FixedClock().now() + timedelta(seconds=5)
    assert tool_ctx.actor_chain[-1].type == "tool" and tool_ctx.actor_chain[0].type == "user"
    # The subject is the pseudonymous id and granted facts: no name, no e-mail, no token.
    subject = tool_ctx.subject.model_dump()
    assert set(subject) == {"id", "type", "roles", "groups", "attributes"} and "employee" in subject["roles"]
    assert tool_ctx.connector_headers["X-Api-Key"] == VALUE


async def test_config_is_a_copy_the_tool_cannot_change() -> None:
    tool_ctx = context()
    with pytest.raises(TypeError):
        tool_ctx.config["region"] = "us"  # type: ignore[index]
    nested = tool_ctx.config["nested"]
    assert isinstance(nested, dict)
    nested["a"] = 2  # a deep copy: the next call's context is built again from the registry
    assert context().config["nested"] == {"a": 1}


async def test_the_http_door_is_the_egress_client_for_the_manifests_hosts() -> None:
    tool_ctx = context()
    client = tool_ctx.http
    assert tool_ctx.http is client  # built once, on first use
    [made] = tool_ctx.made  # type: ignore[attr-defined]
    assert made == {
        "allowed": ["api.testing.example"],
        "hosts": OPERATOR,
        "deadline": 5.0,
        "max_bytes": 1234,
        "proxy": "http://proxy.internal:3128",
        "side_effect": False,
        "follow_redirects": True,
        "credential_headers": ["X-Api-Key"],  # dropped on a redirect to another origin
    }
    await tool_ctx.aclose()
    assert client.is_closed
    await tool_ctx.aclose()  # closing twice is harmless


async def test_the_real_egress_factory_is_the_default_shape() -> None:
    from aep.tools.egress import build_egress_client

    tool_ctx = context(egress=build_egress_client)
    assert isinstance(tool_ctx.http._transport, EgressTransport)
    await tool_ctx.aclose()


async def test_only_declared_secrets() -> None:
    tool_ctx = context()
    with structlog.testing.capture_logs() as logs:
        assert (await tool_ctx.secret("api_key")).get_secret_value() == VALUE
        with pytest.raises(ToolError) as undeclared:
            await tool_ctx.secret("root_password")
    assert undeclared.value.code == "tool.upstream_error" and undeclared.value.details == {
        "reason": "secret_not_declared"
    }
    assert logs[-1]["secret"] == "root_password" and VALUE not in str(logs)
    missing = context(http_tool(secrets={"api_key": "secret://pack.testing_pack/not_set"}))
    with pytest.raises(ToolError) as unavailable:
        await missing.secret("api_key")
    assert unavailable.value.code == "tool.upstream_unavailable" and unavailable.value.details == {
        "reason": "secret_missing"
    }


@pytest.mark.parametrize(
    "ref",
    [
        "secret://pack.other_pack/api_key",  # another pack's
        "secret://tenant.acme/api_key",  # a tenant's
        "secret://platform/api_key",  # the platform's
        "secret://testing/api_key",  # a bare scope: nobody's
    ],
)
async def test_a_secret_of_another_scope_is_never_resolved(ref: str) -> None:
    """Declared in the manifest, set in the environment — and still refused: the value is another owner's
    (04 §9.5). The resolver is never asked."""
    asked: list[str] = []

    class Recording(EnvSecretResolver):
        async def resolve(self, ref: str) -> Any:
            asked.append(ref)
            return await super().resolve(ref)

    tool_ctx = context(http_tool(secrets={"api_key": ref}))
    tool_ctx._secrets = Recording({**OTHER_SCOPES})  # type: ignore[attr-defined]
    with structlog.testing.capture_logs() as logs, pytest.raises(ToolError) as refused:
        await tool_ctx.secret("api_key")
    assert refused.value.code == "tool.upstream_unavailable" and refused.value.details == {
        "reason": "secret_scope"
    }
    assert asked == [] and logs[-1]["event"] == "tool.secret_scope_refused" and "made-up" not in str(logs)


async def test_a_closed_context_stays_closed() -> None:
    """After the call ends nothing is built, resolved or minted through the context: a task the tool left
    running cannot act under an execution that is already recorded (the reviewer's after-end case)."""
    made: list[object] = []

    def factory(allowed: Any, **kw: Any) -> httpx.AsyncClient:
        made.append(kw)
        return httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200)))

    tool_ctx = context(http_tool(auth_audiences=["crm"]), egress=factory, issuer=Issuer())
    client = tool_ctx.http
    await tool_ctx.aclose()
    for door in (lambda: tool_ctx.http,):
        with pytest.raises(ToolError) as closed:
            door()
        assert closed.value.code == "tool.upstream_error" and closed.value.details == {
            "reason": "context_closed"
        }
    for coroutine in (tool_ctx.secret("api_key"), tool_ctx.transaction_token("crm")):
        with pytest.raises(ToolError) as closed:
            await coroutine
        assert closed.value.details == {"reason": "context_closed"}
    assert len(made) == 1  # nothing rebuilt
    with pytest.raises(RuntimeError):  # and the client it already had is closed: nothing leaves through it
        await client.get("https://api.testing.example/items/late")
    # Never opened at all: refused just the same.
    unused = context()
    await unused.aclose()
    with pytest.raises(ToolError):
        _ = unused.http


async def test_transaction_tokens_only_for_declared_audiences() -> None:
    issuer = Issuer()
    tool_ctx = context(http_tool(auth_audiences=["crm"]), issuer=issuer)
    assert await tool_ctx.transaction_token("crm") == "token-for-crm"
    minted = issuer.minted[0]
    assert minted["purpose"] == "testing.http_get.run" and minted["azd"]["tool_execution_id"] == "tex_1"
    assert minted["actor_chain"][-1].type == "tool"
    with pytest.raises(ToolError) as other:
        await tool_ctx.transaction_token("billing")
    assert other.value.code == "tool.egress_denied"
    unconfigured = context(http_tool(auth_audiences=["crm"]), issuer=Issuer(fail=True))
    with pytest.raises(ToolError) as down:
        await unconfigured.transaction_token("crm")
    assert down.value.code == "tool.upstream_unavailable"
    assert down.value.details == {"reason": "transaction_tokens_unavailable"}


async def test_blocking_work_and_the_bound_logger() -> None:
    tool_ctx = context()
    assert await tool_ctx.run_blocking(sum, [1, 2, 3]) == 6
    with structlog.testing.capture_logs() as logs:
        tool_ctx.log().info("tool.step", rows=3)
    assert logs[0]["tool"] == "testing.http_get" and logs[0]["tool_execution_id"] == "tex_1"
    assert logs[0]["tenant_id"] == "acme"


def test_the_tools_module_re_exports_the_contract_types() -> None:
    from aep.common import tools

    assert (ToolCall, ToolResult) == (tools.ToolCall, tools.ToolResult)


async def test_rate_limiter_fails_open_without_valkey() -> None:
    dead = Redis.from_url("redis://127.0.0.1:9/15", socket_connect_timeout=0.2, socket_timeout=0.2)
    limiter = ToolRateLimiter(dead, FixedClock())
    before = counters.value(FAILOPEN_COUNTER)
    with structlog.testing.capture_logs() as logs:
        assert (
            await limiter.check("acme", "testing.echo", "s", per_tenant_per_minute=1, per_subject_per_hour=1)
            is None
        )
    await dead.aclose()
    assert counters.value(FAILOPEN_COUNTER) == before + 1 and logs[0]["event"] == "tool_ratelimit.failopen"
    # Nothing declared: nothing asked of Valkey, nothing counted.
    assert (
        await limiter.check(
            "acme", "testing.echo", "s", per_tenant_per_minute=None, per_subject_per_hour=None
        )
        is None
    )
    assert counters.value(FAILOPEN_COUNTER) == before + 1
