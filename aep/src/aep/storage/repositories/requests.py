"""`runtime.requests` (03 §5): the record of one request, from the moment it is accepted to its result.

Every method takes the connection of a `tenant_session` and names the tenant and the subject in its
`WHERE` clause as well (00-plan rule 16): row security is the second line. A request that is not the
caller's — or not the caller's tenant's — is *absent*: `get` runs the same single query and returns `None`
either way, so nothing about a request's existence, its owner or its tenant reaches the caller by status
code or by timing (05 §2.2 "Pitfalls").
"""

from datetime import datetime
from typing import Literal

from pydantic import JsonValue
from sqlalchemy import RowMapping, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.errors import ErrorInfo
from aep.common.request_models import RequestOutput
from aep.common.routing_types import RoutingDecision
from aep.common.types import Channel, ContractModel, Taint, UsageSummary
from aep.storage.tables import requests

Origin = Literal["text", "invoke", "proposal", "service"]
# The stored statuses (03 §5): the API's `waiting_confirmation` is a view of `waiting_approval`.
StoredStatus = Literal[
    "received",
    "running",
    "waiting_input",
    "waiting_approval",
    "completed",
    "failed",
    "refused",
    "cancelled",
    "expired",
]


class NewRequest(ContractModel):
    request_id: str
    tenant_id: str
    subject_id: str
    conversation_id: str | None
    channel: Channel
    origin: Origin
    confirm_requested: bool
    initial_taint: Taint
    idempotency_key: str | None
    input_text: str
    input_meta: dict[str, JsonValue]
    locale: str
    timezone: str
    registry_revision: int
    policy_revision: str
    trace_id: str
    created_at: datetime


class StoredRequest(ContractModel):
    request_id: str
    tenant_id: str
    subject_id: str
    conversation_id: str | None
    channel: Channel
    origin: Origin
    confirm_requested: bool
    initial_taint: Taint
    idempotency_key: str | None
    input_text: str
    input_meta: dict[str, JsonValue]
    locale: str
    timezone: str
    status: StoredStatus
    routing: RoutingDecision | None
    result: RequestOutput | None
    error: ErrorInfo | None
    registry_revision: int
    policy_revision: str
    trace_id: str
    workflow_id: str | None
    usage: UsageSummary
    created_at: datetime
    run_deadline_at: datetime | None
    completed_at: datetime | None


def _stored(row: RowMapping) -> StoredRequest:
    return StoredRequest.model_validate(dict(row))


def _json(model: ContractModel | None) -> JsonValue:
    return None if model is None else model.model_dump(mode="json")


