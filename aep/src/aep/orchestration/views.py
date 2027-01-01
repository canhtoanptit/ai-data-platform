"""The two projections of a run that both engines share: the state onto its rows (`snapshot_of`, what
`WorkflowRepository.save` writes) and the rows onto the API's `WorkflowView` (`view_of`, 02 §5.2 / §5.6).
`WorkflowViews` reads a run's rows and projects them: what `RequestResult.workflow` shows.
"""

from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.request_models import WorkflowTaskView, WorkflowView
from aep.orchestration.state import ExecutionState
from aep.registry.snapshot import CurrentSnapshot, RegistrySnapshot
from aep.storage.repositories.workflows import (
    StoredWorkflow,
    TaskSnapshot,
    WorkflowRepository,
    WorkflowSnapshot,
)

__all__ = ["WorkflowViews", "snapshot_of", "view_of"]


def snapshot_of(state: ExecutionState) -> WorkflowSnapshot:
    return WorkflowSnapshot(
        workflow_id=state.workflow_id,
        status=state.status,
        counters=state.counters,
        error=state.error,
        deadline_at=state.deadline_at,
        seq=state.seq,
        tasks=[
            TaskSnapshot(
                task_id=t.task_id,
                status=t.status,
                attempt=t.attempt,
                output_ref=t.output_ref,
                error=t.error,
                approval_id=t.approval_id,
                idempotency_key=t.idempotency_key,
                reconcile_attempts=t.reconcile_attempts,
                first_started_at=t.first_started_at,
            )
            for t in state.tasks.values()
        ],
    )


def view_of(stored: StoredWorkflow, snapshot: RegistrySnapshot) -> WorkflowView:
    """Each task with its capability's title as the registry has it now; the id when the capability is
    gone."""

    def title(capability_id: str, version: str) -> str:
        capability = snapshot.capability(capability_id, version) or snapshot.capability(capability_id)
        return capability.title if capability is not None else capability_id

    return WorkflowView(
        workflow_id=stored.workflow_id,
        status=stored.status,
        tasks=[
            WorkflowTaskView(
                task_id=t.task_id,
                capability_id=t.capability_id,
                title=title(t.capability_id, t.capability_version),
                status=t.status,
            )
            for t in stored.tasks
        ],
    )


class WorkflowViews:
    """A run as the API shows it, read from its rows — never from an engine (05 §6.2). The caller has already
    decided the reader may see it (the request's owner check, or the workflow's)."""

    def __init__(self, workflows: WorkflowRepository, registry: CurrentSnapshot) -> None:
        self._workflows = workflows
        self._registry = registry

    async def of(
        self, workflow_id: str, tenant_id: str, *, conn: AsyncConnection | None = None
    ) -> WorkflowView | None:
        stored = await self._workflows.view(workflow_id, tenant_id, conn=conn)
        if stored is None:
            return None
        return view_of(stored, await self._registry.current())
