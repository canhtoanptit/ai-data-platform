"""Whether a subject is locked in the platform (04 §3.7, 02 §21.4). Nothing else decides it.

Two ways to ask, for two paths:

- `is_locked(tenant_id, subject_id)`, on the request path: the tenant's active locks, held in this process and
  reloaded every `AEP_SUBJECT_LOCK_CACHE_S` (from the injected `Clock`). A reload that fails keeps the set it
  had and tries again on the next call — a database error must never empty the set — but trusts it for at most
  `MAX_STALENESS_FACTOR` times the cache time; past that, and when there is no set to keep because this
  process has never loaded the tenant's locks, the request is refused `503 auth.unavailable`: no list is not
  an empty list, and a list too old to trust is not one either. `invalidate(tenant_id)` drops the set at once,
  for whoever sets or lifts a lock in this process (WP-1.5), so the next request reads the table.
- `is_locked_now(conn, tenant_id, subject_id)` and `is_service_disabled_now(conn, client_id)`, on the durable
  path: one indexed read in the task's own transaction, no cache. A step that writes never runs on a
  thirty-second-old answer.

For a service subject, a `disabled` row in `control.service_clients` is a lock, read the same two ways: the
request path through the service-client registry's cache, which has the same lifetime.

Setting and lifting a lock (WP-1.5) is `LockService`, and registering or disabling a machine caller — the
other way an identity is stopped — is `ServiceClientAdmin`. Both invalidate this process's caches at once;
other processes follow within the cache time.

**A lock is never refused for the tenant's own good** (04 §3.7, 02 §21.4). The one refusal is `lock.self`:
nobody locks or unlocks themselves, and whoever set a lock does not lift it (the database's check constraint
is the backstop). A lock that leaves the tenant with no person on record — seen in 90 days, not locked — who
holds `platform.access.admin` is set and made loud: the answer says so, `subject.locked` goes to the tenant's
trail and under `_platform`, and `aep_subject_locks_total{last_admin="true"}` is counted for the operator,
who is the way back. Writing the lock and counting who remains happen in one transaction under the tenant's
administration lock, so two locks fired together cannot each count the other's subject as the one who
remains.
"""

import asyncio
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal, Protocol

import structlog
from sqlalchemy import exists, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.auth.service_clients import CLIENT_ID_PATTERN, ServiceClientRegistry
from aep.common.clock import Clock
from aep.common.errors import PlatformError
from aep.common.ids import IdPrefix, new_id
from aep.common.ports import WorkflowCanceller
from aep.common.types import Actor, ContractModel
from aep.observability import counters
from aep.observability.audit import AuditEmitter, AuditEvent
from aep.storage.engine import Engines
from aep.storage.repositories.admin import AdminStore, LockRecord, LockSource, ServiceClientRecord
from aep.storage.session import tenant_session
from aep.storage.tables import service_clients, subject_locks

_log = structlog.get_logger(__name__)

# How long a set whose reloads keep failing is still trusted, in units of the cache time. Beyond it a lock set
# during a long database fault would go unenforced; the request is refused instead.
MAX_STALENESS_FACTOR = 10


def locks_unavailable() -> PlatformError:
    return PlatformError("auth.unavailable", details={"dependency": "locks"})


class LockLoader(Protocol):
    async def active_subjects(self, tenant_id: str) -> frozenset[str]:
        """The subject ids of the tenant's locks that are not lifted."""
        ...


class DatabaseLockLoader:
    def __init__(self, engines: Engines) -> None:
        self._engines = engines

    async def active_subjects(self, tenant_id: str) -> frozenset[str]:
        query = select(subject_locks.c.subject_id).where(
            subject_locks.c.tenant_id == tenant_id, subject_locks.c.lifted_at.is_(None)
        )
        async with tenant_session(self._engines, tenant_id) as conn:
            return frozenset(str(row[0]) for row in await conn.execute(query))


