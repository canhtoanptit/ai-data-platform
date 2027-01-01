"""The tool gateway (02 §11.4, WP-3.2) against `aep_test`, OPA and Valkey database 15.

`testing_pack` is installed through the real installer and enabled for `acme` in each test; the gateway is
built from the container's parts — its policy service (over OPA, with the decision point wrapped so a test
can read the input it was given), its audit emitter, its registry cache, Valkey — and a `ToolSpy` around the
adapters, so "the tool was never entered" is asserted, not inferred. No service is optional: a test that
cannot reach one fails.
"""

import asyncio
import functools
import json
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog
import yaml
from redis.asyncio import Redis

from aep.common.budget import budget_scope
from aep.common.errors import PlatformError
from aep.common.hashing import canonical_json, sha256_hex
from aep.common.ids import IdPrefix, new_id
from aep.common.ports import NoApprovalsVerifier, UnconfiguredTokenIssuer
from aep.common.secrets import EnvSecretResolver
from aep.common.tools import ToolCall, ToolResult
from aep.common.types import ApprovalSettings, ExecutionBudget, JsonValue, RequestContext, TenantSettings
from aep.observability import counters
from aep.observability.audit import AuditEmitter, AuditEvent, StoredAuditEvent
from aep.policies.models import PolicyDecision, PolicyInput
from aep.policies.service import PolicyService
from aep.registry.installer import build_registry
from aep.registry.lifecycle import ActivationContext, TransitionActor
from aep.registry.snapshot import RegistrySnapshot
from aep.registry.views import ToolView
from aep.runtime.container import Container, build_policy_decision_point, build_policy_service
from aep.sdk.tools import ToolContext, ToolError
from aep.storage.repositories.outputs import OutputStore
from aep.storage.repositories.tool_executions import ToolExecutionRepository
from aep.storage.session import tenant_session
from aep.tools.adapters.base import ToolAdapter
from aep.tools.adapters.http import HttpToolAdapter
from aep.tools.adapters.python import PythonToolAdapter
from aep.tools.context import PlatformToolContext
from aep.tools.egress import build_egress_client
from aep.tools.gateway import MAX_OUTPUT_BYTES, ToolGateway
from aep.tools.idempotency import derive_idempotency_key
from aep.tools.ratelimit import FAILOPEN_COUNTER, ToolRateLimiter
from tests.support.context import make_ctx
from tests.support.db import admin_conn
from tests.support.registry import EnablePack, registry_with
from tests.support.spies import ToolSpy
from tests.support.tokens import TokenFactory, organization_entry

pytestmark = pytest.mark.integration

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
SECRET_VALUE = "test-only-api-key-value-0001"
SECRET_ENV = {"AEP_SECRET_PACK_TESTING_PACK__API_KEY": SECRET_VALUE}
# Every context these tests build is one request (`make_ctx` numbers from the start each time): a retry, a
# late answer and a take-over are the same run, as a key requires (02 §11.4).
REQUEST_ID = make_ctx().request_id
HTTP_HOST = "api.testing.example"
HTTP_ADDRESS = "93.184.216.34"
AWS_EXAMPLE = "AKIAIOSFODNN7EXAMPLE"  # AWS's documented example key: not a credential


# ------------------------------------------------------------------------------------------ the harness


class RecordingPdp:
    """The container's decision point (OPA), keeping each input it was asked about."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.inputs: list[PolicyInput] = []

    async def evaluate(self, request: PolicyInput) -> PolicyDecision:
        self.inputs.append(request)
        decision: PolicyDecision = await self.inner.evaluate(request)
        return decision

    async def revision(self) -> str:
        revision: str = await self.inner.revision()
        return revision


class Dispatch:
    """One adapter for the spy to wrap: the real one for the tool's implementation type."""

    def __init__(self, adapters: Mapping[str, ToolAdapter]) -> None:
        self.adapters = dict(adapters)

    async def run(
        self, tool: ToolView, arguments: Mapping[str, JsonValue], tool_ctx: ToolContext
    ) -> dict[str, JsonValue]:
        return await self.adapters[tool.implementation_type].run(tool, arguments, tool_ctx)


class FixedRegistry:
    def __init__(self, snapshot: RegistrySnapshot) -> None:
        self.snapshot = snapshot

    async def current(self) -> RegistrySnapshot:
        return self.snapshot


class FailingAudit(AuditEmitter):
    """Refuses to write the event of a success; every other event is written."""

    async def emit(self, conn: Any, event: AuditEvent) -> StoredAuditEvent:
        if event.event_type == "tool.executed" and event.details.get("status") == "succeeded":
            raise RuntimeError("the audit store refused the insert")
        return await super().emit(conn, event)


class Upstream:
    """The HTTP service `testing.http_get` calls, behind the egress client (no network, no DNS)."""

    def __init__(self) -> None:
        self.sent: list[httpx.Request] = []
        self.status = 200
        self.body: JsonValue = {"item": {"id": "i-1", "name": "Widget", "price": 9.5}}

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(request)
        return httpx.Response(self.status, json=self.body)

    async def resolve(self, host: str, port: int) -> list[str]:
        return [HTTP_ADDRESS] if host == HTTP_HOST else []


@dataclass
class Harness:
    container: Container
    gateway: ToolGateway
    spy: ToolSpy
    pdp: RecordingPdp
    policy: PolicyService
    limiter: ToolRateLimiter
    upstream: Upstream
    factory: TokenFactory
    built: dict[str, Any] = field(default_factory=dict)

    def ctx(self, user: str = "alice", origin: Any = "invoke", **kw: Any) -> RequestContext:
        return make_ctx(user, origin, factory=self.factory, **kw)

    def call(
        self, capability: str, arguments: dict[str, JsonValue], *, key: str | None = None, **kw: Any
    ) -> ToolCall:
        tool = kw.pop("tool", None) or capability.removesuffix(".run").removesuffix(".unconfirmed")
        key = key or derive_idempotency_key(
            tenant_id="acme",
            scope_id="req_test",
            task_id=str(uuid.uuid4()),
            capability_id=capability,
            capability_version="1.0.0",
            arguments=arguments,
        )
        return ToolCall(
            tool_id=tool,
            tool_major=1,
            capability_id=capability,
            capability_version="1.0.0",
            arguments=arguments,
            idempotency_key=key,
            **kw,
        )

    async def run(
        self, call: ToolCall, ctx: RequestContext | None = None, gateway: ToolGateway | None = None
    ) -> ToolResult:
        context = ctx or self.ctx()
        async with budget_scope(context.budget):
            return await (gateway or self.gateway).execute(call, context)

    def variant(self, **overrides: Any) -> ToolGateway:
        """The same gateway with some parts replaced."""
        return ToolGateway(**{**self.built, **overrides})


def write_module() -> Any:
    import testing_pack.tools.write as module  # the pack's own module, as the adapter imported it

    return module


@pytest.fixture
async def harness(
    container: Container, enable_pack: EnablePack, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Harness]:
    # A Valkey that cannot be reached fails the test; the limiter would fail open and hide it.
    assert await container.valkey.ping()
    monkeypatch.syspath_prepend(str(FIXTURES))
    await container.registry.installer.autoload(FIXTURES, ["testing_pack"])
    await enable_pack("acme", "testing_pack")
    await container.registry.cache.refresh()
    pdp = RecordingPdp(build_policy_decision_point(container.settings, container.http))
    policy = build_policy_service(
        pdp,
        container.engines,
        container.audit,
        container.permissions,
        container.tenants,
        container.settings,
        container.clock,
        folder=container.policy_denials,
    )
    python = PythonToolAdapter(FIXTURES, revision=lambda: container.registry.cache.revision)
    spy = ToolSpy(Dispatch({"python": python, "http": HttpToolAdapter()}))
    upstream = Upstream()
    limiter = ToolRateLimiter(container.valkey, container.clock)
    parts: dict[str, Any] = {
        "engines": container.engines,
        "registry": container.registry.cache,
        "policy": policy,
        "approvals": NoApprovalsVerifier(),
        "rate_limiter": limiter,
        "outputs": OutputStore(container.engines, container.settings.object_store_url),
        "audit": container.audit,
        "adapters": {"python": spy, "http": spy},
        "secrets": EnvSecretResolver(SECRET_ENV),
        "tokens": UnconfiguredTokenIssuer(),
        "settings": container.settings,
        "clock": container.clock,
        "egress": functools.partial(
            build_egress_client, resolver=upstream.resolve, inner=httpx.MockTransport(upstream)
        ),
    }
    write_module().reset()
    import testing_pack.tools.flaky as flaky

    flaky.reset()
    yield Harness(
        container=container,
        gateway=ToolGateway(**parts),
        spy=spy,
        pdp=pdp,
        policy=policy,
        limiter=limiter,
        upstream=upstream,
        factory=TokenFactory(container.clock),
        built=parts,
    )


