"""`GET /v1/workflows/{id}` and `POST /v1/workflows/{id}/cancel` (02 §5.6, §12.3)."""

import asyncio

import pytest

from tests.support.runs import finished, plan_of, rows, run_of, start, step
from tests.support.stack import Stack

pytestmark = pytest.mark.integration


async def test_view(stack: Stack) -> None:
    plan = plan_of(step("a", text="one"), step("b", "testing.echo.run", "a", text="two"))
    _, handle = await start(stack, plan)
    await finished(handle)
    response = await stack.client.get(f"/v1/workflows/{handle.workflow_id}", headers=stack.headers())
    assert response.status_code == 200, response.text
    assert response.json() == {
        "workflow_id": handle.workflow_id,
        "status": "completed",
        "tasks": [
            {"task_id": "a", "capability_id": "testing.echo.run", "title": "Echo", "status": "succeeded"},
            {"task_id": "b", "capability_id": "testing.echo.run", "title": "Echo", "status": "succeeded"},
        ],
    }
    # A tenant administrator may read it too (02 §12.3); carol is one in acme.
    admin = await stack.client.get(f"/v1/workflows/{handle.workflow_id}", headers=stack.headers("carol"))
    assert admin.status_code == 200


async def test_foreign_workflow_is_404(stack: Stack) -> None:
    _, handle = await start(stack, plan_of(step("a", text="one")))
    await finished(handle)
    path = f"/v1/workflows/{handle.workflow_id}"
    nobody = "/v1/workflows/wf_01JE7T2K9Q4M8XW3V5C6B7N8P9"
    answers = [
        await stack.client.get(path, headers=stack.headers("bob")),  # same tenant, not the owner
        await stack.client.get(path, headers=stack.headers("dave")),  # another tenant
        await stack.client.get(nobody, headers=stack.headers()),  # no such run
        await stack.client.get("/v1/workflows/not-an-id", headers=stack.headers()),
        await stack.client.post(f"{path}/cancel", json={"reason": "mine now"}, headers=stack.headers("bob")),
    ]
    assert [a.status_code for a in answers] == [404] * 5
    assert len({a.json()["code"] for a in answers}) == 1  # one answer for every case
    # The owner mismatch is a recorded decision; the id nobody has decides nothing (02 §12.5).
    denied = await rows(
        "select resource_id as id from runtime.policy_decisions where action = 'workflow.read' and not allow"
    )
    assert [d["id"] for d in denied] == [handle.workflow_id]


async def test_cancel_terminal_is_409(stack: Stack) -> None:
    _, handle = await start(stack, plan_of(step("a", text="one")))
    await finished(handle)
    response = await stack.client.post(
        f"/v1/workflows/{handle.workflow_id}/cancel", json={"reason": "too late"}, headers=stack.headers()
    )
    assert response.status_code == 409 and response.json()["code"] == "conflict.state"
    assert (await run_of(handle.workflow_id))["cancel_requested_at"] is None


async def test_cancel_is_idempotent_and_needs_a_reason(stack: Stack) -> None:
    stack.spy.gates["testing.echo"] = asyncio.Event()
    _, handle = await start(stack, plan_of(step("a", text="held")))
    await asyncio.wait_for(stack.spy.entered.wait(), 5)
    path = f"/v1/workflows/{handle.workflow_id}/cancel"
    # 02 §6: required, 1 to 500 characters after trimming — anything else is `422 request.invalid`.
    for body in ({}, {"reason": ""}, {"reason": "   "}, {"reason": "x" * 501}):
        refused = await stack.client.post(path, json=body, headers=stack.headers())
        assert refused.status_code == 422 and refused.json()["code"] == "request.invalid", body
    assert (await run_of(handle.workflow_id))["cancel_requested_at"] is None
    first = await stack.client.post(path, json={"reason": " " + "x" * 500 + " "}, headers=stack.headers())
    asked = (await run_of(handle.workflow_id))["cancel_requested_at"]
    second = await stack.client.post(path, json={"reason": "stop again"}, headers=stack.headers())
    assert first.status_code == 202, first.text
    assert second.status_code in (202, 409)  # 409 once the run has already ended
    if second.status_code == 202:  # still stopping: the first request stands
        assert (await run_of(handle.workflow_id))["cancel_requested_at"] == asked
    assert await handle.wait(3.0)
    assert (await run_of(handle.workflow_id))["status"] == "cancelled"
