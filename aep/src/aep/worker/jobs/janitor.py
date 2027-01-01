"""`janitor` (05 §14): requests whose process is gone.

A request the API process serves has a `run_deadline_at` (WP-3.3 writes it for every request it serves, with
or without a plan), and the process ends it by then — `handle` at its time limit, an inline run at its
deadline. A request still `running` more than `MARGIN` (60 s) after that instant belongs to a process that
crashed or outlived its shutdown grace. For each one, in a session of its own tenant:

- its inline run, if it has one and it is not terminal, ends `failed` with `internal.error`; the run's
  unfinished tasks are `cancelled`, each with its `task.status_changed`, and `workflow.completed` is audited
  (`WorkflowRepository.close_lost_run`, which locks the run's row: of two janitors, or a janitor and an
  engine, one closes it and the other writes nothing). Cancelling the tasks is this module's reading: 05 §14
  names only the run, and a terminal run with `running` tasks would contradict itself (02 §10.3);
- a request with no run, or whose run it has just closed, ends `failed` with `internal.error` (retryable,
  02 §5.1) through `RequestFinisher`, the one way every request ends: its row, the assistant message,
  `request.completed` in the audit trail and `request.failed` on its progress stream — `requests_failed`;
- a request whose run is already terminal — the process died between the run's last save and the request's
  ending — is finished **from the run**, with the run's own status and result, by `RequestFinalizer.finalize`,
  the call the engine would have made (02 §10.6) — `requests_finished`. If the engine's own ending arrives
  after, it finds the request ended and writes nothing;
- a request whose run is not inline and not terminal is another engine's, and is left alone.

Safe because inline runs are read-only (05 §14). The candidates are listed across tenants in the ops session
`janitor` (identifiers only); each is re-read and re-checked in its tenant's session before anything is
written, and the finisher writes only a request that is still open, so a run that finishes at the same moment
wins or loses cleanly.
"""

from datetime import timedelta
from typing import Final

import structlog
from sqlalchemy import select

from aep.common.errors import PlatformError
from aep.common.types import Actor
from aep.runtime.finalize import Ending
from aep.storage.repositories.requests import RequestRepository, StoredRequest
from aep.storage.session import ops_session, tenant_session
from aep.storage.tables import requests
from aep.worker.jobs import JobContext

__all__ = ["MARGIN", "run_janitor"]

_log = structlog.get_logger(__name__)

MARGIN: Final = timedelta(seconds=60)
BATCH: Final = 500
JOB: Final = "janitor"
_ACTOR: Final = Actor(type="platform", id="aep-janitor")


async def run_janitor(ctx: JobContext) -> dict[str, int]:
    now = ctx.clock.now()
    cutoff = now - MARGIN
    async with ops_session(ctx.engines, JOB) as conn:
        stale = (
            await conn.execute(
                select(requests.c.tenant_id, requests.c.request_id)
                .where(
                    requests.c.status == "running",
                    requests.c.run_deadline_at.is_not(None),
                    requests.c.run_deadline_at < cutoff,
                )
                .order_by(requests.c.run_deadline_at)
                .limit(BATCH)
            )
        ).all()
    closed = runs = finished = 0
    for row in stale:
        try:
            request_closed, run_closed, request_finished = await _close(
                ctx, str(row.tenant_id), str(row.request_id)
            )
        except Exception as exc:  # one tenant's failure does not stop the others
            _log.error(
                "janitor.close_failed",
                tenant_id=row.tenant_id,
                request_id=row.request_id,
                error=type(exc).__name__,
            )
            continue
        closed += request_closed
        runs += run_closed
        finished += request_finished
    if closed or runs or finished:
        _log.warning("janitor.closed", requests=closed, workflows=runs, finished=finished)
    return {
        "found": len(stale),
        "requests_failed": closed,
        "requests_finished": finished,
        "workflows_failed": runs,
    }


def _actors(request: StoredRequest) -> list[Actor]:
    first = Actor(type="service" if request.origin == "service" else "user", id=request.subject_id)
    return [first, _ACTOR]


async def _close(ctx: JobContext, tenant_id: str, request_id: str) -> tuple[int, int, int]:
    """(requests failed, runs closed, requests finished from their run) by this call: 0 or 1 each."""
    now = ctx.clock.now()
    error = PlatformError("internal.error", details={"reason": "run_lost"}).to_error_info()
    settings = await ctx.tenants.get(tenant_id)
    repository = RequestRepository()
    async with tenant_session(ctx.engines, tenant_id) as conn:
        request = await repository.get_in_tenant(conn, tenant_id, request_id)
        if (
            request is None
            or request.status != "running"
            or request.run_deadline_at is None
            or request.run_deadline_at >= now - MARGIN
        ):
            return 0, 0, 0
        run_closed = False
        terminal_run: str | None = None
        workflow_id = request.workflow_id
        if workflow_id is not None:
            run_closed = await ctx.workflows.close_lost_run(conn, tenant_id, workflow_id, error)
            if not run_closed:
                run = await ctx.workflows.view(workflow_id, tenant_id, conn=conn)
                if run is not None and not run.terminal:
                    return 0, 0, 0  # not inline: another engine's run, and its request with it
                if run is not None:
                    terminal_run = workflow_id
        if terminal_run is None:
            latency = max(0, int((now - request.created_at).total_seconds() * 1000))
            ending = Ending(
                tenant_id=tenant_id,
                request_id=request_id,
                subject_id=request.subject_id,
                conversation_id=request.conversation_id,
                actor_chain=_actors(request),
                trace_id=request.trace_id,
                received_at=request.created_at,
                retention_days=settings.retention.conversation_days,
                status="failed",
                output=None,
                error=error,
                usage=request.usage.model_copy(update={"latency_ms": latency}),
                completed_at=now,
                taint=request.initial_taint,
                workflow_id=request.workflow_id,
                execution_mode=None if request.routing is None else request.routing.execution_mode,
                reason_codes=() if request.routing is None else tuple(request.routing.reason_codes),
            )
            request_closed = await ctx.finisher.finish(conn, ending)
            return int(request_closed), int(run_closed), 0
    # The run ended and its request did not: end it from the run, as its engine would have — in sessions of
    # the finalizer's own, after this one has committed nothing.
    finished = await ctx.finalizer.finalize(terminal_run, tenant_id)
    return 0, 0, int(finished)