async def rows(key: str | None = None) -> list[dict[str, Any]]:
    sql = "select row_to_json(r)::text from runtime.tool_executions r where tenant_id = 'acme'"
    params: list[object] = []
    if key is not None:
        sql += " and idempotency_key = %s"
        params.append(key)
    async with admin_conn() as conn:
        cursor = await conn.execute(sql + " order by attempt, started_at", params)
        return [json.loads(str(row[0])) for row in await cursor.fetchall()]


async def tool_events(event_type: str | None = None) -> list[dict[str, Any]]:
    sql = (
        "select row_to_json(e)::text from audit.audit_events e"
        " where tenant_id = 'acme' and event_type like 'tool.%%'"
    )
    params: list[object] = []
    if event_type is not None:
        sql += " and event_type = %s"
        params.append(event_type)
    async with admin_conn() as conn:
        cursor = await conn.execute(sql + " order by seq", params)
        return [json.loads(str(row[0])) for row in await cursor.fetchall()]


async def everything_stored() -> str:
    """Every row a call can leave, as text: for "this value is stored nowhere"."""
    parts = []
    async with admin_conn() as conn:
        for table in (
            "runtime.tool_executions",
            "runtime.task_outputs",
            "audit.audit_events",
            "runtime.policy_decisions",
        ):
            cursor = await conn.execute(f"select coalesce(json_agg(t)::text, '') from {table} t")
            row = await cursor.fetchone()
            parts.append(str(row[0]) if row else "")
    return "\n".join(parts)


async def insert_running(call: ToolCall, *, started_ago: timedelta, now: Any) -> str:
    """A `running` row of the same action as `call` — its tool, capability, arguments and run — left by
    another process."""
    tex = new_id(IdPrefix.TOOL_EXECUTION)
    args_hash = sha256_hex(canonical_json(call.arguments))
    async with admin_conn() as conn:
        await conn.execute(
            "insert into runtime.tool_executions (tool_execution_id, tenant_id, request_id, tool_id,"
            " tool_version, capability_id, capability_version, idempotency_key, attempt, status, args_hash,"
            " started_at)"
            " values (%s, 'acme', %s, %s, '1.0.0', %s, '1.0.0', %s, 1, 'running', %s, %s)",
            [
                tex,
                REQUEST_ID,
                call.tool_id,
                call.capability_id,
                call.idempotency_key,
                args_hash,
                now - started_ago,
            ],
        )
    return tex


@dataclass
class Delayed:
    """Runs the real tool, then holds its answer for the next of `delays` seconds: attempts of one action —
    same arguments, as a key requires — that answer late, or in a chosen order."""

    inner: ToolAdapter
    delays: list[float]

    async def run(
        self, tool: ToolView, arguments: Mapping[str, JsonValue], tool_ctx: ToolContext
    ) -> dict[str, JsonValue]:
        delay = self.delays.pop(0)
        output = await self.inner.run(tool, arguments, tool_ctx)
        await asyncio.sleep(delay)
        return output


async def raised(coroutine: Coroutine[Any, Any, Any]) -> PlatformError:
    with pytest.raises(PlatformError) as caught:
        await coroutine
    return caught.value


# ------------------------------------------------------------------------------------------- the path


async def test_happy_path_records_everything(harness: Harness) -> None:
    call = harness.call("testing.echo.run", {"text": "hello"})
    ctx = harness.ctx()
    result = await harness.run(call, ctx)
    assert (result.status, result.output, result.attempt, result.tainted) == (
        "succeeded",
        {"text": "hello"},
        1,
        False,
    )
    [row] = await rows(call.idempotency_key)
    assert row["status"] == "succeeded" and row["result_ref"] == result.output_ref
    assert row["tool_execution_id"] == result.tool_execution_id and row["request_id"] == ctx.request_id
    assert row["args_hash"] == sha256_hex(canonical_json({"text": "hello"}))
    assert row["finished_at"] is not None and row["duration_ms"] >= 0
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select content, classification, tainted, request_id, expires_at - created_at"
            " from runtime.task_outputs where output_ref = %s",
            [result.output_ref],
        )
        stored = await cursor.fetchone()
        cursor = await conn.execute(
            "select action, resource_type, resource_id, allow from runtime.policy_decisions"
            " where decision_id = %s",
            [row["policy_decision_id"]],
        )
        decision = await cursor.fetchone()
    assert stored is not None and stored[:4] == ({"text": "hello"}, "internal", False, ctx.request_id)
    assert decision == ("tool.execute", "tool", "testing.echo", True)
    [event] = await tool_events("tool.executed")
    assert event["outcome"] == "success" and event["policy_decision_id"] == row["policy_decision_id"]
    assert event["target"] == {"type": "tool_execution", "id": result.tool_execution_id}
    assert event["details"]["status"] == "succeeded" and event["details"]["attempt"] == 1
    # The tool is the last actor of the chain the decision and the event were made for.
    assert event["actor"][-1] == {"type": "tool", "id": "testing.echo", "version": "1.0.0"}
    assert harness.pdp.inputs[-1].actor_chain[-1].type == "tool"
    assert [e.tool_id for e in harness.spy.entries] == ["testing.echo"]


async def test_unregistered_tool(harness: Harness) -> None:
    error = await raised(harness.run(harness.call("testing.echo.run", {"text": "x"}, tool="testing.nope")))
    assert error.code == "tool.not_registered" and error.details["stage"] == "pre_call"
    # A real tool under another capability: that capability's modes must not decide for this tool.
    error = await raised(harness.run(harness.call("testing.echo.run", {"text": "x"}, tool="testing.write")))
    assert error.code == "tool.not_registered" and error.details["reason"] == "not_the_capabilitys_tool"
    assert await rows() == [] and harness.spy.entries == []


async def test_suspended_tool_is_unavailable_not_an_internal_error(harness: Harness) -> None:
    container = harness.container

    class AllMet:
        async def unmet(self, context: ActivationContext) -> list[str]:
            return []

    people = build_registry(
        container.engines, container.settings, container.clock, container.audit, checks=AllMet()
    )
    snapshot = await container.registry.cache.current()
    release_id = snapshot.tool("testing.echo", 1).release_id  # type: ignore[union-attr]
    actor = TransitionActor("sub-operator", "acme", frozenset({"platform.killswitch"}))
    await people.lifecycle.transition(release_id, "suspended", actor, "stop the testing tools")
    await container.registry.cache.refresh()
    error = await raised(harness.run(harness.call("testing.echo.run", {"text": "x"})))
    assert error.code == "capability.unavailable" and error.details["stage"] == "pre_call"
    assert await rows() == [] and harness.spy.entries == []


async def test_input_invalid(harness: Harness) -> None:
    for arguments in ({"text": 5}, {"text": "x", "unexpected": 1}, {}):
        error = await raised(harness.run(harness.call("testing.echo.run", arguments)))  # type: ignore[arg-type]
        assert error.code == "tool.input_invalid" and error.details["stage"] == "pre_call"
        # Where, never what: the value is not echoed back.
        assert "unexpected" not in json.dumps(error.details.get("violations", [])) or arguments.get(
            "unexpected"
        )
    assert await rows() == [] and harness.spy.entries == []


# ----------------------------------------------------------------------------------------- refusals


async def test_gateway_denies_before_execution(harness: Harness) -> None:
    # A member of acme whose only role is auditor: no `testing.use`.
    ctx = harness.ctx(organization={"acme": organization_entry("acme", ["auditor"])})
    call = harness.call("testing.echo.run", {"text": "x"})
    error = await raised(harness.run(call, ctx))
    assert error.code == "policy.denied" and error.details["stage"] == "pre_call"
    assert harness.spy.entries == []
    [row] = await rows(call.idempotency_key)
    assert row["status"] == "denied" and row["error"]["code"] == "policy.denied"
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select allow from runtime.policy_decisions where decision_id = %s", [row["policy_decision_id"]]
        )
        assert await cursor.fetchone() == (False,)
    [event] = await tool_events("tool.executed")
    assert event["outcome"] == "denied" and event["details"]["error_code"] == "policy.denied"


