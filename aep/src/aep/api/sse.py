"""The progress stream's wire format and loop (02 §5.4).

`event_stream(poll, after, clock=, max_seconds=)` yields Server-Sent Events: one message per outbox event
(`id` is the `event_id`, `event` its type, `data` the envelope as compact JSON), a comment line `: keep-alive`
when nothing was sent for `KEEPALIVE_SECONDS`, and the end of the stream after `request.completed` or
`request.failed`.

- Each poll is one statement (`Outbox.poll_request`): the events after the last one sent — at the start, after
  the client's `Last-Event-ID` — and whether the request is still open, read together. So a stream on a
  finished request replays its events and closes, and one whose request finished without a terminal event on
  record (it ended before the outbox existed) closes when a poll finds nothing new and the request ended:
  whatever the ending transaction wrote is in that same read.
- A stream lives at most `max_seconds` (`AEP_STREAM_MAX_SECONDS`) by the platform's clock: then it writes
  `retry: 1000` and ends without a terminal event, and the client resumes with `Last-Event-ID` — as it must
  after any stream that ends without one.
- The waits between polls and the keep-alive are transport timing, read from the event loop's monotonic
  clock, not the platform's `Clock`.
- A client that disconnects ends the stream (Starlette cancels the generator); nothing else is affected.

How many streams one subject holds open at once in one process is `StreamSlots`'
(`AEP_STREAM_MAX_PER_SUBJECT`): the route takes a slot before it answers and the stream gives it back in a
`finally`.
"""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from typing import Final

from aep.common.clock import Clock
from aep.storage.outbox import TERMINAL_EVENT_TYPES, EventEnvelope

__all__ = [
    "KEEPALIVE_SECONDS",
    "MEDIA_TYPE",
    "POLL_SECONDS",
    "RESUME",
    "EventEnvelope",
    "StreamSlots",
    "event_stream",
    "format_event",
]

POLL_SECONDS: Final = 0.25
KEEPALIVE_SECONDS: Final = 15.0
KEEPALIVE: Final = ": keep-alive\n\n"
RESUME: Final = "retry: 1000\n\n"  # how long the client waits before it reconnects, in milliseconds
MEDIA_TYPE: Final = "text/event-stream"

# One poll: the events after a cursor, and whether the request has ended.
Poll = Callable[[str | None], Awaitable[tuple[list[EventEnvelope], bool]]]


def format_event(envelope: EventEnvelope) -> str:
    data = json.dumps(envelope.model_dump(mode="json"), separators=(",", ":"), ensure_ascii=False)
    return f"id: {envelope.event_id}\nevent: {envelope.type}\ndata: {data}\n\n"


class StreamSlots:
    """Streams open per subject in this process (02 §5.4). Counted in memory: a stream is a connection to
    this process, and it is this process's sockets and polls the limit protects."""

    def __init__(self) -> None:
        self._open: dict[tuple[str, str], int] = {}

    def take(self, tenant_id: str, subject_id: str, limit: int) -> bool:
        key = (tenant_id, subject_id)
        if self._open.get(key, 0) >= limit:
            return False
        self._open[key] = self._open.get(key, 0) + 1
        return True

    def give_back(self, tenant_id: str, subject_id: str) -> None:
        key = (tenant_id, subject_id)
        left = self._open.get(key, 0) - 1
        if left > 0:
            self._open[key] = left
        else:
            self._open.pop(key, None)

    def open(self, tenant_id: str, subject_id: str) -> int:
        return self._open.get((tenant_id, subject_id), 0)


async def event_stream(
    poll: Poll,
    after: str | None,
    *,
    clock: Clock,
    max_seconds: float,
    poll_seconds: float = POLL_SECONDS,
    keepalive_seconds: float = KEEPALIVE_SECONDS,
) -> AsyncIterator[str]:
    loop = asyncio.get_running_loop()
    last_sent = loop.time()
    ends_at = clock.now() + timedelta(seconds=max_seconds)
    cursor = after
    while True:
        if clock.now() >= ends_at:
            yield RESUME  # its life is over: the client resumes from the last id it received
            return
        batch, finished = await poll(cursor)
        for envelope in batch:
            yield format_event(envelope)
            cursor = envelope.event_id
            last_sent = loop.time()
            if envelope.type in TERMINAL_EVENT_TYPES:
                return
        if batch:
            continue  # there may be more than one poll's worth
        if finished:
            return
        if loop.time() - last_sent >= keepalive_seconds:
            yield KEEPALIVE
            last_sent = loop.time()
        await asyncio.sleep(poll_seconds)
