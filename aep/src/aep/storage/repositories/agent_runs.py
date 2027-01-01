"""`runtime.agent_runs` (03 §7): one row per agent run, written when the run starts and finished when it ends,
whatever way it ends (05 §8 "Stop reason").

Every method takes the connection of a `tenant_session` and names the tenant in its `WHERE` clause as well
(00-plan rule 16). The row holds identifiers, counts, the run's usage and its error as an `ErrorInfo` — never
a message, an argument or a result.

- `insert` — the row, `running`, when the run starts: a run that never ends (its process died) is still on
  record.
- `finish` — the status, the stop reason, the counts, the taint, the usage and the error, once: a row that is
  no longer `running` is left as it is, and `False` says so.
- `get` — one row, for tests and the request record.
"""

from datetime import datetime
from typing import Literal

from pydantic import JsonValue
from sqlalchemy import RowMapping, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.errors import ErrorInfo
from aep.common.types import ContractModel, UsageSummary
from aep.storage.tables import agent_runs as t

__all__ = ["AgentRunRepository", "AgentRunRow", "AgentRunStatus", "NewAgentRun"]

AgentRunStatus = Literal["running", "completed", "failed", "limit_exceeded", "cancelled"]


class NewAgentRun(ContractModel):
    agent_run_id: str
    tenant_id: str
    request_id: str | None
    workflow_id: str | None
    task_id: str | None
    agent_id: str
    agent_version: str
    started_at: datetime


class AgentRunRow(ContractModel):
    agent_run_id: str
    tenant_id: str
    request_id: str | None
    workflow_id: str | None
    task_id: str | None
    agent_id: str
    agent_version: str
    status: AgentRunStatus
    stop_reason: str | None
    steps: int
    tool_calls: int
    tainted: bool
    usage: dict[str, JsonValue]
    error: ErrorInfo | None
    started_at: datetime
    finished_at: datetime | None


def _row(row: RowMapping) -> AgentRunRow:
    return AgentRunRow.model_validate(dict(row))


class AgentRunRepository:
    async def insert(self, conn: AsyncConnection, run: NewAgentRun) -> None:
        await conn.execute(insert(t).values(**run.model_dump(), status="running"))

    async def finish(
        self,
        conn: AsyncConnection,
        *,
        tenant_id: str,
        agent_run_id: str,
        status: AgentRunStatus,
        stop_reason: str | None,
        steps: int,
        tool_calls: int,
        tainted: bool,
        usage: UsageSummary,
        error: ErrorInfo | None,
        finished_at: datetime,
    ) -> bool:
        result = await conn.execute(
            update(t)
            .where(t.c.tenant_id == tenant_id, t.c.agent_run_id == agent_run_id, t.c.status == "running")
            .values(
                status=status,
                stop_reason=stop_reason,
                steps=steps,
                tool_calls=tool_calls,
                tainted=tainted,
                usage=usage.model_dump(mode="json"),
                error=None if error is None else error.model_dump(mode="json"),
                finished_at=finished_at,
            )
        )
        return bool(result.rowcount)

    async def get(self, conn: AsyncConnection, tenant_id: str, agent_run_id: str) -> AgentRunRow | None:
        row = (
            (
                await conn.execute(
                    select(t).where(t.c.tenant_id == tenant_id, t.c.agent_run_id == agent_run_id)
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else _row(row)
