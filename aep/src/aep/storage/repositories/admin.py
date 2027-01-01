"""The administration tables (03 §3): role bindings, held changes, subject locks, service clients, and the
tenant's capability switches (03 §4).

Every method takes the connection of the session its caller opened, and row security decides what it sees:
a write belongs in `control_session(engines, tenant_id)` — the tenant's own control session, which is the
only one row security lets write that tenant's rows — and every query also names the tenant (00-plan rule
16). `control.service_clients` has no row policy (it is read before a tenant is known); its writes are made
in the session of the tenant the client belongs to, so that the audit event of the change commits with it.

`lock_administration(conn, tenant_id)` takes the tenant's administration lock,
`pg_advisory_xact_lock(hashtextextended('lock:' || tenant_id, 0))` (02 §21.4), held to the end of the
transaction. Every change to who may administer a tenant takes it first — a lock, an unlock, a binding change,
a decision on a held change — so that two of them cannot each count the other's subject as the one who
remains, and so that a decision and a cancellation, or two administrators, have one order.
"""

from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Any, Final, Literal

from pydantic import Field, JsonValue
from sqlalchemy import and_, delete, exists, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.types import ContractModel
from aep.storage import tables as t
from aep.storage.engine import Engines
from aep.storage.session import control_session

BindingSource = Literal["pack", "tenant_admin", "platform"]
BindingStatus = Literal["active", "suppressed"]
ChangeStatus = Literal["pending", "applied", "rejected", "cancelled", "expired", "superseded"]
LockSource = Literal["admin", "operator", "identity_provider"]

_ADMINISTRATION_LOCK = text("select pg_advisory_xact_lock(hashtextextended('lock:' || :tenant_id, 0))")


class BindingRecord(ContractModel):
    tenant_id: str
    principal: str
    permission: str
    source: BindingSource
    pack_id: str | None
    status: BindingStatus
    changed_by: str
    changed_at: datetime


class TenantVersions(ContractModel):
    tenant_id: str
    settings: dict[str, JsonValue]
    settings_version: int
    bindings_version: int


class ChangeRecord(ContractModel):
    change_id: str
    tenant_id: str
    kind: str
    change: dict[str, JsonValue]
    summary: dict[str, JsonValue]
    payload_hash: str
    base_version: int
    status: ChangeStatus
    requested_by: str
    requested_at: datetime
    expires_at: datetime
    decided_by: str | None
    decided_at: datetime | None
    comment: str


class LockRecord(ContractModel):
    lock_id: str
    tenant_id: str
    subject_id: str
    reason: str
    source: LockSource
    locked_by: str
    locked_at: datetime
    lifted_by: str | None
    lifted_at: datetime | None
    lift_reason: str | None


class SubjectRow(ContractModel):
    tenant_id: str
    subject_id: str
    subject_type: Literal["user", "service"]
    username: str | None
    roles: list[str] = Field(default_factory=list)
    groups: list[str] = Field(default_factory=list)
    first_seen_at: datetime
    last_seen_at: datetime
    locked: bool = False


class ServiceClientRecord(ContractModel):
    client_id: str
    tenant_id: str
    purpose: str
    status: Literal["active", "disabled"]
    changed_by: str
    changed_at: datetime
    created_at: datetime


class OverrideRow(ContractModel):
    tenant_id: str
    capability_id: str
    enabled: bool
    reason: str
    updated_by: str
    updated_at: datetime


def _row[M: ContractModel](model: type[M], row: Any) -> M:
    return model.model_validate(dict(row._mapping))


def _columns(table: Any, model: type[ContractModel]) -> list[Any]:
    return [table.c[name] for name in model.model_fields if name in table.c]


_ACTIVE_LOCK = and_(
    t.subject_locks.c.tenant_id == t.subjects.c.tenant_id,
    t.subject_locks.c.subject_id == t.subjects.c.subject_id,
    t.subject_locks.c.lifted_at.is_(None),
)


