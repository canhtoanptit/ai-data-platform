"""The subject record, `runtime.subjects` (04 §3.7, 02 §21.4): who was seen, with which roles, when.

`SubjectRegistry.seen(principal)` runs after a request's response is decided. It writes the subject's roles,
groups and attributes when they differ from what this process last wrote for (tenant, subject), and otherwise
at most once per `AEP_SUBJECT_SEEN_INTERVAL_S` — an in-process, bounded map of what was written and when;
several replicas each write once per interval, which is harmless. No Valkey: the cache module arrives in
WP-2.1 and is not needed for this.

It never fails the request: any exception is logged, by class, and swallowed. Durable work narrows its
snapshot to the latest record (04 §3.5 step 4), so a write that is lost costs at most one interval of
narrowing, never a widening.
"""

from collections import OrderedDict
from datetime import datetime, timedelta
from typing import Protocol

import structlog
from sqlalchemy.dialects.postgresql import insert

from aep.common.clock import Clock
from aep.common.hashing import canonical_json, sha256_hex
from aep.common.types import Principal
from aep.observability import counters
from aep.storage.engine import Engines
from aep.storage.session import tenant_session
from aep.storage.tables import subjects

_log = structlog.get_logger(__name__)

MAX_REMEMBERED_SUBJECTS = 100_000


class SubjectWriter(Protocol):
    async def write(self, principal: Principal, seen_at: datetime) -> None: ...


class DatabaseSubjectWriter:
    def __init__(self, engines: Engines) -> None:
        self._engines = engines

    async def write(self, principal: Principal, seen_at: datetime) -> None:
        values = {
            "tenant_id": principal.tenant_id,
            "subject_id": principal.subject_id,
            "subject_type": principal.subject_type,
            "username": principal.username,
            "roles": sorted(principal.roles),
            "groups": sorted(principal.groups),
            "attributes": dict(principal.attributes),
            "first_seen_at": seen_at,
            "last_seen_at": seen_at,
        }
        statement = insert(subjects).values(values)
        statement = statement.on_conflict_do_update(
            index_elements=[subjects.c.tenant_id, subjects.c.subject_id],
            set_={
                name: statement.excluded[name]
                for name in ("subject_type", "username", "roles", "groups", "attributes", "last_seen_at")
            },
        )
        async with tenant_session(self._engines, principal.tenant_id) as conn:
            await conn.execute(statement)


def _grants_hash(principal: Principal) -> str:
    return sha256_hex(
        canonical_json(
            {
                "type": principal.subject_type,
                "roles": sorted(principal.roles),
                "groups": sorted(principal.groups),
                "attributes": principal.attributes,
            }
        )
    )


class SubjectRegistry:
    def __init__(self, writer: SubjectWriter, clock: Clock, *, interval_seconds: int) -> None:
        self._writer = writer
        self._clock = clock
        self._interval = timedelta(seconds=interval_seconds)
        self._written: OrderedDict[tuple[str, str], tuple[str, datetime]] = OrderedDict()

    async def seen(self, principal: Principal) -> None:
        try:
            await self._seen(principal)
        except Exception as exc:
            _log.warning("auth.subject_seen_failed", tenant_id=principal.tenant_id, error=type(exc).__name__)
            counters.inc("aep_subject_seen_failed_total")

    async def _seen(self, principal: Principal) -> None:
        key = (principal.tenant_id, principal.subject_id)
        digest = _grants_hash(principal)
        now = self._clock.now()
        last = self._written.get(key)
        if last is not None and last[0] == digest and now - last[1] < self._interval:
            return
        await self._writer.write(principal, now)
        self._written[key] = (digest, now)
        self._written.move_to_end(key)
        while len(self._written) > MAX_REMEMBERED_SUBJECTS:
            self._written.popitem(last=False)
