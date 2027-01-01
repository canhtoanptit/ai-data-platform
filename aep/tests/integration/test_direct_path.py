"""The direct path end to end (WP-3.3): a request routed to one read is preflighted, invoked through the tool
gateway with its retries, and answered from a template — over the composition root on `aep_test`, OPA
deciding, Valkey database 15. The tools are the testing pack's behind a `ToolSpy`; the weather question is the
sample pack's. No model is asked anything: the scripted fake the test container carries is never reached."""

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

import pytest
import structlog

from aep.common.errors import PlatformError
from aep.common.request_models import RequestBody, RequestOutput
from aep.common.routing_types import RoutingDecision
from aep.common.types import ExecutionBudget, JsonValue, RequestContext
from aep.orchestration.direct import DirectExecutor
from aep.orchestration.retry import NAMED_POLICIES, delay_ms
from aep.runtime.container import Container
from aep.runtime.ports import ExecutorResult
from aep.runtime.service import RequestService
from tests.integration.test_requests_api import count, rows
from tests.support.audit_rows import audit_rows
from tests.support.context import make_ctx
from tests.support.db import admin_conn
from tests.support.stack import JITTER, Stack
from tests.support.tokens import organization_entry

pytestmark = pytest.mark.integration

MARKER = "LEAK-MARKER-7"  # what `testing.malformed` returns and its schema refuses


def executions() -> Any:
    return rows(
        "select tool_id, status, attempt, idempotency_key, error from runtime.tool_executions"
        " where tenant_id = 'acme' order by started_at, attempt"
    )


async def everything_stored() -> str:
    """Every row a request can leave, as text: for "this value is stored nowhere"."""
    parts = []
    async with admin_conn() as conn:
        for table in (
            "runtime.requests",
            "runtime.messages",
            "runtime.tool_executions",
            "runtime.task_outputs",
            "audit.audit_events",
        ):
            cursor = await conn.execute(f"select coalesce(json_agg(t)::text, '') from {table} t")
            row = await cursor.fetchone()
            parts.append(str(row[0]) if row else "")
    return "\n".join(parts)


# ------------------------------------------------------------------------------------ the happy path


async def test_weather_direct(sample_stack: Stack) -> None:
    with structlog.testing.capture_logs() as logs:
        response = await sample_stack.ask("What is the weather in Hanoi today?")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "completed" and result["error"] is None
    assert result["routing"]["execution_mode"] == "direct_tool"
    assert result["routing"]["capability"] == "weather.current.read"
    assert result["usage"]["model_calls"] == 0 and result["usage"]["tool_calls"] == 1
    # The templated English sentence (the sample pack's template), over the tool's validated output.
    assert result["output"]["text"].startswith("hanoi: 24.0°C, cloudy. Observed ")
    assert result["output"]["data"]["temperature_c"] == 24.0 and "24" in result["output"]["text"]
    [run] = await executions()
    assert (run["tool_id"], run["status"], run["attempt"]) == ("weather_provider.current", "succeeded", 1)
    # The entity's value reached the tool, and the defaults the manifest gives filled the rest.
    assert sample_stack.spy.entries[0].arguments["location"] == "hanoi"
    assert sample_stack.spy.entries[0].arguments["units"] == "metric"
    assert sample_stack.spy.entries[0].arguments["date"]  # the entity said "today", or else `$ctx.today`
    audited = [
        e["event_type"]
        for e in await rows("select event_type from audit.audit_events where tenant_id = 'acme' order by seq")
    ]
    assert [t for t in audited if t in ("request.received", "tool.executed", "request.completed")] == [
        "request.received",
        "tool.executed",
        "request.completed",
    ]
    assert "hanoi" not in repr(logs).lower().replace("location", "")  # no entity value in a log line
    # The stored answer is what the caller got, and the assistant message holds its text.
    [stored] = await rows("select status, result from runtime.requests")
    assert stored["status"] == "completed" and stored["result"]["text"] == result["output"]["text"]


async def test_the_same_template_answers_the_other_wording(sample_stack: Stack) -> None:
    first = (await sample_stack.ask("What is the weather in Hanoi today?")).json()
    second = (await sample_stack.ask("current temperature hanoi")).json()
    assert second["status"] == "completed"
    assert second["routing"]["capability"] == first["routing"]["capability"]
    assert second["output"]["text"].split(" Observed")[0] == first["output"]["text"].split(" Observed")[0]


