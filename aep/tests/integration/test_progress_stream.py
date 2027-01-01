"""`GET /v1/requests/{id}/events` (02 §5.4): the request's outbox events as Server-Sent Events, in order,
owner-checked, resumable, closed after the terminal event."""

import asyncio
import json
from typing import Any

import pytest

from aep.api.routers import requests as requests_router
from aep.common.types import UsageSummary
from aep.runtime.finalize import Ending
from aep.storage.repositories.requests import RequestRepository
from aep.storage.session import tenant_session
from tests.support.runs import events_of, finished, open_request, plan_of, rows, start, step
from tests.support.stack import SUMMARY_REPLY, Stack

pytestmark = pytest.mark.integration


def messages(body: str) -> list[dict[str, Any]]:
    """The SSE messages of a body: `id`, `event` and the parsed `data` of each; comments dropped."""
    found = []
    for block in body.split("\n\n"):
        fields: dict[str, Any] = {}
        for line in block.splitlines():
            if line.startswith(":"):
                continue
            name, _, value = line.partition(": ")
            fields[name] = json.loads(value) if name == "data" else value
        if fields:
            found.append(fields)
    return found


async def stream(stack: Stack, request_id: str, user: str = "alice", **headers: str) -> Any:
    return await stack.client.get(
        f"/v1/requests/{request_id}/events", headers={**stack.headers(user), **headers}, timeout=10
    )


async def test_events_in_order(stack: Stack) -> None:
    ctx, handle = await start(
        stack, plan_of(step("a", text="one"), step("b", "testing.echo.run", "a", text="two"))
    )
    await finished(handle)
    response = await stream(stack, ctx.request_id)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    sent = messages(response.text)
    stored = await events_of(ctx.request_id)
    assert [m["id"] for m in sent] == [e["payload"]["event_id"] for e in stored]
    # A planner plan is answered (WP-4.3: its final capability has no template, so the stack's fake model
    # summarises it), and an answer's text is streamed before the terminal event.
    assert [m["event"] for m in sent] == [
        "request.accepted",
        *["task.status_changed"] * 6,
        "output.delta",
        "request.completed",
    ]
    assert all(m["data"]["type"] == m["event"] and m["data"]["event_id"] == m["id"] for m in sent)
    assert all(m["data"]["tenant_id"] == "acme" and m["data"]["request_id"] == ctx.request_id for m in sent)
    assert sent[-2]["data"]["data"] == {"text": SUMMARY_REPLY}
    changes = [(m["data"]["data"]["task_id"], m["data"]["data"]["status"]) for m in sent[1:-2]]
    assert changes == [
        ("a", "ready"),
        ("a", "running"),
        ("a", "succeeded"),
        ("b", "ready"),
        ("b", "running"),
        ("b", "succeeded"),
    ]


async def test_resume_after_last_event_id(stack: Stack) -> None:
    ctx, handle = await start(stack, plan_of(step("a", text="one")))
    await finished(handle)
    everything = messages((await stream(stack, ctx.request_id)).text)
    resumed = messages((await stream(stack, ctx.request_id, **{"Last-Event-ID": everything[1]["id"]})).text)
    assert [m["id"] for m in resumed] == [m["id"] for m in everything[2:]]
    # An id that is not one of this request's events reads from the start: too much rather than too little.
    unknown = messages((await stream(stack, ctx.request_id, **{"Last-Event-ID": "evt_nothing"})).text)
    assert [m["id"] for m in unknown] == [m["id"] for m in everything]


async def test_closes_on_terminal_event(stack: Stack) -> None:
    """Opened while the plan runs: the stream follows it live and ends after `request.completed`."""
    release = asyncio.Event()
    stack.spy.gates["testing.echo"] = release
    ctx, handle = await start(stack, plan_of(step("a", text="held")))
    await asyncio.wait_for(stack.spy.entered.wait(), 5)
    following = asyncio.create_task(stream(stack, ctx.request_id))
    await asyncio.sleep(0.3)  # the stream has sent what there is and is polling
    assert not following.done()
    release.set()
    response = await asyncio.wait_for(following, 5)
    sent = messages(response.text)
    assert sent[-1]["event"] == "request.completed"
    assert [m["data"]["data"]["status"] for m in sent if m["event"] == "task.status_changed"] == [
        "ready",
        "running",
        "succeeded",
    ]
    await finished(handle)


