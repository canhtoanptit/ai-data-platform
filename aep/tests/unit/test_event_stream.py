"""The progress stream's loop and wire format (02 §5.4) and the outbox envelope's order (02 §16.1), without a
database: the reads are fakes."""

import json
from datetime import timedelta

import pytest

from aep.api.sse import KEEPALIVE, RESUME, StreamSlots, event_stream, format_event
from aep.storage.outbox import EventEnvelope, Outbox
from tests.support.determinism import FixedClock
from tests.support.orchestration import T0

pytestmark = pytest.mark.unit


def envelope(n: int, kind: str = "task.status_changed") -> EventEnvelope:
    return EventEnvelope(
        event_id=f"evt_{n}",
        type=kind,
        tenant_id="acme",
        request_id="req_1",
        occurred_at=T0 + timedelta(microseconds=n),
        data={"n": n},
    )


class Reads:
    """One poll: a batch handed out per poll, then nothing; the request finished after `finished_after` polls.
    Each poll is one call — the events and the status read together, as `Outbox.poll_request` does."""

    def __init__(self, batches: list[list[EventEnvelope]], finished_after: int = 10**6) -> None:
        self.batches = batches
        self.cursors: list[str | None] = []
        self.finished_after = finished_after

    async def poll(self, after: str | None) -> tuple[list[EventEnvelope], bool]:
        self.cursors.append(after)
        batch = self.batches.pop(0) if self.batches else []
        return batch, len(self.cursors) > self.finished_after


async def collect(
    reads: Reads,
    after: str | None = None,
    *,
    clock: FixedClock | None = None,
    max_seconds: float = 900,
    **timing: float,
) -> list[str]:
    stream = event_stream(
        reads.poll, after, clock=clock or FixedClock(T0), max_seconds=max_seconds, poll_seconds=0, **timing
    )
    return [chunk async for chunk in stream]


def test_format_is_one_sse_message() -> None:
    text = format_event(envelope(1))
    lines = text.splitlines()
    assert lines[0] == "id: evt_1" and lines[1] == "event: task.status_changed" and text.endswith("\n\n")
    data = json.loads(lines[2].removeprefix("data: "))
    assert data["event_id"] == "evt_1" and data["data"] == {"n": 1} and data["occurred_at"].endswith("Z")


async def test_the_stream_follows_and_closes_after_the_terminal_event() -> None:
    reads = Reads([[envelope(1)], [], [envelope(2), envelope(3, "request.completed"), envelope(4)]])
    chunks = await collect(reads, after="evt_0")
    assert [c.splitlines()[0] for c in chunks] == ["id: evt_1", "id: evt_2", "id: evt_3"]  # nothing after it
    assert reads.cursors == ["evt_0", "evt_1", "evt_1"]  # each read starts after the last event sent


async def test_a_finished_request_without_a_terminal_event_closes() -> None:
    reads = Reads([[envelope(1)]], finished_after=0)
    chunks = await collect(reads)
    assert [c.splitlines()[0] for c in chunks] == ["id: evt_1"]
    assert len(reads.cursors) == 2  # the events, then a poll with nothing new and the request ended


async def test_a_terminal_event_read_with_the_ending_closes_at_once() -> None:
    reads = Reads([[envelope(1, "request.failed")]], finished_after=0)
    chunks = await collect(reads)
    assert chunks == [format_event(envelope(1, "request.failed"))] and len(reads.cursors) == 1


async def test_a_stream_ends_after_its_lifetime_for_the_client_to_resume() -> None:
    """02 §5.4: past `AEP_STREAM_MAX_SECONDS` by the platform's clock, `retry: 1000` and the end — no terminal
    event; a resume with `Last-Event-ID` carries on from the last event sent."""
    clock = FixedClock(T0)
    batches = [[envelope(1)], [envelope(2)], [envelope(3, "request.completed")]]

    class Aging(Reads):
        async def poll(self, after: str | None) -> tuple[list[EventEnvelope], bool]:
            answer = await super().poll(after)
            clock.advance(seconds=400)  # each poll takes the stream 400 s closer to its end
            return answer

    reads = Aging(batches)
    chunks = await collect(reads, clock=clock, max_seconds=900)
    assert [c.splitlines()[0] for c in chunks] == ["id: evt_1", "id: evt_2", "id: evt_3"]
    reads = Aging([[envelope(1)], [envelope(2)], [envelope(3)], [envelope(4, "request.completed")]])
    chunks = await collect(reads, clock=clock, max_seconds=900)
    assert chunks[-1] == RESUME and [c.splitlines()[0] for c in chunks[:-1]] == [
        "id: evt_1",
        "id: evt_2",
        "id: evt_3",
    ]
    resumed = await collect(Reads([[envelope(4, "request.completed")]]), after="evt_3", clock=clock)
    assert [c.splitlines()[0] for c in resumed] == ["id: evt_4"]


def test_stream_slots_count_per_subject_and_give_back() -> None:
    slots = StreamSlots()
    assert all(slots.take("acme", "alice", 2) for _ in range(2))
    assert not slots.take("acme", "alice", 2)  # the third
    assert slots.take("acme", "bob", 2) and slots.take(
        "globex", "alice", 2
    )  # another subject, another tenant
    slots.give_back("acme", "alice")
    assert slots.open("acme", "alice") == 1 and slots.take("acme", "alice", 2)
    for _ in range(3):
        slots.give_back("acme", "alice")
    assert slots.open("acme", "alice") == 0


async def test_keep_alive_when_nothing_happens() -> None:
    reads = Reads([], finished_after=2)
    chunks = await collect(reads, keepalive_seconds=0)
    assert len(chunks) == 2
    assert KEEPALIVE in chunks and all(c == KEEPALIVE for c in chunks)


def test_the_outbox_stamps_in_order_even_on_a_fixed_clock() -> None:
    outbox = Outbox(engines=None, clock=FixedClock(T0))  # type: ignore[arg-type]
    first = outbox.envelope("request.accepted", tenant_id="acme", request_id="req_1")
    second = outbox.envelope("task.status_changed", tenant_id="acme", request_id="req_1", data={"x": 1})
    assert first.occurred_at == T0 and second.occurred_at == T0 + timedelta(microseconds=1)
    assert first.event_id != second.event_id and first.event_id.startswith("evt_")
    with pytest.raises(ValueError):
        outbox.envelope(
            "workflow.started", tenant_id="acme", request_id="req_1"
        )  # an audit type, not an event