async def test_usage_reports_tool_calls(stack: Stack) -> None:
    result = (await stack.invoke("testing.echo.run", {"text": "hello"})).json()
    assert result["status"] == "completed"
    assert result["output"]["data"] == {"text": "hello"} and result["output"]["text"] == ""
    assert result["usage"]["tool_calls"] == 1 and result["usage"]["model_calls"] == 0
    assert result["usage"]["latency_ms"] >= 0


# --------------------------------------------------------------------------------------------- retry


async def test_retry_then_success(stack: Stack) -> None:
    arguments = {"fail_code": "tool.upstream_unavailable", "fail_times": 2}
    response = await stack.invoke("testing.flaky.run", arguments)
    assert response.status_code == 200, response.text
    assert response.json()["output"]["data"] == {"attempts": 3}
    runs = await executions()
    assert [(r["status"], r["attempt"]) for r in runs] == [("failed", 1), ("failed", 2), ("succeeded", 3)]
    assert len({r["idempotency_key"] for r in runs}) == 1  # the same action: one key
    policy = NAMED_POLICIES["transient-only"]
    assert stack.sleeper.delays == [delay_ms(policy, 1, JITTER), delay_ms(policy, 2, JITTER)]
    assert stack.spy.called("testing.flaky") == 3
    assert response.json()["usage"]["tool_calls"] == 3  # each attempt counted against the budget


async def test_retry_exhausted(stack: Stack) -> None:
    response = await stack.invoke(
        "testing.flaky.run", {"fail_code": "tool.upstream_unavailable", "fail_times": 5}
    )
    assert response.status_code == 503 and response.json()["code"] == "tool.upstream_unavailable"
    runs = await executions()
    assert [(r["status"], r["attempt"]) for r in runs] == [("failed", 1), ("failed", 2), ("failed", 3)]
    assert len(stack.sleeper.delays) == 2  # no wait after the last attempt, and no fourth attempt
    [request] = await rows("select status, error from runtime.requests")
    assert request["status"] == "failed" and request["error"]["code"] == "tool.upstream_unavailable"


async def test_business_rule_not_retried(stack: Stack) -> None:
    response = await stack.invoke("testing.flaky.run", {"fail_code": "tool.business_rule", "fail_times": 5})
    assert response.status_code == 409 and response.json()["code"] == "tool.business_rule"
    assert len(await executions()) == 1 and stack.sleeper.delays == []


# ----------------------------------------------------------------------------------- what is refused


async def test_malformed_output_fails_request(stack: Stack, caplog: pytest.LogCaptureFixture) -> None:
    """T11: the tool's answer breaks its schema; the request fails and the answer is stored nowhere."""
    with structlog.testing.capture_logs() as logs:
        response = await stack.invoke("testing.malformed.run", {})
    assert response.status_code == 502 and response.json()["code"] == "tool.output_invalid"
    assert MARKER not in response.text
    [request] = await rows("select status, result, error from runtime.requests")
    assert request["status"] == "failed" and request["result"] is None
    assert request["error"]["code"] == "tool.output_invalid"
    [run] = await executions()
    assert run["status"] == "failed" and run["error"]["code"] == "tool.output_invalid"
    assert MARKER not in await everything_stored()
    assert MARKER not in repr(logs) + caplog.text
    assert await count("runtime.task_outputs") == 0  # an output that fails its schema is discarded


async def test_direct_needing_approval_does_not_execute(stack: Stack) -> None:
    """The direct path cannot wait for a person: a call whose policy asks for approval is not run."""
    snapshot = await stack.container.registry.cache.current()
    capability = snapshot.capability("testing.write.run")
    assert capability is not None
    direct = DirectExecutor(stack.container.invoker, stack.container.registry.cache)
    decision = RoutingDecision(
        execution_mode="direct_tool",
        intent=None,
        intent_confidence=1.0,
        entities={},
        capability="testing.write.run",
        capability_version=capability.version,
        candidates=[],
        planner_required=False,
        approval_required=False,
        reason_codes=["single_capability"],
        decision_table_version="test/1",
    )
    from aep.common.budget import budget_scope
    from aep.common.types import ApprovalSettings, TenantSettings

    ctx = make_ctx(
        "alice",
        tenant_settings=TenantSettings(approvals=ApprovalSettings(r2_requires_approval=True)),
        factory=stack.tokens,
    )
    async with budget_scope(ctx.budget):
        with pytest.raises(PlatformError) as raised:
            await direct.run(decision, ctx, message=None, arguments={"text": "x"})
    assert raised.value.code == "workflow.durable_engine_unavailable"
    assert stack.spy.entries == [] and await executions() == []


