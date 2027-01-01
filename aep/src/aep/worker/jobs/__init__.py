"""The worker's periodic jobs (05 §14, ADR-008): `JOBS`, by name.

A `JobSpec` is the function, how often it runs, and — for a job that reads across tenants — the name of the
ops session it opens (`ALLOWED_OPS_JOBS`); every write to a tenant's rows is made in a session of that tenant.
A job takes a `JobContext` (what it reads and writes with, built from the container) and returns counts, which
`aep jobs run` prints and a scheduler logs. The scheduler loop that runs them at their intervals is the
worker's (WP-5.2); `aep jobs run <name>` runs one once.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from aep.common.clock import Clock
from aep.runtime.finalize import RequestFinalizer, RequestFinisher, TenantSettingsSource
from aep.storage.engine import Engines
from aep.storage.repositories.workflows import WorkflowRepository

if TYPE_CHECKING:
    from aep.runtime.container import Container

__all__ = ["JOBS", "JobContext", "JobSpec"]


@dataclass(frozen=True)
class JobContext:
    engines: Engines
    clock: Clock
    workflows: WorkflowRepository
    finisher: RequestFinisher
    tenants: TenantSettingsSource
    # Ends a request from its terminal run, as the engine would have (the janitor's recovery, 02 §10.6).
    finalizer: RequestFinalizer

    @classmethod
    def of(cls, container: "Container") -> "JobContext":
        return cls(
            engines=container.engines,
            clock=container.clock,
            workflows=container.workflows,
            finisher=container.finalizer.finisher,
            tenants=container.tenants,
            finalizer=container.finalizer,
        )


@dataclass(frozen=True)
class JobSpec:
    fn: Callable[[JobContext], Awaitable[dict[str, int]]]
    interval_seconds: int
    ops_session: str | None  # the ops session the job opens, one of ALLOWED_OPS_JOBS; None when it opens none


def _jobs() -> dict[str, JobSpec]:
    from aep.worker.jobs.janitor import run_janitor
    from aep.worker.jobs.outbox_relay import run_outbox_relay

    return {
        # 05 §14: a request still `running` more than 60 s after its `run_deadline_at`; every minute.
        "janitor": JobSpec(fn=run_janitor, interval_seconds=60, ops_session="janitor"),
        # ADR-008: published soon after the commit; a log sink until an event bus exists.
        "outbox_relay": JobSpec(fn=run_outbox_relay, interval_seconds=5, ops_session="outbox_relay"),
    }


JOBS: dict[str, JobSpec] = _jobs()
