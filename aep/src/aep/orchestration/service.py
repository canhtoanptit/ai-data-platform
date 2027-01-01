"""`ExecutionService.start`: a validated plan becomes a run (02 §10, 05 §6); `plan_result` is what the run
answers (02 §9.2); `deadline_for` the table after 02 §10.3.

`start(plan, report, ctx, *, source, requested_mode)` is given the plan `PlanValidator.normalise` returned and
the report `validate` gave (02 §9.3 "The stored plan"), and:

1. refuses a plan that is not valid or whose tasks are not pinned to the report's `resolved_versions`
   (`ValueError`: a caller's defect, never a request's outcome); the request must be `running`;
2. stores the plan `validated` in `runtime.plans` — `plan_hash` of the plan as stored (03 §7), the report in
   `validation` — unless the caller already has (`stored=True`: the planner stores every attempt with its
   revision count, 05 §5.1, and hands over the one that validated);
3. chooses the engine (`select_engine`, 05 §6.5). `temporal` while `AEP_DURABLE_ENGINE=none` (or no durable
   engine is built) is `503 workflow.durable_engine_unavailable`: the plan stays `validated`, no run exists,
   nothing runs — a write is never downgraded to the inline engine;
4. in one transaction: the plan `executed` (a plan runs once), the run `created` with its principal snapshot,
   budget, deadline and authorization window, one `pending` row per task, the request's `workflow_id`, and
   `workflow.started` in the audit trail;
5. starts the engine and returns its `WorkflowHandle`.

The durable engine is a seam (`durable=`): `TemporalEngine` in WP-5.2.
"""

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Final, Literal, Protocol

from aep.common.clock import Clock
from aep.common.errors import PlatformError
from aep.common.ids import IdPrefix, new_id
from aep.common.paths import PathError, PathNotFound, extract
from aep.common.plan import Plan, PlanSource, PlanValidationReport
from aep.common.settings import Settings
from aep.common.types import JsonValue, Principal, PrincipalSnapshot, RequestContext, UsageSummary
from aep.observability.audit import AuditEmitter, AuditEvent
from aep.orchestration.ports import ExecutionEngine, RunSpec, WorkflowHandle
from aep.orchestration.select import select_engine
from aep.orchestration.tasks import build_task_meta, tool_of
from aep.registry.snapshot import CurrentSnapshot
from aep.registry.views import CapabilityView
from aep.storage.engine import Engines
from aep.storage.repositories.requests import RequestRepository
from aep.storage.repositories.workflows import NewRun, NewTaskRow, PlanRepository, WorkflowRepository
from aep.storage.session import tenant_session

__all__ = ["ExecutionService", "PermissionSource", "deadline_for", "leaves", "plan_result"]

# 02 §10.3, the table after it: a direct action's run outlives its confirmation and its approval by an hour.
DIRECT_MARGIN: Final = timedelta(hours=1)
# Statuses of a request a run may be started for: it is being served.
_SERVED: Final = frozenset({"running"})


class PermissionSource(Protocol):
    """What the principal snapshot's `permissions` are read from (`PermissionResolver.resolve`)."""

    async def resolve(
        self, tenant_id: str, principals: list[str], *, subject_type: Literal["user", "service"] = "user"
    ) -> frozenset[str]: ...


# =================================================================================================== deadline


def deadline_for(
    source: PlanSource,
    plan: Plan,
    ctx: RequestContext,
    caps: Mapping[str, CapabilityView],
    *,
    now: datetime,
    confirmation_ttl_s: int,
    deadline_seconds: int | None = None,
) -> datetime:
    """`deadline_at` by the plan's source (02 §10.3):

    - `planner`, `compound` → `now + budget.max_runtime_seconds`;
    - `direct` → `now + AEP_CONFIRMATION_TTL_S` + the approval's lifetime (the capability's `expirySeconds`,
      else the tenant's `approvals.default_expiry_seconds`; 0 when no approval can be required — approval
      mode `none`) + 1 hour; a direct plan has one task, and for more the longest lifetime counts;
    - `workflow_manifest` → `now + deadlineSeconds`, which the caller passes (`deadline_seconds`, WP-5.3).
    """
    if source in ("planner", "compound"):
        return now + timedelta(seconds=ctx.budget.max_runtime_seconds)
    if source == "direct":
        default = ctx.tenant_settings.approvals.default_expiry_seconds
        lifetime = 0
        for task in plan.tasks:
            capability = caps[task.capability_id]
            if capability.approval_mode != "none":
                lifetime = max(lifetime, capability.approval_expiry_seconds or default)
        return now + timedelta(seconds=confirmation_ttl_s + lifetime) + DIRECT_MARGIN
    if deadline_seconds is None:
        raise ValueError("a workflow manifest's run needs its deadlineSeconds")
    return now + timedelta(seconds=deadline_seconds)