async def test_a_mode_that_is_not_built_fails_as_unavailable(stack: Stack) -> None:
    """A write routes to the governed-action workflow, which WP-5.3 builds: until then the request fails
    truthfully, with nothing run."""
    response = await stack.invoke("testing.write.run", {"text": "x"})
    assert response.status_code == 409 and response.json()["code"] == "capability.unavailable"
    assert stack.spy.entries == [] and await executions() == []
    [request] = await rows("select status, routing, error from runtime.requests")
    assert request["status"] == "failed" and request["routing"]["execution_mode"] == "workflow"


async def test_invoke_unauthorised_capability_is_404(stack: Stack) -> None:
    """S06 at the API (02 §8.4): a capability that is not enabled for the caller's tenant, one the caller may
    not invoke and one that does not exist are answered alike — `404 capability.not_found`. The second is a
    decision all the same: stored and audited before the answer. In every case the tool is not entered."""
    unknown = await stack.invoke("nothing.here", {"text": "x"})
    elsewhere = await stack.invoke("testing.echo.run", {"text": "x"}, user="dave")  # globex: pack not enabled
    # A member of acme whose only role is auditor: no `testing.use`.
    auditor = stack.headers("alice", "acme", organization={"acme": organization_entry("acme", ["auditor"])})
    refused = await stack.client.post(
        "/v1/requests",
        json={"invoke": {"capability_id": "testing.echo.run", "arguments": {"text": "x"}}},
        headers=auditor,
    )
    responses = (unknown, elsewhere, refused)
    assert [r.status_code for r in responses] == [404, 404, 404]
    assert all(r.json()["code"] == "capability.not_found" for r in responses)

    def shape(r: Any) -> tuple[Any, ...]:
        body = {k: v for k, v in r.json().items() if k not in ("request_id", "trace_id")}
        return body, r.headers["content-type"], sorted(k for k in r.headers if k not in ("x-request-id",))

    assert shape(unknown) == shape(elsewhere) == shape(refused)
    assert stack.spy.entries == [] and await executions() == []
    # One stored deny decision — for the caller who may not, and for no one else — and its audit event.
    [decision] = await rows(
        "select action, allow, resource_id, reasons, request_id from runtime.policy_decisions"
    )
    assert (decision["action"], decision["allow"], decision["resource_id"]) == (
        "capability.invoke",
        False,
        "testing.echo.run",
    )
    assert decision["reasons"] and decision["reasons"] != ["ok"]
    assert decision["request_id"] == refused.json()["request_id"]
    assert len(await audit_rows("acme", "policy.evaluated")) == 1
    # The stored request and its read-back are alike too (`GET` of a request that was refused as not found).
    stored = await rows("select request_id, status, error from runtime.requests order by created_at")
    assert {r["status"] for r in stored} == {"refused"}
    assert {r["error"]["code"] for r in stored} == {"capability.not_found"}
    assert len({json.dumps(r["error"], sort_keys=True) for r in stored}) == 1


async def test_failed_request_is_readable(stack: Stack) -> None:
    first = await stack.invoke("testing.flaky.run", {"fail_code": "tool.business_rule", "fail_times": 1})
    assert first.status_code == 409
    [request] = await rows("select request_id from runtime.requests")
    later = await stack.client.get(f"/v1/requests/{request['request_id']}", headers=stack.headers())
    assert later.status_code == 200
    body = later.json()
    assert body["status"] == "failed" and body["output"] is None
    assert body["error"]["code"] == "tool.business_rule"


# ------------------------------------------------------------------------ waiting is not running


@dataclass
class Gate:
    """An executor that waits for the test to let it finish, or for an hour."""

    release: asyncio.Event
    finished: int = 0

    async def execute(
        self,
        ctx: RequestContext,
        decision: RoutingDecision,
        *,
        message: str | None,
        arguments: Mapping[str, JsonValue] | None = None,
    ) -> ExecutorResult:
        await self.release.wait()
        self.finished += 1
        return ExecutorResult(RequestOutput(text="done"))


