"""`outbox_relay` (ADR-008, 03 §11): publish what the outbox holds, in order, and mark it published.

There is no event bus in the first release: publishing is a structured log line per event — its id, tenant,
type and request, never its `data` (an `output.delta` carries answer text) — and `published_at` is set. The
rows are read in the ops session `outbox_relay` (the relay works across tenants), oldest first through the
partial index `outbox_unpublished`, in batches of `BATCH`, each row locked with `SKIP LOCKED` so two relays
never publish one event twice. A run stops after `MAX_BATCHES` and leaves the rest to the next.
"""

from typing import Final

import structlog
from sqlalchemy import select, update

from aep.storage.session import ops_session
from aep.storage.tables import outbox
from aep.worker.jobs import JobContext

__all__ = ["BATCH", "run_outbox_relay"]

_log = structlog.get_logger(__name__)

JOB: Final = "outbox_relay"
BATCH: Final = 200
MAX_BATCHES: Final = 50


async def run_outbox_relay(ctx: JobContext) -> dict[str, int]:
    published = 0
    for _ in range(MAX_BATCHES):
        async with ops_session(ctx.engines, JOB) as conn:
            rows = (
                await conn.execute(
                    select(
                        outbox.c.event_id,
                        outbox.c.tenant_id,
                        outbox.c.event_type,
                        outbox.c.payload["request_id"].astext.label("request_id"),
                    )
                    .where(outbox.c.published_at.is_(None))
                    .order_by(outbox.c.created_at, outbox.c.event_id)
                    .limit(BATCH)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            if not rows:
                break
            for row in rows:
                _log.info(
                    "outbox.published",
                    event_id=row.event_id,
                    tenant_id=row.tenant_id,
                    event_type=row.event_type,
                    request_id=row.request_id,
                )
            await conn.execute(
                update(outbox)
                .where(outbox.c.event_id.in_([row.event_id for row in rows]))
                .values(published_at=ctx.clock.now())
            )
        published += len(rows)
        if len(rows) < BATCH:
            break
    return {"published": published}