async def test_replay_for_finished_request(stack: Stack) -> None:
    # A request served on the direct path: the request service's own events.
    answer = await stack.invoke("testing.echo.run", {"text": "hello"})
    request_id = answer.json()["request_id"]
    sent = messages((await stream(stack, request_id)).text)
    assert [m["event"] for m in sent] == ["request.accepted", "routing.decided", "request.completed"]
    decided = sent[1]["data"]["data"]
    assert decided["execution_mode"] == "direct_tool" and decided["capability"] == "testing.echo.run"
    assert "entities" not in decided  # identifiers and codes only
    assert sent[2]["data"]["data"] == {"status": "completed", "error_code": None}

    # A request that ended without a terminal event on record (as one that ended before the outbox existed)
    # is replayed and closed too: the stream does not wait for an event that will never come.
    ctx = await open_request(stack)
    async with tenant_session(stack.container.engines, "acme") as conn:
        await RequestRepository().finish(
            conn,
            "acme",
            ctx.request_id,
            status="completed",
            result=None,
            error=None,
            usage=UsageSummary(),
            completed_at=stack.clock.now(),
        )
    assert [m["event"] for m in messages((await stream(stack, ctx.request_id)).text)] == ["request.accepted"]


async def test_foreign_request_is_404(stack: Stack) -> None:
    ctx, handle = await start(stack, plan_of(step("a", text="one")))
    await finished(handle)
    answers = [
        await stream(stack, ctx.request_id, "bob"),  # the same tenant, not the owner
        await stream(stack, ctx.request_id, "dave"),  # another tenant
        await stream(stack, "req_01JE7T2K9Q4M8XW3V5C6B7N8P9"),  # nobody's
        await stream(stack, "not-an-id!"),
    ]
    assert [a.status_code for a in answers] == [404] * 4
    assert all(a.json()["code"] == "resource.not_found" for a in answers)
    assert all("event:" not in a.text for a in answers)


TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"


async def test_every_envelope_carries_the_requests_trace_id(stack: Stack) -> None:
    """Each event of a request carries the trace id its result gives (`RequestResult.trace_id`): both are the
    request row's, which the correlation layer set. Until WP-7.1 that layer sets 32 zeros on every request
    (the direct call below); a request given a real one (the plan) shows it everywhere."""
    answer = await stack.invoke("testing.echo.run", {"text": "hello"})
    direct = answer.json()
    assert {e["payload"]["trace_id"] for e in await events_of(direct["request_id"])} == {direct["trace_id"]}

    ctx, handle = await start(
        stack,
        plan_of(step("a", text="one"), step("b", "testing.echo.run", "a", text="two")),
        trace_id=TRACE_ID,
    )
    await finished(handle)
    result = (await stack.client.get(f"/v1/requests/{ctx.request_id}", headers=stack.headers())).json()
    assert result["trace_id"] == TRACE_ID
    sent = messages((await stream(stack, ctx.request_id)).text)
    # request.accepted, six task changes, the answer's output.delta (WP-4.3) and request.completed.
    assert len(sent) == 9 and {m["data"]["trace_id"] for m in sent} == {TRACE_ID}


async def test_the_result_shows_the_requests_run(stack: Stack) -> None:
    """02 §5.2: `RequestResult.workflow` for every request that has a run; none for one that has not."""
    ctx, handle = await start(
        stack, plan_of(step("a", text="one"), step("b", "testing.echo.run", "a", text="two"))
    )
    await finished(handle)
    result = (await stack.client.get(f"/v1/requests/{ctx.request_id}", headers=stack.headers())).json()
    assert result["workflow"] == {
        "workflow_id": handle.workflow_id,
        "status": "completed",
        "tasks": [
            {"task_id": "a", "capability_id": "testing.echo.run", "title": "Echo", "status": "succeeded"},
            {"task_id": "b", "capability_id": "testing.echo.run", "title": "Echo", "status": "succeeded"},
        ],
    }
    direct = (await stack.invoke("testing.echo.run", {"text": "hello"})).json()
    assert direct["workflow"] is None  # the POST answer of a request without a run
    again = await stack.client.get(f"/v1/requests/{direct['request_id']}", headers=stack.headers())
    assert again.json()["workflow"] is None


