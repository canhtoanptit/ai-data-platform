"""The administration tables in memory, for unit tests of the services (no database).

`MemoryAdminStore` is an `AdminStore` whose sessions hold nothing and whose repository keeps the rows of
`control.tenants` (versions and settings), `control.role_bindings`, `control.admin_changes`,
`control.subject_locks`, `runtime.subjects`, `control.service_clients`, `control.tenant_packs` and
`control.tenant_capability_overrides` in dictionaries. It answers every question `AdminRepository` answers,
with the same filters — and with the database's own check constraints on who decides and who unlocks, so a
service that skipped its own check would still be caught here, as it would be by PostgreSQL.

`RecordingAudit` is an `AuditEmitter` that keeps the events it is given, per trail.
"""

from collections.abc import AsyncIterator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from pydantic import JsonValue
from sqlalchemy.exc import IntegrityError

from aep.observability.audit import AuditEmitter, AuditEvent, StoredAuditEvent
from aep.storage.repositories.admin import (
    AdminRepository,
    AdminStore,
    BindingRecord,
    BindingStatus,
    ChangeRecord,
    ChangeStatus,
    LockRecord,
    OverrideRow,
    ServiceClientRecord,
    SubjectRow,
    TenantVersions,
)
from aep.storage.session import _require_tenant
from tests.support.determinism import FixedClock

EPOCH = FixedClock().now()


class CheckViolation(IntegrityError):
    def __init__(self, constraint: str) -> None:
        super().__init__(constraint, {}, Exception(constraint))


@dataclass
class TenantRow:
    settings: dict[str, JsonValue] = field(default_factory=dict)
    settings_version: int = 1
    bindings_version: int = 1