class Hang:
    async def execute(
        self,
        ctx: RequestContext,
        decision: RoutingDecision,
        *,
        message: str | None,
        arguments: Mapping[str, JsonValue] | None = None,
    ) -> ExecutorResult:
        await asyncio.sleep(3600)
        raise AssertionError("not reached")


def service_of(
    container: Container, *, executor: Any = None, wait: float = 0.2, detached_max: int = 3
) -> RequestService:
    """The container's request service with the wait and, if given, the executor replaced."""
    original = container.requests
    return RequestService(
        container.engines,
        container.clock,
        container.audit,
        router=original._router,
        executor=executor or original._executor,
        responder=original._responder,
        replies=original._replies,
        proposals=original._proposals,
        window=original._window,
        background=container.background,
        sync_timeout_s=wait,
        inline_detached_max_per_subject=detached_max,
    )


async def submit_invoke(
    container: Container,
    service: RequestService,
    capability: str,
    arguments: Mapping[str, JsonValue],
    *,
    user: str = "alice",
    budget: ExecutionBudget | None = None,
    key: str | None = None,
) -> Any:
    from aep.common.ids import IdPrefix, new_id

    body = RequestBody.model_validate({"invoke": {"capability_id": capability, "arguments": dict(arguments)}})
    return await service.submit(
        make_ctx(user).principal,
        body,
        tenant_settings=await container.tenants.get("acme"),
        request_id=new_id(IdPrefix.REQUEST),
        trace_id="0" * 32,
        registry_revision=container.registry.cache.revision,
        policy_revision="p1",
        platform_budget=budget,
        idempotency_key=key,
    )


async def completed_events() -> int:
    return len(await audit_rows("acme", "request.completed"))


async def wait_for_status(request_id: str, status: str, seconds: float = 10.0) -> dict[str, Any]:
    async with asyncio.timeout(seconds):
        while True:
            [row] = await rows(
                "select status, result, error from runtime.requests where request_id = %s", request_id
            )
            if row["status"] == status:
                return row
            await asyncio.sleep(0.05)


async def until(check: Callable[[], Awaitable[bool]], seconds: float = 10.0) -> None:
    async with asyncio.timeout(seconds):
        while True:
            if await check():
                return
            await asyncio.sleep(0.02)


async def requests_at_least(n: int) -> bool:
    return await count("runtime.requests") >= n


async def test_slow_read_is_answered_202_and_completes(stack: Stack) -> None:
    stack.container.requests = service_of(stack.container, wait=0.2)  # the constructor's floor is not 5 s
    response = await stack.invoke("testing.slow.run", {"seconds": 0.5})
    assert response.status_code == 202, response.text
    accepted = response.json()
    assert (
        accepted["status"] == "running" and accepted["status_url"] == f"/v1/requests/{accepted['request_id']}"
    )
    assert response.headers["location"] == accepted["status_url"]
    await wait_for_status(accepted["request_id"], "completed")
    later = await stack.client.get(accepted["status_url"], headers=stack.headers())
    assert later.status_code == 200 and later.json()["status"] == "completed"
    assert later.json()["output"]["data"] == {"slept": 0.5}
    assert await completed_events() == 1


async def test_run_past_max_runtime_fails_with_deadline_exceeded(stack: Stack) -> None:
    container, budget = stack.container, ExecutionBudget(max_runtime_seconds=1)
    # The wait is shorter than the budget: the caller has its 202 long before, and no 504 is ever returned.
    short = service_of(container, executor=Hang(), wait=0.2)
    accepted = await submit_invoke(container, short, "testing.echo.run", {"text": "x"}, budget=budget)
    assert accepted.status == "running"
    failed = await wait_for_status(accepted.request_id, "failed", seconds=10)
    assert failed["error"]["code"] == "workflow.deadline_exceeded"
    later = await stack.client.get(f"/v1/requests/{accepted.request_id}", headers=stack.headers())
    assert later.status_code == 200 and later.json()["status"] == "failed"
    assert await completed_events() == 1
    # The wait is longer than the budget: the same failure is the call's own answer.
    long = service_of(container, executor=Hang(), wait=5)
    answered = await submit_invoke(container, long, "testing.echo.run", {"text": "y"}, budget=budget)
    assert answered.status == "failed" and answered.error is not None
    assert answered.error.code == "workflow.deadline_exceeded"
    from aep.runtime.outcomes import answer_for

    assert answer_for(answered).problem is not None and answer_for(answered).problem.spec.http_status == 504  # type: ignore[union-attr]