class LockCheck:
    def __init__(self, loader: LockLoader, clock: Clock, *, cache_seconds: int) -> None:
        self._loader = loader
        self._clock = clock
        self._ttl = timedelta(seconds=cache_seconds)
        self._sets: dict[str, tuple[frozenset[str], datetime]] = {}
        # One reload per tenant at a time: the requests that find the set stale while one runs use its answer,
        # and a tenant whose reload hangs does not hold up the others.
        self._reloads: dict[str, asyncio.Lock] = {}

    async def is_locked(self, tenant_id: str, subject_id: str) -> bool:
        entry = self._sets.get(tenant_id)
        if entry is None or self._clock.now() - entry[1] >= self._ttl:
            entry = await self._refresh(tenant_id)
        return subject_id in entry[0]

    async def _refresh(self, tenant_id: str) -> tuple[frozenset[str], datetime]:
        async with self._reloads.setdefault(tenant_id, asyncio.Lock()):
            now = self._clock.now()
            entry = self._sets.get(tenant_id)
            if entry is not None and now - entry[1] < self._ttl:
                return entry
            try:
                subjects = await self._loader.active_subjects(tenant_id)
            except Exception as exc:
                _log.error("auth.lock_refresh_failed", tenant_id=tenant_id, error=type(exc).__name__)
                counters.inc("aep_auth_lock_refresh_failed_total")
                if entry is None or now - entry[1] >= self._ttl * MAX_STALENESS_FACTOR:
                    raise locks_unavailable() from None
                # Keep the set we had, stamped as it was: the next call tries the database again.
                return entry
            entry = (subjects, now)
            self._sets[tenant_id] = entry
            return entry

    def invalidate(self, tenant_id: str) -> None:
        self._sets.pop(tenant_id, None)

    async def is_locked_now(self, conn: AsyncConnection, tenant_id: str, subject_id: str) -> bool:
        """For the durable preflight, in the task's own tenant session: the table itself, never the cache."""
        query = select(
            exists().where(
                subject_locks.c.tenant_id == tenant_id,
                subject_locks.c.subject_id == subject_id,
                subject_locks.c.lifted_at.is_(None),
            )
        )
        return bool((await conn.execute(query)).scalar())

    async def is_service_disabled_now(self, conn: AsyncConnection, client_id: str) -> bool:
        """For the durable preflight: whether a service subject's client may no longer act.

        A client that is no longer registered at all is as disabled as one whose row says so.
        """
        query = select(service_clients.c.status).where(service_clients.c.client_id == client_id)
        status = (await conn.execute(query)).scalar_one_or_none()
        return status != "active"


# --- setting and lifting a lock (WP-1.5) ---------------------------------------------------------------

LOCKS_COUNTER: Final = "aep_subject_locks_total"
REASON_MIN, REASON_MAX = 10, 500


class PendingChanges(Protocol):
    """The held changes a lock cancels (`ChangeService.cancel_for_subject`, in the lock's transaction)."""

    async def cancel_for_subject(
        self, tenant_id: str, subject_id: str, *, conn: AsyncConnection | None = None
    ) -> int: ...


class AdminCounter(Protocol):
    """How many people on record could still administer access in the tenant, in this transaction
    (`aep.policies.bindings.count_admin_holders`)."""

    async def __call__(self, conn: AsyncConnection, tenant_id: str) -> int: ...


@dataclass(frozen=True)
class AdminActor:
    """Who sets or lifts a lock, or changes a service client.

    `id` is what `locked_by` and `lifted_by` record and what `lock.self` compares: the subject id of a person
    or a machine, or `cli:<name>` for the command line's break-glass. `chain` is the audit actor chain.
    """

    id: str
    chain: tuple[Actor, ...]
    subject_id: str | None = None

    @classmethod
    def command_line(cls, name: str) -> "AdminActor":
        actor = f"cli:{name}"
        return cls(id=actor, chain=(Actor(type="platform", id=actor),))


class LockResult(ContractModel):
    lock: LockRecord
    created: bool  # False: the subject was locked already, and the lock is returned unchanged
    leaves_no_administrator: bool
    changes_cancelled: int
    workflows_cancelled: int


def _reason(value: str) -> str:
    text = value.strip()
    if not REASON_MIN <= len(text) <= REASON_MAX:
        raise PlatformError(
            "request.invalid",
            f"A reason is {REASON_MIN} to {REASON_MAX} characters.",
            details={"reason": "reason_length"},
        )
    return text


def _self(subject_id: str) -> PlatformError:
    return PlatformError(
        "policy.denied",
        "Nobody locks or unlocks themselves, and whoever set a lock does not lift it.",
        details={"reason": "lock.self", "subject_id": subject_id},
    )