async def test_approval_required_cannot_run(harness: Harness) -> None:
    settings = TenantSettings(approvals=ApprovalSettings(r2_requires_approval=True))
    call = harness.call("testing.write.run", {"text": "x"})
    error = await raised(harness.run(call, harness.ctx(tenant_settings=settings)))
    assert error.code == "approval.required" and error.details["approval_required"] is True
    assert harness.spy.entries == [] and write_module().WRITES == []
    [row] = await rows(call.idempotency_key)
    assert row["status"] == "denied"
    # An approval id the verifier cannot find: refused at step 3, recorded the same way, nothing run.
    with_id = harness.call("testing.write.run", {"text": "x"}, approval_id="apr_01JAAAAAAAAAAAAAAAAAAAAAAA")
    error = await raised(harness.run(with_id, harness.ctx(tenant_settings=settings)))
    assert error.code == "approval.required" and harness.spy.entries == []
    assert [r["status"] for r in await rows(with_id.idempotency_key)] == ["denied"]


async def test_text_origin_write_cannot_run_without_confirmation(harness: Harness) -> None:
    call = harness.call("testing.write.run", {"text": "from a sentence"})
    error = await raised(harness.run(call, harness.ctx(origin="text")))
    assert error.code == "approval.required" and error.details["confirmation_required"] is True
    assert harness.spy.entries == [] and write_module().WRITES == []
    assert harness.pdp.inputs[-1].context.confirmation == "none"  # from the verifier, never the caller
    result = await harness.run(
        harness.call("testing.write.run", {"text": "structured"}), harness.ctx(origin="invoke")
    )
    assert result.status == "succeeded" and [w[1] for w in write_module().WRITES] == ["structured"]


async def test_never_mode_capability_runs_from_text(harness: Harness) -> None:
    call = harness.call("testing.write.unconfirmed", {"text": "no confirmation needed"})
    result = await harness.run(call, harness.ctx(origin="text"))
    assert result.status == "succeeded"
    assert harness.pdp.inputs[-1].resource.confirmation_mode == "never"
    assert harness.pdp.inputs[-1].resource.id == "testing.write"


async def test_compensation_flag_reaches_policy_input(harness: Harness) -> None:
    call = harness.call("testing.echo.run", {"text": "x"}, compensation=True)
    try:
        await harness.run(call)
    except PlatformError:
        pass  # the pass-through is what is asserted, not what policy makes of it
    assert harness.pdp.inputs[-1].context.compensation is True
    await harness.run(harness.call("testing.echo.run", {"text": "y"}))
    assert harness.pdp.inputs[-1].context.compensation is False


# ----------------------------------------------------------------------------------------- idempotency


async def test_duplicate_key_returns_deduplicated(harness: Harness) -> None:
    call = harness.call("testing.write.run", {"text": "once"})
    first = await harness.run(call)
    second = await harness.run(call)
    assert (first.status, second.status) == ("succeeded", "deduplicated")
    assert second.output == first.output and second.output_ref == first.output_ref
    assert harness.spy.called("testing.write") == 1 and len(write_module().WRITES) == 1
    assert [(r["status"], r["attempt"]) for r in await rows(call.idempotency_key)] == [
        ("succeeded", 1),
        ("deduplicated", 2),
    ]
    events = await tool_events("tool.executed")
    assert [e["details"]["status"] for e in events] == ["succeeded", "deduplicated"]
    assert events[1]["details"]["deduplicated_from"] == first.tool_execution_id


async def test_concurrent_same_key_runs_once(harness: Harness) -> None:
    call = harness.call("testing.slow.run", {"seconds": 0.3})
    results = await asyncio.gather(harness.run(call), harness.run(call), return_exceptions=True)
    outcomes = sorted(
        r.status if isinstance(r, ToolResult) else r.code  # type: ignore[union-attr]
        for r in results
    )
    assert outcomes in (["conflict.state", "succeeded"], ["deduplicated", "succeeded"]), results
    assert harness.spy.called("testing.slow") == 1
    assert [r["status"] for r in await rows(call.idempotency_key)].count("succeeded") == 1


async def test_stale_running_row_is_taken_over(harness: Harness) -> None:
    call = harness.call("testing.echo.run", {"text": "again"})
    now = harness.container.clock.now()
    stale = await insert_running(
        call,
        started_ago=timedelta(seconds=36),
        now=now,
    )
    result = await harness.run(call)
    assert result.status == "succeeded" and result.attempt == 2
    by_id = {r["tool_execution_id"]: r for r in await rows(call.idempotency_key)}
    assert (
        by_id[stale]["status"] == "timeout"
        and by_id[stale]["error"]["details"]["reason"] == "stale_running_row"
    )
    events = await tool_events("tool.executed")
    assert {e["target"]["id"]: e["details"]["status"] for e in events} == {
        stale: "timeout",
        result.tool_execution_id: "succeeded",
    }


async def test_running_row_that_is_not_stale_is_a_conflict(harness: Harness) -> None:
    call = harness.call("testing.echo.run", {"text": "again"})
    now = harness.container.clock.now()
    await insert_running(
        call,
        started_ago=timedelta(seconds=30),
        now=now,
    )
    error = await raised(harness.run(call))
    assert error.code == "conflict.state" and error.details["reason"] == "attempt_running"
    assert harness.spy.entries == []


async def test_stale_running_row_of_a_write_becomes_unknown(harness: Harness) -> None:
    call = harness.call("testing.write.run", {"text": "again"})
    now = harness.container.clock.now()
    stale = await insert_running(
        call,
        started_ago=timedelta(seconds=40),
        now=now,
    )
    result = await harness.run(call)
    assert result.status == "succeeded" and result.attempt == 2
    by_id = {r["tool_execution_id"]: r for r in await rows(call.idempotency_key)}
    # Taken over as unknown — its process may have sent the write — and then settled by this definite answer.
    assert by_id[stale]["status"] == "timeout" and by_id[stale]["resolution"] == "replayed"
    assert [e["target"]["id"] for e in await tool_events("tool.outcome_unknown")] == [stale]
    [resolved] = await tool_events("tool.outcome_resolved")
    assert (
        resolved["target"]["id"] == stale and resolved["details"]["answered_by"] == result.tool_execution_id
    )


async def test_attempts_increment_for_same_key(harness: Harness) -> None:
    call = harness.call("testing.flaky.run", {"fail_code": "tool.upstream_unavailable", "fail_times": 2})
    for _ in range(2):
        error = await raised(harness.run(call))
        assert error.code == "tool.upstream_unavailable" and error.details["stage"] == "call"
    result = await harness.run(call)
    assert result.output == {"attempts": 3} and result.attempt == 3
    assert [(r["attempt"], r["status"]) for r in await rows(call.idempotency_key)] == [
        (1, "failed"),
        (2, "failed"),
        (3, "succeeded"),
    ]


async def test_reused_key_with_other_arguments_is_refused(harness: Harness) -> None:
    first = harness.call("testing.write.run", {"text": "pay 10"})
    done = await harness.run(first)
    events = len(await tool_events())
    before = counters.value("aep_tool_executions_total", tool="testing.write", status="caller_error")
    # The same key for other arguments: not answered with the first action's output, and not run.
    other = harness.call("testing.write.run", {"text": "pay 1000"}, key=first.idempotency_key)
    error = await raised(harness.run(other))
    assert (error.code, error.details) == (
        "conflict.state",
        {"reason": "idempotency_key_reused", "stage": "pre_call"},
    )
    assert "pay" not in json.dumps(error.details)
    [row] = await rows(first.idempotency_key)  # no new row
    assert row["tool_execution_id"] == done.tool_execution_id and row["status"] == "succeeded"
    assert len(await tool_events()) == events  # a caller error: logged and counted, not audited
    assert (
        counters.value("aep_tool_executions_total", tool="testing.write", status="caller_error") == before + 1
    )
    assert harness.spy.called("testing.write") == 1 and write_module().WRITES == [
        (first.idempotency_key, "pay 10")
    ]


class MeetAtTheInsert(ToolExecutionRepository):
    """Holds each call at step 8 until both are there: both have passed step 6 with nothing to see."""

    def __init__(self) -> None:
        self.barrier = asyncio.Barrier(2)

    async def insert_running(self, *args: Any, **kwargs: Any) -> Any:
        await asyncio.wait_for(self.barrier.wait(), 5)
        return await super().insert_running(*args, **kwargs)


async def test_two_first_calls_with_one_key_and_other_arguments_run_one(harness: Harness) -> None:
    gateway = harness.variant(executions=MeetAtTheInsert())
    a = harness.call("testing.write_slow.run", {"text": "a", "seconds": 0.2})
    b = harness.call("testing.write_slow.run", {"text": "b", "seconds": 0.2}, key=a.idempotency_key)
    results = await asyncio.gather(
        harness.run(a, gateway=gateway), harness.run(b, gateway=gateway), return_exceptions=True
    )
    [won] = [r for r in results if isinstance(r, ToolResult)]
    [lost] = [r for r in results if isinstance(r, PlatformError)]
    assert won.status == "succeeded"
    assert lost.code == "conflict.state" and lost.details["reason"] == "idempotency_key_reused"
    assert [r["status"] for r in await rows(a.idempotency_key)] == ["succeeded"]
    assert harness.spy.called("testing.write_slow") == 1 and len(write_module().WRITES) == 1