async def test_result_is_persisted_once_when_the_wait_ends_as_the_run_does(stack: Stack) -> None:
    """The run finishes as the wait runs out: one owner of the result, so one row and one event."""
    container = stack.container
    release = asyncio.Event()
    gate = Gate(release)
    service = service_of(container, executor=gate, wait=0.2)
    asyncio.get_running_loop().call_later(0.2, release.set)  # the same instant the wait ends
    result = await submit_invoke(container, service, "testing.echo.run", {"text": "x"})
    done = await wait_for_status(result.request_id, "completed")
    assert done["result"]["text"] == "done"
    assert gate.finished == 1 and await completed_events() == 1
    assert await count("runtime.requests") == 1
    later = await stack.client.get(f"/v1/requests/{result.request_id}", headers=stack.headers())
    assert later.status_code == 200 and later.json()["status"] == "completed"


async def test_disconnect_does_not_cancel_the_run(stack: Stack) -> None:
    """The caller is cancelled while it waits — a closed connection — and the run goes on to its end."""
    container = stack.container
    release = asyncio.Event()
    service = service_of(container, executor=Gate(release), wait=30)
    waiting = asyncio.create_task(submit_invoke(container, service, "testing.echo.run", {"text": "x"}))
    await until(lambda: requests_at_least(1))
    [request] = await rows("select request_id from runtime.requests")
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert (await rows("select status from runtime.requests"))[0]["status"] == "running"
    release.set()
    done = await wait_for_status(request["request_id"], "completed")
    assert done["result"]["text"] == "done" and await completed_events() == 1


async def test_fourth_detached_run_is_refused(stack: Stack) -> None:
    container, clock = stack.container, stack.clock
    release = asyncio.Event()
    service = service_of(container, executor=Gate(release), wait=0.1, detached_max=3)
    started = [
        await submit_invoke(container, service, "testing.echo.run", {"text": str(n)}) for n in range(3)
    ]
    assert [r.status for r in started] == ["running"] * 3
    # The wait has passed for the three (the service's clock is the test's: move it), so they count.
    clock.advance(seconds=1)
    with pytest.raises(PlatformError) as raised:
        await submit_invoke(container, service, "testing.echo.run", {"text": "4"})
    assert raised.value.code == "rate_limit.exceeded"
    assert await count("runtime.requests") == 3  # refused before a row was written
    # Another subject is served.
    other = await submit_invoke(container, service, "testing.echo.run", {"text": "bob's"}, user="bob")
    assert other.status == "running"
    release.set()
    for request in await rows("select request_id from runtime.requests"):
        await wait_for_status(request["request_id"], "completed")
    # Nothing is still going: the subject may ask again.
    assert (await submit_invoke(container, service, "testing.echo.run", {"text": "5"})).status in (
        "running",
        "completed",
    )


async def test_callers_who_left_count_like_any_other(stack: Stack) -> None:
    """Three runs whose callers were cancelled before the wait ended count once the wait has passed."""
    container, clock = stack.container, stack.clock
    release = asyncio.Event()
    service = service_of(container, executor=Gate(release), wait=30, detached_max=3)
    waiting = [
        asyncio.create_task(submit_invoke(container, service, "testing.echo.run", {"text": str(n)}))
        for n in range(3)
    ]
    await until(lambda: requests_at_least(3))
    for task in waiting:
        task.cancel()
    await asyncio.gather(*waiting, return_exceptions=True)
    clock.advance(seconds=60)  # past the wait (30 s) the callers would have had
    with pytest.raises(PlatformError) as raised:
        await submit_invoke(container, service, "testing.echo.run", {"text": "4"})
    assert raised.value.code == "rate_limit.exceeded"
    release.set()
    for request in await rows("select request_id from runtime.requests"):
        await wait_for_status(request["request_id"], "completed")


# ------------------------------------------------------------------------ what is not stored


async def test_no_message_text_in_the_logs_of_a_direct_request(sample_stack: Stack) -> None:
    with structlog.testing.capture_logs() as logs:
        response = await sample_stack.ask("What is the weather in Hanoi today?")
    assert response.status_code == 200
    text = json.dumps(logs, default=str).lower()
    assert "weather in hanoi" not in text and "24.0" not in text  # neither the words nor the tool's answer