class LockService:
    def __init__(
        self,
        store: AdminStore,
        clock: Clock,
        audit: AuditEmitter,
        check: LockCheck,
        *,
        changes: PendingChanges,
        admins: AdminCounter,
        canceller: WorkflowCanceller,
        id_factory: Callable[[str], str] = new_id,
    ) -> None:
        self._store = store
        self._repo = store.repo
        self._clock = clock
        self._audit = audit
        self._check = check
        self._changes = changes
        self._admins = admins
        self._canceller = canceller
        self._new_id = id_factory

    async def lock(
        self,
        tenant_id: str,
        subject_id: str,
        reason: str,
        source: LockSource,
        actor: AdminActor,
        cancel_running: bool,
    ) -> LockResult:
        """Lock a subject of a tenant. An active lock is returned unchanged. Never refused because of who
        would remain; refused only to the subject itself (`lock.self`)."""
        text = _reason(reason)
        if subject_id in (actor.id, actor.subject_id):
            raise _self(subject_id)
        now = self._clock.now()
        async with self._store.session(tenant_id) as conn:
            await self._repo.lock_administration(conn, tenant_id)
            existing = await self._repo.active_lock(conn, tenant_id, subject_id)
            if existing is not None:
                return LockResult(
                    lock=existing,
                    created=False,
                    leaves_no_administrator=False,
                    changes_cancelled=0,
                    workflows_cancelled=0,
                )
            record = LockRecord(
                lock_id=self._new_id(IdPrefix.SUBJECT_LOCK),
                tenant_id=tenant_id,
                subject_id=subject_id,
                reason=text,
                source=source,
                locked_by=actor.id,
                locked_at=now,
                lifted_by=None,
                lifted_at=None,
                lift_reason=None,
            )
            await self._repo.insert_lock(conn, record)
            cancelled = await self._changes.cancel_for_subject(tenant_id, subject_id, conn=conn)
            # Counted after the lock is written, in its transaction: the subject just locked is not counted.
            leaves = await self._admins(conn, tenant_id) == 0
            event = AuditEvent(
                tenant_id=tenant_id,
                event_type="subject.locked",
                outcome="success",
                actor=list(actor.chain),
                subject_id=actor.subject_id,
                target={"type": "subject", "id": subject_id},
                details={
                    "lock_id": record.lock_id,
                    "subject_id": subject_id,
                    "source": source,
                    "locked_by": actor.id,
                    "reason": text,
                    "cancel_running": cancel_running,
                    "changes_cancelled": cancelled,
                    "leaves_no_administrator": leaves,
                },
            )
            await self._audit.emit(conn, event)
        self._check.invalidate(tenant_id)
        if leaves:
            # Where it will be acted on: the platform's own trail, which the operator reads (03 §2.1: a
            # second transaction, after the tenant's has committed).
            await self._audit.emit_platform(event)
        counters.inc(LOCKS_COUNTER, source=source, action="locked", last_admin="true" if leaves else "false")
        workflows = 0
        if cancel_running:
            workflows = await self._canceller.cancel_for_subject(tenant_id, subject_id, "subject_locked")
        return LockResult(
            lock=record,
            created=True,
            leaves_no_administrator=leaves,
            changes_cancelled=cancelled,
            workflows_cancelled=workflows,
        )

    async def unlock(
        self, tenant_id: str, subject_id: str, reason: str, actor: AdminActor, *, operator: bool
    ) -> LockRecord:
        """Lift a subject's lock. Refused to the subject and to whoever set it (`lock.self`); `409` when the
        subject is not locked. `operator` records that the lock was lifted from outside the tenant."""
        text = _reason(reason)
        if subject_id in (actor.id, actor.subject_id):
            raise _self(subject_id)
        now = self._clock.now()
        async with self._store.session(tenant_id) as conn:
            await self._repo.lock_administration(conn, tenant_id)
            existing = await self._repo.active_lock(conn, tenant_id, subject_id, for_update=True)
            if existing is None:
                raise PlatformError(
                    "conflict.state", "This subject is not locked.", details={"reason": "not_locked"}
                )
            if existing.locked_by == actor.id:
                raise _self(subject_id)
            try:
                lifted = await self._repo.lift_lock(
                    conn, tenant_id, existing.lock_id, lifted_by=actor.id, now=now, reason=text
                )
            except IntegrityError:
                # The database's copy of the rule (03 §3): the locker is not the unlocker.
                raise _self(subject_id) from None
            assert lifted is not None  # the row is held `for update` and was active
            await self._audit.emit(
                conn,
                AuditEvent(
                    tenant_id=tenant_id,
                    event_type="subject.unlocked",
                    outcome="success",
                    actor=list(actor.chain),
                    subject_id=actor.subject_id,
                    target={"type": "subject", "id": subject_id},
                    details={
                        "lock_id": existing.lock_id,
                        "subject_id": subject_id,
                        "source": existing.source,
                        "locked_by": existing.locked_by,
                        "lifted_by": actor.id,
                        "reason": text,
                        "operator": operator,
                    },
                ),
            )
        self._check.invalidate(tenant_id)
        counters.inc(
            LOCKS_COUNTER, source="operator" if operator else "admin", action="unlocked", last_admin="false"
        )
        return lifted


