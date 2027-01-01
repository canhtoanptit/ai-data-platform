"""In-memory stand-ins for the auth module's database ports, for the unit tests (no I/O).

The adapters they replace — `SessionTenantReader`, `DatabaseServiceClientLoader`, `DatabaseLockLoader`,
`DatabaseSubjectWriter` — are exercised against the real database by the integration and security tests.
"""

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from aep.auth.service_clients import ServiceClient
from aep.common.types import Principal
from aep.observability.audit import AuditEvent
from aep.registry.snapshot import RegistrySnapshot
from aep.storage.repositories.tenants import Tenant, TenantStatus

_EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


def tenant_row(
    tenant_id: str,
    *,
    status: TenantStatus = "active",
    data_residency: str = "any",
    settings: Mapping[str, Any] | None = None,
    display_name: str | None = None,
) -> Tenant:
    return Tenant(
        tenant_id=tenant_id,
        idp_org_id=None,
        display_name=display_name or tenant_id.title(),
        status=status,
        status_reason="",
        status_changed_by=None,
        status_changed_at=_EPOCH,
        purge_after=None,
        purge_authorised=None,
        provisioning=[],
        data_residency=data_residency,
        settings=dict(settings or {}),
        settings_version=1,
        bindings_version=1,
        system=False,
        created_at=_EPOCH,
        updated_at=_EPOCH,
    )


class FakeTenantReader:
    def __init__(self, *rows: Tenant) -> None:
        self.rows = {row.tenant_id: row for row in rows}
        self.reads: list[str] = []
        self.failing = False

    async def read(self, tenant_id: str) -> Tenant | None:
        self.reads.append(tenant_id)
        if self.failing:
            raise ConnectionError("database unreachable")
        return self.rows.get(tenant_id)


class FakeServiceClientLoader:
    def __init__(self, *clients: ServiceClient) -> None:
        self.clients = {client.client_id: client for client in clients}
        self.loads: list[str] = []
        self.failing = False

    async def load(self, client_id: str) -> ServiceClient | None:
        self.loads.append(client_id)
        if self.failing:
            raise ConnectionError("database unreachable")
        return self.clients.get(client_id)


class FakeLockLoader:
    def __init__(self, locks: Mapping[str, set[str]] | None = None) -> None:
        self.locks: dict[str, set[str]] = {
            tenant: set(subjects) for tenant, subjects in (locks or {}).items()
        }
        self.loads: list[str] = []
        self.failing = False

    async def active_subjects(self, tenant_id: str) -> frozenset[str]:
        self.loads.append(tenant_id)
        if self.failing:
            raise ConnectionError("database unreachable")
        return frozenset(self.locks.get(tenant_id, set()))


class FakeSubjectWriter:
    def __init__(self) -> None:
        self.writes: list[tuple[Principal, datetime]] = []
        self.failing = False

    async def write(self, principal: Principal, seen_at: datetime) -> None:
        if self.failing:
            raise ConnectionError("database unreachable")
        self.writes.append((principal, seen_at))


class RecordingDenialSink:
    """Where `DenialAuditor` writes in the unit tests: the events, by trail."""

    def __init__(self) -> None:
        self.events: list[AuditEvent] = []
        self.failing = False

    async def write(self, event: AuditEvent) -> None:
        if self.failing:
            raise ConnectionError("audit store unreachable")
        self.events.append(event)

    @property
    def platform(self) -> list[AuditEvent]:
        return [event for event in self.events if event.tenant_id == "_platform"]

    @property
    def tenant(self) -> list[AuditEvent]:
        return [event for event in self.events if event.tenant_id != "_platform"]


class FakeBindingReader:
    """`BindingReader` over a dict: (tenant, principal) -> its permissions. Records what was asked."""

    def __init__(self, grants: Mapping[tuple[str, str], Iterable[str]] | None = None) -> None:
        self.grants = {key: frozenset(value) for key, value in (grants or {}).items()}
        self.reads: list[tuple[str, tuple[str, ...]]] = []
        self.fail = False

    async def read(self, tenant_id: str, principals: Sequence[str]) -> frozenset[str]:
        self.reads.append((tenant_id, tuple(principals)))
        if self.fail:
            raise ConnectionError("the database is down")
        return frozenset(p for principal in principals for p in self.grants.get((tenant_id, principal), ()))


class FakeSnapshotSource:
    """`SnapshotSource` that serves a snapshot a test replaces, and counts the loads."""

    def __init__(self, snapshot: RegistrySnapshot) -> None:
        self.snapshot = snapshot
        self.loads = 0
        self.revision_reads = 0
        self.fail = False

    async def revision(self) -> int:
        self.revision_reads += 1
        if self.fail:
            raise ConnectionError("the database is down")
        return self.snapshot.revision

    async def load(self) -> RegistrySnapshot:
        self.loads += 1
        if self.fail:
            raise ConnectionError("the database is down")
        return self.snapshot
