"""What an engine is to the platform (02 §10.6), and the seams later work packages plug into.

- `ExecutionEngine` — `start`, `cancel`, `signal_approval`, `describe`. 02 §10.6 writes `start(plan, ctx)`; a
  run's facts — its id, tenant, request, source, budget, deadline, task facts and starting taint — are decided
  by `ExecutionService` before any engine is chosen, so they travel as the keyword `run=` (`RunSpec`), and the
  three calls that name a run by id take the tenant it belongs to (`tenant_id=`), because every read of a run
  is a tenant session (00-plan rule 16). `TemporalEngine` (WP-5.2) implements the same protocol.
- `WorkflowHandle` — what `start` returns: the run's id and engine, and for an inline run an event that is set
  when it has ended and its request has been finished (`wait`).
- `WorkflowView` — a run as `GET /v1/workflows/{id}` and `RequestResult.workflow` show it (02 §5.2): status
  and task list. The stored statuses are shown as they are; `waiting_confirmation` is a view WP-5.1 adds.
- `RequestFinalizer` — `finalize(workflow_id, tenant_id)`: ends a request after its run has ended
  (`aep.runtime.finalize`, injected by the composition root: `orchestration` does not import `runtime`).
- `EngineMismatch` — the inline engine was asked to wait for a person (`RequestApproval`). That is a defect:
  a plan the report says needs approval is never given to it (05 §6.5), and an obligation the report could
  not predict is refused by its runner at preflight (`workflow.durable_engine_unavailable`, 02 §10.6), so the
  core never asks. The engine handles it as it handles its own defects: see `InlineEngine`.
"""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

from pydantic import Field

from aep.common.plan import Plan, PlanSource
from aep.common.request_models import WorkflowTaskView, WorkflowView
from aep.common.types import ContractModel, ExecutionBudget, RequestContext, Taint, UsageSummary
from aep.orchestration.state import TaskMeta

__all__ = [
    "EngineMismatch",
    "ExecutionEngine",
    "RequestFinalizer",
    "RunSpec",
    "WorkflowHandle",
    "WorkflowTaskView",
    "WorkflowView",
]


class EngineMismatch(Exception):
    """The inline engine met an effect only the durable engine can perform (05 §6.3): a defect upstream of it,
    since its runner refuses every obligation before the core could ask for one."""


class RunSpec(ContractModel):
    """Everything an engine needs to run a plan that the plan itself does not say."""

    workflow_id: str
    tenant_id: str
    request_id: str
    source: PlanSource
    budget: ExecutionBudget
    deadline_at: datetime
    task_meta: dict[str, TaskMeta]
    taint: Taint = Field(default_factory=Taint)  # the request's `initial_taint` (03 §5)
    # What `$ctx.message` resolves from: the request's `input_text`; for a `part_<n>` task of a compound plan,
    # the text of part n from the stored routing decision (02 §8.7).
    message: str | None = None
    part_messages: dict[int, str] = Field(default_factory=dict)
    # What the request has spent before its run — routing's and the planner's model calls (WP-4.3): the run's
    # counters start from it, so the run's budget is what the request has left and its usage is the
    # request's whole usage (02 §3.5).
    usage: UsageSummary = Field(default_factory=UsageSummary)


@dataclass
class WorkflowHandle:
    workflow_id: str
    engine: Literal["inline", "temporal"]
    # Set when an inline run has ended and `finalize_request` has run; None for a durable run, which outlives
    # the process that started it.
    done: asyncio.Event | None = field(default=None)

    async def wait(self, seconds: float | None = None) -> bool:
        """True once the run has ended (inline); False after `seconds`, and always for a durable run."""
        if self.done is None:
            return False
        try:
            async with asyncio.timeout(seconds):
                await self.done.wait()
        except TimeoutError:
            return False
        return True


class RequestFinalizer(Protocol):
    async def finalize(self, workflow_id: str, tenant_id: str) -> bool: ...


class ExecutionEngine(Protocol):
    @property
    def name(self) -> Literal["inline", "temporal"]: ...

    async def start(self, plan: Plan, ctx: RequestContext, *, run: RunSpec) -> WorkflowHandle: ...

    async def cancel(self, workflow_id: str, reason: str, *, tenant_id: str) -> None: ...

    async def signal_approval(
        self, workflow_id: str, task_id: str, decision: str, *, tenant_id: str
    ) -> None: ...

    async def describe(self, workflow_id: str, *, tenant_id: str) -> WorkflowView | None: ...