async def test_one_owner_check_for_a_request_its_stream_and_its_run(stack: Stack) -> None:
    """carol, a tenant administrator and auditor of alice's tenant: the request and its stream answer her
    404 — the same decision, `request.read`, which is the owner's alone — while the run's view and cancel,
    through the same check with their own actions, let a tenant administrator in (02 §12.3)."""
    release = asyncio.Event()
    stack.spy.gates["testing.echo"] = release
    ctx, handle = await start(stack, plan_of(step("a", text="held")))
    await asyncio.wait_for(stack.spy.entered.wait(), 5)
    request = await stack.client.get(f"/v1/requests/{ctx.request_id}", headers=stack.headers("carol"))
    events = await stream(stack, ctx.request_id, "carol")
    assert [request.status_code, events.status_code] == [404, 404]
    # One answer, as for an id nobody has: only the HTTP call's own id differs.
    assert {**request.json(), "request_id": None} == {**events.json(), "request_id": None}
    view = await stack.client.get(f"/v1/workflows/{handle.workflow_id}", headers=stack.headers("carol"))
    cancel = await stack.client.post(
        f"/v1/workflows/{handle.workflow_id}/cancel",
        json={"reason": "stop it"},
        headers=stack.headers("carol"),
    )
    assert [view.status_code, cancel.status_code] == [200, 202]
    release.set()
    await finished(handle)
    denied = await rows(
        "select action, reasons from runtime.policy_decisions where resource_id = %s and not allow",
        ctx.request_id,
    )
    # The stream's refusal repeats the read's — the same question — so it is folded into the first record
    # (02 §12.5): one denial stands for both.
    assert [(d["action"], d["reasons"]) for d in denied] == [("request.read", ["owner.mismatch"])]


async def test_a_subject_holds_at_most_five_streams_in_one_process(stack: Stack) -> None:
    """02 §5.4: the sixth open stream of one subject is `429 rate_limit.exceeded` with `Retry-After: 5`; a
    stream that ends gives its slot back, and another subject is counted apart."""
    release = asyncio.Event()
    stack.spy.gates["testing.echo"] = release
    ctx, handle = await start(stack, plan_of(step("a", text="held")))
    await asyncio.wait_for(stack.spy.entered.wait(), 5)
    subject = ctx.principal.subject_id
    held = [asyncio.create_task(stream(stack, ctx.request_id)) for _ in range(5)]
    await until_open(subject, 5)
    sixth = await stream(stack, ctx.request_id)
    assert sixth.status_code == 429 and sixth.json()["code"] == "rate_limit.exceeded"
    assert sixth.headers["Retry-After"] == "5"
    release.set()
    for answer in await asyncio.gather(*held):
        assert answer.status_code == 200 and messages(answer.text)[-1]["event"] == "request.completed"
    await finished(handle)
    assert STREAMS.open("acme", subject) == 0  # each ended stream gave its slot back
    assert (await stream(stack, ctx.request_id)).status_code == 200


async def test_a_stream_ends_at_its_lifetime_and_resumes(stack: Stack) -> None:
    """02 §5.4: past `AEP_STREAM_MAX_SECONDS` by the platform's clock the server writes `retry: 1000` and ends
    the stream without a terminal event; a resume with `Last-Event-ID` carries on after the last event."""
    ctx = await open_request(stack)
    following = asyncio.create_task(stream(stack, ctx.request_id))
    await until_open(ctx.principal.subject_id, 1)
    await asyncio.sleep(0.3)  # the stream has sent what there is and is polling
    stack.clock.advance(seconds=stack.container.settings.stream_max_seconds + 1)
    ended = await asyncio.wait_for(following, 5)
    sent = [m for m in messages(ended.text) if "event" in m]  # the `retry:` line is not an event
    assert ended.text.endswith("retry: 1000\n\n") and [m["event"] for m in sent] == ["request.accepted"]
    async with tenant_session(stack.container.engines, "acme") as conn:
        await stack.container.finalizer.finisher.finish(conn, ending_of(ctx, stack))
    resumed = messages((await stream(stack, ctx.request_id, **{"Last-Event-ID": sent[0]["id"]})).text)
    assert [m["event"] for m in resumed] == ["request.completed"]  # nothing repeated, the rest delivered


STREAMS = requests_router._STREAMS


async def until_open(subject_id: str, count: int) -> None:
    async with asyncio.timeout(5):
        while STREAMS.open("acme", subject_id) < count:  # noqa: ASYNC110 - the route takes slots as it runs
            await asyncio.sleep(0.01)


def ending_of(ctx: Any, stack: Stack) -> Ending:
    now = stack.clock.now()
    return Ending(
        tenant_id="acme",
        request_id=ctx.request_id,
        subject_id=ctx.principal.subject_id,
        conversation_id=None,
        actor_chain=ctx.actor_chain,
        trace_id=ctx.trace_id,
        received_at=ctx.received_at,
        retention_days=30,
        status="completed",
        output=None,
        error=None,
        usage=UsageSummary(),
        completed_at=now,
    )
