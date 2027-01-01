"""`runtime.plans`, `runtime.workflow_runs` and `runtime.task_runs` (03 §7): a stored plan, a run of it, and
the record of every transition (05 §6.2).

- `PlanRepository` stores a plan with its source and its validation report, and marks it `executed` when a run
  starts. `plan_hash` is the SHA-256 of the canonical JSON of the plan as stored — the normalised plan — never
  the report's own `plan_hash`, which is of the plan before normalising (03 §7).
- `WorkflowRepository.insert_run` writes a run and its tasks in the caller's transaction (the one that starts
  it). `save(state, tenant_id=)` writes, in one transaction of its own: the run's row, each task row that
  changed, one outbox event `task.status_changed` per task whose status changed, and — when the run reaches a
  terminal status — `workflow.completed` or `workflow.cancelled` in the audit trail. It compares with the
  rows as stored, not with the engine's previous state. **The fence** (02 §10.6): under a lock on the run's
  row, a snapshot is written only when its count (`WorkflowSnapshot.seq`, the core's `ExecutionState.seq`) is
  above the stored `state_seq`, which it then becomes; one that is not newer writes nothing — no row, no
  outbox event, no audit event — and raises `StaleWrite`, so a second engine on the same run, or a save that
  lands late, can never move a task backwards. A run already terminal in the table is never changed: a newer
  save that would is `conflict.state`. Within a save that writes, a task row already terminal is never
  changed either.
- `close_lost_run` — the janitor's, and the inline engine's own when its loop fails — takes the same lock,
  reads the run again, and does nothing to a run that is terminal or not inline: one close, one set of
  events, one audit event, whoever comes second writes nothing. It moves `state_seq` past the stored one, so
  an engine that wakes up later is stale.
- `view(workflow_id, tenant_id)` is what `GET /v1/workflows/{id}` and `finalize_request` read; it never asks
  an engine (05 §6.2).
- `pin_defaults_at` stores the instant `$ctx.today` and `$ctx.now` are taken from, once per task (03 §7);
  `record_input` the resolved, redacted input, for display only.

Every method names the tenant in its `WHERE` clause and runs in a session of that tenant (00-plan rule 16).
"""

from collections.abc import Mapping
from datetime import datetime
from typing import Any, Final

from pydantic import Field
from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.clock import Clock
from aep.common.errors import ErrorInfo, PlatformError
from aep.common.hashing import canonical_json, sha256_hex
from aep.common.plan import Plan, PlanSource, PlanValidationReport
from aep.common.types import Actor, ContractModel, ExecutionBudget, JsonValue, PrincipalSnapshot, UsageSummary
from aep.observability import counters
from aep.observability.audit import AuditEmitter, AuditEvent
from aep.storage.engine import Engines
from aep.storage.outbox import Outbox
from aep.storage.session import tenant_session
from aep.storage.tables import plans, requests, task_runs, workflow_runs

__all__ = [
    "NewRun",
    "NewTaskRow",
    "PlanRepository",
    "PlanRow",
    "StaleWrite",
    "StoredPlan",
    "StoredTask",
    "StoredWorkflow",
    "TaskSnapshot",
    "WorkflowRepository",
    "WorkflowSnapshot",
    "plan_hash_of",
]

TERMINAL_WORKFLOW: Final = frozenset({"completed", "failed", "cancelled", "expired"})


class StaleWrite(Exception):
    """A snapshot whose count is not above the one stored (02 §10.6): nothing was written. The engine that
    offered it no longer owns the run."""

    def __init__(self, workflow_id: str, offered: int, stored: int) -> None:
        super().__init__(f"{workflow_id}: snapshot {offered} is not newer than the stored {stored}")
        self.workflow_id = workflow_id
        self.offered = offered
        self.stored = stored


TERMINAL_TASK: Final = frozenset({"succeeded", "failed", "cancelled", "skipped"})
WORKFLOWS_COUNTER: Final = "aep_workflows_total"
TASKS_COUNTER: Final = "aep_tasks_total"
_PLATFORM: Final = Actor(type="platform", id="aep-api")