class RequestRepository:
    async def insert(self, conn: AsyncConnection, new: NewRequest) -> bool:
        """Store a request as `received`. False when the caller's idempotency key already names a request:
        the first of two identical calls won, and nothing was written (`ON CONFLICT DO NOTHING` waits for the
        winner's transaction to end, so the loser re-reads a committed row)."""
        statement = (
            pg_insert(requests)
            .values(
                request_id=new.request_id,
                tenant_id=new.tenant_id,
                subject_id=new.subject_id,
                conversation_id=new.conversation_id,
                channel=new.channel,
                origin=new.origin,
                confirm_requested=new.confirm_requested,
                initial_taint=new.initial_taint.model_dump(mode="json"),
                idempotency_key=new.idempotency_key,
                input_text=new.input_text,
                input_meta=new.input_meta,
                locale=new.locale,
                timezone=new.timezone,
                status="received",
                registry_revision=new.registry_revision,
                policy_revision=new.policy_revision,
                trace_id=new.trace_id,
                created_at=new.created_at,
            )
            .on_conflict_do_nothing(
                index_elements=["tenant_id", "subject_id", "idempotency_key"],
                index_where=requests.c.idempotency_key.is_not(None),
            )
            .returning(requests.c.request_id)
        )
        return (await conn.execute(statement)).scalar_one_or_none() is not None

    async def get(
        self, conn: AsyncConnection, tenant_id: str, subject_id: str, request_id: str
    ) -> StoredRequest | None:
        row = (
            (
                await conn.execute(
                    select(requests).where(
                        requests.c.tenant_id == tenant_id,
                        requests.c.subject_id == subject_id,
                        requests.c.request_id == request_id,
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else _stored(row)

    async def get_in_tenant(
        self, conn: AsyncConnection, tenant_id: str, request_id: str
    ) -> StoredRequest | None:
        """A request of the tenant whoever made it: only so that the policy decision about it names its owner
        (`request.read`, 02 §12.3) — never returned to a caller the engine did not allow."""
        row = (
            (
                await conn.execute(
                    select(requests).where(
                        requests.c.tenant_id == tenant_id, requests.c.request_id == request_id
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else _stored(row)

    async def by_idempotency_key(
        self, conn: AsyncConnection, tenant_id: str, subject_id: str, key: str
    ) -> StoredRequest | None:
        row = (
            (
                await conn.execute(
                    select(requests).where(
                        requests.c.tenant_id == tenant_id,
                        requests.c.subject_id == subject_id,
                        requests.c.idempotency_key == key,
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else _stored(row)

    async def record_proposal(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        request_id: str,
        *,
        initial_taint: Taint,
        input_meta: dict[str, JsonValue],
    ) -> None:
        """What a spent proposal gave the request: its taint and its stored call, in the transaction that
        spent it (02 §13.7)."""
        await conn.execute(
            update(requests)
            .where(requests.c.tenant_id == tenant_id, requests.c.request_id == request_id)
            .values(initial_taint=initial_taint.model_dump(mode="json"), input_meta=input_meta)
        )

    async def mark_running(
        self, conn: AsyncConnection, tenant_id: str, request_id: str, *, deadline: datetime
    ) -> None:
        """The run starts in this process: `running`, and the instant by which it must have ended — what the
        janitor and the per-subject cap of detached runs read (05 §2.2 step 9)."""
        await conn.execute(
            update(requests)
            .where(requests.c.tenant_id == tenant_id, requests.c.request_id == request_id)
            .values(status="running", run_deadline_at=deadline)
        )

    async def count_detached(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        subject_id: str,
        *,
        created_before: datetime,
        now: datetime,
    ) -> int:
        """The subject's runs that have outlived the wait of the call that started them (05 §2.2 step 9):
        `running`, a deadline set and not yet passed, created before `created_before`."""
        count = await conn.execute(
            select(func.count())
            .select_from(requests)
            .where(
                requests.c.tenant_id == tenant_id,
                requests.c.subject_id == subject_id,
                requests.c.status == "running",
                requests.c.run_deadline_at.is_not(None),
                requests.c.run_deadline_at > now,
                requests.c.created_at < created_before,
            )
        )
        return int(count.scalar_one())

    async def record_routing(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        request_id: str,
        decision: RoutingDecision,
        *,
        origin: Origin,
        initial_taint: Taint,
    ) -> None:
        """The routing decision with what routing decided about origin and taint, in one statement: a
        workflow resumed days later rebuilds its context from this row and must find what routing found."""
        await conn.execute(
            update(requests)
            .where(requests.c.tenant_id == tenant_id, requests.c.request_id == request_id)
            .values(
                routing=decision.model_dump(mode="json"),
                origin=origin,
                initial_taint=initial_taint.model_dump(mode="json"),
            )
        )

    async def finish(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        request_id: str,
        *,
        status: StoredStatus,
        result: RequestOutput | None,
        error: ErrorInfo | None,
        usage: UsageSummary,
        completed_at: datetime | None,
    ) -> None:
        await conn.execute(
            update(requests)
            .where(requests.c.tenant_id == tenant_id, requests.c.request_id == request_id)
            .values(
                status=status,
                result=_json(result),
                error=_json(error),
                usage=usage.model_dump(mode="json"),
                completed_at=completed_at,
            )
        )
