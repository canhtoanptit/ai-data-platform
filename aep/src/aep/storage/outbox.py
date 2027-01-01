"""The transactional outbox (03 §11, ADR-008): an event is inserted in the transaction of the change it
describes, read back by the progress stream (02 §5.4), and published by the worker's relay.

`Outbox.envelope(...)` makes an `EventEnvelope` (02 §16.1); `Outbox.add(conn, envelope)` inserts it in the
caller's transaction; `read_for_request(tenant_id, request_id, after_event_id)` reads one request's events in
(`created_at`, `event_id`) order, after the one a client last saw (`Last-Event-ID`).

**Order.** A stream resumes after the last event it sent, so the order must be total and follow the order the
events were produced in. `created_at` is therefore assigned here, not by the column's `now()` — which is the
same for every row of one transaction — and never goes backwards within a process: each event is stamped
`max(clock.now(), previous + 1 µs)`. One request's events are produced one after another (the request service,
then its run's saves, then its finishing), so their commit order is their stamp order. The `event_id` (a ULID)
only breaks a tie that cannot arise within a process.

**Content.** Events carry identifiers, statuses and codes (ADR-008). The one exception is the contract's own:
`output.delta` carries the rendered text of the answer the caller is about to read (02 §5.4). The outbox is a
tenant table under the row policies, and the stream is owner-checked like the request itself.
"""

from datetime import datetime, timedelta
from typing import Final, Literal

from pydantic import Field, field_serializer
from sqlalchemy import exists, func, insert, or_, select, true, tuple_
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.clock import Clock, format_timestamp
from aep.common.ids import IdPrefix, new_id
from aep.common.types import ContractModel, JsonValue
from aep.storage.engine import Engines
from aep.storage.session import tenant_session
from aep.storage.tables import outbox as t
from aep.storage.tables import requests

__all__ = ["STREAM_EVENT_TYPES", "TERMINAL_EVENT_TYPES", "EventEnvelope", "Outbox"]

# 02 §5.4: what the progress stream carries; `tenant.budget_warning` belongs to no request.
STREAM_EVENT_TYPES: Final[frozenset[str]] = frozenset(
    {
        "request.accepted",
        "routing.decided",
        "plan.validated",
        "task.status_changed",
        "confirmation.requested",
        "confirmation.decided",
        "approval.requested",
        "approval.decided",
        "output.delta",
        "request.completed",
        "request.failed",
    }
)
EVENT_TYPES: Final[frozenset[str]] = STREAM_EVENT_TYPES | {"tenant.budget_warning"}
TERMINAL_EVENT_TYPES: Final[frozenset[str]] = frozenset({"request.completed", "request.failed"})
_TICK: Final = timedelta(microseconds=1)
_BATCH: Final = 500


class EventEnvelope(ContractModel):
    """02 §16.1. Field names follow CloudEvents 1.0 semantics."""

    event_id: str
    type: str
    spec_version: Literal["1"] = "1"
    source: str = "aep-api"
    tenant_id: str
    request_id: str | None = None
    workflow_id: str | None = None
    trace_id: str | None = None
    occurred_at: datetime
    data: dict[str, JsonValue] = Field(default_factory=dict)

    @field_serializer("occurred_at")
    def _timestamp(self, value: datetime) -> str:
        return format_timestamp(value)