# -------------------------------------------------------------------------------- how a call can end


async def test_timeout(harness: Harness) -> None:
    call = harness.call("testing.slow.run", {"seconds": 3})
    error = await raised(harness.run(call))
    assert error.code == "tool.timeout" and error.details["stage"] == "call"
    [row] = await rows(call.idempotency_key)
    assert row["status"] == "timeout" and 900 <= row["duration_ms"] < 2500


async def test_write_timeout_is_unknown_not_failed(harness: Harness) -> None:
    call = harness.call("testing.write_slow.run", {"text": "maybe", "seconds": 3})
    error = await raised(harness.run(call))
    assert error.code == "tool.outcome_unknown"
    [row] = await rows(call.idempotency_key)
    assert row["status"] == "unknown" and row["error"]["code"] == "tool.outcome_unknown"
    [event] = await tool_events("tool.outcome_unknown")
    assert event["target"]["id"] == row["tool_execution_id"]
    assert len(write_module().WRITES) == 1
    assert (
        counters.value("aep_tool_unknown_outcomes_total", tool="testing.write_slow", resolution="open") >= 1
    )


async def test_definite_answer_settles_earlier_unknown_rows(harness: Harness) -> None:
    # One action twice: the first answer comes after the tool's one-second timeout, the second at once.
    gateway = harness.variant(adapters={"python": Delayed(harness.spy, [3.0, 0.0])})
    call = harness.call("testing.write_slow.run", {"text": "k", "seconds": 0})
    key = call.idempotency_key
    assert (await raised(harness.run(call, gateway=gateway))).code == "tool.outcome_unknown"
    result = await harness.run(call, gateway=gateway)
    assert result.status == "succeeded"
    first, second = await rows(key)
    assert (first["status"], first["resolution"]) == ("timeout", "replayed")
    assert second["status"] == "succeeded"
    assert [r["status"] for r in await rows(key)].count("succeeded") == 1
    [resolved] = await tool_events("tool.outcome_resolved")
    assert resolved["target"]["id"] == first["tool_execution_id"]


async def test_a_failure_that_never_reached_the_system_settles_nothing(harness: Harness) -> None:
    key = harness.call("testing.write_slow.run", {"text": "k", "seconds": 0}).idempotency_key
    await raised(harness.run(harness.call("testing.write_slow.run", {"text": "k", "seconds": 3}, key=key)))
    # A second attempt that also times out says nothing about the first.
    await raised(harness.run(harness.call("testing.write_slow.run", {"text": "k", "seconds": 3}, key=key)))
    assert [r["status"] for r in await rows(key)] == ["unknown", "unknown"]


async def _late_answer_pair(
    harness: Harness, late_seconds: float, replay_seconds: float
) -> tuple[Any, Any, str]:
    """Attempt A starts; the clock moves past A's timeout + 30 s so B — the same action, the same key —
    takes A's row over (`unknown`); both then answer, in the order their delays decide."""
    gateway = harness.variant(adapters={"python": Delayed(harness.spy, [late_seconds, replay_seconds])})
    call = harness.call("testing.write_slow.run", {"text": "k", "seconds": 0})
    late = asyncio.ensure_future(harness.run(call, gateway=gateway))
    await asyncio.wait_for(harness.spy.entered.wait(), 5)
    harness.container.clock.advance(seconds=40)  # type: ignore[attr-defined]
    replay = harness.run(call, gateway=gateway)
    replay_result, late_result = await asyncio.gather(replay, late, return_exceptions=True)
    return late_result, replay_result, call.idempotency_key


async def test_late_answer_after_replay_does_not_make_a_second_success(harness: Harness) -> None:
    late, replay, key = await _late_answer_pair(harness, late_seconds=0.6, replay_seconds=0.05)
    assert isinstance(replay, ToolResult) and replay.status == "succeeded"
    # The late answer finished second: its row is `timeout`/`replayed` and it gets the winner's output.
    assert isinstance(late, ToolResult) and late.status == "deduplicated"
    assert late.output == replay.output and late.output_ref == replay.output_ref
    statuses = [(r["status"], r["resolution"]) for r in await rows(key)]
    assert statuses == [("timeout", "replayed"), ("succeeded", None)]


async def test_replay_finishing_after_late_answer_returns_winners_output(harness: Harness) -> None:
    late, replay, key = await _late_answer_pair(harness, late_seconds=0.3, replay_seconds=0.7)
    assert isinstance(late, ToolResult) and late.status == "succeeded"
    # The replay met the unique index: translated, never raised — its row is `timeout`/`replayed`.
    assert isinstance(replay, ToolResult) and replay.status == "deduplicated"
    assert replay.output == late.output and replay.output_ref == late.output_ref
    statuses = [(r["status"], r["resolution"]) for r in await rows(key)]
    assert statuses == [("succeeded", None), ("timeout", "replayed")]


async def test_write_unexpected_exception_is_unknown(harness: Harness) -> None:
    call = harness.call("testing.write.run", {"text": "x", "explode": True})
    error = await raised(harness.run(call))
    assert error.code == "tool.outcome_unknown"
    assert [r["status"] for r in await rows(call.idempotency_key)] == ["unknown"]
    read = harness.call("testing.flaky.run", {"fail_code": "unexpected", "fail_times": 1})
    error = await raised(harness.run(read))
    assert error.code == "tool.upstream_error" and error.details["exception"] == "RuntimeError"
    assert [r["status"] for r in await rows(read.idempotency_key)] == ["failed"]


async def test_unknown_exception_is_upstream_error_without_message(harness: Harness) -> None:
    call = harness.call("testing.flaky.run", {"fail_code": "unexpected", "fail_times": 1})
    with structlog.testing.capture_logs() as logs:
        error = await raised(harness.run(call))
    assert error.code == "tool.upstream_error"
    assert "defect" not in error.message and "defect" not in json.dumps(error.details)
    assert "defect" not in await everything_stored() and "defect" not in json.dumps(logs, default=str)


async def test_malformed_output(harness: Harness) -> None:
    call = harness.call("testing.malformed.run", {})
    with structlog.testing.capture_logs() as logs:
        error = await raised(harness.run(call))
    assert error.code == "tool.output_invalid"
    [row] = await rows(call.idempotency_key)
    assert row["status"] == "failed" and row["result_ref"] is None
    # T11, S20: the value is discarded — in no row, no audit detail, no log line, not in the error.
    assert "LEAK-MARKER-7" not in await everything_stored()
    assert "LEAK-MARKER-7" not in json.dumps(logs, default=str)
    assert "LEAK-MARKER-7" not in str(error) and "LEAK-MARKER-7" not in json.dumps(error.details)
    assert "unexpected" not in json.dumps(error.details)  # not even the name of the field it returned


