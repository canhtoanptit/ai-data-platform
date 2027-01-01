"""`PolicyRevisionWatcher.revision()` (04 §4.5): served from what was read, never a queue in front of an
engine that is down."""

import asyncio

import pytest

from aep.common.errors import PlatformError
from aep.policies.models import RunningBundle
from aep.policies.revision import PolicyRevisionWatcher
from tests.support.determinism import FixedClock
from tests.support.policy import MemoryBundleLedger

pytestmark = pytest.mark.unit


class CountingMeta:
    """A meta source that answers `answers` times, then fails; every call counted, each a little slow so that
    concurrent callers would pile up behind it if they asked."""

    def __init__(self, answers: int) -> None:
        self.calls = 0
        self._answers = answers

    async def meta(self) -> RunningBundle:
        self.calls += 1
        await asyncio.sleep(0.01)
        if self.calls > self._answers:
            raise OSError("engine down")
        return RunningBundle(
            revision="2026-12-06.abcdef123456", content_hash="0" * 64, sources=[], pack_policies={}
        )


async def test_revision_is_served_without_asking_the_engine_once_read() -> None:
    meta = CountingMeta(answers=1)
    watcher = PolicyRevisionWatcher(meta, MemoryBundleLedger(), FixedClock())
    await watcher.refresh()
    assert meta.calls == 1

    clock_independent = await asyncio.gather(*(watcher.revision() for _ in range(200)))
    assert set(clock_independent) == {"2026-12-06.abcdef123456"}
    assert meta.calls == 1  # the engine is now down, and nobody asked it

    # The supervised loop's tick does ask, fails, and keeps the revision in hand.
    with pytest.raises(OSError):
        await watcher.refresh()
    assert await watcher.revision() == "2026-12-06.abcdef123456"
    assert meta.calls == 2


async def test_revision_is_not_read_again_however_old_it_is() -> None:
    meta = CountingMeta(answers=5)
    clock = FixedClock()
    watcher = PolicyRevisionWatcher(meta, MemoryBundleLedger(), clock)
    await watcher.revision()
    clock.advance(hours=3)
    await watcher.revision()
    assert meta.calls == 1


async def test_a_cold_start_burst_asks_once() -> None:
    meta = CountingMeta(answers=0)
    clock = FixedClock()
    watcher = PolicyRevisionWatcher(meta, MemoryBundleLedger(), clock)

    answers = await asyncio.gather(*(watcher.revision() for _ in range(50)), return_exceptions=True)
    assert meta.calls == 1
    assert all(isinstance(a, PlatformError) and a.code == "policy.unavailable" for a in answers)

    # Still inside the second: remembered, not asked.
    clock.advance(milliseconds=900)
    with pytest.raises(PlatformError):
        await watcher.revision()
    assert meta.calls == 1

    # After it, the next caller asks again.
    clock.advance(milliseconds=200)
    with pytest.raises(PlatformError):
        await watcher.revision()
    assert meta.calls == 2


async def test_a_cold_start_burst_shares_the_one_answer() -> None:
    meta = CountingMeta(answers=1)
    watcher = PolicyRevisionWatcher(meta, MemoryBundleLedger(), FixedClock())
    answers = await asyncio.gather(*(watcher.revision() for _ in range(50)))
    assert set(answers) == {"2026-12-06.abcdef123456"} and meta.calls == 1
