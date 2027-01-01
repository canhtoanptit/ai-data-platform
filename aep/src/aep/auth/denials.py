"""The `auth.denied` audit events, written after the response and folded (02 §16.2, 04 §11).

A refused request must not cost a database write of its own: an unauthenticated caller could otherwise turn
the audit trail into a write amplifier, every garbage token one more row under the `_platform` chain's
advisory lock. So denials are recorded in memory, in the request, and written by one supervised task the
application's lifespan runs:

- a denial is keyed by (trail, reason, subject) — the trail is `_platform` or the tenant whose trail it
  belongs in, the subject is the caller's subject id when the token was verified and none before;
- the first denial of a key is written at once (as soon as the writer gets to it, never waiting for a window)
  with `details.count = 1`, and opens a 60-second window;
- repeats inside the window are folded: when the window closes — or at shutdown — one more event is written,
  `details.count` the number of repeats, and the key is free again;
- at most `MAX_LIVE_KEYS` keys with a subject are open at once; beyond that a denial folds into the key of its
  trail and reason with no subject, so a flood of denials for made-up subjects writes a bounded number of
  rows.

Every single denial is still counted (`aep_auth_denied_total{reason}`) and logged with its request id by the
caller; only the audit rows are folded. Time is the injected clock's; the writer waits on the queue with a
real timeout only to notice windows that have closed.
"""

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Protocol

import structlog

from aep.auth.context import PLATFORM_ACTOR
from aep.common.clock import Clock
from aep.common.types import Actor
from aep.observability import counters
from aep.observability.audit import AuditEmitter, AuditEvent
from aep.storage.engine import Engines
from aep.storage.session import PLATFORM_TENANT, tenant_session

_log = structlog.get_logger(__name__)

WINDOW: Final = timedelta(seconds=60)
MAX_LIVE_KEYS: Final = 1000
MAX_QUEUED_EVENTS: Final = 10_000
TICK_SECONDS: Final = 1.0

_Key = tuple[str, str, str | None]


@dataclass(frozen=True, slots=True)
class Denial:
    trail: str  # `_platform`, or the tenant whose own trail records it
    reason: str
    actor: tuple[Actor, ...]
    subject_id: str | None
    request_id: str
    trace_id: str


@dataclass(slots=True)
class _Window:
    opened_at: datetime
    first: Denial
    last: Denial | None = None
    repeats: int = 0


class DenialSink(Protocol):
    async def write(self, event: AuditEvent) -> None: ...


class AuditDenialSink:
    """Writes an event in its trail: `_platform` in a transaction of its own, a tenant in its own session."""

    def __init__(self, emitter: AuditEmitter, engines: Engines) -> None:
        self._emitter = emitter
        self._engines = engines

    async def write(self, event: AuditEvent) -> None:
        if event.tenant_id == PLATFORM_TENANT:
            await self._emitter.emit_platform(event)
            return
        async with tenant_session(self._engines, event.tenant_id) as conn:
            await self._emitter.emit(conn, event)


class DenialAuditor:
    def __init__(
        self,
        sink: DenialSink,
        clock: Clock,
        *,
        window: timedelta = WINDOW,
        max_live_keys: int = MAX_LIVE_KEYS,
        tick_seconds: float = TICK_SECONDS,
    ) -> None:
        self._sink = sink
        self._clock = clock
        self._window = window
        self._max_live_keys = max_live_keys
        self._tick = tick_seconds
        # Open windows in the order they opened, so the ones that have closed are always at the front.
        self._live: OrderedDict[_Key, _Window] = OrderedDict()
        # `None` is the writer's signal to stop.
        self._queue: asyncio.Queue[AuditEvent | None] = asyncio.Queue(maxsize=MAX_QUEUED_EVENTS)
        self._has_writer = False

    # --- in the request: no I/O ---------------------------------------------------------------------------

    def record(self, denial: Denial) -> None:
        now = self._clock.now()
        self._flush_due(now)
        key: _Key = (denial.trail, denial.reason, denial.subject_id)
        if key not in self._live and denial.subject_id is not None and len(self._live) >= self._max_live_keys:
            # Too many callers at once to keep apart: fold into the trail's and reason's own key.
            key = (denial.trail, denial.reason, None)
            denial = Denial(
                denial.trail, denial.reason, (PLATFORM_ACTOR,), None, denial.request_id, denial.trace_id
            )
        window = self._live.get(key)
        if window is None:
            self._live[key] = _Window(opened_at=now, first=denial)
            self._enqueue(self._event(denial, count=1))
            return
        window.repeats += 1
        window.last = denial

    def flush_due(self) -> None:
        """Queue the folded event of every window that has closed by the clock."""
        self._flush_due(self._clock.now())

    def _flush_due(self, now: datetime) -> None:
        while self._live:
            key, window = next(iter(self._live.items()))
            if now - window.opened_at < self._window:
                return
            del self._live[key]
            self._close(window)

    def _close(self, window: _Window) -> None:
        if window.repeats:
            self._enqueue(self._event(window.last or window.first, count=window.repeats))

    def _event(self, denial: Denial, *, count: int) -> AuditEvent:
        return AuditEvent(
            tenant_id=denial.trail,
            event_type="auth.denied",
            outcome="denied",
            actor=list(denial.actor),
            subject_id=denial.subject_id,
            request_id=denial.request_id,
            trace_id=denial.trace_id,
            details={"reason": denial.reason, "count": count},
        )

    def _enqueue(self, event: AuditEvent) -> None:
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            # The writer is far behind; the counter still holds every denial.
            _log.warning("auth.denied_audit_dropped", reason=event.details.get("reason"))
            counters.inc("aep_auth_denied_audit_dropped_total")

    # --- the writer: one supervised task of the application's lifespan ----------------------------------

    def start(self, group: asyncio.TaskGroup) -> None:
        """Run the writer in `group` (the lifespan's), so a failure of it is never silent."""
        self._has_writer = True
        group.create_task(self._run(), name="aep-auth-denied-writer")

    async def _run(self) -> None:
        """Write queued events until the stop mark `close()` queues; never raises."""
        while True:
            try:
                event = await asyncio.wait_for(self._queue.get(), timeout=self._tick)
            except TimeoutError:
                self._flush_due(self._clock.now())
                continue
            try:
                if event is None:
                    return
                await self._write(event)
            finally:
                self._queue.task_done()

    async def drain(self) -> None:
        """Until everything queued so far is written."""
        if self._has_writer:
            await self._queue.join()
            return
        while not self._queue.empty():
            event = self._queue.get_nowait()
            try:
                if event is not None:
                    await self._write(event)
            finally:
                self._queue.task_done()

    async def close(self) -> None:
        """Fold every open window into its event, write everything queued, and stop the writer."""
        while self._live:
            _, window = self._live.popitem(last=False)
            self._close(window)
        if self._has_writer:
            await self._queue.put(None)  # behind everything queued: the writer stops when it gets there
        await self.drain()

    async def _write(self, event: AuditEvent) -> None:
        try:
            await self._sink.write(event)
        except Exception as exc:
            # Never the event's content: its reason, and the class of what went wrong.
            _log.warning(
                "auth.denied_audit_failed", reason=event.details.get("reason"), error=type(exc).__name__
            )
            counters.inc("aep_auth_denied_audit_failed_total")