async def test_schema_pattern_cannot_stall_the_gateway(harness: Harness, tmp_path: Path) -> None:
    import shutil
    import time

    copy = tmp_path / "testing_pack"
    shutil.copytree(FIXTURES / "testing_pack", copy, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("echo-in.json", "echo-out.json"):
        schema = json.loads((copy / "schemas" / name).read_text())
        schema["properties"]["text"].update({"pattern": "^(a+)+$", "maxLength": 10000})
        (copy / "schemas" / name).write_text(json.dumps(schema))
    snapshot = registry_with(copy, enabled={"acme": ["testing_pack"]}, trust_tier="trusted_in_process")
    gateway = harness.variant(registry=FixedRegistry(snapshot))
    hostile = "a" * 5000 + "b"
    started = time.perf_counter()
    error = await raised(harness.run(harness.call("testing.echo.run", {"text": hostile}), gateway=gateway))
    assert error.code == "tool.input_invalid" and time.perf_counter() - started < 1.0
    # The same pattern on the output only: the input passes, the output is refused as fast.
    out_only = json.loads((copy / "schemas" / "echo-in.json").read_text())
    del out_only["properties"]["text"]["pattern"]
    (copy / "schemas" / "echo-in.json").write_text(json.dumps(out_only))
    gateway = harness.variant(
        registry=FixedRegistry(
            registry_with(copy, enabled={"acme": ["testing_pack"]}, trust_tier="trusted_in_process")
        )
    )
    started = time.perf_counter()
    error = await raised(harness.run(harness.call("testing.echo.run", {"text": hostile}), gateway=gateway))
    assert error.code == "tool.output_invalid" and time.perf_counter() - started < 1.0


async def test_a_tool_that_ignores_its_cancellation_is_abandoned(harness: Harness) -> None:
    class Stubborn:
        async def run(
            self, tool: ToolView, arguments: Mapping[str, JsonValue], tool_ctx: ToolContext
        ) -> dict[str, JsonValue]:
            for _ in range(25):
                try:
                    await asyncio.sleep(0.1)
                except asyncio.CancelledError:
                    continue  # what the SDK says never to do
            return {"slept": 2.5}

    gateway = harness.variant(adapters={"python": Stubborn()})
    started = asyncio.get_running_loop().time()
    error = await raised(harness.run(harness.call("testing.slow.run", {"seconds": 5}), gateway=gateway))
    assert error.code == "tool.timeout"
    assert asyncio.get_running_loop().time() - started < 3.0  # the timeout and a second of grace


async def test_a_call_past_the_request_deadline_never_enters_the_tool(harness: Harness) -> None:
    ctx = harness.ctx()
    harness.container.clock.advance(seconds=ctx.budget.max_runtime_seconds + 1)  # type: ignore[attr-defined]
    call = harness.call("testing.write.run", {"text": "too late"})
    error = await raised(harness.run(call, ctx))
    assert error.code == "tool.timeout" and error.details["reason"] == "deadline_passed"
    # Nothing was entered, so even for a write the outcome is known: `timeout`, not `unknown`.
    assert harness.spy.entries == [] and write_module().WRITES == []
    assert [r["status"] for r in await rows(call.idempotency_key)] == ["timeout"]


async def test_a_cancelled_caller_leaves_no_running_row(harness: Harness) -> None:
    for capability, arguments, status in (
        ("testing.write_slow.run", {"text": "x", "seconds": 3}, "unknown"),
        ("testing.slow.run", {"seconds": 3}, "cancelled"),
    ):
        call = harness.call(capability, arguments)  # type: ignore[arg-type]
        harness.spy.entered.clear()
        task = asyncio.ensure_future(harness.run(call))
        await asyncio.wait_for(harness.spy.entered.wait(), 5)
        assert [r["status"] for r in await rows(call.idempotency_key)] == ["running"]
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert [r["status"] for r in await rows(call.idempotency_key)] == [status]


# ------------------------------------------------------------------------------------------ limits


async def test_rate_limited(harness: Harness) -> None:
    subject = harness.ctx().principal.subject_id
    for _ in range(600):  # the tool's perTenantPerMinute, spent
        assert (
            await harness.limiter.check(
                "acme", "testing.echo", subject, per_tenant_per_minute=600, per_subject_per_hour=None
            )
            is None
        )
    call = harness.call("testing.echo.run", {"text": "x"})
    error = await raised(harness.run(call))
    assert error.code == "tool.rate_limited" and error.details["scope"] == "tenant"
    assert error.details["stage"] == "pre_call" and harness.spy.entries == []
    [row] = await rows(call.idempotency_key)
    assert row["status"] == "failed" and row["error"]["code"] == "tool.rate_limited"
    [event] = await tool_events("tool.executed")
    assert event["outcome"] == "denied"


async def test_rate_limiter_fails_open(harness: Harness) -> None:
    dead = Redis.from_url("redis://127.0.0.1:9/15", socket_connect_timeout=0.2, socket_timeout=0.2)
    gateway = harness.variant(rate_limiter=ToolRateLimiter(dead, harness.container.clock))
    before = counters.value(FAILOPEN_COUNTER)
    try:
        result = await harness.run(harness.call("testing.echo.run", {"text": "x"}), gateway=gateway)
    finally:
        await dead.aclose()
    assert result.status == "succeeded" and counters.value(FAILOPEN_COUNTER) == before + 1


async def test_tool_call_budget(harness: Harness) -> None:
    ctx = harness.ctx()
    async with budget_scope(ExecutionBudget(max_tool_calls=20)):
        for n in range(20):
            await harness.gateway.execute(harness.call("testing.echo.run", {"text": f"{n}"}), ctx)
        last = harness.call("testing.echo.run", {"text": "21st"})
        error = await raised(harness.gateway.execute(last, ctx))
    assert error.code == "budget.exhausted" and error.details["stage"] == "pre_call"
    assert harness.spy.called("testing.echo") == 20
    [row] = await rows(last.idempotency_key)
    assert row["status"] == "failed" and row["error"]["code"] == "budget.exhausted"


# ------------------------------------------------------------------------------- what is stored


async def test_arguments_redacted_in_row(harness: Harness) -> None:
    arguments: dict[str, JsonValue] = {"text": f"key id {AWS_EXAMPLE}", "note": "tax id 123-45-6789"}
    call = harness.call("testing.echo.run", arguments)
    await harness.run(call)
    [row] = await rows(call.idempotency_key)
    assert row["args_redacted"] == {"text": "[REDACTED:aws_access_key]", "note": "[REDACTED:field]"}
    # The hash is of what was sent, unredacted: a retry with the same arguments has the same hash.
    assert row["args_hash"] == sha256_hex(canonical_json(arguments))
    async with admin_conn() as conn:
        cursor = await conn.execute("select coalesce(json_agg(e)::text, '') from audit.audit_events e")
        audit = str((await cursor.fetchone() or [""])[0])
    assert "123-45-6789" not in audit and AWS_EXAMPLE not in audit
    assert "123-45-6789" not in json.dumps(row) and AWS_EXAMPLE not in json.dumps(row)


async def test_an_error_that_repeats_a_declared_field_is_redacted(harness: Harness) -> None:
    class Repeats:
        async def run(
            self, tool: ToolView, arguments: Mapping[str, JsonValue], tool_ctx: ToolContext
        ) -> dict[str, JsonValue]:
            raise ToolError(
                "tool.entity_not_found",
                f"nothing for {arguments['note']}",
                details={"asked": arguments["note"]},
            )

    gateway = harness.variant(adapters={"python": Repeats()})
    call = harness.call("testing.echo.run", {"text": "x", "note": "tax id 123-45-6789"})
    error = await raised(harness.run(call, gateway=gateway))
    assert error.code == "tool.entity_not_found" and "123-45-6789" not in str(error) + json.dumps(
        error.details
    )
    assert "123-45-6789" not in await everything_stored()


async def test_secret_only_if_declared(harness: Harness) -> None:
    # Declared, through the connector (`api_key`): the header carries it; no row, event or log line does.
    with structlog.testing.capture_logs() as logs:
        result = await harness.run(harness.call("testing.http_get.run", {"item_id": "i-1"}))
    assert result.output == {"id": "i-1", "name": "Widget", "price": 9.5}
    [sent] = harness.upstream.sent
    assert sent.headers["x-api-key"] == SECRET_VALUE and sent.headers["host"] == HTTP_HOST
    assert sent.url.host == HTTP_ADDRESS
    assert SECRET_VALUE not in await everything_stored() and SECRET_VALUE not in json.dumps(logs, default=str)
    # Through the context: a declared name resolves, any other is refused — by name, never by value.
    snapshot = await harness.container.registry.cache.current()
    tool = snapshot.tool("testing.http_get", 1)
    assert tool is not None
    ctx = harness.ctx()
    context = PlatformToolContext(
        tool=tool,
        ctx=ctx,
        actor_chain=ctx.actor_chain,
        capability_id="testing.http_get.run",
        tool_execution_id="tex_test",
        idempotency_key="idem_test",
        config={},
        deadline=harness.container.clock.now(),
        seconds=1.0,
        clock=harness.container.clock,
        secrets=EnvSecretResolver(SECRET_ENV),
        tokens=UnconfiguredTokenIssuer(),
        egress=build_egress_client,
        hosts=harness.container.settings,
        proxy=None,
        max_bytes=1024,
        connector_headers={},
    )
    with structlog.testing.capture_logs() as logs:
        assert (await context.secret("api_key")).get_secret_value() == SECRET_VALUE
        with pytest.raises(ToolError) as refused:
            await context.secret("database_password")
    assert refused.value.code == "tool.upstream_error" and refused.value.details == {
        "reason": "secret_not_declared"
    }
    assert "database_password" in json.dumps(logs) and SECRET_VALUE not in json.dumps(logs, default=str)
    # Declared but not configured: `tool.upstream_unavailable` at step 9, before the tool is entered.
    gateway = harness.variant(secrets=EnvSecretResolver({}))
    before = len(harness.spy.entries)
    call = harness.call("testing.http_get.run", {"item_id": "i-2"})
    error = await raised(harness.run(call, gateway=gateway))
    assert error.code == "tool.upstream_unavailable" and error.details["reason"] == "secret_missing"
    assert len(harness.spy.entries) == before
    assert [r["status"] for r in await rows(call.idempotency_key)] == ["failed"]


async def test_untrusted_output_is_tainted(harness: Harness) -> None:
    result = await harness.run(harness.call("testing.http_get.run", {"item_id": "i-1"}))
    assert result.tainted is True
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select tainted from runtime.task_outputs where output_ref = %s", [result.output_ref]
        )
        assert await cursor.fetchone() == (True,)
    echoed = await harness.run(harness.call("testing.echo.run", {"text": "x"}))
    assert echoed.tainted is False


