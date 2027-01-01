"""`GET /v1/workflows/{workflow_id}` and `POST /v1/workflows/{workflow_id}/cancel` (02 §5.6).

Both read the run from `runtime.workflow_runs` and `runtime.task_runs` — never from an engine (05 §6.2) — and
ask policy with the run's owner (02 §12.3): `workflow.read` is the owner's, a tenant administrator's or an
auditor's; `workflow.cancel` the owner's or a tenant administrator's. A run that is not in the caller's
tenant, does not exist, or may not be read is `404`, one answer for all (a refusal is recorded like any
other).

Cancelling sets `cancel_requested_at` once (idempotent) and answers `202` with the run as it stands; the
engine running the run reads the column and stops it (05 §6.3) — the call is not tied to the replica that
runs it. A run already terminal is `409 conflict.state`. The body's `reason` is required, 1 to 500 characters
after trimming (`422 request.invalid` otherwise, 02 §6), and is not stored: the run ends with
`workflow.cancelled`, and no person's text goes into the audit trail.
"""

from typing import Annotated

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import StringConstraints

from aep.api.body import StrictBody, StrictJsonRoute
from aep.api.deps import ContainerDep, CtxDep, require_owned
from aep.common.errors import PlatformError
from aep.common.ids import IdPrefix, is_id
from aep.common.request_models import WorkflowView
from aep.common.types import RequestContext
from aep.orchestration.views import view_of
from aep.runtime.container import Container
from aep.storage.repositories.workflows import StoredWorkflow

router = APIRouter(prefix="/v1", tags=["workflows"], route_class=StrictJsonRoute)


# 02 §6: read by the person who cancels, never stored as text.
CancelReason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class CancelWorkflow(StrictBody):
    reason: CancelReason


async def _allowed(
    action: str, workflow_id: str, ctx: RequestContext, container: Container
) -> StoredWorkflow:
    if not is_id(workflow_id, IdPrefix.WORKFLOW_RUN):
        raise PlatformError("resource.not_found")
    stored = await container.workflows.view(workflow_id, ctx.tenant_id)
    if stored is None:
        raise PlatformError("resource.not_found")  # nothing to decide, nothing recorded (02 §12.5)
    await require_owned(action, "workflow", workflow_id, stored.owner_id, ctx, container)
    return stored


async def _view(stored: StoredWorkflow, container: Container) -> WorkflowView:
    return view_of(stored, await container.registry.cache.current())


@router.get("/workflows/{workflow_id}", response_model=WorkflowView)
async def get_workflow(workflow_id: str, ctx: CtxDep, container: ContainerDep) -> WorkflowView:
    return await _view(await _allowed("workflow.read", workflow_id, ctx, container), container)


@router.post("/workflows/{workflow_id}/cancel", response_model=WorkflowView, status_code=202)
async def cancel_workflow(
    workflow_id: str, body: CancelWorkflow, ctx: CtxDep, container: ContainerDep
) -> JSONResponse:
    stored = await _allowed("workflow.cancel", workflow_id, ctx, container)
    if stored.terminal or not await container.execution.cancel(workflow_id, tenant_id=ctx.tenant_id):
        raise PlatformError("conflict.state", details={"reason": "workflow_terminal"})
    current = await container.workflows.view(workflow_id, ctx.tenant_id) or stored
    return JSONResponse((await _view(current, container)).model_dump(mode="json"), status_code=202)
