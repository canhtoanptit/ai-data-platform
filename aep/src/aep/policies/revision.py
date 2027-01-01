"""`PolicyRevisionWatcher`: which policy bundle is being served, read every 30 seconds (04 §4.5).

It reads `data.aep.meta` from the decision point at start-up and every `interval` after, records each revision
it has not seen in `control.policy_bundles` (03 §4: revision, content hash, sources) for audit reconstruction,
and hands the current one to `get_ctx`, which stamps it on every request.

**`revision()` never turns an engine outage into a queue.** Once a revision has been read, `revision()`
returns it and does not call the engine: the supervised loop is what refreshes it, and a failed tick keeps the
one in hand (the decisions themselves still fail closed, each on its own). Only a process that has never read
one asks on demand — one caller at a time, the others waiting for that answer — and a failed on-demand read is
remembered for `COLD_RETRY`, so a burst of requests at start-up asks once and each gets `policy.unavailable`:
nothing authenticated is served on a bundle nobody can name.
"""

import asyncio
from datetime import datetime, timedelta
from typing import Final, Protocol

import structlog
from sqlalchemy.dialects.postgresql import insert

from aep.common.clock import Clock
from aep.common.errors import PlatformError
from aep.policies.models import RunningBundle
from aep.policies.ports import BundleMeta
from aep.storage.engine import Engines
from aep.storage.session import PLATFORM_TENANT, control_session
from aep.storage.tables import policy_bundles

_log = structlog.get_logger(__name__)

INTERVAL: Final = timedelta(seconds=30)
COLD_RETRY: Final = timedelta(seconds=1)
WATCHER_ACTOR: Final = "system:policy_watcher"


class BundleLedger(Protocol):
    async def record(self, bundle: RunningBundle) -> bool:
        """Store a revision not seen before; True when it was new."""
        ...


class DatabaseBundleLedger:
    """`control.policy_bundles` is the platform's: written on the control role in the `_platform` session."""

    def __init__(self, engines: Engines, clock: Clock) -> None:
        self._engines = engines
        self._clock = clock

    async def record(self, bundle: RunningBundle) -> bool:
        statement = (
            insert(policy_bundles)
            .values(
                revision=bundle.revision,
                content_hash=bundle.content_hash,
                sources=[source.model_dump() for source in bundle.sources],
                activated_at=self._clock.now(),
                activated_by=WATCHER_ACTOR,
            )
            .on_conflict_do_nothing(index_elements=["revision"])
            .returning(policy_bundles.c.revision)
        )
        async with control_session(self._engines, PLATFORM_TENANT) as conn:
            return (await conn.execute(statement)).first() is not None


class PolicyRevisionWatcher:
    def __init__(
        self,
        meta: BundleMeta,
        ledger: BundleLedger,
        clock: Clock,
        *,
        interval: timedelta = INTERVAL,
    ) -> None:
        self._meta = meta
        self._ledger = ledger
        self._clock = clock
        self._interval = interval
        self._current: RunningBundle | None = None
        self._lock = asyncio.Lock()
        self._cold = asyncio.Lock()  # the on-demand read of a process that has none yet
        self._cold_failed_at: datetime | None = None
        self._stop = asyncio.Event()

    @property
    def current(self) -> RunningBundle | None:
        """The bundle last read, or None when none has been."""
        return self._current

    async def refresh(self) -> RunningBundle:
        """Read the running bundle now and record it when its revision is new. Raises when it cannot be
        read."""
        async with self._lock:
            bundle = await self._meta.meta()
            if self._current is None or bundle.revision != self._current.revision:
                if await self._ledger.record(bundle):
                    _log.info("policy.revision_recorded", revision=bundle.revision)
            self._current = bundle
            return bundle

    async def revision(self) -> str:
        """The revision to stamp on a request: the one last read, without asking the engine; read on demand
        only while none ever was, and `policy.unavailable` when that read fails or failed under
        `COLD_RETRY` ago."""
        if self._current is not None:
            return self._current.revision
        async with self._cold:
            if self._current is not None:  # read by the caller this one waited for
                return self._current.revision
            failed_at = self._cold_failed_at
            if failed_at is not None and self._clock.now() - failed_at < COLD_RETRY:
                raise PlatformError("policy.unavailable", details={"cause": "revision"})
            try:
                return (await self.refresh()).revision
            except Exception as exc:
                self._cold_failed_at = self._clock.now()
                _log.error("policy.revision_read_failed", error=type(exc).__name__)
                if isinstance(exc, PlatformError):
                    raise
                raise PlatformError("policy.unavailable", details={"cause": "revision"}) from None

    def start(self, group: asyncio.TaskGroup) -> None:
        """Run the 30-second poll in `group` (the lifespan's), so it is supervised and never silent."""
        group.create_task(self._run(), name="aep-policy-revision-watcher")

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.refresh()
            except Exception as exc:  # a tick that fails is retried on the next; it never ends the loop
                _log.warning("policy.revision_read_failed", error=type(exc).__name__)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._interval.total_seconds())
            except TimeoutError:
                continue

    def close(self) -> None:
        self._stop.set()
