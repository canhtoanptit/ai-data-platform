"""`runtime.tool_executions` (03 §6): one row per attempt of a tool call.

Every method takes the connection of a `tenant_session` and names the tenant in its `WHERE` clause as well
(00-plan rule 16). The two partial unique indexes are the guarantee and this module leans on them rather than
on a look first (02 §11.4): at most one `running` row per key — a second insert meets
`tool_executions_running_once` — and at most one `succeeded` row — a second success meets
`tool_executions_succeeded_once`. Each statement that may meet one runs inside a savepoint, so the caller's
transaction survives the violation and the method can say what it means.

- `insert_running` — the attempt's row, numbered one more than the rows the key already has; when another
  attempt is `running` and older than the tool's timeout plus 30 seconds it is taken over — marked `timeout`,
  or `unknown` for a side-effecting tool whose process may have died after sending — otherwise
  `conflict.state`.
- `insert_terminal` — a row that starts finished: a refusal (`denied`, `failed` for a limit) or a
  `deduplicated` answer.
- `finish` / `finish_success` — the end of an attempt, from `running`, or from `unknown` when a late answer
  arrives (a definite answer always wins). A success that meets the unique index — another row of the key
  succeeded first — closes the row `timeout` with `resolution = 'replayed'` instead (02 §11.4, §11.7).
- `settle_unknown` — a definite answer settles the key's earlier `unknown` rows: `timeout`, `replayed`.
- `find_succeeded`, `count_attempts`, `latest`, `get`, `other_action` (does the key name another action, or
  another run?) — reads.
"""

from datetime import datetime
from typing import Final, Literal

from pydantic import JsonValue
from sqlalchemy import RowMapping, func, insert, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.errors import ErrorInfo, PlatformError
from aep.common.types import ContractModel
from aep.storage.tables import tool_executions as t

__all__ = [
    "ExecutionRow",
    "ExecutionStatus",
    "NewExecution",
    "RunningInsert",
    "SuccessOutcome",
    "ToolExecutionRepository",
]

ExecutionStatus = Literal[
    "running", "succeeded", "failed", "timeout", "denied", "deduplicated", "cancelled", "unknown"
]
SuccessOutcome = Literal["succeeded", "replayed", "gone"]

_UNIQUE_VIOLATION: Final = "23505"
# How many times an insert is tried when the attempt number it took was taken by a concurrent attempt.
_MAX_TRIES: Final = 5
_OPEN: Final = ("running", "unknown")


class NewExecution(ContractModel):
    tool_execution_id: str
    tenant_id: str
    request_id: str | None
    workflow_id: str | None
    task_id: str | None
    agent_run_id: str | None
    tool_id: str
    tool_version: str
    capability_id: str
    capability_version: str
    idempotency_key: str
    args_hash: str
    args_redacted: dict[str, JsonValue]
    policy_decision_id: str | None
    approval_id: str | None
    started_at: datetime


class ExecutionRow(ContractModel):
    tool_execution_id: str
    tenant_id: str
    request_id: str | None
    workflow_id: str | None
    task_id: str | None
    agent_run_id: str | None
    tool_id: str
    tool_version: str
    capability_id: str
    capability_version: str
    idempotency_key: str
    attempt: int
    status: ExecutionStatus
    args_hash: str
    args_redacted: dict[str, JsonValue]
    result_ref: str | None
    error: ErrorInfo | None
    policy_decision_id: str | None
    approval_id: str | None
    duration_ms: int | None
    started_at: datetime
    finished_at: datetime | None
    resolution: str | None
    resolved_by: str | None
    resolved_at: datetime | None
    resolution_note: str | None


class RunningInsert(ContractModel):
    attempt: int
    taken_over: list[ExecutionRow]  # stale attempts this insert closed, each in its new status


def _row(row: RowMapping) -> ExecutionRow:
    return ExecutionRow.model_validate(dict(row))


def _unique_violation(exc: IntegrityError) -> bool:
    return getattr(getattr(exc, "orig", None), "sqlstate", None) == _UNIQUE_VIOLATION


def _error(error: ErrorInfo | None) -> JsonValue:
    return None if error is None else error.model_dump(mode="json")