# ===================================================================================================== result


def leaves(plan: Plan) -> list[str]:
    """The tasks nothing depends on, in plan order."""
    needed = {d for t in plan.tasks for d in t.depends_on}
    return [t.task_id for t in plan.tasks if t.task_id not in needed]


def plan_result(
    statuses: Mapping[str, str], plan: Plan, outputs: Mapping[str, dict[str, JsonValue]]
) -> dict[str, JsonValue]:
    """The result of a plan (02 §9.2), in order of precedence: the object built from `output_bindings` when
    present; otherwise the output of its single leaf task; otherwise `{task_id: output}` over its leaves.
    Skipped and failed optional leaves are omitted.

    Pure: `statuses` are the tasks' final statuses and `outputs` the stored outputs by task id, which the
    caller loads (`finalize_request`). A binding whose task or path has no value is left out rather than
    invented; a single leaf that was omitted gives `{}`.
    """
    if plan.output_bindings:
        built: dict[str, JsonValue] = {}
        for name, binding in plan.output_bindings.items():
            source = outputs.get(binding.task_id)
            if source is None or statuses.get(binding.task_id) != "succeeded":
                continue
            try:
                built[name] = extract(source, binding.path)
            except (PathNotFound, PathError):
                continue
        return built
    ends = [t for t in leaves(plan) if statuses.get(t) == "succeeded" and t in outputs]
    if len(leaves(plan)) == 1:
        return dict(outputs[ends[0]]) if ends else {}
    return {t: outputs[t] for t in ends}


# ==================================================================================================== service


def principal_snapshot(principal: Principal, permissions: frozenset[str], at: datetime) -> PrincipalSnapshot:
    return PrincipalSnapshot(
        subject_id=principal.subject_id,
        subject_type=principal.subject_type,
        tenant_id=principal.tenant_id,
        roles=sorted(principal.roles),
        groups=sorted(principal.groups),
        attributes=dict(principal.attributes),
        permissions=sorted(permissions),
        client_id=principal.authorized_party if principal.subject_type == "service" else None,
        captured_at=at,
    )