# --- machine callers (04 §3.8, 02 §21.5) ---------------------------------------------------------------

PURPOSE_MIN, PURPOSE_MAX = 10, 200
# The identity provider's own clients (Keycloak's, in every realm): never a machine caller of a tenant.
IDENTITY_PROVIDER_CLIENTS: Final[frozenset[str]] = frozenset(
    {"account", "account-console", "admin-cli", "broker", "realm-management", "security-admin-console"}
)


class ServiceClientAdmin:
    """Registering a machine caller to its one tenant, changing its purpose, disabling it — an operator's act,
    because it creates a credential. A disabled client is refused as a locked subject (02 §21.4)."""

    def __init__(
        self,
        store: AdminStore,
        clock: Clock,
        audit: AuditEmitter,
        registry: ServiceClientRegistry,
        *,
        allowed_clients: Collection[str],
        reserved_clients: Collection[str] = IDENTITY_PROVIDER_CLIENTS,
    ) -> None:
        self._store = store
        self._repo = store.repo
        self._clock = clock
        self._audit = audit
        self._registry = registry
        self._allowed = frozenset(allowed_clients)
        self._reserved = frozenset(reserved_clients)

    async def put(
        self,
        tenant_id: str,
        client_id: str,
        *,
        purpose: str | None,
        status: Literal["active", "disabled"],
        actor: AdminActor,
        reason: str | None = None,
    ) -> tuple[ServiceClientRecord, bool]:
        """Register or change a client of `tenant_id`; returns the row and whether it was created.

        A client id that people sign in through (`AEP_AUTH_ALLOWED_CLIENTS`) is `422`: a client is one or the
        other, never both. One registered to another tenant is `409`: moving a client is deleting it and
        registering a new one.
        """
        if CLIENT_ID_PATTERN.fullmatch(client_id) is None:
            raise PlatformError("request.invalid", "Not a client id.", details={"reason": "client_id"})
        if client_id in self._reserved:
            raise PlatformError(
                "request.invalid",
                "This client id is the platform's own audience or one of the identity provider's clients.",
                details={"reason": "reserved_client"},
            )
        text = None if reason is None else _reason(reason)
        if client_id in self._allowed:
            raise PlatformError(
                "request.invalid",
                "This client is an application people sign in through; it cannot also be a machine.",
                details={"reason": "allowed_client"},
            )
        if purpose is not None:
            purpose = purpose.strip()
            if not PURPOSE_MIN <= len(purpose) <= PURPOSE_MAX:
                raise PlatformError(
                    "request.invalid",
                    f"A purpose is {PURPOSE_MIN} to {PURPOSE_MAX} characters.",
                    details={"reason": "purpose_length"},
                )
        now = self._clock.now()
        async with self._store.session(tenant_id) as conn:
            if not await self._repo.tenant_exists(conn, tenant_id):
                raise PlatformError("resource.not_found")
            before = await self._repo.service_client(conn, client_id)
            if before is not None and before.tenant_id != tenant_id:
                raise _other_tenant()
            if before is None and purpose is None:
                raise PlatformError(
                    "request.invalid", "A new client needs a purpose.", details={"reason": "purpose_length"}
                )
            row = await self._repo.put_service_client(
                conn,
                client_id=client_id,
                tenant_id=tenant_id,
                purpose=purpose,
                status=status,
                actor=actor.id,
                now=now,
            )
            if row is None:  # registered to another tenant between the read and the write
                raise _other_tenant()
            event = AuditEvent(
                tenant_id=tenant_id,
                event_type="service_client.changed",
                outcome="success",
                actor=list(actor.chain),
                subject_id=actor.subject_id,
                target={"type": "service_client", "id": client_id},
                details={
                    "client_id": client_id,
                    "tenant_id": tenant_id,
                    "status": row.status,
                    "previous_status": None if before is None else before.status,
                    "created": before is None,
                    "purpose_changed": before is not None
                    and purpose is not None
                    and purpose != before.purpose,
                    "changed_by": actor.id,
                    **({"reason": text} if text is not None else {}),
                },
            )
            await self._audit.emit(conn, event)
        self._registry.invalidate(client_id)
        await self._audit.emit_platform(event)
        return row, before is None


def _other_tenant() -> PlatformError:
    return PlatformError(
        "conflict.state",
        "This client is registered to another tenant; one client, one tenant.",
        details={"reason": "other_tenant"},
    )