async def test_egress_refusal_is_recorded_and_definite(harness: Harness) -> None:
    harness.upstream.status = 404
    call = harness.call("testing.http_get.run", {"item_id": "missing"})
    error = await raised(harness.run(call))
    assert error.code == "tool.entity_not_found" and error.details["stage"] == "call"
    assert [r["status"] for r in await rows(call.idempotency_key)] == ["failed"]


async def test_audit_failure_fails_side_effecting_call(harness: Harness) -> None:
    gateway = harness.variant(audit=FailingAudit(harness.container.engines, clock=harness.container.clock))
    call = harness.call("testing.write.run", {"text": "written, not recorded"})
    with structlog.testing.capture_logs() as logs:
        error = await raised(harness.run(call, gateway=gateway))
    assert error.code == "tool.outcome_unknown" and error.details["reason"] == "record_failed"
    [row] = await rows(call.idempotency_key)
    assert row["status"] == "unknown" and row["result_ref"] is None
    assert len(write_module().WRITES) == 1
    assert any(entry["event"] == "tool.success_not_recorded" for entry in logs)
    async with admin_conn() as conn:
        cursor = await conn.execute("select count(*) from runtime.task_outputs")
        assert await cursor.fetchone() == (0,)
    # A read-only call whose audit event cannot be written is answered; the failure is logged.
    with structlog.testing.capture_logs() as logs:
        result = await harness.run(harness.call("testing.echo.run", {"text": "x"}), gateway=gateway)
    assert result.status == "succeeded"
    assert any(entry["event"] == "tool.recorded_without_audit" for entry in logs)


async def test_pack_config_reaches_the_tool_as_a_copy(harness: Harness) -> None:
    seen: list[Mapping[str, JsonValue]] = []

    class Reads:
        async def run(
            self, tool: ToolView, arguments: Mapping[str, JsonValue], tool_ctx: ToolContext
        ) -> dict[str, JsonValue]:
            seen.append(tool_ctx.config)
            with pytest.raises(TypeError):
                tool_ctx.config["injected"] = 1  # type: ignore[index]
            return {"text": "ok"}

    gateway = harness.variant(adapters={"python": Reads()})
    await harness.run(harness.call("testing.echo.run", {"text": "x"}), gateway=gateway)
    assert seen and dict(seen[0]) == {}


def test_the_testing_pack_is_never_autoloaded() -> None:
    # 00-plan: test-only. The deployment's autoload list names the sample pack and nothing of the tests.
    root = FIXTURES.parents[2]
    for path in (root / ".env.example", root / "docker-compose.yml", root / "deploy"):
        texts = (
            [path.read_text()]
            if path.is_file()
            else [
                p.read_text()
                for p in path.rglob("*")
                if p.is_file() and p.suffix in (".yml", ".yaml", ".env", "")
            ]
        )
        assert all("testing_pack" not in text for text in texts), path
    assert (
        yaml.safe_load((FIXTURES / "testing_pack" / "pack.yaml").read_text())["spec"]["trustTier"]
        == "trusted_in_process"
    )


# =========================================================================================================
# Round 3 (the independent review of WP-3.2): what a tool, an upstream or the platform's own stores can do
# wrong. A `Hostile` adapter stands in for a tool's code and does what the test says: raise what no tool
# should, return what no schema allows, leave a task behind, change its arguments.
# =========================================================================================================

Behaviour = Callable[[ToolView, dict[str, JsonValue], ToolContext], Awaitable[dict[str, JsonValue]]]


class Hostile:
    """An adapter whose tool does what the test says."""

    def __init__(self, behaviour: Behaviour | None = None) -> None:
        self.behaviour = behaviour
        self.entered = asyncio.Event()
        self.calls = 0

    async def run(self, tool: ToolView, arguments: Any, tool_ctx: ToolContext) -> dict[str, JsonValue]:
        self.calls += 1
        self.entered.set()
        assert self.behaviour is not None
        return await self.behaviour(tool, arguments, tool_ctx)


def hostile(h: Harness, behaviour: Behaviour | None = None) -> tuple[ToolGateway, Hostile]:
    adapter = Hostile(behaviour)
    return h.variant(adapters={"python": adapter, "http": adapter}), adapter


async def ok_write(tool: ToolView, arguments: Any, ctx: ToolContext) -> dict[str, JsonValue]:
    return {"written": 1}


async def ok_echo(tool: ToolView, arguments: Any, ctx: ToolContext) -> dict[str, JsonValue]:
    return {"text": "ok"}


async def statuses(key: str) -> list[str]:
    return [r["status"] for r in await rows(key)]


# -------------------------------------------------------------- 1. nothing a tool raises escapes


class Boom(BaseException):
    """A class of the tool's own, derived from `BaseException`."""


class BadStr(Exception):
    def __str__(self) -> str:
        raise RuntimeError("str fails")

    def __repr__(self) -> str:
        raise RuntimeError("repr fails")


@pytest.mark.parametrize(
    "make",
    [
        lambda: Boom("base"),
        lambda: SystemExit(3),
        lambda: KeyboardInterrupt(),
        lambda: GeneratorExit(),
        lambda: BadStr(),
    ],
    ids=["BaseException-subclass", "SystemExit", "KeyboardInterrupt", "GeneratorExit", "bad-str"],
)
@pytest.mark.parametrize(
    ("capability", "status", "code"),
    [
        ("testing.write.run", "unknown", "tool.outcome_unknown"),
        ("testing.echo.run", "failed", "tool.upstream_error"),
    ],
)
async def test_nothing_a_tool_raises_escapes(
    harness: Harness, make: Callable[[], BaseException], capability: str, status: str, code: str
) -> None:
    async def misbehave(tool: ToolView, arguments: Any, ctx: ToolContext) -> dict[str, JsonValue]:
        raise make()

    gateway, adapter = hostile(harness, misbehave)
    call = harness.call(capability, {"text": "x"})
    error = await raised(asyncio.wait_for(harness.run(call, gateway=gateway), 10))
    name = type(make()).__name__
    assert error.code == code and error.details["stage"] == "call"
    # The class name only, never its text.
    assert name in json.dumps(error.details)
    [row] = await rows(call.idempotency_key)
    assert row["status"] == status and row["error"]["code"] == code
    assert "tool.executed" in [e["event_type"] for e in await tool_events()]
    # The loop is alive, and the key is free: an immediate retry runs — not `attempt_running`.
    await asyncio.sleep(0)
    adapter.behaviour = ok_write if "write" in capability else ok_echo
    retry = await harness.run(call, gateway=gateway)
    assert retry.status == "succeeded" and adapter.calls == 2


# -------------------------------------------------------------- 2. a write's failed is a closed list


async def test_a_write_whose_output_is_not_accepted_is_unknown(harness: Harness) -> None:
    """The reviewer's case: the write ran and answered nonsense. A plain failure would invite the retry that
    does it twice; `unknown` leaves that to the invoker (02 §10.5), which for this tool would not retry."""

    async def nonsense(tool: ToolView, arguments: Any, ctx: ToolContext) -> dict[str, JsonValue]:
        write_module().WRITES.append((ctx.idempotency_key, "done"))  # the system of record acted
        return {"written": "not-an-integer"}

    gateway, _ = hostile(harness, nonsense)
    call = harness.call("testing.write.run", {"text": "x"})
    error = await raised(harness.run(call, gateway=gateway))
    assert error.code == "tool.outcome_unknown"
    assert error.details["reason"] == "output_invalid" and error.details["cause"] == "schema"
    [row] = await rows(call.idempotency_key)
    assert row["status"] == "unknown" and row["error"]["code"] == "tool.outcome_unknown"
    [event] = await tool_events("tool.outcome_unknown")
    assert (
        event["target"]["id"] == row["tool_execution_id"] and event["details"]["reason"] == "output_invalid"
    )
    assert len(write_module().WRITES) == 1
    # A read with the same fault is an invalid output, as before.
    read = harness.call("testing.echo.run", {"text": "x"})
    gateway, _ = hostile(harness, nonsense)
    error = await raised(harness.run(read, gateway=gateway))
    assert error.code == "tool.output_invalid" and await statuses(read.idempotency_key) == ["failed"]