def plan_hash_of(plan: Plan) -> str:
    """The SHA-256 of the canonical JSON of the plan as stored (03 §7)."""
    return sha256_hex(canonical_json(plan.model_dump(mode="json")))


def _json(model: ContractModel | None) -> JsonValue:
    return None if model is None else model.model_dump(mode="json")


# ===================================================================================================== plans


class StoredPlan(ContractModel):
    plan_id: str
    tenant_id: str
    request_id: str
    source: PlanSource
    source_ref: str | None
    plan: Plan
    plan_hash: str
    validation: dict[str, JsonValue]
    revision_count: int
    status: str
    created_at: datetime


class PlanRow(ContractModel):
    """A stored plan as written, whatever it holds: a rejected planner attempt may not parse as a `Plan`
    (02 §9.3 check 1), so `plan` is the JSON of the row."""

    plan_id: str
    source: PlanSource
    plan: dict[str, JsonValue]
    validation: dict[str, JsonValue]
    revision_count: int
    status: str
    created_at: datetime


class PlanRepository:
    async def insert(
        self,
        conn: AsyncConnection,
        *,
        plan: Plan | Mapping[str, JsonValue],
        report: PlanValidationReport,
        tenant_id: str,
        request_id: str,
        source: PlanSource,
        status: str,
        created_at: datetime,
        source_ref: str | None = None,
        revision_count: int = 0,
        planner_profile: str | None = None,
        prompt_version: str | None = None,
    ) -> str:
        # A plan, or — for a planner's attempt that does not parse as one — the JSON object as it was written,
        # with the id the platform gave it (05 §5.1): `plan` is the normalised plan when valid, else the plan
        # as written (03 §7), and `plan_hash` is of what is stored either way.
        if isinstance(plan, Plan):
            plan_id, stored = plan.plan_id, plan.model_dump(mode="json")
        else:
            written = plan.get("plan_id")
            if not isinstance(written, str):
                raise ValueError("a plan stored as written carries its plan_id")
            plan_id, stored = written, dict(plan)
        digest = sha256_hex(canonical_json(stored))
        await conn.execute(
            insert(plans).values(
                plan_id=plan_id,
                tenant_id=tenant_id,
                request_id=request_id,
                source=source,
                source_ref=source_ref,
                plan=stored,
                plan_hash=digest,
                validation=report.model_dump(mode="json"),
                revision_count=revision_count,
                status=status,
                planner_profile=planner_profile,
                prompt_version=prompt_version,
                created_at=created_at,
            )
        )
        return digest

    async def mark_executed(self, conn: AsyncConnection, tenant_id: str, plan_id: str) -> bool:
        """`validated` → `executed`; False when the plan is not there or not `validated` (a plan runs
        once)."""
        result = await conn.execute(
            update(plans)
            .where(plans.c.tenant_id == tenant_id, plans.c.plan_id == plan_id, plans.c.status == "validated")
            .values(status="executed")
            .returning(plans.c.plan_id)
        )
        return result.scalar_one_or_none() is not None

    async def latest_for_request(
        self, conn: AsyncConnection, tenant_id: str, request_id: str, *, source: PlanSource
    ) -> PlanRow | None:
        """The request's last stored plan of `source` — for a planner, its last attempt — as written."""
        row = (
            (
                await conn.execute(
                    select(plans)
                    .where(
                        plans.c.tenant_id == tenant_id,
                        plans.c.request_id == request_id,
                        plans.c.source == source,
                    )
                    .order_by(plans.c.revision_count.desc(), plans.c.created_at.desc())
                    .limit(1)
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        return PlanRow.model_validate({k: row[k] for k in PlanRow.model_fields})

    async def get(self, conn: AsyncConnection, tenant_id: str, plan_id: str) -> StoredPlan | None:
        row = (
            (
                await conn.execute(
                    select(plans).where(plans.c.tenant_id == tenant_id, plans.c.plan_id == plan_id)
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        return StoredPlan.model_validate({k: row[k] for k in StoredPlan.model_fields})


# ===================================================================================================== runs


class NewTaskRow(ContractModel):
    task_id: str
    capability_id: str
    capability_version: str
    depends_on: list[str]


class NewRun(ContractModel):
    workflow_id: str
    tenant_id: str
    request_id: str
    plan_id: str
    engine: str
    principal_snapshot: PrincipalSnapshot
    budget: ExecutionBudget
    deadline_at: datetime
    authz_expires_at: datetime
    created_at: datetime
    tasks: list[NewTaskRow]


class StoredTask(ContractModel):
    task_id: str
    capability_id: str
    capability_version: str
    status: str
    attempt: int
    depends_on: list[str]
    input: dict[str, JsonValue]
    defaults_at: datetime | None
    output_ref: str | None
    error: ErrorInfo | None
    approval_id: str | None
    idempotency_key: str | None
    reconcile_attempts: int
    started_at: datetime | None
    finished_at: datetime | None


class StoredWorkflow(ContractModel):
    workflow_id: str
    tenant_id: str
    request_id: str
    plan_id: str
    engine: str
    status: str
    principal_snapshot: PrincipalSnapshot
    budgets: ExecutionBudget
    counters: UsageSummary
    deadline_at: datetime
    cancel_requested_at: datetime | None
    authz_expires_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    error: ErrorInfo | None
    created_at: datetime
    updated_at: datetime
    tasks: list[StoredTask] = Field(default_factory=list)  # in plan order

    @property
    def owner_id(self) -> str:
        return self.principal_snapshot.subject_id

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL_WORKFLOW


class TaskSnapshot(ContractModel):
    """What `save` writes of one task: the fields of a task row that the orchestration state owns."""

    task_id: str
    status: str
    attempt: int
    output_ref: str | None
    error: ErrorInfo | None
    approval_id: str | None
    idempotency_key: str | None
    reconcile_attempts: int
    first_started_at: datetime | None


class WorkflowSnapshot(ContractModel):
    """What `save` writes of a run: the state's projection onto its rows. Built by the engine side
    (`aep.orchestration.service.snapshot_of`) so that storage needs nothing of the orchestration's types."""

    workflow_id: str
    status: str
    counters: UsageSummary
    error: ErrorInfo | None
    # The core's deadline: an approval's creation or escalation moves it later (02 §10.3); the row follows.
    deadline_at: datetime
    # The core's count of steps (02 §10.6): written only when above the row's `state_seq`.
    seq: int
    tasks: list[TaskSnapshot]


def _task(row: Mapping[Any, Any]) -> StoredTask:
    return StoredTask.model_validate({k: row[k] for k in StoredTask.model_fields})


def _actor(snapshot: PrincipalSnapshot) -> Actor:
    if snapshot.subject_type == "service":
        return Actor(type="service", id=snapshot.client_id or snapshot.subject_id)
    return Actor(type="user", id=snapshot.subject_id)


class WorkflowRepository:
    def __init__(
        self,
        engines: Engines,
        audit: AuditEmitter,
        outbox: Outbox,
        clock: Clock,
        *,
        platform_actor: Actor = _PLATFORM,
    ) -> None:
        self._engines = engines
        self._audit = audit
        self._outbox = outbox
        self._clock = clock
        self._platform = platform_actor

    # ------------------------------------------------------------------------------------------ insert

    async def insert_run(self, conn: AsyncConnection, run: NewRun, status: str) -> None:
        """The run and its task rows, in the transaction that starts it; the request names its run."""
        await conn.execute(
            insert(workflow_runs).values(
                workflow_id=run.workflow_id,
                tenant_id=run.tenant_id,
                request_id=run.request_id,
                plan_id=run.plan_id,
                engine=run.engine,
                status=status,
                principal_snapshot=run.principal_snapshot.model_dump(mode="json"),
                budgets=run.budget.model_dump(mode="json"),
                counters=UsageSummary().model_dump(mode="json"),
                deadline_at=run.deadline_at,
                authz_expires_at=run.authz_expires_at,
                created_at=run.created_at,
                updated_at=run.created_at,
            )
        )
        if run.tasks:
            await conn.execute(
                insert(task_runs),
                [
                    {
                        "workflow_id": run.workflow_id,
                        "task_id": task.task_id,
                        "tenant_id": run.tenant_id,
                        "capability_id": task.capability_id,
                        "capability_version": task.capability_version,
                        "status": "pending",
                        "depends_on": list(task.depends_on),
                        "updated_at": run.created_at,
                    }
                    for task in run.tasks
                ],
            )
        await conn.execute(
            update(requests)
            .where(requests.c.tenant_id == run.tenant_id, requests.c.request_id == run.request_id)
            .values(workflow_id=run.workflow_id)
        )

    # -------------------------------------------------------------------------------------------- save

    async def save(self, snapshot: WorkflowSnapshot, *, tenant_id: str) -> None:
        now = self._clock.now()
        reached: list[str] = []
        finished: str | None = None
        engine = ""
        async with tenant_session(self._engines, tenant_id) as conn:
            head = (
                (
                    await conn.execute(
                        select(
                            workflow_runs.c.status,
                            workflow_runs.c.state_seq,
                            workflow_runs.c.engine,
                            workflow_runs.c.request_id,
                            workflow_runs.c.started_at,
                            workflow_runs.c.principal_snapshot,
                            requests.c.trace_id,
                        )
                        .select_from(
                            workflow_runs.outerjoin(
                                requests,
                                (requests.c.tenant_id == workflow_runs.c.tenant_id)
                                & (requests.c.request_id == workflow_runs.c.request_id),
                            )
                        )
                        .where(
                            workflow_runs.c.tenant_id == tenant_id,
                            workflow_runs.c.workflow_id == snapshot.workflow_id,
                        )
                        .with_for_update(of=workflow_runs)
                    )
                )
                .mappings()
                .one_or_none()
            )
            if head is None:
                raise PlatformError("internal.error", details={"reason": "workflow_row_missing"})
            engine = str(head["engine"])
            if snapshot.seq <= int(head["state_seq"]):
                # Not newer than what is stored: written by someone else, or already. Nothing is written.
                raise StaleWrite(snapshot.workflow_id, snapshot.seq, int(head["state_seq"]))
            if head["status"] in TERMINAL_WORKFLOW:
                if head["status"] == snapshot.status:
                    return
                raise PlatformError("conflict.state", details={"reason": "workflow_terminal"})
            stored = {
                row["task_id"]: row
                for row in (
                    await conn.execute(
                        select(task_runs).where(
                            task_runs.c.tenant_id == tenant_id,
                            task_runs.c.workflow_id == snapshot.workflow_id,
                        )
                    )
                ).mappings()
            }
            request_id = str(head["request_id"])
            trace_id = head["trace_id"]
            for task in snapshot.tasks:
                row = stored.get(task.task_id)
                if row is None:
                    raise PlatformError("internal.error", details={"reason": "task_row_missing"})
                if row["status"] in TERMINAL_TASK:
                    continue  # a terminal task never moves again: not by this save, whatever it holds
                values = self._task_values(task, row, now)
                if not values:
                    continue
                changed = await conn.execute(
                    update(task_runs)
                    .where(
                        task_runs.c.tenant_id == tenant_id,
                        task_runs.c.workflow_id == snapshot.workflow_id,
                        task_runs.c.task_id == task.task_id,
                        task_runs.c.status.not_in(TERMINAL_TASK),  # and the database says the same
                    )
                    .values(**values, updated_at=now)
                )
                if changed.rowcount and "status" in values:
                    await self._outbox.emit(
                        conn,
                        "task.status_changed",
                        tenant_id=tenant_id,
                        request_id=request_id,
                        workflow_id=snapshot.workflow_id,
                        trace_id=trace_id,
                        data={
                            "workflow_id": snapshot.workflow_id,
                            "task_id": task.task_id,
                            "status": task.status,
                        },
                    )
                    if task.status in TERMINAL_TASK:
                        reached.append(task.status)
            run_values: dict[str, Any] = {
                "status": snapshot.status,
                "counters": snapshot.counters.model_dump(mode="json"),
                "error": _json(snapshot.error),
                "deadline_at": snapshot.deadline_at,
                "state_seq": snapshot.seq,
                "updated_at": now,
            }
            if head["started_at"] is None and snapshot.status not in ("created", "validating"):
                run_values["started_at"] = now
            if snapshot.status in TERMINAL_WORKFLOW:
                run_values["finished_at"] = now
                finished = snapshot.status
            await conn.execute(
                update(workflow_runs)
                .where(
                    workflow_runs.c.tenant_id == tenant_id,
                    workflow_runs.c.workflow_id == snapshot.workflow_id,
                )
                .values(**run_values)
            )
            if finished is not None:
                principal = PrincipalSnapshot.model_validate(head["principal_snapshot"])
                await self._audit.emit(
                    conn,
                    self._terminal_event(snapshot, principal, tenant_id, request_id, trace_id, engine),
                )
        for status in reached:
            counters.inc(TASKS_COUNTER, status=status)
        if finished is not None:
            counters.inc(WORKFLOWS_COUNTER, engine=engine, status=finished)

    def _task_values(self, task: TaskSnapshot, row: Mapping[Any, Any], now: datetime) -> dict[str, Any]:
        """The columns of one task row that differ from the state, with the times they imply."""
        wanted: dict[str, Any] = {
            "status": task.status,
            "attempt": task.attempt,
            "output_ref": task.output_ref,
            "error": _json(task.error),
            "approval_id": task.approval_id,
            "idempotency_key": task.idempotency_key,
            "reconcile_attempts": task.reconcile_attempts,
        }
        values = {k: v for k, v in wanted.items() if row[k] != v}
        if row["started_at"] is None and task.first_started_at is not None:
            values["started_at"] = task.first_started_at
        if task.status in TERMINAL_TASK and row["finished_at"] is None:
            values["finished_at"] = now
        return values

    def _terminal_event(
        self,
        snapshot: WorkflowSnapshot,
        principal: PrincipalSnapshot,
        tenant_id: str,
        request_id: str,
        trace_id: str | None,
        engine: str,
    ) -> AuditEvent:
        statuses = [t.status for t in snapshot.tasks]
        return AuditEvent(
            tenant_id=tenant_id,
            event_type="workflow.cancelled" if snapshot.status == "cancelled" else "workflow.completed",
            outcome="success" if snapshot.status == "completed" else "failure",
            actor=[_actor(principal), self._platform],
            subject_id=principal.subject_id,
            target={"type": "workflow", "id": snapshot.workflow_id},
            request_id=request_id,
            workflow_id=snapshot.workflow_id,
            trace_id=trace_id,
            details={
                "status": snapshot.status,
                "engine": engine,
                "error_code": None if snapshot.error is None else snapshot.error.code,
                "tasks": len(statuses),
                "succeeded": statuses.count("succeeded"),
                "failed": statuses.count("failed"),
                "tool_calls": snapshot.counters.tool_calls,
                "model_calls": snapshot.counters.model_calls,
            },
        )

    # ---------------------------------------------------------------------------------------- reading

    async def view(
        self, workflow_id: str, tenant_id: str, *, conn: AsyncConnection | None = None
    ) -> StoredWorkflow | None:
        if conn is None:
            async with tenant_session(self._engines, tenant_id) as own:
                return await self.view(workflow_id, tenant_id, conn=own)
        row = (
            (
                await conn.execute(
                    select(workflow_runs, plans.c.plan["tasks"].label("plan_tasks"))
                    .select_from(workflow_runs.join(plans, plans.c.plan_id == workflow_runs.c.plan_id))
                    .where(workflow_runs.c.tenant_id == tenant_id, workflow_runs.c.workflow_id == workflow_id)
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        order = [str(t.get("task_id")) for t in row["plan_tasks"] or [] if isinstance(t, dict)]
        tasks = {
            r["task_id"]: _task(r)
            for r in (
                await conn.execute(
                    select(task_runs).where(
                        task_runs.c.tenant_id == tenant_id, task_runs.c.workflow_id == workflow_id
                    )
                )
            ).mappings()
        }
        ordered = [tasks[t] for t in order if t in tasks] + [t for k, t in tasks.items() if k not in order]
        fields = {k: row[k] for k in StoredWorkflow.model_fields if k != "tasks"}
        return StoredWorkflow.model_validate({**fields, "tasks": ordered})

    async def request_cancel(self, tenant_id: str, workflow_id: str, at: datetime) -> bool:
        """Set `cancel_requested_at` once (02 §5.6: idempotent); False when the run is terminal or absent."""
        async with tenant_session(self._engines, tenant_id) as conn:
            result = await conn.execute(
                update(workflow_runs)
                .where(
                    workflow_runs.c.tenant_id == tenant_id,
                    workflow_runs.c.workflow_id == workflow_id,
                    workflow_runs.c.status.not_in(TERMINAL_WORKFLOW),
                )
                .values(
                    cancel_requested_at=func.coalesce(workflow_runs.c.cancel_requested_at, at), updated_at=at
                )
                .returning(workflow_runs.c.workflow_id)
            )
            return result.scalar_one_or_none() is not None

    async def cancel_requested(self, tenant_id: str, workflow_id: str) -> bool:
        async with tenant_session(self._engines, tenant_id) as conn:
            value = (
                await conn.execute(
                    select(workflow_runs.c.cancel_requested_at).where(
                        workflow_runs.c.tenant_id == tenant_id, workflow_runs.c.workflow_id == workflow_id
                    )
                )
            ).scalar_one_or_none()
        return value is not None

    # ---------------------------------------------------------------------------------- the task runner

    async def pin_defaults_at(
        self, tenant_id: str, workflow_id: str, task_id: str, instant: datetime
    ) -> datetime:
        """The task's `defaults_at`: the stored one, else `instant`, stored now (03 §7). Whichever of two
        concurrent first preflights commits first wins, and both read its value."""
        async with tenant_session(self._engines, tenant_id) as conn:
            where = (
                task_runs.c.tenant_id == tenant_id,
                task_runs.c.workflow_id == workflow_id,
                task_runs.c.task_id == task_id,
            )
            set_now = await conn.execute(
                update(task_runs)
                .where(*where, task_runs.c.defaults_at.is_(None))
                .values(defaults_at=instant)
                .returning(task_runs.c.defaults_at)
            )
            pinned = set_now.scalar_one_or_none()
            if pinned is not None:
                return pinned  # type: ignore[no-any-return]
            stored = (await conn.execute(select(task_runs.c.defaults_at).where(*where))).scalar_one_or_none()
        if stored is None:
            raise PlatformError("internal.error", details={"reason": "task_row_missing"})
        return stored  # type: ignore[no-any-return]

    async def defaults_at(self, tenant_id: str, workflow_id: str, task_id: str) -> datetime | None:
        async with tenant_session(self._engines, tenant_id) as conn:
            return (
                await conn.execute(
                    select(task_runs.c.defaults_at).where(
                        task_runs.c.tenant_id == tenant_id,
                        task_runs.c.workflow_id == workflow_id,
                        task_runs.c.task_id == task_id,
                    )
                )
            ).scalar_one_or_none()

    async def record_input(
        self, tenant_id: str, workflow_id: str, task_id: str, redacted: Mapping[str, JsonValue]
    ) -> None:
        """The resolved input with its declared fields and every secret-shaped string redacted: for display,
        never read back as arguments (03 §7)."""
        async with tenant_session(self._engines, tenant_id) as conn:
            await conn.execute(
                update(task_runs)
                .where(
                    task_runs.c.tenant_id == tenant_id,
                    task_runs.c.workflow_id == workflow_id,
                    task_runs.c.task_id == task_id,
                )
                .values(input=dict(redacted), updated_at=self._clock.now())
            )

    # ---------------------------------------------------------------------------------------- the janitor

    async def close_run(self, tenant_id: str, workflow_id: str, error: ErrorInfo) -> bool:
        """`close_lost_run` in a transaction of its own: what the inline engine does when its own loop
        fails."""
        async with tenant_session(self._engines, tenant_id) as conn:
            return await self.close_lost_run(conn, tenant_id, workflow_id, error)

    async def close_lost_run(
        self, conn: AsyncConnection, tenant_id: str, workflow_id: str, error: ErrorInfo
    ) -> bool:
        """An inline run whose process is gone (05 §14): `failed` with `error`, and its unfinished task rows
        `cancelled`, each with its `task.status_changed`, and `workflow.completed` in the audit trail — in the
        caller's transaction. False when the run is not inline, is terminal already, or is not there.

        Exactly once: the run's row is locked and read again before anything is decided, so of two callers
        (two janitors, a janitor and the engine) the second waits for the first's commit and finds the run
        terminal; every update is also guarded by "not terminal". `state_seq` moves past the stored count, so
        an engine that wakes up later is refused as stale (02 §10.6)."""
        head = (
            (
                await conn.execute(
                    select(workflow_runs.c.status, workflow_runs.c.engine, workflow_runs.c.state_seq)
                    .where(workflow_runs.c.tenant_id == tenant_id, workflow_runs.c.workflow_id == workflow_id)
                    .with_for_update()
                )
            )
            .mappings()
            .one_or_none()
        )
        if head is None or head["engine"] != "inline" or head["status"] in TERMINAL_WORKFLOW:
            return False
        run = await self.view(workflow_id, tenant_id, conn=conn)
        assert run is not None  # locked a statement ago, in this transaction
        tasks = [
            TaskSnapshot(
                task_id=t.task_id,
                status=t.status if t.status in TERMINAL_TASK else "cancelled",
                attempt=t.attempt,
                output_ref=t.output_ref,
                error=t.error,
                approval_id=t.approval_id,
                idempotency_key=t.idempotency_key,
                reconcile_attempts=t.reconcile_attempts,
                first_started_at=t.started_at,
            )
            for t in run.tasks
        ]
        seq = int(head["state_seq"]) + 1
        snapshot = WorkflowSnapshot(
            workflow_id=workflow_id,
            status="failed",
            counters=run.counters,
            error=error,
            deadline_at=run.deadline_at,
            seq=seq,
            tasks=tasks,
        )
        now = self._clock.now()
        trace_id = (
            await conn.execute(
                select(requests.c.trace_id).where(
                    requests.c.tenant_id == tenant_id, requests.c.request_id == run.request_id
                )
            )
        ).scalar_one_or_none()
        for task, stored in zip(tasks, run.tasks, strict=True):
            if task.status == stored.status:
                continue
            changed = await conn.execute(
                update(task_runs)
                .where(
                    task_runs.c.tenant_id == tenant_id,
                    task_runs.c.workflow_id == workflow_id,
                    task_runs.c.task_id == task.task_id,
                    task_runs.c.status.not_in(TERMINAL_TASK),
                )
                .values(status=task.status, finished_at=now, updated_at=now)
            )
            if not changed.rowcount:
                continue
            await self._outbox.emit(
                conn,
                "task.status_changed",
                tenant_id=tenant_id,
                request_id=run.request_id,
                workflow_id=workflow_id,
                trace_id=trace_id,
                data={"workflow_id": workflow_id, "task_id": task.task_id, "status": task.status},
            )
        closed = await conn.execute(
            update(workflow_runs)
            .where(
                workflow_runs.c.tenant_id == tenant_id,
                workflow_runs.c.workflow_id == workflow_id,
                workflow_runs.c.status.not_in(TERMINAL_WORKFLOW),
            )
            .values(
                status="failed",
                error=error.model_dump(mode="json"),
                state_seq=seq,
                finished_at=now,
                updated_at=now,
            )
        )
        if not closed.rowcount:  # cannot happen under the lock; guarded all the same
            return False
        await self._audit.emit(
            conn,
            self._terminal_event(
                snapshot, run.principal_snapshot, tenant_id, run.request_id, trace_id, run.engine
            ),
        )
        counters.inc(WORKFLOWS_COUNTER, engine=run.engine, status="failed")
        return True
