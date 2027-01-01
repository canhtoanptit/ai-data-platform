"""`DenialAuditor` on its own (no I/O): the writer task, the trails, and what happens when writing fails.

The named tests of the folding — first at once, repeats folded, flushed at shutdown, a bounded flood — are in
`test_deps.py`, through the request path.
"""

import asyncio
from typing import Any

import pytest

from aep.auth.context import PLATFORM_ACTOR
from aep.auth.denials import AuditDenialSink, Denial, DenialAuditor
from aep.common.settings import Settings
from aep.observability import counters
from aep.observability.audit import AuditEmitter, AuditEvent
from aep.storage.engine import Engines
from tests.support.determinism import FixedClock
from tests.support.fakes import RecordingDenialSink

pytestmark = pytest.mark.unit


def _denial(reason: str = "bad_signature", subject: str | None = None, trail: str = "_platform") -> Denial:
    return Denial(
        trail=trail,
        reason=reason,
        actor=(PLATFORM_ACTOR,),
        subject_id=subject,
        request_id="req_1",
        trace_id="0" * 32,
    )


async def test_the_writer_closes_windows_by_itself() -> None:
    sink, clock = RecordingDenialSink(), FixedClock()
    auditor = DenialAuditor(sink, clock, tick_seconds=0.01)
    async with asyncio.TaskGroup() as group:
        auditor.start(group)
        for _ in range(3):
            auditor.record(_denial())
        await auditor.drain()
        assert [event.details["count"] for event in sink.events] == [1]
        clock.advance(seconds=60)
        for _ in range(100):  # the writer looks at the clock every tick; no request needs to come
            if len(sink.events) == 2:
                break
            await asyncio.sleep(0.01)
        await auditor.close()
    assert [event.details["count"] for event in sink.events] == [1, 2]


async def test_a_new_window_opens_after_one_closes() -> None:
    sink, clock = RecordingDenialSink(), FixedClock()
    auditor = DenialAuditor(sink, clock)
    auditor.record(_denial())
    clock.advance(seconds=61)
    auditor.record(_denial())  # the old window had no repeats: nothing to fold; this one is a first again
    await auditor.close()
    assert [event.details["count"] for event in sink.events] == [1, 1]


async def test_a_failing_sink_is_counted_and_never_raises() -> None:
    counters.reset()
    sink = RecordingDenialSink()
    sink.failing = True
    auditor = DenialAuditor(sink, FixedClock())
    auditor.record(_denial("bad_signature"))
    auditor.record(_denial("expired"))
    await auditor.close()
    assert counters.value("aep_auth_denied_audit_failed_total") == 2


async def test_a_full_queue_drops_and_counts() -> None:
    counters.reset()
    sink = RecordingDenialSink()
    auditor = DenialAuditor(sink, FixedClock())
    auditor._queue = asyncio.Queue(maxsize=1)  # a writer far behind
    auditor.record(_denial("bad_signature"))
    auditor.record(_denial("expired"))
    assert counters.value("aep_auth_denied_audit_dropped_total") == 1
    await auditor.close()
    assert [event.details["reason"] for event in sink.events] == ["bad_signature"]


async def test_past_the_bound_denials_fold_into_their_reason() -> None:
    sink = RecordingDenialSink()
    auditor = DenialAuditor(sink, FixedClock(), max_live_keys=2)
    for subject in ("s1", "s2", "s3", "s4"):
        auditor.record(_denial("tenant_unresolved", subject))
    await auditor.close()
    assert [(event.subject_id, event.details["count"]) for event in sink.events] == [
        ("s1", 1),
        ("s2", 1),
        (None, 1),  # s3, with no subject: the key of its reason
        (None, 1),  # s4, folded into it, written at shutdown
    ]
    assert all(event.actor == [PLATFORM_ACTOR] for event in sink.events if event.subject_id is None)


class _Emitter(AuditEmitter):
    def __init__(self, engines: Engines) -> None:
        super().__init__(engines)
        self.written: list[tuple[str, Any]] = []

    async def emit_platform(self, event: AuditEvent) -> None:  # type: ignore[override]
        self.written.append(("platform", event.tenant_id))

    async def emit(self, conn: Any, event: AuditEvent) -> None:  # type: ignore[override]
        self.written.append(("tenant", event.tenant_id))


async def test_the_sink_writes_each_event_in_its_trail(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import asynccontextmanager

    from aep.auth import denials

    opened: list[str] = []

    @asynccontextmanager
    async def session(engines: Engines, tenant_id: str) -> Any:
        opened.append(tenant_id)
        yield None

    monkeypatch.setattr(denials, "tenant_session", session)
    engines = Engines(settings)
    emitter = _Emitter(engines)
    sink = AuditDenialSink(emitter, engines)
    auditor = DenialAuditor(sink, FixedClock())
    auditor.record(_denial("bad_signature"))
    auditor.record(_denial("subject_locked", "s1", trail="acme"))
    await auditor.close()
    assert emitter.written == [("platform", "_platform"), ("tenant", "acme")]
    assert opened == [
        "acme"
    ]  # the tenant's trail in its own session; `_platform` in a transaction of its own
    await engines.dispose()