class Outbox:
    def __init__(self, engines: Engines, clock: Clock, *, source: str = "aep-api") -> None:
        self._engines = engines
        self._clock = clock
        self._source = source
        self._last: datetime | None = None

    def _stamp(self) -> datetime:
        now = self._clock.now()
        if self._last is not None and now <= self._last:
            now = self._last + _TICK
        self._last = now
        return now

    def envelope(
        self,
        event_type: str,
        *,
        tenant_id: str,
        request_id: str | None,
        workflow_id: str | None = None,
        trace_id: str | None = None,
        data: dict[str, JsonValue] | None = None,
    ) -> EventEnvelope:
        if event_type not in EVENT_TYPES:
            raise ValueError(f"{event_type!r} is not an event of 02 §5.4 / §16")
        return EventEnvelope(
            event_id=new_id(IdPrefix.OUTBOX_EVENT),
            type=event_type,
            source=self._source,
            tenant_id=tenant_id,
            request_id=request_id,
            workflow_id=workflow_id,
            trace_id=trace_id,
            occurred_at=self._stamp(),
            data=data or {},
        )

    async def add(self, conn: AsyncConnection, envelope: EventEnvelope) -> None:
        """Insert in the caller's transaction, which must be a session of the event's tenant."""
        await conn.execute(
            insert(t).values(
                event_id=envelope.event_id,
                tenant_id=envelope.tenant_id,
                event_type=envelope.type,
                payload=envelope.model_dump(mode="json"),
                created_at=envelope.occurred_at,
            )
        )

    async def emit(
        self,
        conn: AsyncConnection,
        event_type: str,
        *,
        tenant_id: str,
        request_id: str | None,
        workflow_id: str | None = None,
        trace_id: str | None = None,
        data: dict[str, JsonValue] | None = None,
    ) -> EventEnvelope:
        envelope = self.envelope(
            event_type,
            tenant_id=tenant_id,
            request_id=request_id,
            workflow_id=workflow_id,
            trace_id=trace_id,
            data=data,
        )
        await self.add(conn, envelope)
        return envelope

    async def read_for_request(
        self, tenant_id: str, request_id: str, after_event_id: str | None = None, *, limit: int = _BATCH
    ) -> list[EventEnvelope]:
        """One request's events after `after_event_id`, oldest first. An id that is not one of this request's
        events — another tenant's, another request's, one that never existed — reads from the start: a client
        is sent too much rather than too little, and learns nothing about the id."""
        request = t.c.payload["request_id"].astext
        async with tenant_session(self._engines, tenant_id) as conn:
            query = select(t.c.payload).where(t.c.tenant_id == tenant_id, request == request_id)
            if after_event_id is not None:
                cursor = (
                    await conn.execute(
                        select(t.c.created_at, t.c.event_id).where(
                            t.c.tenant_id == tenant_id, request == request_id, t.c.event_id == after_event_id
                        )
                    )
                ).one_or_none()
                if cursor is not None:
                    query = query.where(
                        tuple_(t.c.created_at, t.c.event_id) > tuple_(cursor.created_at, cursor.event_id)
                    )
            rows = await conn.execute(query.order_by(t.c.created_at, t.c.event_id).limit(limit))
            return [EventEnvelope.model_validate(row.payload) for row in rows]

    async def poll_request(
        self, tenant_id: str, request_id: str, after_event_id: str | None = None, *, limit: int = _BATCH
    ) -> tuple[list[EventEnvelope], str | None]:
        """What one poll of the progress stream reads, in one statement: the request's events after
        `after_event_id` (the same rule as `read_for_request`), and the request's status — None when there is
        no such request. Read together, a status that says the request has ended comes with every event the
        ending transaction wrote."""
        request = t.c.payload["request_id"].astext
        events = select(t.c.payload, t.c.created_at, t.c.event_id).where(
            t.c.tenant_id == tenant_id, request == request_id
        )
        if after_event_id is not None:
            cursor = (
                select(t.c.created_at, t.c.event_id)
                .where(t.c.tenant_id == tenant_id, request == request_id, t.c.event_id == after_event_id)
                .cte("cursor")
            )
            events = events.where(
                or_(
                    ~exists(select(cursor.c.event_id)),
                    tuple_(t.c.created_at, t.c.event_id)
                    > tuple_(
                        select(cursor.c.created_at).scalar_subquery(),
                        select(cursor.c.event_id).scalar_subquery(),
                    ),
                )
            )
        batch = events.order_by(t.c.created_at, t.c.event_id).limit(limit).lateral("batch")
        query = (
            select(requests.c.status, batch.c.payload)
            .select_from(requests.outerjoin(batch, true()))
            .where(requests.c.tenant_id == tenant_id, requests.c.request_id == request_id)
            .order_by(batch.c.created_at, batch.c.event_id)
        )
        async with tenant_session(self._engines, tenant_id) as conn:
            rows = (await conn.execute(query)).all()
        if not rows:
            return [], None
        found = [EventEnvelope.model_validate(row.payload) for row in rows if row.payload is not None]
        return found, str(rows[0].status)

    async def unpublished(self, conn: AsyncConnection) -> int:
        """How many rows wait for the relay (any tenant: the relay's ops session)."""
        count = await conn.execute(select(func.count()).select_from(t).where(t.c.published_at.is_(None)))
        return int(count.scalar_one())