class ToolExecutionRepository:
    # --------------------------------------------------------------------------------------------- reads

    async def get(self, conn: AsyncConnection, tenant_id: str, tool_execution_id: str) -> ExecutionRow | None:
        query = select(t).where(t.c.tenant_id == tenant_id, t.c.tool_execution_id == tool_execution_id)
        row = (await conn.execute(query)).mappings().one_or_none()
        return None if row is None else _row(row)

    async def find_succeeded(self, conn: AsyncConnection, tenant_id: str, key: str) -> ExecutionRow | None:
        query = select(t).where(
            t.c.tenant_id == tenant_id, t.c.idempotency_key == key, t.c.status == "succeeded"
        )
        row = (await conn.execute(query)).mappings().one_or_none()
        return None if row is None else _row(row)

    async def count_attempts(self, conn: AsyncConnection, tenant_id: str, key: str) -> int:
        query = select(func.count()).where(t.c.tenant_id == tenant_id, t.c.idempotency_key == key)
        return int((await conn.execute(query)).scalar_one())

    async def other_action(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        key: str,
        *,
        tool_id: str,
        capability_id: str,
        args_hash: str,
        workflow_id: str | None,
        request_id: str,
    ) -> bool:
        """Whether the key has a row for another tool, capability, arguments or run: a key names one action
        of one run (02 §11.4). The run is the workflow when the call has one; outside a run it is the request,
        so a row of a workflow, or of another request, is another run."""
        other_run = (
            t.c.workflow_id.is_distinct_from(workflow_id)
            if workflow_id is not None
            else or_(t.c.workflow_id.is_not(None), t.c.request_id.is_distinct_from(request_id))
        )
        query = (
            select(t.c.tool_execution_id)
            .where(
                t.c.tenant_id == tenant_id,
                t.c.idempotency_key == key,
                or_(
                    t.c.tool_id != tool_id,
                    t.c.capability_id != capability_id,
                    t.c.args_hash != args_hash,
                    other_run,
                ),
            )
            .limit(1)
        )
        return (await conn.execute(query)).first() is not None

    async def latest(self, conn: AsyncConnection, tenant_id: str, key: str) -> ExecutionRow | None:
        query = (
            select(t)
            .where(t.c.tenant_id == tenant_id, t.c.idempotency_key == key)
            .order_by(t.c.attempt.desc())
            .limit(1)
        )
        row = (await conn.execute(query)).mappings().one_or_none()
        return None if row is None else _row(row)

    async def _running(self, conn: AsyncConnection, tenant_id: str, key: str) -> ExecutionRow | None:
        query = (
            select(t)
            .where(t.c.tenant_id == tenant_id, t.c.idempotency_key == key, t.c.status == "running")
            .with_for_update()
        )
        row = (await conn.execute(query)).mappings().one_or_none()
        return None if row is None else _row(row)

    # ------------------------------------------------------------------------------------------- inserts

    async def insert_running(
        self,
        conn: AsyncConnection,
        new: NewExecution,
        *,
        stale_before: datetime,
        stale_status: Literal["timeout", "unknown"],
        now: datetime,
    ) -> RunningInsert:
        """The attempt's `running` row (see the module docstring). `stale_before` is now minus the tool's
        timeout and 30 seconds; a `running` row that started before it is closed `stale_status`."""
        taken_over: list[ExecutionRow] = []
        for _ in range(_MAX_TRIES):
            attempt = await self.count_attempts(conn, new.tenant_id, new.idempotency_key) + 1
            try:
                async with conn.begin_nested():
                    await conn.execute(
                        insert(t).values(**new.model_dump(), attempt=attempt, status="running")
                    )
                return RunningInsert(attempt=attempt, taken_over=taken_over)
            except IntegrityError as exc:
                if not _unique_violation(exc):
                    raise
            # Either another attempt is running, or a concurrent one took this attempt number.
            running = await self._running(conn, new.tenant_id, new.idempotency_key)
            if running is None:
                continue
            if running.started_at >= stale_before:
                raise PlatformError(
                    "conflict.state",
                    "Another attempt of this action is still running.",
                    details={"reason": "attempt_running", "stage": "pre_call"},
                )
            code = "tool.outcome_unknown" if stale_status == "unknown" else "tool.timeout"
            error = PlatformError(code, details={"reason": "stale_running_row"}).to_error_info()
            closed = (
                (
                    await conn.execute(
                        update(t)
                        .where(
                            t.c.tenant_id == new.tenant_id,
                            t.c.tool_execution_id == running.tool_execution_id,
                            t.c.status == "running",
                        )
                        .values(status=stale_status, error=_error(error), finished_at=now)
                        .returning(t)
                    )
                )
                .mappings()
                .one()
            )
            taken_over.append(_row(closed))
        raise PlatformError(
            "conflict.state",
            "Too many attempts of this action at once.",
            details={"reason": "attempts_contended", "stage": "pre_call"},
        )

    async def insert_terminal(
        self,
        conn: AsyncConnection,
        new: NewExecution,
        *,
        status: Literal["denied", "failed", "deduplicated"],
        error: ErrorInfo | None,
        result_ref: str | None,
        finished_at: datetime,
    ) -> int:
        """A row that starts finished. Returns its attempt number."""
        for _ in range(_MAX_TRIES):
            attempt = await self.count_attempts(conn, new.tenant_id, new.idempotency_key) + 1
            try:
                async with conn.begin_nested():
                    await conn.execute(
                        insert(t).values(
                            **new.model_dump(),
                            attempt=attempt,
                            status=status,
                            error=_error(error),
                            result_ref=result_ref,
                            duration_ms=0,
                            finished_at=finished_at,
                        )
                    )
                return attempt
            except IntegrityError as exc:
                if not _unique_violation(exc):
                    raise
        raise PlatformError(
            "conflict.state",
            "Too many attempts of this action at once.",
            details={"reason": "attempts_contended", "stage": "pre_call"},
        )

    # -------------------------------------------------------------------------------------------- ends

    async def finish(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        tool_execution_id: str,
        *,
        status: Literal["failed", "timeout", "unknown", "cancelled"],
        error: ErrorInfo | None,
        duration_ms: int | None,
        finished_at: datetime,
    ) -> bool:
        """End an attempt without success. False when the row is no longer open (another process closed it
        as stale, and not `unknown`)."""
        result = await conn.execute(
            update(t)
            .where(
                t.c.tenant_id == tenant_id,
                t.c.tool_execution_id == tool_execution_id,
                t.c.status.in_(_OPEN),
            )
            .values(status=status, error=_error(error), duration_ms=duration_ms, finished_at=finished_at)
        )
        return result.rowcount == 1

    async def finish_success(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        tool_execution_id: str,
        *,
        result_ref: str | None,
        duration_ms: int | None,
        finished_at: datetime,
    ) -> SuccessOutcome:
        """`succeeded`; or, when another row of the key succeeded first, `replayed` — the row is closed
        `timeout` with `resolution = 'replayed'` and keeps no output; or `gone` when the row is not open."""
        try:
            async with conn.begin_nested():
                result = await conn.execute(
                    update(t)
                    .where(
                        t.c.tenant_id == tenant_id,
                        t.c.tool_execution_id == tool_execution_id,
                        t.c.status.in_(_OPEN),
                    )
                    .values(
                        status="succeeded",
                        result_ref=result_ref,
                        error=None,
                        duration_ms=duration_ms,
                        finished_at=finished_at,
                    )
                )
            return "succeeded" if result.rowcount == 1 else "gone"
        except IntegrityError as exc:
            if not _unique_violation(exc):
                raise
        result = await conn.execute(
            update(t)
            .where(
                t.c.tenant_id == tenant_id,
                t.c.tool_execution_id == tool_execution_id,
                t.c.status.in_(_OPEN),
            )
            .values(
                status="timeout",
                resolution="replayed",
                resolved_at=finished_at,
                duration_ms=duration_ms,
                finished_at=func.coalesce(t.c.finished_at, finished_at),
            )
        )
        return "replayed" if result.rowcount == 1 else "gone"

    async def settle_unknown(
        self, conn: AsyncConnection, tenant_id: str, key: str, *, answered_by: str, now: datetime
    ) -> list[str]:
        """The key's `unknown` rows other than `answered_by` become `timeout`, `resolution = 'replayed'`:
        a definite answer to a later attempt says what the earlier ones did. Returns their ids."""
        result = await conn.execute(
            update(t)
            .where(
                t.c.tenant_id == tenant_id,
                t.c.idempotency_key == key,
                t.c.status == "unknown",
                t.c.tool_execution_id != answered_by,
            )
            .values(status="timeout", resolution="replayed", resolved_at=now)
            .returning(t.c.tool_execution_id)
        )
        return [str(r) for r in result.scalars().all()]
