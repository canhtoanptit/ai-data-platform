"""Scenario T10 — a transient tool failure — at workflow level (usecases/01 §2, 02 §10.5).

`testing.flaky` fails with the code it is given for the first `fail_times` calls of an idempotency key. Its
capability's policy is `transient-only`. The waits between attempts go through the stack's recording sleeper
(no time passes), and the jitter is the stack's fixed draw, so each delay is the back-off formula's exactly.
"""

import pytest

from aep.common.plan import Plan
from aep.common.retry import NAMED_POLICIES, delay_ms
from tests.support.runs import events_of, finished, plan_of, request_of, rows, run_of, start, step, tasks_of
from tests.support.stack import JITTER, Stack

pytestmark = pytest.mark.integration


def flaky(code: str, times: int) -> Plan:
    # The tool counts calls per idempotency key, and a run's key names its workflow: no state leaks between
    # tests.
    return plan_of(step("a", "testing.flaky.run", fail_code=code, fail_times=times))


async def executions() -> list[dict[str, object]]:
    return await rows("select status, attempt, idempotency_key from runtime.tool_executions order by attempt")


async def test_fails_twice_then_succeeds(stack: Stack) -> None:
    ctx, handle = await start(stack, flaky("tool.upstream_unavailable", 2))
    await finished(handle)
    runs = await executions()
    assert [(r["status"], r["attempt"]) for r in runs] == [("failed", 1), ("failed", 2), ("succeeded", 3)]
    assert len({r["idempotency_key"] for r in runs}) == 1  # one action, one key
    policy = NAMED_POLICIES["transient-only"]
    assert stack.sleeper.delays == [delay_ms(policy, 1, JITTER), delay_ms(policy, 2, JITTER)]
    [task] = (await tasks_of(handle.workflow_id)).values()
    assert task["status"] == "succeeded" and task["attempt"] == 3 and task["error"] is None
    assert (await run_of(handle.workflow_id))["status"] == "completed"
    request = await request_of(ctx.request_id)
    assert request["status"] == "completed" and request["result"]["data"] == {"attempts": 3}
    assert request["usage"]["tool_calls"] == 3  # each attempt counted
    changes = [
        e["payload"]["data"]["status"]
        for e in await events_of(ctx.request_id)
        if e["event_type"] == "task.status_changed"
    ]
    assert changes == [
        "ready",
        "running",
        "retry_scheduled",
        "ready",
        "running",
        "retry_scheduled",
        "ready",
        "running",
        "succeeded",
    ]


async def test_fails_three_times_no_fourth_attempt(stack: Stack) -> None:
    ctx, handle = await start(stack, flaky("tool.upstream_unavailable", 3))
    await finished(handle)
    runs = await executions()
    assert [(r["status"], r["attempt"]) for r in runs] == [("failed", 1), ("failed", 2), ("failed", 3)]
    assert stack.spy.called("testing.flaky") == 3 and len(stack.sleeper.delays) == 2  # no fourth attempt
    [task] = (await tasks_of(handle.workflow_id)).values()
    assert task["status"] == "failed" and task["error"]["code"] == "tool.upstream_unavailable"
    run = await run_of(handle.workflow_id)
    assert run["status"] == "failed" and run["error"]["code"] == "tool.upstream_unavailable"
    request = await request_of(ctx.request_id)
    assert request["status"] == "failed" and request["result"] is None  # nothing reports success
    assert request["error"]["code"] == "tool.upstream_unavailable"
    kinds = [e["event_type"] for e in await events_of(ctx.request_id)]
    assert kinds[-1] == "request.failed" and "request.completed" not in kinds


async def test_business_rule_is_one_attempt(stack: Stack) -> None:
    ctx, handle = await start(stack, flaky("tool.business_rule", 5))
    await finished(handle)
    assert [(r["status"], r["attempt"]) for r in await executions()] == [("failed", 1)]
    assert stack.sleeper.delays == []
    [task] = (await tasks_of(handle.workflow_id)).values()
    assert (
        task["status"] == "failed" and task["error"]["code"] == "tool.business_rule" and task["attempt"] == 1
    )
    assert (await request_of(ctx.request_id))["error"]["code"] == "tool.business_rule"