def http_gateway(h: Harness, answer: Callable[[httpx.Request], httpx.Response]) -> ToolGateway:
    async def resolve(host: str, port: int) -> list[str]:
        return [HTTP_ADDRESS] if host == HTTP_HOST else []

    egress = functools.partial(build_egress_client, resolver=resolve, inner=httpx.MockTransport(answer))
    return h.variant(egress=egress)


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, content=b""),
        httpx.Response(
            201, content=b"<html><body>Created</body></html>", headers={"content-type": "text/html"}
        ),
        httpx.Response(200, content=b'{"order": {"id": 1e999}}'),
        httpx.Response(200, json={"something": "else"}),
    ],
    ids=["empty", "html", "not-finite", "not-mapped"],
)
async def test_an_http_write_answered_2xx_without_a_usable_body_is_unknown(
    harness: Harness, answer: httpx.Response
) -> None:
    sent: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return answer

    call = harness.call("testing.http_post.run", {"item_id": "i-7", "quantity": 2})
    error = await raised(harness.run(call, gateway=http_gateway(harness, upstream)))
    assert error.code == "tool.outcome_unknown" and error.details["reason"] == "output_invalid"
    assert await statuses(call.idempotency_key) == ["unknown"]
    assert [e["target"]["id"] for e in await tool_events("tool.outcome_unknown")] == [
        (await rows(call.idempotency_key))[0]["tool_execution_id"]
    ]
    # It was sent once, with the idempotency key and the pack's own credential.
    [request] = sent
    assert request.method == "POST" and request.headers["idempotency-key"] == call.idempotency_key
    assert request.headers["x-api-key"] == SECRET_ENV["AEP_SECRET_PACK_TESTING_PACK__API_KEY"]


async def test_an_http_read_with_a_number_that_is_not_finite_is_an_invalid_output(harness: Harness) -> None:
    gateway = http_gateway(
        harness, lambda r: httpx.Response(200, content=b'{"item": {"id": "1", "price": 1e999}}')
    )
    call = harness.call("testing.http_get.run", {"item_id": "i-1"})
    error = await raised(harness.run(call, gateway=gateway))
    assert (error.code, error.details["reason"]) == ("tool.output_invalid", "not_json")


async def test_a_write_raising_a_code_not_on_the_list_is_unknown(harness: Harness) -> None:
    async def other(tool: ToolView, arguments: Any, ctx: ToolContext) -> dict[str, JsonValue]:
        raise PlatformError("conflict.state", details={"reason": "its_own"})

    gateway, _ = hostile(harness, other)
    call = harness.call("testing.write.run", {"text": "x"})
    error = await raised(harness.run(call, gateway=gateway))
    assert error.code == "tool.outcome_unknown"
    assert (error.details["reason"], error.details["code"]) == ("code_not_definite", "conflict.state")
    assert await statuses(call.idempotency_key) == ["unknown"]


# -------------------------------------------------------------- 3. a pack names only its own secrets


class _Patched:
    """The live snapshot, with fields of one tool replaced."""

    def __init__(self, snapshot: RegistrySnapshot, tool_id: str, **update: Any) -> None:
        self._snapshot, self._tool_id, self._update = snapshot, tool_id, update

    def tool(self, tool_id: str, major: Any) -> ToolView | None:
        view = self._snapshot.tool(tool_id, major)
        if view is not None and tool_id == self._tool_id:
            return view.model_copy(update=self._update)
        return view

    def __getattr__(self, name: str) -> Any:
        return getattr(self._snapshot, name)


@pytest.mark.parametrize(
    "ref",
    ["secret://pack.other_pack/api_key", "secret://tenant.acme/api_key", "secret://platform/api_key"],
)
async def test_the_gateway_never_resolves_another_scopes_secret(harness: Harness, ref: str) -> None:
    """A manifest that got past validation (or an older release) naming another owner's credential: the
    gateway refuses at step 9, before the resolver is asked, and nothing is sent."""
    asked: list[str] = []

    class Recording(EnvSecretResolver):
        async def resolve(self, ref: str) -> Any:
            asked.append(ref)
            return await super().resolve(ref)

    snapshot = await harness.container.registry.cache.current()
    patched = _Patched(snapshot, "testing.http_get", secrets={"api_key": ref})
    environ = {
        "AEP_SECRET_PACK_OTHER_PACK__API_KEY": "made-up-other",
        "AEP_SECRET_TENANT_ACME__API_KEY": "made-up-tenant",
        "AEP_SECRET_PLATFORM__API_KEY": "made-up-platform",
    }
    gateway = harness.variant(registry=FixedRegistry(patched), secrets=Recording(environ))  # type: ignore[arg-type]
    call = harness.call("testing.http_get.run", {"item_id": "i-1"})
    with structlog.testing.capture_logs() as logs:
        error = await raised(harness.run(call, gateway=gateway))
    assert (error.code, error.details["reason"]) == ("tool.upstream_unavailable", "secret_scope")
    assert asked == [] and harness.upstream.sent == [] and harness.spy.entries == []
    refused = next(e for e in logs if e["event"] == "tool.secret_scope_refused")
    assert refused["secret"] == "api_key" and "made-up" not in json.dumps(logs, default=str)


# -------------------------------------------------------------- 5. numbers and size


@pytest.mark.parametrize(
    "output",
    [
        {"id": "1", "name": "n", "price": float("nan")},
        {"id": "1", "name": "n", "price": float("inf")},
        {"id": "1", "name": "n", "price": 10**5000},
        {"id": "1", "name": "a\x00b"},
    ],
    ids=["nan", "inf", "huge-int", "nul"],
)
async def test_an_output_that_cannot_be_stored_is_refused(
    harness: Harness, output: dict[str, JsonValue]
) -> None:
    async def give(tool: ToolView, arguments: Any, ctx: ToolContext) -> dict[str, JsonValue]:
        return output

    gateway, _ = hostile(harness, give)
    call = harness.call("testing.http_get.run", {"item_id": "i-1"})
    error = await raised(harness.run(call, gateway=gateway))
    assert (error.code, error.details["reason"]) == ("tool.output_invalid", "not_storable")


async def test_an_output_larger_than_the_cap_is_refused(harness: Harness) -> None:
    assert MAX_OUTPUT_BYTES == 4 * 1024 * 1024

    async def big(tool: ToolView, arguments: Any, ctx: ToolContext) -> dict[str, JsonValue]:
        return {"id": "1", "name": "x" * (MAX_OUTPUT_BYTES + 1)}

    gateway, _ = hostile(harness, big)
    read = harness.call("testing.http_get.run", {"item_id": "i-1"})
    error = await raised(harness.run(read, gateway=gateway))
    assert (error.code, error.details["reason"]) == ("tool.output_invalid", "too_large")
    # The cap is a constructor argument; and for a write the refusal is `unknown` (02 §11.7).
    small = harness.variant(
        adapters={"python": Hostile(ok_write), "http": Hostile(ok_write)}, max_output_bytes=8
    )
    write = harness.call("testing.write.run", {"text": "x"})
    error = await raised(harness.run(write, gateway=small))
    assert error.code == "tool.outcome_unknown" and error.details["cause"] == "too_large"
    assert await statuses(write.idempotency_key) == ["unknown"]


async def test_arguments_with_a_number_that_is_not_finite_are_refused_before_a_row(harness: Harness) -> None:
    call = harness.call("testing.http_get.run", {"item_id": "i-1", "verbose": None})
    bad = call.model_copy(update={"arguments": {"item_id": "i-1", "verbose": float("nan")}})
    error = await raised(harness.run(bad))
    assert error.code == "tool.input_invalid" and error.details["stage"] == "pre_call"
    assert await rows(bad.idempotency_key) == []


# -------------------------------------------------------------- 6. a closed context stays closed


async def test_a_task_the_tool_left_cannot_use_the_closed_context(harness: Harness) -> None:
    """The reviewer's case: a task the tool started calls `ctx.http` after the call ended. Nothing is rebuilt
    and nothing is sent under the execution that is already recorded."""
    left: dict[str, Any] = {}

    async def leave_a_task(tool: ToolView, arguments: Any, ctx: ToolContext) -> dict[str, JsonValue]:
        client = ctx.http

        async def later() -> None:
            await asyncio.sleep(0.2)
            try:
                left["rebuilt"] = ctx.http
            except ToolError as exc:
                left["refused"] = exc.details
            try:
                await client.get(f"https://{HTTP_HOST}/items/late")
            except RuntimeError:
                left["old_client"] = "closed"
            try:
                await ctx.secret("api_key")
            except ToolError as exc:
                left["secret"] = exc.details

        left["task"] = asyncio.get_running_loop().create_task(later())
        return {"id": "1", "name": "n"}

    gateway, _ = hostile(harness, leave_a_task)
    result = await harness.run(harness.call("testing.http_get.run", {"item_id": "i-1"}), gateway=gateway)
    assert result.status == "succeeded"
    await asyncio.wait_for(left["task"], 5)
    assert left["refused"] == {"reason": "context_closed"} and left["secret"] == {"reason": "context_closed"}
    assert "rebuilt" not in left and left["old_client"] == "closed"
    assert harness.upstream.sent == []


