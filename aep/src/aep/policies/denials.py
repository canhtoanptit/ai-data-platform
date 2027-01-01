"""A repeated denial is folded (02 §12.5): the sibling of `aep.auth.denials` for policy decisions.

A caller who is refused can ask again as often as they like; every refusal stored and audited in full would
let any signed-in person fill their tenant's decisions table and audit trail at will. So:

- a denial is keyed by (tenant, subject, action, resource type and id, reasons) — `DenialKey`;
- the first denial of a key is stored and audited **in the request**, exactly as before (`PolicyService`), and
  opens a 60-second window here;
- a denial with the same key inside the window writes nothing in the request: `PolicyService` counts it
  (`aep_policy_decisions_total` as any decision, and `aep_policy_denied_repeats_total{action}`), logs it with
  its request id, and answers it as the first — with the first decision's id;
- when the window closes, or at shutdown, if there were repeats, one more `policy.evaluated` event is written
  to the tenant's trail by one supervised task of the application's lifespan, with `details.decision_id` the
  first decision's and `details.repeats` their number; then the key is free again;
- at most `MAX_LIVE_KEYS` keys are open at once; beyond that a denial folds into the key of its tenant, action
  and reasons alone, so denials for made-up resources write a bounded number of rows. The event that closes
  such a key names no subject.

An allow is never folded. Why this is a sibling of `aep.auth.denials` rather than a generalisation of it: the
first event of a key is written differently (here in the request, with the stored decision, in one
transaction; there after the response, by the writer), the key and the closing event's contents differ, and
`policies` does not import `auth` (05 §1) — what they share is the window arithmetic, a few lines.

Time is the injected clock's; the writer waits on its queue with a real timeout only to notice windows that
have closed.
"""

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Protocol

import structlog

from aep.common.clock import Clock
from aep.common.types import Actor
from aep.observability import counters
from aep.observability.audit import AuditEmitter, AuditEvent
from aep.storage.engine import Engines
from aep.storage.session import tenant_session

_log = structlog.get_logger(__name__)

WINDOW: Final = timedelta(seconds=60)
MAX_LIVE_KEYS: Final = 1000
MAX_QUEUED_EVENTS: Final = 10_000
TICK_SECONDS: Final = 1.0

REPEATS_COUNTER: Final = "aep_policy_denied_repeats_total"
DROPPED_COUNTER: Final = "aep_policy_denied_audit_dropped_total"
FAILED_COUNTER: Final = "aep_policy_denied_audit_failed_total"

# The actor of an event that folds many subjects' denials: the platform itself (the same identity as
# `aep.auth.context.PLATFORM_ACTOR`, which this layer does not import).
FOLDING_ACTOR: Final = Actor(type="platform", id="aep-api")


@dataclass(frozen=True, slots=True)
class DenialKey:
    tenant_id: str
    subject_id: str | None
    action: str
    resource_type: str | None
    resource_id: str | None
    reasons: tuple[str, ...]

    def folded(self) -> "DenialKey":
        """The key of the tenant, action and reasons alone, for when too many keys are open."""
        return DenialKey(self.tenant_id, None, self.action, None, None, self.reasons)


@dataclass(slots=True)
class _Window:
    opened_at: datetime
    decision_id: str
    first: AuditEvent
    repeats: int = 0


class DecisionEventSink(Protocol):
    async def write(self, event: AuditEvent) -> None: ...


class AuditDecisionEventSink:
    """Writes the closing event in its tenant's own trail, in a session of that tenant."""

    def __init__(self, emitter: AuditEmitter, engines: Engines) -> None:
        self._emitter = emitter
        self._engines = engines

    async def write(self, event: AuditEvent) -> None:
        async with tenant_session(self._engines, event.tenant_id) as conn:
            await self._emitter.emit(conn, event)


class DenialFolder:
    def __init__(
        self,
        sink: DecisionEventSink,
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
        self._live: OrderedDict[DenialKey, _Window] = OrderedDict()
        # `None` is the writer's signal to stop.
        self._queue: asyncio.Queue[AuditEvent | None] = asyncio.Queue(maxsize=MAX_QUEUED_EVENTS)
        self._has_writer = False

    # --- in the request: no I/O ---------------------------------------------------------------------------

    def repeat_of(self, key: DenialKey) -> tuple[DenialKey, str | None]:
        """The key this denial is kept under, and the id of the first decision of its open window — or None
        when no window is open for it (the denial is then stored, and `opened` called)."""
        self._flush_due(self._clock.now())
        if key not in self._live and len(self._live) >= self._max_live_keys:
            key = key.folded()  # too many at once to keep apart
        window = self._live.get(key)
        if window is None:
            return key, None
        window.repeats += 1
        return key, window.decision_id

    def opened(self, key: DenialKey, decision_id: str, first: AuditEvent) -> None:
        """The first denial of `key` was stored and audited: open its window."""
        if key not in self._live:
            self._live[key] = _Window(opened_at=self._clock.now(), decision_id=decision_id, first=first)

    @property
    def open_keys(self) -> int:
        return len(self._live)

    def flush_due(self) -> None:
        """Queue the closing event of every window that has closed by the clock."""
        self._flush_due(self._clock.now())

    def _flush_due(self, now: datetime) -> None:
        while self._live:
            key, window = next(iter(self._live.items()))
            if now - window.opened_at < self._window:
                return
            del self._live[key]
            self._close(key, window)

    def _close(self, key: DenialKey, window: _Window) -> None:
        if window.repeats:
            self._enqueue(self._closing_event(key, window))

    def _closing_event(self, key: DenialKey, window: _Window) -> AuditEvent:
        first = window.first
        named = key.subject_id is not None  # a folded key speaks for many subjects and names none
        details = {
            "decision_id": window.decision_id,
            "repeats": window.repeats,
            "action": key.action,
            "allow": False,
            "reasons": list(key.reasons),
            "policy_revision": first.details.get("policy_revision"),
        }
        return AuditEvent(
            tenant_id=key.tenant_id,
            event_type="policy.evaluated",
            outcome="denied",
            actor=list(first.actor) if named else [FOLDING_ACTOR],
            subject_id=first.subject_id if named else None,
            capability_id=first.capability_id if named else None,
            tool_id=first.tool_id if named else None,
            target=dict(first.target) if named else {},
            policy_decision_id=window.decision_id,
            details=details,
        )

    def _enqueue(self, event: AuditEvent) -> None:
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            # The writer is far behind; every denial was still refused, counted and logged.
            _log.warning("policy.denied_audit_dropped", action=event.details.get("action"))
            counters.inc(DROPPED_COUNTER)

    # --- the writer: one supervised task of the application's lifespan ----------------------------------

    def start(self, group: asyncio.TaskGroup) -> None:
        """Run the writer in `group` (the lifespan's), so a failure of it is never silent."""
        self._has_writer = True
        group.create_task(self._run(), name="aep-policy-denied-writer")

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
            key, window = self._live.popitem(last=False)
            self._close(key, window)
        if self._has_writer:
            await self._queue.put(None)  # behind everything queued: the writer stops when it gets there
        await self.drain()

    async def _write(self, event: AuditEvent) -> None:
        try:
            await self._sink.write(event)
        except Exception as exc:
            # Never the event's content: its action, and the class of what went wrong.
            _log.warning(
                "policy.denied_audit_failed", action=event.details.get("action"), error=type(exc).__name__
            )
            counters.inc(FAILED_COUNTER)