class MemoryRepository(AdminRepository):
    def __init__(self) -> None:
        self.tenants: dict[str, TenantRow] = {}
        self.bindings_: dict[tuple[str, str, str], BindingRecord] = {}
        self.changes: dict[str, ChangeRecord] = {}
        self.locks: list[LockRecord] = []
        self.subjects: dict[tuple[str, str], SubjectRow] = {}
        self.clients: dict[str, ServiceClientRecord] = {}
        self.packs: dict[str, set[str]] = {}
        self.overrides: dict[tuple[str, str], OverrideRow] = {}
        self.revision = 0
        self.administration_locks: list[str] = []

    # --- setting up -----------------------------------------------------------------------------------

    def tenant(self, tenant_id: str, **values: Any) -> TenantRow:
        row = self.tenants.setdefault(tenant_id, TenantRow())
        for name, value in values.items():
            setattr(row, name, value)
        return row

    def bind(
        self,
        tenant_id: str,
        principal: str,
        permission: str,
        *,
        source: Literal["pack", "tenant_admin", "platform"] = "platform",
        pack_id: str | None = None,
        status: BindingStatus = "active",
    ) -> None:
        self.bindings_[(tenant_id, principal, permission)] = BindingRecord(
            tenant_id=tenant_id,
            principal=principal,
            permission=permission,
            source=source,
            pack_id=pack_id,
            status=status,
            changed_by="system:seed",
            changed_at=EPOCH,
        )

    def see(
        self,
        tenant_id: str,
        subject_id: str,
        *roles: str,
        groups: Sequence[str] = (),
        kind: Literal["user", "service"] = "user",
        at: datetime = EPOCH,
    ) -> None:
        self.subjects[(tenant_id, subject_id)] = SubjectRow(
            tenant_id=tenant_id,
            subject_id=subject_id,
            subject_type=kind,
            username=subject_id,
            roles=list(roles),
            groups=list(groups),
            first_seen_at=at,
            last_seen_at=at,
        )

    def register(
        self, tenant_id: str, client_id: str, status: Literal["active", "disabled"] = "active"
    ) -> None:
        self.clients[client_id] = ServiceClientRecord(
            client_id=client_id,
            tenant_id=tenant_id,
            purpose="a machine of the tests",
            status=status,
            changed_by="system:seed",
            changed_at=EPOCH,
            created_at=EPOCH,
        )

    # --- the tenant -----------------------------------------------------------------------------------

    async def lock_administration(self, conn: Any, tenant_id: str) -> None:
        self.administration_locks.append(tenant_id)

    async def tenant_ids(self, conn: Any) -> list[str]:
        return sorted(self.tenants)

    async def tenant_exists(self, conn: Any, tenant_id: str) -> bool:
        return tenant_id in self.tenants

    async def tenant_versions(
        self, conn: Any, tenant_id: str, *, for_update: bool = False
    ) -> TenantVersions | None:
        row = self.tenants.get(tenant_id)
        if row is None:
            return None
        return TenantVersions(
            tenant_id=tenant_id,
            settings=dict(row.settings),
            settings_version=row.settings_version,
            bindings_version=row.bindings_version,
        )

    async def bump_bindings_version(self, conn: Any, tenant_id: str, now: datetime) -> int:
        self.tenants[tenant_id].bindings_version += 1
        return self.tenants[tenant_id].bindings_version

    async def update_settings(
        self,
        conn: Any,
        tenant_id: str,
        settings: dict[str, JsonValue],
        *,
        expected_version: int,
        now: datetime,
    ) -> int | None:
        row = self.tenants[tenant_id]
        if row.settings_version != expected_version:
            return None
        row.settings, row.settings_version = dict(settings), row.settings_version + 1
        return row.settings_version

    async def bump_registry_revision(self, conn: Any, now: datetime) -> int:
        self.revision += 1
        return self.revision

    async def enabled_packs(self, conn: Any, tenant_id: str) -> frozenset[str]:
        return frozenset(self.packs.get(tenant_id, set()))

    # --- bindings -------------------------------------------------------------------------------------

    async def bindings(self, conn: Any, tenant_id: str) -> list[BindingRecord]:
        return sorted(
            (b for (t, _, _), b in self.bindings_.items() if t == tenant_id),
            key=lambda b: (b.principal, b.permission),
        )

    async def insert_binding(
        self, conn: Any, tenant_id: str, principal: str, permission: str, actor: str, now: datetime
    ) -> None:
        key = (tenant_id, principal, permission)
        if key in self.bindings_:
            raise CheckViolation("role_bindings_pkey")
        self.bind(tenant_id, principal, permission, source="tenant_admin")
        self.bindings_[key] = self.bindings_[key].model_copy(update={"changed_by": actor, "changed_at": now})

    async def delete_tenant_binding(self, conn: Any, tenant_id: str, principal: str, permission: str) -> bool:
        key = (tenant_id, principal, permission)
        row = self.bindings_.get(key)
        if row is None or row.source != "tenant_admin":
            return False
        del self.bindings_[key]
        return True

    async def set_binding_status(
        self,
        conn: Any,
        tenant_id: str,
        principal: str,
        permission: str,
        status: BindingStatus,
        actor: str,
        now: datetime,
    ) -> bool:
        key = (tenant_id, principal, permission)
        row = self.bindings_.get(key)
        if row is None or row.source == "tenant_admin" or row.status == status:
            return False
        self.bindings_[key] = row.model_copy(
            update={"status": status, "changed_by": actor, "changed_at": now}
        )
        return True

    # --- held changes ---------------------------------------------------------------------------------

    async def insert_change(self, conn: Any, record: ChangeRecord) -> None:
        self.changes[record.change_id] = record

    async def get_change(
        self, conn: Any, tenant_id: str, change_id: str, *, for_update: bool = False
    ) -> ChangeRecord | None:
        record = self.changes.get(change_id)
        return record if record is not None and record.tenant_id == tenant_id else None

    async def list_changes(
        self,
        conn: Any,
        tenant_id: str,
        *,
        status: str | None = None,
        kinds: Sequence[str] | None = None,
        limit: int = 200,
    ) -> list[ChangeRecord]:
        rows = [
            r
            for r in self.changes.values()
            if r.tenant_id == tenant_id
            and (status is None or r.status == status)
            and (kinds is None or r.kind in kinds)
        ]
        return sorted(rows, key=lambda r: (r.requested_at, r.change_id), reverse=True)[:limit]

    async def pending_changes_for_update(
        self,
        conn: Any,
        tenant_id: str,
        *,
        requested_by: str | None = None,
        due_at: datetime | None = None,
    ) -> list[ChangeRecord]:
        return [
            r
            for r in self.changes.values()
            if r.tenant_id == tenant_id
            and r.status == "pending"
            and (requested_by is None or r.requested_by == requested_by)
            and (due_at is None or r.expires_at <= due_at)
        ]

    async def set_change_payload(
        self, conn: Any, tenant_id: str, change_id: str, change: dict[str, Any]
    ) -> None:
        record = self.changes[change_id]
        assert record.tenant_id == tenant_id
        self.changes[change_id] = record.model_copy(update={"change": change})

    async def decide_change(
        self,
        conn: Any,
        tenant_id: str,
        change_id: str,
        *,
        status: ChangeStatus,
        decided_by: str | None,
        decided_at: datetime,
        comment: str,
    ) -> bool:
        record = self.changes.get(change_id)
        if record is None or record.tenant_id != tenant_id or record.status != "pending":
            return False
        # The database's check: `decided_by is null or decided_by <> requested_by or status = 'cancelled'`.
        if decided_by == record.requested_by and status != "cancelled":
            raise CheckViolation("admin_changes_check")
        self.changes[change_id] = record.model_copy(
            update={"status": status, "decided_by": decided_by, "decided_at": decided_at, "comment": comment}
        )
        return True

    # --- locks ----------------------------------------------------------------------------------------

    async def active_lock(
        self, conn: Any, tenant_id: str, subject_id: str, *, for_update: bool = False
    ) -> LockRecord | None:
        for lock in self.locks:
            if lock.tenant_id == tenant_id and lock.subject_id == subject_id and lock.lifted_at is None:
                return lock
        return None

    async def insert_lock(self, conn: Any, record: LockRecord) -> None:
        if await self.active_lock(conn, record.tenant_id, record.subject_id) is not None:
            raise CheckViolation("subject_locks_active")
        self.locks.append(record)

    async def lift_lock(
        self, conn: Any, tenant_id: str, lock_id: str, *, lifted_by: str, now: datetime, reason: str
    ) -> LockRecord | None:
        for index, lock in enumerate(self.locks):
            if lock.tenant_id == tenant_id and lock.lock_id == lock_id and lock.lifted_at is None:
                if lifted_by == lock.locked_by:  # `check (lifted_by is null or lifted_by <> locked_by)`
                    raise CheckViolation("subject_locks_check")
                lifted = lock.model_copy(
                    update={"lifted_by": lifted_by, "lifted_at": now, "lift_reason": reason}
                )
                self.locks[index] = lifted
                return lifted
        return None

    async def is_locked(self, conn: Any, tenant_id: str, subject_id: str) -> bool:
        return await self.active_lock(conn, tenant_id, subject_id) is not None

    # --- subjects -------------------------------------------------------------------------------------

    def _with_lock(self, row: SubjectRow) -> SubjectRow:
        locked = any(
            lock.tenant_id == row.tenant_id and lock.subject_id == row.subject_id and lock.lifted_at is None
            for lock in self.locks
        )
        return row.model_copy(update={"locked": locked})

    async def any_subject(self, conn: Any, tenant_id: str) -> bool:
        return any(t == tenant_id for t, _ in self.subjects)

    async def subject(self, conn: Any, tenant_id: str, subject_id: str) -> SubjectRow | None:
        row = self.subjects.get((tenant_id, subject_id))
        return None if row is None else self._with_lock(row)

    async def subjects_seen_since(
        self, conn: Any, tenant_id: str, *, seen_since: datetime
    ) -> list[SubjectRow]:
        return [
            self._with_lock(row)
            for (t, _), row in sorted(self.subjects.items())
            if t == tenant_id and row.last_seen_at >= seen_since
        ]

    async def list_subjects(
        self,
        conn: Any,
        tenant_id: str,
        *,
        role: str | None = None,
        group: str | None = None,
        seen_before: datetime | None = None,
        locked: bool | None = None,
        cursor: str | None = None,
        limit: int = 100,
    ) -> list[SubjectRow]:
        rows = [self._with_lock(row) for (t, _), row in sorted(self.subjects.items()) if t == tenant_id]
        rows = [
            r
            for r in rows
            if (role is None or role in r.roles)
            and (group is None or group in r.groups)
            and (seen_before is None or r.last_seen_at < seen_before)
            and (locked is None or r.locked == locked)
            and (cursor is None or r.subject_id > cursor)
        ]
        return rows[:limit]

    # --- service clients ------------------------------------------------------------------------------

    async def service_clients_of(self, conn: Any, tenant_id: str) -> list[ServiceClientRecord]:
        return sorted(
            (c for c in self.clients.values() if c.tenant_id == tenant_id), key=lambda c: c.client_id
        )

    async def service_client(self, conn: Any, client_id: str) -> ServiceClientRecord | None:
        return self.clients.get(client_id)

    async def put_service_client(
        self,
        conn: Any,
        *,
        client_id: str,
        tenant_id: str,
        purpose: str | None,
        status: Literal["active", "disabled"],
        actor: str,
        now: datetime,
    ) -> ServiceClientRecord | None:
        before = self.clients.get(client_id)
        if before is not None and before.tenant_id != tenant_id:
            return None
        row = ServiceClientRecord(
            client_id=client_id,
            tenant_id=tenant_id,
            purpose=purpose if purpose is not None else (before.purpose if before else ""),
            status=status,
            changed_by=actor,
            changed_at=now,
            created_at=before.created_at if before else now,
        )
        self.clients[client_id] = row
        return row

    async def service_client_ids(self, conn: Any, tenant_id: str) -> frozenset[str]:
        return frozenset(c.client_id for c in self.clients.values() if c.tenant_id == tenant_id)

    # --- capability switches --------------------------------------------------------------------------

    async def override(self, conn: Any, tenant_id: str, capability_id: str) -> OverrideRow | None:
        return self.overrides.get((tenant_id, capability_id))

    async def set_override(
        self,
        conn: Any,
        *,
        tenant_id: str,
        capability_id: str,
        enabled: bool,
        reason: str,
        actor: str,
        now: datetime,
    ) -> OverrideRow:
        row = OverrideRow(
            tenant_id=tenant_id,
            capability_id=capability_id,
            enabled=enabled,
            reason=reason,
            updated_by=actor,
            updated_at=now,
        )
        self.overrides[(tenant_id, capability_id)] = row
        return row