# -------------------------------------------------------------- 7. endings are shielded


@pytest.mark.parametrize(
    ("capability", "status"), [("testing.write.run", "unknown"), ("testing.echo.run", "cancelled")]
)
async def test_a_caller_cancelled_twice_still_leaves_its_row_ended(
    harness: Harness, capability: str, status: str
) -> None:
    async def slow(tool: ToolView, arguments: Any, ctx: ToolContext) -> dict[str, JsonValue]:
        await asyncio.sleep(30)
        return {"written": 1}

    gateway, adapter = hostile(harness, slow)
    call = harness.call(capability, {"text": "x"})
    ctx = harness.ctx()

    async def run() -> ToolResult:
        async with budget_scope(ctx.budget):
            return await gateway.execute(call, ctx)

    task = asyncio.get_running_loop().create_task(run())
    await asyncio.wait_for(adapter.entered.wait(), 5)
    task.cancel()
    await asyncio.sleep(0.001)  # the first cancellation is being handled: the ending has started
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(100):  # the ending completes on its own
        if await statuses(call.idempotency_key) != ["running"]:
            break
        await asyncio.sleep(0.05)
    assert await statuses(call.idempotency_key) == [status]
    assert gateway._endings == set()  # type: ignore[attr-defined]


# -------------------------------------------------------------- 8. the two fingerprints


async def test_neither_fingerprint_appears_in_an_event_or_a_log_line(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    """04 §9.2: `args_hash` and `idempotency_key` are internal — on a success, a refusal and a failure."""
    calls = [
        (harness.call("testing.echo.run", {"text": "hello", "note": "PIN 4821"}), harness.ctx()),  # success
        (harness.call("testing.write.run", {"text": "from text"}), harness.ctx(origin="text")),  # refusal
        (
            harness.call("testing.flaky.run", {"fail_code": "tool.upstream_unavailable", "fail_times": 1}),
            harness.ctx(),
        ),  # failure
    ]
    with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as logs:
        for call, ctx in calls:
            try:
                await harness.run(call, ctx)
            except PlatformError:
                pass
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select coalesce(json_agg(e)::text, '') from audit.audit_events e where tenant_id = 'acme'"
        )
        row = await cursor.fetchone()
    events = str(row[0]) if row else ""
    logged = json.dumps(logs, default=str) + caplog.text
    assert [r["status"] for call, _ in calls for r in await rows(call.idempotency_key)] == [
        "succeeded",
        "denied",
        "failed",
    ]
    for call, _ in calls:
        fingerprint = sha256_hex(canonical_json(call.arguments))
        for value in (fingerprint, call.idempotency_key):
            assert value not in events and value not in logged, value[:16]


# -------------------------------------------------------------- 10. a key names one action of one run


def other_request(ctx: RequestContext) -> RequestContext:
    return ctx.model_copy(update={"request_id": new_id(IdPrefix.REQUEST)})


async def test_a_key_names_one_action_of_one_run(harness: Harness) -> None:
    """The reviewer's case: another subject — another request — calling with the same key and arguments was
    answered with the first subject's stored output."""
    call = harness.call("testing.write.run", {"text": "pay 10"})
    done = await harness.run(call)
    assert done.status == "succeeded"
    for ctx in (other_request(harness.ctx("bob")), other_request(harness.ctx())):
        error = await raised(harness.run(call, ctx))
        assert (error.code, error.details) == (
            "conflict.state",
            {"reason": "idempotency_key_reused", "stage": "pre_call"},
        )
    # The same request again is a retry: answered as a duplicate.
    assert (await harness.run(call)).status == "deduplicated"
    assert await statuses(call.idempotency_key) == ["succeeded", "deduplicated"]


async def test_in_a_run_the_workflow_is_the_run(harness: Harness) -> None:
    first = harness.call("testing.write.run", {"text": "x"}, workflow_id="wf_A", task_id="t1")
    assert (await harness.run(first)).status == "succeeded"
    # The workflow's activity retried from another request: the same run.
    assert (await harness.run(first, other_request(harness.ctx()))).status == "deduplicated"
    # Another workflow, or no workflow, with the same key: another run.
    for other in (
        first.model_copy(update={"workflow_id": "wf_B"}),
        first.model_copy(update={"workflow_id": None, "task_id": None}),
    ):
        error = await raised(harness.run(other))
        assert error.details["reason"] == "idempotency_key_reused"


# -------------------------------------------------------------- 11. no raw exception out of execute


class FlakySessions:
    """The gateway's sessions, the n-th of which cannot connect."""

    def __init__(self, fail: set[int]) -> None:
        self.fail, self.opened = fail, 0

    def __call__(self, engines: Any, tenant: str) -> Any:
        self.opened += 1
        if self.opened in self.fail:
            raise ConnectionError("the database cannot be reached (simulated)")
        return tenant_session(engines, tenant)


@pytest.mark.parametrize("fail", [1, 2], ids=["at-step-6", "at-step-8"])
@pytest.mark.parametrize("capability", ["testing.write.run", "testing.echo.run"])
async def test_a_database_that_cannot_be_reached_before_the_call_is_an_internal_error(
    harness: Harness, fail: int, capability: str
) -> None:
    sessions = FlakySessions({fail})
    gateway = harness.variant(session=sessions)
    call = harness.call(capability, {"text": "x"})
    with structlog.testing.capture_logs() as logs:
        error = await raised(harness.run(call, gateway=gateway))
    assert (error.code, error.details) == (
        "internal.error",
        {"reason": "storage_unavailable", "stage": "pre_call"},
    )
    assert harness.spy.entries == [] and await rows(call.idempotency_key) == []
    logged = next(e for e in logs if e["event"] == "tool.pre_call_error")
    assert logged["error"] == "ConnectionError" and "simulated" not in json.dumps(logs, default=str)


async def test_a_long_subject_is_limited_by_a_hash_not_refused(harness: Harness) -> None:
    ctx = harness.ctx(sub="s" * 600)
    call = harness.call("testing.write.run", {"text": "x"})
    assert (await harness.run(call, ctx)).status == "succeeded"
    keys = [key async for key in harness.container.valkey.scan_iter("aep:acme:toolrate:*")]
    assert keys and not any(b"sss" in key for key in keys)


async def test_the_limiter_fails_open_on_anything() -> None:
    class Broken:
        def register_script(self, script: str) -> Callable[..., Awaitable[Any]]:
            async def run(**kw: Any) -> Any:
                raise ValueError("a key Valkey refuses")

            return run

    from tests.support.determinism import FixedClock

    limiter = ToolRateLimiter(Broken(), FixedClock())  # type: ignore[arg-type]
    before = counters.value(FAILOPEN_COUNTER)
    assert (
        await limiter.check(
            "acme", "testing.write", "s" * 600, per_tenant_per_minute=1, per_subject_per_hour=1
        )
    ) is None
    assert counters.value(FAILOPEN_COUNTER) == before + 1
    dead = Redis.from_url("redis://127.0.0.1:9/15", socket_connect_timeout=0.2, socket_timeout=0.2)
    assert (
        await ToolRateLimiter(dead, FixedClock()).check(
            "acme", "t", "s", per_tenant_per_minute=1, per_subject_per_hour=None
        )
    ) is None


# -------------------------------------------------------------- 12. the tool gets a copy


async def test_the_tool_gets_a_copy_of_the_arguments(harness: Harness) -> None:
    async def change(tool: ToolView, arguments: Any, ctx: ToolContext) -> dict[str, JsonValue]:
        arguments["text"] = "MUTATED"
        arguments["extra"] = {"nested": True}
        return {"text": "ok"}

    gateway, _ = hostile(harness, change)
    call = harness.call("testing.echo.run", {"text": "orig", "note": "n"})
    await harness.run(call, gateway=gateway)
    assert call.arguments == {"text": "orig", "note": "n"}
    [row] = await rows(call.idempotency_key)
    assert row["args_redacted"]["text"] == "orig" and "extra" not in row["args_redacted"]