class AdminRepository:
    # -------------------------------------------------------------------------------------- the tenant

    async def lock_administration(self, conn: AsyncConnection, tenant_id: str) -> None:
        await conn.execute(_ADMINISTRATION_LOCK, {"tenant_id": tenant_id})

    async def tenant_versions(
        self, conn: AsyncConnection, tenant_id: str, *, for_update: bool = False
    ) -> TenantVersions | None:
        query = select(
            t.tenants.c.tenant_id,
            t.tenants.c.settings,
            t.tenants.c.settings_version,
            t.tenants.c.bindings_version,
        ).where(t.tenants.c.tenant_id == tenant_id)
        if for_update:
            query = query.with_for_update()
        row = (await conn.execute(query)).one_or_none()
        return None if row is None else _row(TenantVersions, row)

    async def bump_bindings_version(self, conn: AsyncConnection, tenant_id: str, now: datetime) -> int:
        result = await conn.execute(
            update(t.tenants)
            .where(t.tenants.c.tenant_id == tenant_id)
            .values(bindings_version=t.tenants.c.bindings_version + 1, updated_at=now)
            .returning(t.tenants.c.bindings_version)
        )
        return int(result.scalar_one())

    async def update_settings(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        settings: dict[str, JsonValue],
        *,
        expected_version: int,
        now: datetime,
    ) -> int | None:
        """Replace the settings if `settings_version` is still `expected_version`: the new version, or
        None."""
        result = await conn.execute(
            update(t.tenants)
            .where(t.tenants.c.tenant_id == tenant_id, t.tenants.c.settings_version == expected_version)
            .values(settings=settings, settings_version=t.tenants.c.settings_version + 1, updated_at=now)
            .returning(t.tenants.c.settings_version)
        )
        value = result.scalar_one_or_none()
        return None if value is None else int(value)

    async def bump_registry_revision(self, conn: AsyncConnection, now: datetime) -> int:
        """What is routable or granted changed: permission caches and registry snapshots drop (03 §4)."""
        result = await conn.execute(
            update(t.registry_revision)
            .where(t.registry_revision.c.id == 1)
            .values(revision=t.registry_revision.c.revision + 1, updated_at=now)
            .returning(t.registry_revision.c.revision)
        )
        return int(result.scalar_one())

    async def tenant_ids(self, conn: AsyncConnection) -> list[str]:
        """Every tenant but the platform's own, as `control_session()` sees the list of tenants."""
        query = (
            select(t.tenants.c.tenant_id).where(t.tenants.c.system.is_(False)).order_by(t.tenants.c.tenant_id)
        )
        return [str(v) for v in (await conn.execute(query)).scalars().all()]

    async def tenant_exists(self, conn: AsyncConnection, tenant_id: str) -> bool:
        query = select(exists().where(t.tenants.c.tenant_id == tenant_id))
        return bool((await conn.execute(query)).scalar())

    async def enabled_packs(self, conn: AsyncConnection, tenant_id: str) -> frozenset[str]:
        query = select(t.tenant_packs.c.pack_id).where(
            t.tenant_packs.c.tenant_id == tenant_id, t.tenant_packs.c.enabled.is_(True)
        )
        return frozenset(str(v) for v in (await conn.execute(query)).scalars().all())

    # -------------------------------------------------------------------------------- role bindings

    async def bindings(self, conn: AsyncConnection, tenant_id: str) -> list[BindingRecord]:
        query = (
            select(*_columns(t.role_bindings, BindingRecord))
            .where(t.role_bindings.c.tenant_id == tenant_id)
            .order_by(t.role_bindings.c.principal, t.role_bindings.c.permission)
        )
        return [_row(BindingRecord, row) for row in (await conn.execute(query)).all()]

    async def insert_binding(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        principal: str,
        permission: str,
        actor: str,
        now: datetime,
    ) -> None:
        await conn.execute(
            insert(t.role_bindings).values(
                tenant_id=tenant_id,
                principal=principal,
                permission=permission,
                source="tenant_admin",
                pack_id=None,
                status="active",
                changed_by=actor,
                changed_at=now,
                created_at=now,
            )
        )

    async def delete_tenant_binding(
        self, conn: AsyncConnection, tenant_id: str, principal: str, permission: str
    ) -> bool:
        """Delete a row the tenant made; a pack's or the platform's row is never deleted by a tenant."""
        result = await conn.execute(
            delete(t.role_bindings)
            .where(
                t.role_bindings.c.tenant_id == tenant_id,
                t.role_bindings.c.principal == principal,
                t.role_bindings.c.permission == permission,
                t.role_bindings.c.source == "tenant_admin",
            )
            .returning(t.role_bindings.c.permission)
        )
        return result.first() is not None

    async def set_binding_status(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        principal: str,
        permission: str,
        status: BindingStatus,
        actor: str,
        now: datetime,
    ) -> bool:
        """Suppress or restore a row the tenant did not make (a pack's default, a provisioning binding)."""
        result = await conn.execute(
            update(t.role_bindings)
            .where(
                t.role_bindings.c.tenant_id == tenant_id,
                t.role_bindings.c.principal == principal,
                t.role_bindings.c.permission == permission,
                t.role_bindings.c.source.in_(("pack", "platform")),
                t.role_bindings.c.status != status,
            )
            .values(status=status, changed_by=actor, changed_at=now)
            .returning(t.role_bindings.c.permission)
        )
        return result.first() is not None

    # --------------------------------------------------------------------------------- held changes

    async def insert_change(self, conn: AsyncConnection, record: ChangeRecord) -> None:
        await conn.execute(insert(t.admin_changes).values(**record.model_dump()))

    async def get_change(
        self, conn: AsyncConnection, tenant_id: str, change_id: str, *, for_update: bool = False
    ) -> ChangeRecord | None:
        query = select(*_columns(t.admin_changes, ChangeRecord)).where(
            t.admin_changes.c.tenant_id == tenant_id, t.admin_changes.c.change_id == change_id
        )
        if for_update:
            query = query.with_for_update()
        row = (await conn.execute(query)).one_or_none()
        return None if row is None else _row(ChangeRecord, row)

    async def list_changes(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        *,
        status: str | None = None,
        kinds: Sequence[str] | None = None,
        limit: int = 200,
    ) -> list[ChangeRecord]:
        query = select(*_columns(t.admin_changes, ChangeRecord)).where(
            t.admin_changes.c.tenant_id == tenant_id
        )
        if status is not None:
            query = query.where(t.admin_changes.c.status == status)
        if kinds is not None:
            query = query.where(t.admin_changes.c.kind.in_(list(kinds)))
        query = query.order_by(t.admin_changes.c.requested_at.desc(), t.admin_changes.c.change_id.desc())
        return [_row(ChangeRecord, row) for row in (await conn.execute(query.limit(limit))).all()]

    async def pending_changes_for_update(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        *,
        requested_by: str | None = None,
        due_at: datetime | None = None,
    ) -> list[ChangeRecord]:
        """Pending changes of the tenant — of one requester, or past `due_at` — locked for the caller."""
        query = select(*_columns(t.admin_changes, ChangeRecord)).where(
            t.admin_changes.c.tenant_id == tenant_id, t.admin_changes.c.status == "pending"
        )
        if requested_by is not None:
            query = query.where(t.admin_changes.c.requested_by == requested_by)
        if due_at is not None:
            query = query.where(t.admin_changes.c.expires_at <= due_at)
        query = query.order_by(t.admin_changes.c.requested_at, t.admin_changes.c.change_id).with_for_update()
        return [_row(ChangeRecord, row) for row in (await conn.execute(query)).all()]

    async def set_change_payload(
        self, conn: AsyncConnection, tenant_id: str, change_id: str, change: dict[str, JsonValue]
    ) -> None:
        """Replace a change's stored payload: done once, when it is closed, to drop a value only the tenant's
        settings may hold (02 §21.3). `payload_hash` is left as it was asked for."""
        await conn.execute(
            update(t.admin_changes)
            .where(t.admin_changes.c.tenant_id == tenant_id, t.admin_changes.c.change_id == change_id)
            .values(change=change)
        )

    async def decide_change(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        change_id: str,
        *,
        status: ChangeStatus,
        decided_by: str | None,
        decided_at: datetime,
        comment: str,
    ) -> bool:
        """Move a pending change to its final status; False when it was no longer pending."""
        result = await conn.execute(
            update(t.admin_changes)
            .where(
                t.admin_changes.c.tenant_id == tenant_id,
                t.admin_changes.c.change_id == change_id,
                t.admin_changes.c.status == "pending",
            )
            .values(status=status, decided_by=decided_by, decided_at=decided_at, comment=comment)
            .returning(t.admin_changes.c.change_id)
        )
        return result.first() is not None

    # ----------------------------------------------------------------------------------------- locks

    async def active_lock(
        self, conn: AsyncConnection, tenant_id: str, subject_id: str, *, for_update: bool = False
    ) -> LockRecord | None:
        query = select(*_columns(t.subject_locks, LockRecord)).where(
            t.subject_locks.c.tenant_id == tenant_id,
            t.subject_locks.c.subject_id == subject_id,
            t.subject_locks.c.lifted_at.is_(None),
        )
        if for_update:
            query = query.with_for_update()
        row = (await conn.execute(query)).one_or_none()
        return None if row is None else _row(LockRecord, row)

    async def insert_lock(self, conn: AsyncConnection, record: LockRecord) -> None:
        await conn.execute(insert(t.subject_locks).values(**record.model_dump()))

    async def lift_lock(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        lock_id: str,
        *,
        lifted_by: str,
        now: datetime,
        reason: str,
    ) -> LockRecord | None:
        result = await conn.execute(
            update(t.subject_locks)
            .where(
                t.subject_locks.c.tenant_id == tenant_id,
                t.subject_locks.c.lock_id == lock_id,
                t.subject_locks.c.lifted_at.is_(None),
            )
            .values(lifted_by=lifted_by, lifted_at=now, lift_reason=reason)
            .returning(*_columns(t.subject_locks, LockRecord))
        )
        row = result.one_or_none()
        return None if row is None else _row(LockRecord, row)

    async def is_locked(self, conn: AsyncConnection, tenant_id: str, subject_id: str) -> bool:
        query = select(
            exists().where(
                t.subject_locks.c.tenant_id == tenant_id,
                t.subject_locks.c.subject_id == subject_id,
                t.subject_locks.c.lifted_at.is_(None),
            )
        )
        return bool((await conn.execute(query)).scalar())

    # -------------------------------------------------------------------------------------- subjects

    async def any_subject(self, conn: AsyncConnection, tenant_id: str) -> bool:
        """Whether the platform has seen anyone at all for the tenant (rule 5 of 02 §21.2)."""
        query = select(exists().where(t.subjects.c.tenant_id == tenant_id))
        return bool((await conn.execute(query)).scalar())

    async def subject(self, conn: AsyncConnection, tenant_id: str, subject_id: str) -> SubjectRow | None:
        rows = await self._subjects(
            conn, tenant_id, extra=[t.subjects.c.subject_id == subject_id], limit=1, cursor=None
        )
        return rows[0] if rows else None

    async def subjects_seen_since(
        self, conn: AsyncConnection, tenant_id: str, *, seen_since: datetime
    ) -> list[SubjectRow]:
        return await self._subjects(
            conn, tenant_id, extra=[t.subjects.c.last_seen_at >= seen_since], limit=None, cursor=None
        )

    async def list_subjects(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        *,
        role: str | None = None,
        group: str | None = None,
        seen_before: datetime | None = None,
        locked: bool | None = None,
        cursor: str | None = None,
        limit: int = 100,
    ) -> list[SubjectRow]:
        extra: list[Any] = []
        if role is not None:
            extra.append(t.subjects.c.roles.any(role))
        if group is not None:
            extra.append(t.subjects.c.groups.any(group))
        if seen_before is not None:
            extra.append(t.subjects.c.last_seen_at < seen_before)
        if locked is not None:
            extra.append(exists().where(_ACTIVE_LOCK) if locked else ~exists().where(_ACTIVE_LOCK))
        return await self._subjects(conn, tenant_id, extra=extra, limit=limit, cursor=cursor)

    async def _subjects(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        *,
        extra: Sequence[Any],
        limit: int | None,
        cursor: str | None,
    ) -> list[SubjectRow]:
        s = t.subjects
        query = select(
            s.c.tenant_id,
            s.c.subject_id,
            s.c.subject_type,
            s.c.username,
            s.c.roles,
            s.c.groups,
            s.c.first_seen_at,
            s.c.last_seen_at,
            exists().where(_ACTIVE_LOCK).label("locked"),
        ).where(s.c.tenant_id == tenant_id, *extra)
        if cursor is not None:
            query = query.where(s.c.subject_id > cursor)
        query = query.order_by(s.c.subject_id)
        if limit is not None:
            query = query.limit(limit)
        return [_row(SubjectRow, row) for row in (await conn.execute(query)).all()]

    # ------------------------------------------------------------------------------ service clients

    async def service_clients_of(self, conn: AsyncConnection, tenant_id: str) -> list[ServiceClientRecord]:
        query = (
            select(*_columns(t.service_clients, ServiceClientRecord))
            .where(t.service_clients.c.tenant_id == tenant_id)
            .order_by(t.service_clients.c.client_id)
        )
        return [_row(ServiceClientRecord, row) for row in (await conn.execute(query)).all()]

    async def service_client(self, conn: AsyncConnection, client_id: str) -> ServiceClientRecord | None:
        query = select(*_columns(t.service_clients, ServiceClientRecord)).where(
            t.service_clients.c.client_id == client_id
        )
        row = (await conn.execute(query)).one_or_none()
        return None if row is None else _row(ServiceClientRecord, row)

    async def put_service_client(
        self,
        conn: AsyncConnection,
        *,
        client_id: str,
        tenant_id: str,
        purpose: str | None,
        status: Literal["active", "disabled"],
        actor: str,
        now: datetime,
    ) -> ServiceClientRecord | None:
        """Register a client to `tenant_id`, or change the one it already has there.

        None when the id belongs to another tenant — one client, one tenant, for ever (02 §21.5): the
        conflicting row is neither read nor changed. A new client needs a purpose.
        """
        values: dict[str, Any] = {
            "client_id": client_id,
            "tenant_id": tenant_id,
            "purpose": purpose or "",
            "status": status,
            "changed_by": actor,
            "changed_at": now,
            "created_at": now,
        }
        updates: dict[str, Any] = {"status": status, "changed_by": actor, "changed_at": now}
        if purpose is not None:
            updates["purpose"] = purpose
        statement = (
            pg_insert(t.service_clients)
            .values(**values)
            .on_conflict_do_update(
                index_elements=[t.service_clients.c.client_id],
                set_=updates,
                where=t.service_clients.c.tenant_id == tenant_id,
            )
            .returning(*_columns(t.service_clients, ServiceClientRecord))
        )
        try:
            row = (await conn.execute(statement)).one_or_none()
        except DBAPIError as exc:
            # The row policy keeps another tenant's row out of reach (03 §3): PostgreSQL refuses the update
            # path with 42501 rather than skipping it. The transaction is lost either way; the caller answers
            # `409 other_tenant`.
            if _sqlstate(exc) == INSUFFICIENT_PRIVILEGE:
                return None
            raise
        return None if row is None else _row(ServiceClientRecord, row)

    async def service_client_ids(self, conn: AsyncConnection, tenant_id: str) -> frozenset[str]:
        query = select(t.service_clients.c.client_id).where(t.service_clients.c.tenant_id == tenant_id)
        return frozenset(str(v) for v in (await conn.execute(query)).scalars().all())

    # --------------------------------------------------------------------------- capability switches

    async def override(self, conn: AsyncConnection, tenant_id: str, capability_id: str) -> OverrideRow | None:
        query = select(*_columns(t.tenant_capability_overrides, OverrideRow)).where(
            t.tenant_capability_overrides.c.tenant_id == tenant_id,
            t.tenant_capability_overrides.c.capability_id == capability_id,
        )
        row = (await conn.execute(query.with_for_update())).one_or_none()
        return None if row is None else _row(OverrideRow, row)

    async def set_override(
        self,
        conn: AsyncConnection,
        *,
        tenant_id: str,
        capability_id: str,
        enabled: bool,
        reason: str,
        actor: str,
        now: datetime,
    ) -> OverrideRow:
        values = {
            "tenant_id": tenant_id,
            "capability_id": capability_id,
            "enabled": enabled,
            "reason": reason,
            "updated_by": actor,
            "updated_at": now,
        }
        statement = (
            pg_insert(t.tenant_capability_overrides)
            .values(**values)
            .on_conflict_do_update(
                index_elements=[
                    t.tenant_capability_overrides.c.tenant_id,
                    t.tenant_capability_overrides.c.capability_id,
                ],
                set_={k: v for k, v in values.items() if k not in ("tenant_id", "capability_id")},
            )
            .returning(*_columns(t.tenant_capability_overrides, OverrideRow))
        )
        return _row(OverrideRow, (await conn.execute(statement)).one())


class AdminStore:
    """The administration tables and the sessions they are written in: one object the services take, so
    that a test can give them both in memory."""

    def __init__(self, engines: Engines, repository: AdminRepository | None = None) -> None:
        self._engines = engines
        self.repo = repository or AdminRepository()

    def session(self, tenant_id: str | None = None) -> AbstractAsyncContextManager[AsyncConnection]:
        """A control-plane transaction, bound to `tenant_id` when one is given (writes need it)."""
        return control_session(self._engines, tenant_id)


__all__ = [
    "AdminRepository",
    "AdminStore",
    "BindingRecord",
    "ChangeRecord",
    "LockRecord",
    "OverrideRow",
    "ServiceClientRecord",
    "SubjectRow",
    "TenantVersions",
]


INSUFFICIENT_PRIVILEGE: Final = "42501"


def _sqlstate(exc: DBAPIError) -> str | None:
    for candidate in (exc.orig, getattr(exc.orig, "__cause__", None)):
        state = getattr(candidate, "sqlstate", None) or getattr(candidate, "pgcode", None)
        if isinstance(state, str):
            return state
    return None