class MemoryAdminStore(AdminStore):
    def __init__(self, repository: MemoryRepository | None = None) -> None:
        self.repo: MemoryRepository = repository or MemoryRepository()
        self.sessions: list[str | None] = []

    def session(self, tenant_id: str | None = None) -> AbstractAsyncContextManager[Any]:
        if tenant_id is not None and tenant_id != "_platform":
            _require_tenant(tenant_id)  # the same refusal as a real session's, before any work
        self.sessions.append(tenant_id)
        return self._session()

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[object]:
        yield object()


class RecordingAudit(AuditEmitter):
    """Keeps every event, by trail; `emit_platform` adds the copy under `_platform`."""

    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    async def emit(self, conn: Any, event: AuditEvent) -> StoredAuditEvent:
        self.events.append(event)
        return StoredAuditEvent.model_validate(
            {
                **event.model_dump(),
                "event_id": event.event_id or f"aud_{len(self.events):026d}",
                "occurred_at": event.occurred_at or EPOCH,
                "seq": len(self.events),
                "prev_hash": "0" * 64,
                "event_hash": "0" * 64,
            }
        )

    async def emit_platform(self, event: AuditEvent) -> StoredAuditEvent | None:
        return await self.emit(None, event.model_copy(update={"tenant_id": "_platform", "event_id": None}))

    def of(self, event_type: str, tenant_id: str | None = None) -> list[AuditEvent]:
        return [
            e
            for e in self.events
            if e.event_type == event_type and (tenant_id is None or e.tenant_id == tenant_id)
        ]