class ExecutionService:
    def __init__(
        self,
        engines: Engines,
        clock: Clock,
        audit: AuditEmitter,
        registry: CurrentSnapshot,
        workflows: WorkflowRepository,
        permissions: PermissionSource,
        settings: Settings,
        *,
        inline: ExecutionEngine,
        durable: ExecutionEngine | None = None,
        plans: PlanRepository | None = None,
        requests: RequestRepository | None = None,
    ) -> None:
        self._engines = engines
        self._clock = clock
        self._audit = audit
        self._registry = registry
        self._workflows = workflows
        self._permissions = permissions
        self._settings = settings
        self._inline = inline
        self._durable = durable
        self._plans = plans or PlanRepository()
        self._requests = requests or RequestRepository()

    @property
    def inline(self) -> ExecutionEngine:
        return self._inline

    @property
    def durable_available(self) -> bool:
        """Whether a run may go to the durable engine: one is built and `AEP_DURABLE_ENGINE` is not `none`.
        The request service asks it before planning a request with `mode: "async"` (05 §5.1)."""
        return self._durable is not None and self._settings.durable_engine != "none"

    async def start(
        self,
        plan: Plan,
        report: PlanValidationReport,
        ctx: RequestContext,
        *,
        source: PlanSource,
        requested_mode: str = "auto",
        deadline_seconds: int | None = None,
        source_ref: str | None = None,
        stored: bool = False,
        usage: UsageSummary | None = None,
    ) -> WorkflowHandle:
        """`stored`: the plan is already in `runtime.plans` as `validated` (the planner's attempt); it is then
        only marked `executed`. `usage`: what the request spent before the run, which the run's counters start
        from (`RunSpec.usage`)."""
        if not report.valid:
            raise ValueError("only a valid plan is run")
        for task in plan.tasks:
            if report.resolved_versions.get(task.task_id) != task.capability_version:
                raise ValueError("the plan is not the normalised one its report was made for")
        tenant_id = ctx.tenant_id
        async with tenant_session(self._engines, tenant_id) as conn:
            request = await self._requests.get_in_tenant(conn, tenant_id, ctx.request_id)
        if request is None or request.status not in _SERVED:
            raise PlatformError("conflict.state", details={"reason": "request_not_running"})
        snapshot = await self._registry.current()
        caps: dict[str, CapabilityView] = {}
        for task in plan.tasks:
            capability = snapshot.capability(task.capability_id, task.capability_version)
            if capability is None:
                raise PlatformError("capability.revoked", details={"capability_id": task.capability_id})
            caps[task.capability_id] = capability
        now = self._clock.now()
        if not stored:
            async with tenant_session(self._engines, tenant_id) as conn:
                await self._plans.insert(
                    conn,
                    plan=plan,
                    report=report,
                    tenant_id=tenant_id,
                    request_id=ctx.request_id,
                    source=source,
                    source_ref=source_ref,
                    status="validated",
                    created_at=now,
                )
        engine_name = select_engine(plan, report, caps, requested_mode)
        engine = self._inline if engine_name == "inline" else self._durable
        if engine is None or (engine_name == "temporal" and self._settings.durable_engine == "none"):
            raise PlatformError("workflow.durable_engine_unavailable")
        deadline_at = deadline_for(
            source,
            plan,
            ctx,
            caps,
            now=now,
            confirmation_ttl_s=self._settings.confirmation_ttl_s,
            deadline_seconds=deadline_seconds,
        )
        principal = ctx.principal
        permissions = await self._permissions.resolve(
            tenant_id, principal.principals(), subject_type=principal.subject_type
        )
        workflow_id = new_id(IdPrefix.WORKFLOW_RUN)
        run = NewRun(
            workflow_id=workflow_id,
            tenant_id=tenant_id,
            request_id=ctx.request_id,
            plan_id=plan.plan_id,
            engine=engine_name,
            principal_snapshot=principal_snapshot(principal, permissions, now),
            budget=ctx.budget,
            deadline_at=deadline_at,
            authz_expires_at=now + timedelta(seconds=ctx.tenant_settings.approvals.authz_window_seconds),
            created_at=now,
            tasks=[
                NewTaskRow(
                    task_id=t.task_id,
                    capability_id=t.capability_id,
                    capability_version=t.capability_version,
                    depends_on=list(t.depends_on),
                )
                for t in plan.tasks
            ],
        )
        async with tenant_session(self._engines, tenant_id) as conn:
            if not await self._plans.mark_executed(conn, tenant_id, plan.plan_id):
                raise PlatformError("conflict.state", details={"reason": "plan_not_validated"})
            await self._workflows.insert_run(conn, run, "created")
            await self._audit.emit(
                conn,
                AuditEvent(
                    tenant_id=tenant_id,
                    event_type="workflow.started",
                    outcome="success",
                    actor=ctx.actor_chain,
                    subject_id=principal.subject_id,
                    target={"type": "workflow", "id": workflow_id},
                    request_id=ctx.request_id,
                    workflow_id=workflow_id,
                    trace_id=ctx.trace_id,
                    details={
                        "engine": engine_name,
                        "source": source,
                        "plan_id": plan.plan_id,
                        "tasks": len(plan.tasks),
                        "deadline_at": deadline_at.isoformat(),
                    },
                ),
            )
        spec = RunSpec(
            workflow_id=workflow_id,
            tenant_id=tenant_id,
            request_id=ctx.request_id,
            source=source,
            budget=ctx.budget,
            deadline_at=deadline_at,
            task_meta={
                t.task_id: build_task_meta(caps[t.capability_id], tool_of(snapshot, caps[t.capability_id]))
                for t in plan.tasks
            },
            # The request's starting taint as stored (03 §5): a run resumed elsewhere reads the same row.
            taint=request.initial_taint,
            message=request.input_text or None,
            # A `part_<n>` task's `$ctx.message` is its part's text from the stored decision (02 §8.7).
            part_messages=(
                {part.index: part.text for part in request.routing.parts}
                if source == "compound" and request.routing is not None
                else {}
            ),
            usage=usage or UsageSummary(),
        )
        return await engine.start(plan, ctx, run=spec)

    async def cancel(self, workflow_id: str, *, tenant_id: str) -> bool:
        """Ask a run to stop: `cancel_requested_at`, set once; False when it is terminal or not there. The
        inline engine reads the column (05 §6.3); WP-5.2 also signals a durable run."""
        return await self._workflows.request_cancel(tenant_id, workflow_id, self._clock.now())
