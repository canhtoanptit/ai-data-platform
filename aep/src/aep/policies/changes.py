"""Changes that wait for a second person (02 §21.3, 04 §4.7): "two people to open, one to stop".

`ChangeService.submit(kind, change, ctx, tenant_id)` checks a change against the tenant's state as it is now
and either applies it at once (`Applied`) or — when it opens something and `AEP_ADMIN_TWO_PERSON` is on —
stores it `pending` in `control.admin_changes` with a summary the platform computed (`Held`). `decide` is the
second person's act, or the requester's withdrawal. Each kind of change is a `ChangeKind`: the permission a
confirmer must hold, how to summarise it, how to check it against current state, how to apply it.

Three rules live here, not in a route, because they must hold whatever checks the permission: a change is
never decided by its requester (`change.self`, compared by subject id — the database's check constraint is the
last line, not the first); it is cancelled only by its requester (`change.not_requester`); and a machine
administers nothing (`service.not_permitted`). Whether the decider may decide is the policy engine's
(`admin_change.decide` / `admin_change.cancel`, 02 §12.3), asked once the change is read — the requester is
the resource's owner and the permission its kind needs is the resource's permission — so the engine's own
`change.self` and `change.not_requester` are the second line behind the service's. A change the caller could
not decide is not shown to them at all (`404`), before anything is asked.

A decision runs in one transaction, under the tenant's administration lock (the one a lock takes, 02 §21.4)
and with the change's row taken `for update`, in the order of the contract:

1. the change is `pending` and not past `expires_at` — one past it is marked `expired` whoever looks, and the
   answer is `409`;
2. the decider is not its requester (or, for `cancel`, is its requester), and the engine allows it;
3. a recent sign-in (the route asks first; the service asks again);
4. on `approve`: the requester is still entitled — not locked, still holding by the subject record the
   permission they asked with — and the **stored** change, whose hash must still be its `payload_hash`, is
   checked again against **current** state; either failing makes it `superseded` (`409`); otherwise it is
   applied — exactly what was stored, never a body the confirmer sends;
5. the decision is audited (`admin.change_decided`) in the same transaction.

A held change expires `AEP_ADMIN_CHANGE_TTL_S` after it was asked for. Locking a subject cancels the
subject's own pending changes (`cancel_for_subject`, in the lock's transaction). `expire_due` marks a
tenant's overdue ones; the hourly job that calls it is WP-7.6's.
"""

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final, Literal

import structlog
from pydantic import JsonValue
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.clock import Clock, format_timestamp
from aep.common.errors import PlatformError
from aep.common.hashing import canonical_json, sha256_hex
from aep.common.ids import IdPrefix, new_id
from aep.common.ports import PermissionCatalogue
from aep.common.settings import Settings
from aep.common.types import Actor, ContractModel, RequestContext
from aep.observability.audit import AuditEmitter, AuditEvent
from aep.policies.bindings import (
    ApplyActor,
    BindingChange,
    Problem,
    apply_change,
    check_change,
    holds_by_record,
    impact,
    is_held,
    load_holders,
    load_state,
    refusal,
    summarise,
)
from aep.policies.models import PolicyResource
from aep.policies.resources import owned_resource, tenant_resource
from aep.policies.scopes import has_permission, is_operator, is_operator_permission
from aep.policies.service import PolicyService, denied
from aep.policies.settings_rules import changes as setting_changes
from aep.policies.settings_rules import (
    classify_patch,
    is_masked_webhook,
    mask_settings,
    masked_webhook,
    patched,
)
from aep.storage.repositories.admin import AdminStore, ChangeRecord, ChangeStatus
from aep.storage.session import is_tenant_id

_log = structlog.get_logger(__name__)

TENANTS_MANAGE: Final = "platform.tenants.manage"
TENANT_ADMIN: Final = "platform.tenant.admin"
ACCESS_ADMIN: Final = "platform.access.admin"
# The kinds that wait for an operator rather than a tenant (02 §21.3 `?scope=operator`).
OPERATOR_KINDS: Final = ("pack_enable", "tenant_purge")

ChangeKindName = Literal["role_bindings", "settings", "pack_enable", "tenant_purge"]
Decision = Literal["approve", "reject", "cancel"]
JsonObject = dict[str, JsonValue]


class AdminChange(ContractModel):
    """A change held for a second person (02 §21.3), as stored in `control.admin_changes`."""

    change_id: str
    tenant_id: str
    kind: ChangeKindName
    change: JsonObject  # the change as requested; never returned to anyone but its requester
    summary: JsonObject  # what a person confirming it is shown, computed by the platform
    payload_hash: str  # sha256 of the canonical change
    base_version: int
    status: ChangeStatus
    requested_by: str
    requested_at: datetime
    expires_at: datetime
    decided_by: str | None = None
    decided_at: datetime | None = None
    comment: str = ""


@dataclass(frozen=True)
class Check:
    """A change checked against the tenant's current state: what refuses it, whether it waits for a second
    person, and the version it was computed from."""

    problems: list[Problem]
    holds: bool
    base_version: int


def _nothing(_: str) -> None:
    return None


@dataclass(frozen=True)
class ChangeKind:
    """One kind of administrative change.

    `permission` is what a confirmer must hold in the tenant (an operator may always confirm);
    `requester_permission` what the requester needed, re-read from their subject record before a held change
    is applied (`permission` when None). `recheck` runs in the transaction that applies; `apply` writes in it
    and audits; `after_commit` drops this process's caches once the transaction committed.
    """

    permission: str
    summarise: Callable[[AsyncConnection, str, JsonObject], Awaitable[JsonObject]]
    recheck: Callable[[AsyncConnection, str, JsonObject], Awaitable[Check]]
    apply: Callable[[AsyncConnection, str, JsonObject, ApplyActor], Awaitable[JsonObject]]
    requester_permission: str | None = None
    after_commit: Callable[[str], None] = _nothing
    # A change of this kind that this says is the operator plane's (02 §21.2, D2): asked for and confirmed
    # only by operators, its requester re-checked for `platform.tenants.manage`, shown to nobody else.
    operator_only: Callable[[JsonObject], bool] | None = None
    # The stored change as it may be shown, and kept once the change is closed: a value only the tenant's
    # settings may hold (the webhook address) replaced by its masked form (02 §21.3).
    mask: Callable[[JsonObject], JsonObject] | None = None


@dataclass(frozen=True)
class Applied:
    result: JsonObject


@dataclass(frozen=True)
class Held:
    change_id: str
    expires_at: datetime
    summary: JsonObject


@dataclass(frozen=True)
class DryRun:
    would: Literal["apply", "hold"]
    summary: JsonObject


@dataclass(frozen=True)
class Caller:
    """Who asks or decides, as the service needs to know them."""

    subject_id: str
    subject_type: Literal["user", "service"]
    tenant_id: str
    username: str | None
    permissions: frozenset[str]
    auth_time: datetime | None
    chain: tuple[Actor, ...]
    operator: bool  # a person of the operator tenant holding `platform.tenants.manage`

    @classmethod
    def of(cls, ctx: RequestContext, settings: Settings) -> "Caller":
        principal = ctx.principal
        return cls(
            subject_id=principal.subject_id,
            subject_type=principal.subject_type,
            tenant_id=principal.tenant_id,
            username=principal.username,
            permissions=principal.permissions,
            auth_time=principal.auth_time,
            chain=tuple(ctx.actor_chain),
            # A machine is never an operator acting on another tenant (04 §3.8).
            operator=principal.subject_type == "user"
            and is_operator(principal.tenant_id, settings)
            and has_permission(principal.permissions, TENANTS_MANAGE),
        )

    def described(self) -> JsonObject:
        return {
            "subject_id": self.subject_id,
            "username": self.username,
            "tenant_id": self.tenant_id,
            "operator": self.operator,
        }


class ChangeView(ContractModel):
    """A held change as the list and the decision answer it (02 §21.3). `change` is the requester's alone."""

    change_id: str
    tenant_id: str
    kind: str
    status: str
    summary: JsonObject
    payload_hash: str
    base_version: int
    requested_by: str
    requested_at: str
    expires_at: str
    decided_by: str | None
    decided_at: str | None
    comment: str


class OwnChangeView(ChangeView):
    change: JsonObject


CatalogueSource = Callable[[], Awaitable[PermissionCatalogue]]


def payload_hash(change: Mapping[str, Any]) -> str:
    return sha256_hex(canonical_json(change))


def _json_object(value: Mapping[str, Any]) -> JsonObject:
    """A JSON object of plain values, as it will be stored and hashed."""
    loaded = json.loads(canonical_json(value))
    assert isinstance(loaded, dict)
    return loaded


def machine_refused() -> PlatformError:
    return PlatformError(
        "policy.denied", "A machine does not administer.", details={"reason": "service.not_permitted"}
    )


def _audit_value(key: str, value: JsonValue) -> JsonValue:
    """A setting's value as the audit trail may hold it. A webhook address can carry a credential in its
    path or query, so the trail keeps its scheme, host and a hash; every other value is kept as it is — a
    `secret_ref` is the name of a secret, never the secret (02 §16.2)."""
    if key == "notifications.webhook_url" and isinstance(value, str):
        return masked_webhook(value)
    return value


class ChangeService:
    def __init__(
        self,
        store: AdminStore,
        settings: Settings,
        clock: Clock,
        audit: AuditEmitter,
        *,
        policy: PolicyService,
        catalogue: CatalogueSource,
        on_bindings_changed: Callable[[str], None] = _nothing,
        on_settings_changed: Callable[[str], None] = _nothing,
        id_factory: Callable[[str], str] = new_id,
    ) -> None:
        self._store = store
        self._repo = store.repo
        self._settings = settings
        self._clock = clock
        self._audit = audit
        self._policy = policy
        self._catalogue = catalogue
        self._new_id = id_factory
        self._ttl = timedelta(seconds=settings.admin_change_ttl_s)
        self._kinds: dict[str, ChangeKind] = {}
        # The kinds `policies` owns. `pack_enable` is registered by the composition root, because applying it
        # is the installer's act and `policies` never imports `registry` (05 §1).
        self.register(
            "role_bindings",
            ChangeKind(
                permission=ACCESS_ADMIN,
                summarise=self._bindings_summary,
                recheck=self._bindings_check,
                apply=self._bindings_apply,
                after_commit=on_bindings_changed,
                operator_only=_names_an_operator_permission,
            ),
        )
        self.register(
            "settings",
            ChangeKind(
                permission=TENANT_ADMIN,
                summarise=self._settings_summary,
                recheck=self._settings_check,
                apply=self._settings_apply,
                after_commit=on_settings_changed,
                mask=_masked_settings_change,
            ),
        )

    # -------------------------------------------------------------------------------------- the kinds

    @property
    def kinds(self) -> frozenset[str]:
        return frozenset(self._kinds)

    def register(self, kind: str, spec: ChangeKind) -> None:
        if kind in self._kinds:
            raise ValueError(f"the kind {kind!r} is registered already")
        self._kinds[kind] = spec

    def _spec(self, kind: str) -> ChangeKind:
        spec = self._kinds.get(kind)
        if spec is None:
            raise PlatformError("conflict.state", details={"reason": "kind_not_available", "kind": kind})
        return spec

    # ------------------------------------------------------------------------------------- submitting

    async def submit(
        self,
        kind: str,
        change: Mapping[str, Any],
        ctx: RequestContext,
        tenant_id: str,
        *,
        dry_run: bool = False,
    ) -> Applied | Held | DryRun:
        """Check the change against current state; apply it at once, or hold it for a second person.

        With `dry_run` every check of the real call runs and nothing is written, held or audited: the answer
        says whether the change would apply or wait, with the summary a second person would see (02 §21.3).
        """
        caller = Caller.of(ctx, self._settings)
        if caller.subject_type == "service":
            raise machine_refused()
        spec = self._spec(kind)
        payload = _json_object(change)
        now = self._clock.now()
        held: Held | None = None
        result: JsonObject = {}
        async with self._store.session(tenant_id) as conn:
            await self._repo.lock_administration(conn, tenant_id)
            check = await spec.recheck(conn, tenant_id, payload)
            if check.problems:
                raise refusal(check.problems)
            if _operator_only(spec, payload) and not caller.operator:
                # Every `policy.denied` leaves a record (02 §12.5): the engine is asked first and its
                # `scope.operator_only` is stored; the service's own refusal stays as the second line.
                await self._policy.require(
                    "tenants.manage", tenant_resource(tenant_id), ctx, refused_as="scope.operator_only"
                )
                raise _operator_only_refusal()
            hold = check.holds and self._settings.admin_two_person
            if dry_run:
                return DryRun("hold" if hold else "apply", await spec.summarise(conn, tenant_id, payload))
            if hold:
                summary = {
                    **await spec.summarise(conn, tenant_id, payload),
                    "requested_by": caller.described(),
                }
                record = ChangeRecord(
                    change_id=self._new_id(IdPrefix.ADMIN_CHANGE),
                    tenant_id=tenant_id,
                    kind=kind,
                    change=payload,
                    summary=summary,
                    payload_hash=payload_hash(payload),
                    base_version=check.base_version,
                    status="pending",
                    requested_by=caller.subject_id,
                    requested_at=now,
                    expires_at=now + self._ttl,
                    decided_by=None,
                    decided_at=None,
                    comment="",
                )
                await self._repo.insert_change(conn, record)
                await self._audit.emit(conn, self._requested_event(record, caller))
                held = Held(record.change_id, record.expires_at, summary)
            else:
                actor = ApplyActor(caller.subject_id, caller.chain, caller.subject_id)
                result = await spec.apply(conn, tenant_id, payload, actor)
        if held is not None:
            return held
        spec.after_commit(tenant_id)
        return Applied(result)

    # --------------------------------------------------------------------------------------- deciding

    async def decide(
        self, change_id: str, decision: Decision, comment: str, ctx: RequestContext, tenant_id: str
    ) -> ChangeView:
        """The second person's approval or rejection, or the requester's withdrawal (02 §21.3)."""
        caller = Caller.of(ctx, self._settings)
        if caller.subject_type == "service":
            raise machine_refused()
        if decision != "cancel":
            self._require_recent_sign_in(caller)
        elsewhere = await self._requester_elsewhere(tenant_id, change_id) if decision == "approve" else None
        now = self._clock.now()
        failure: PlatformError | None = None
        spec: ChangeKind | None = None
        async with self._store.session(tenant_id) as conn:
            await self._repo.lock_administration(conn, tenant_id)
            record = await self._repo.get_change(conn, tenant_id, change_id, for_update=True)
            if record is None or not self._may_see(record, caller, tenant_id):
                raise PlatformError("resource.not_found")
            spec = self._kinds.get(record.kind)
            if record.status != "pending":
                raise PlatformError(
                    "conflict.state",
                    f"This change is {record.status}, no longer waiting.",
                    details={"reason": "not_pending", "status": record.status},
                )
            if now >= record.expires_at:
                record = await self._close(conn, record, "expired", now, comment, None, decision)
                failure = PlatformError(
                    "conflict.state",
                    "This change expired before it was decided.",
                    details={"reason": "expired"},
                )
            elif decision == "cancel":
                # The engine first, so that a refusal is on record (02 §12.5) — its `change.not_requester`
                # says what the service's own rule says; the service's rule is the second line, and what
                # the caller is told is the service's, as it was.
                asked = await self._policy.authorize("admin_change.cancel", self._resource(record, spec), ctx)
                if caller.subject_id != record.requested_by:
                    raise PlatformError(
                        "policy.denied",
                        "Only the person who asked for a change can withdraw it.",
                        details={"reason": "change.not_requester", "decision_id": asked.decision_id},
                    )
                if not asked.allow:
                    raise denied(asked)
                record = await self._close(conn, record, "cancelled", now, comment, caller, decision)
            else:
                own = caller.subject_id == record.requested_by
                if spec is None and not own:
                    raise PlatformError("conflict.state", details={"reason": "kind_not_available"})
                # The engine first (02 §12.5): its `change.self` is stored for a requester deciding their
                # own change, whatever else it finds; the caller is told `change.self`, as before.
                asked = await self._policy.authorize("admin_change.decide", self._resource(record, spec), ctx)
                if own:
                    raise PlatformError(
                        "policy.denied",
                        "A change is decided by someone other than the person who asked for it.",
                        details={"reason": "change.self", "decision_id": asked.decision_id},
                    )
                assert spec is not None  # refused above for anyone but the requester
                if not asked.allow:
                    # A change of the operator plane is an operator's to decide: anyone else is told so.
                    raise denied(
                        asked, "scope.operator_only" if _operator_only(spec, record.change) else None
                    )
                if decision == "reject":
                    record = await self._close(conn, record, "rejected", now, comment, caller, decision)
                else:
                    cause = await self._why_superseded(conn, record, spec, elsewhere)
                    if cause is not None:
                        record = await self._close(
                            conn, record, "superseded", now, comment, caller, decision, cause=cause
                        )
                        failure = PlatformError(
                            "conflict.state",
                            "The state this change was asked against has moved; ask again.",
                            details={"reason": "superseded", "cause": cause},
                        )
                    else:
                        actor = ApplyActor(
                            caller.subject_id, caller.chain, record.requested_by, record.change_id
                        )
                        await spec.apply(conn, tenant_id, record.change, actor)
                        record = await self._close(conn, record, "applied", now, comment, caller, decision)
        if failure is not None:
            raise failure
        if record.status == "applied" and spec is not None:
            spec.after_commit(tenant_id)
        return self.view(record, caller, now)

    async def _requester_elsewhere(self, tenant_id: str, change_id: str) -> tuple[bool, bool] | None:
        """For a change asked for from another tenant (an operator's): whether the requester is locked there,
        and whether their record there still gives them what they asked with. One transaction cannot hold two
        tenants, so this is read before the decision's own."""
        async with self._store.session(tenant_id) as conn:
            record = await self._repo.get_change(conn, tenant_id, change_id)
        if record is None:
            return None
        home = _requester_tenant(record)
        spec = self._kinds.get(record.kind)
        if home == tenant_id or spec is None or not is_tenant_id(home):
            return None
        async with self._store.session(home) as conn:
            locked = await self._repo.is_locked(conn, home, record.requested_by)
            holds = await holds_by_record(
                conn,
                home,
                record.requested_by,
                _requester_permission(spec, record.change),
                settings=self._settings,
                repository=self._repo,
            )
        return locked, holds

    async def _why_superseded(
        self,
        conn: AsyncConnection,
        record: ChangeRecord,
        spec: ChangeKind,
        elsewhere: tuple[bool, bool] | None,
    ) -> str | None:
        """Why the stored change may no longer be applied, or None. A leaver's request is not confirmed
        after they left; a change computed against a state that has moved is not applied to the new one."""
        tenant_id = record.tenant_id
        home = _requester_tenant(record)
        if home == tenant_id:
            if await self._repo.is_locked(conn, tenant_id, record.requested_by):
                return "requester_locked"
            wanted = _requester_permission(spec, record.change)
            if not await holds_by_record(
                conn, tenant_id, record.requested_by, wanted, settings=self._settings, repository=self._repo
            ):
                return "requester_not_entitled"
        else:
            if elsewhere is None:
                return "requester_unknown"
            locked, holds = elsewhere
            if locked:
                return "requester_locked"
            if not holds:
                return "requester_not_entitled"
        if payload_hash(record.change) != record.payload_hash:
            _log.error("admin.change_payload_mismatch", tenant_id=tenant_id, change_id=record.change_id)
            return "payload_mismatch"
        try:
            check = await spec.recheck(conn, tenant_id, record.change)
        except PlatformError as exc:
            reason = exc.details.get("reason")
            return reason if isinstance(reason, str) else exc.code
        return check.problems[0].reason if check.problems else None

    @staticmethod
    def _resource(record: ChangeRecord, spec: ChangeKind | None) -> PolicyResource:
        """The held change as policy sees it (02 §12.3): its requester as owner, and as permission what a
        confirmer must hold — `platform.tenants.manage` for a change of the operator plane."""
        permission = None
        if spec is not None:
            permission = TENANTS_MANAGE if _operator_only(spec, record.change) else spec.permission
        return owned_resource(
            "admin_change", record.change_id, record.tenant_id, record.requested_by, permission=permission
        )

    def _may_see(self, record: ChangeRecord, caller: Caller, tenant_id: str) -> bool:
        """A change is shown to its requester and to people who could decide it — nobody else (02 §21.3)."""
        if caller.subject_id == record.requested_by:
            return True
        spec = self._kinds.get(record.kind)
        if spec is None:
            return caller.operator
        return self._may_decide(caller, tenant_id, spec, record)

    def _may_decide(self, caller: Caller, tenant_id: str, spec: ChangeKind, record: ChangeRecord) -> bool:
        if caller.operator:
            return True
        if _operator_only(spec, record.change):
            return False
        return caller.tenant_id == tenant_id and has_permission(caller.permissions, spec.permission)

    def _require_recent_sign_in(self, caller: Caller) -> None:
        """The route asks for it first (with its challenge); this is the service's own copy of the rule."""
        if caller.auth_time is None:
            raise PlatformError("auth.step_up_required")
        age = (self._clock.now() - caller.auth_time).total_seconds()
        if age > self._settings.admin_max_auth_age_s or age < -self._settings.auth_leeway_seconds:
            raise PlatformError("auth.step_up_required")

    async def _close(
        self,
        conn: AsyncConnection,
        record: ChangeRecord,
        status: ChangeStatus,
        now: datetime,
        comment: str,
        caller: Caller | None,
        decision: str,
        *,
        cause: str | None = None,
        system: str = "system:expiry",
    ) -> ChangeRecord:
        decided_by = caller.subject_id if caller is not None else system
        if not await self._repo.decide_change(
            conn,
            record.tenant_id,
            record.change_id,
            status=status,
            decided_by=decided_by,
            decided_at=now,
            comment=comment,
        ):
            raise PlatformError("conflict.state", details={"reason": "not_pending"})
        change = record.change
        spec = self._kinds.get(record.kind)
        if spec is not None and spec.mask is not None and spec.mask(change) != change:
            # Closed in any way, a change keeps no value that only the tenant's settings may hold. The
            # `payload_hash` stays the hash of the change as it was asked for.
            change = spec.mask(change)
            await self._repo.set_change_payload(conn, record.tenant_id, record.change_id, change)
        closed = record.model_copy(
            update={
                "status": status,
                "decided_by": decided_by,
                "decided_at": now,
                "comment": comment,
                "change": change,
            }
        )
        await self._audit.emit(conn, self._decided_event(closed, caller, decision, cause))
        return closed

    # ----------------------------------------------------------------------------- the subject and time

    async def cancel_for_subject(
        self, tenant_id: str, subject_id: str, *, conn: AsyncConnection | None = None
    ) -> int:
        """Cancel the subject's own pending changes in the tenant (`cancelled`, decided by `system:lock`).

        Given `conn`, in that transaction — a lock's, which holds the tenant's administration lock already."""
        if conn is not None:
            return await self._cancel_all(conn, tenant_id, subject_id)
        async with self._store.session(tenant_id) as own:
            await self._repo.lock_administration(own, tenant_id)
            return await self._cancel_all(own, tenant_id, subject_id)

    async def _cancel_all(self, conn: AsyncConnection, tenant_id: str, subject_id: str) -> int:
        now = self._clock.now()
        rows = await self._repo.pending_changes_for_update(conn, tenant_id, requested_by=subject_id)
        for row in rows:
            await self._close(conn, row, "cancelled", now, "", None, "lock", system="system:lock")
        return len(rows)

    async def expire_due(self, tenant_id: str, now: datetime) -> int:
        """Mark the tenant's pending changes past `expires_at` as `expired`; how many there were."""
        async with self._store.session(tenant_id) as conn:
            await self._repo.lock_administration(conn, tenant_id)
            rows = await self._repo.pending_changes_for_update(conn, tenant_id, due_at=now)
            for row in rows:
                await self._close(conn, row, "expired", now, "", None, "expire")
        return len(rows)

    # ---------------------------------------------------------------------------------------- reading

    def view(self, record: ChangeRecord, caller: Caller | None, now: datetime) -> ChangeView:
        fields: dict[str, Any] = {
            "change_id": record.change_id,
            "tenant_id": record.tenant_id,
            "kind": record.kind,
            "status": effective_status(record, now),
            "summary": record.summary,
            "payload_hash": record.payload_hash,
            "base_version": record.base_version,
            "requested_by": record.requested_by,
            "requested_at": format_timestamp(record.requested_at),
            "expires_at": format_timestamp(record.expires_at),
            "decided_by": record.decided_by,
            "decided_at": None if record.decided_at is None else format_timestamp(record.decided_at),
            "comment": record.comment,
        }
        if caller is not None and caller.subject_id == record.requested_by:
            spec = self._kinds.get(record.kind)
            change = spec.mask(record.change) if spec is not None and spec.mask is not None else record.change
            return OwnChangeView(**fields, change=change)
        return ChangeView(**fields)

    async def list_changes(
        self, ctx: RequestContext, tenant_id: str, *, status: str | None = None, limit: int = 200
    ) -> Sequence[ChangeView]:
        """The tenant's changes the caller may see: their own and those they could decide."""
        caller = Caller.of(ctx, self._settings)
        if caller.subject_type == "service":
            raise machine_refused()
        now = self._clock.now()
        async with self._store.session(tenant_id) as conn:
            rows = await self._repo.list_changes(conn, tenant_id, limit=limit)
        return [
            self.view(row, caller, now)
            for row in rows
            if self._may_see(row, caller, tenant_id)
            and (status is None or effective_status(row, now) == status)
        ]

    async def get(self, ctx: RequestContext, tenant_id: str, change_id: str) -> ChangeView:
        caller = Caller.of(ctx, self._settings)
        if caller.subject_type == "service":
            raise machine_refused()
        async with self._store.session(tenant_id) as conn:
            record = await self._repo.get_change(conn, tenant_id, change_id)
        if record is None or not self._may_see(record, caller, tenant_id):
            raise PlatformError("resource.not_found")
        return self.view(record, caller, self._clock.now())

    async def operator_queue(self, ctx: RequestContext) -> Sequence[ChangeView]:
        """The pending changes of every tenant that wait for an operator (`?scope=operator`, 02 §21.3)."""
        caller = Caller.of(ctx, self._settings)
        if not caller.operator:
            raise PlatformError("policy.denied", details={"reason": "scope.operator_only"})
        now = self._clock.now()
        async with self._store.session() as conn:
            tenant_ids = await self._repo.tenant_ids(conn)
        found: list[ChangeView] = []
        for tenant_id in tenant_ids:
            async with self._store.session(tenant_id) as conn:
                rows = await self._repo.list_changes(conn, tenant_id, status="pending", kinds=OPERATOR_KINDS)
            found += [self.view(row, caller, now) for row in rows if effective_status(row, now) == "pending"]
        return found

    # ---------------------------------------------------------------------------------- audit events

    def _requested_event(self, record: ChangeRecord, caller: Caller) -> AuditEvent:
        return AuditEvent(
            tenant_id=record.tenant_id,
            event_type="admin.change_requested",
            outcome="success",
            actor=list(caller.chain),
            subject_id=caller.subject_id,
            target={"type": "admin_change", "id": record.change_id},
            details={
                "change_id": record.change_id,
                "kind": record.kind,
                "payload_hash": record.payload_hash,
                "base_version": record.base_version,
                "requested_by": record.requested_by,
                "expires_at": format_timestamp(record.expires_at),
            },
        )

    def _decided_event(
        self, record: ChangeRecord, caller: Caller | None, decision: str, cause: str | None
    ) -> AuditEvent:
        details: JsonObject = {
            "change_id": record.change_id,
            "kind": record.kind,
            "payload_hash": record.payload_hash,
            "decision": decision,
            "status": record.status,
            "requested_by": record.requested_by,
            "decided_by": record.decided_by,
        }
        if cause is not None:
            details["cause"] = cause
        return AuditEvent(
            tenant_id=record.tenant_id,
            event_type="admin.change_decided",
            outcome="success" if record.status in ("applied", "cancelled") else "denied",
            actor=list(caller.chain)
            if caller is not None
            else [Actor(type="platform", id=str(record.decided_by))],
            subject_id=None if caller is None else caller.subject_id,
            target={"type": "admin_change", "id": record.change_id},
            details=details,
        )

    # ------------------------------------------------------------------------------- role bindings kind

    async def _bindings_check(self, conn: AsyncConnection, tenant_id: str, payload: JsonObject) -> Check:
        change = BindingChange.model_validate(payload)
        catalogue = await self._catalogue()
        state, current = await load_state(conn, tenant_id, self._repo)
        problems = check_change(
            state,
            current,
            change,
            catalogue,
            self._settings,
            service_clients=await self._repo.service_client_ids(conn, tenant_id),
            holders=await load_holders(conn, tenant_id, now=self._clock.now(), repository=self._repo),
        )
        return Check(problems, is_held(change, catalogue, tenant_id), change.base_version)

    async def _bindings_summary(
        self, conn: AsyncConnection, tenant_id: str, payload: JsonObject
    ) -> JsonObject:
        change = BindingChange.model_validate(payload)
        catalogue = await self._catalogue()
        found = await impact(
            conn, tenant_id, change, settings=self._settings, now=self._clock.now(), repository=self._repo
        )
        return {**summarise(change, catalogue, tenant_id), "impact": found}

    async def _bindings_apply(
        self, conn: AsyncConnection, tenant_id: str, payload: JsonObject, actor: ApplyActor
    ) -> JsonObject:
        return await apply_change(
            conn,
            tenant_id,
            BindingChange.model_validate(payload),
            actor,
            audit=self._audit,
            now=self._clock.now(),
            repository=self._repo,
        )

    # ------------------------------------------------------------------------------------ settings kind
    # The stored change is `{"patch": <JSON merge patch>, "settings_version": <the If-Match it was made
    # against>}`.

    async def _settings_check(self, conn: AsyncConnection, tenant_id: str, payload: JsonObject) -> Check:
        expected = _int(payload.get("settings_version"))
        versions = await self._repo.tenant_versions(conn, tenant_id)
        if versions is None:
            return Check(
                [Problem(rule=0, reason="not_found", message="No such tenant.", code="resource.not_found")],
                False,
                expected,
            )
        if versions.settings_version != expected:
            stale = Problem(
                rule=0,
                reason="stale",
                code="conflict.state",
                message="The settings were changed since they were read; read them again.",
            )
            return Check([stale], False, expected)
        _, old, new = patched(versions.settings, _patch(payload))
        return Check([], classify_patch(old, new) == "security", expected)

    async def _settings_summary(
        self, conn: AsyncConnection, tenant_id: str, payload: JsonObject
    ) -> JsonObject:
        versions = await self._repo.tenant_versions(conn, tenant_id)
        assert versions is not None  # the check before this one found it
        _, old, new = patched(versions.settings, _patch(payload))
        return {
            "settings_version": versions.settings_version,
            "class": classify_patch(old, new),
            "changes": _masked_changes(setting_changes(old, new)),
        }

    async def _settings_apply(
        self, conn: AsyncConnection, tenant_id: str, payload: JsonObject, actor: ApplyActor
    ) -> JsonObject:
        expected = _int(payload.get("settings_version"))
        now = self._clock.now()
        versions = await self._repo.tenant_versions(conn, tenant_id, for_update=True)
        if versions is None:
            raise PlatformError("resource.not_found")
        merged, old, new = patched(versions.settings, _patch(payload))
        version = await self._repo.update_settings(
            conn, tenant_id, merged, expected_version=expected, now=now
        )
        if version is None:
            raise PlatformError(
                "conflict.state",
                "The settings were changed since they were read.",
                details={"reason": "stale"},
            )
        details: JsonObject = {
            "changes": _masked_changes(setting_changes(old, new)),
            "class": classify_patch(old, new),
            "settings_version": version,
            "requested_by": actor.requested_by,
        }
        if actor.change_id is not None:
            details |= {"change_id": actor.change_id, "confirmed_by": actor.subject_id}
        await self._audit.emit(
            conn,
            AuditEvent(
                tenant_id=tenant_id,
                event_type="tenant.settings_changed",
                outcome="success",
                actor=list(actor.chain),
                subject_id=actor.subject_id,
                target={"type": "tenant", "id": tenant_id},
                details=details,
            ),
        )
        return {"settings_version": version, "settings": mask_settings(new.model_dump(mode="json"))}


def effective_status(record: ChangeRecord, now: datetime) -> str:
    """A pending change past `expires_at` is expired whoever looks at it."""
    return "expired" if record.status == "pending" and now >= record.expires_at else record.status


def _requester_tenant(record: ChangeRecord) -> str:
    described = record.summary.get("requested_by")
    if isinstance(described, dict):
        home = described.get("tenant_id")
        if isinstance(home, str):
            return home
    return record.tenant_id


def _int(value: JsonValue) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PlatformError("request.invalid", details={"reason": "version"})
    return value


def _patch(payload: JsonObject) -> dict[str, JsonValue]:
    patch = payload.get("patch")
    if not isinstance(patch, dict):
        raise PlatformError(
            "request.invalid", "A settings change is a JSON object.", details={"reason": "patch"}
        )
    return patch


def _operator_only(spec: ChangeKind, change: JsonObject) -> bool:
    return spec.operator_only is not None and spec.operator_only(change)


def _requester_permission(spec: ChangeKind, change: JsonObject) -> str:
    """What the requester must still hold, by their subject record, when the change is confirmed."""
    if _operator_only(spec, change):
        return TENANTS_MANAGE
    return spec.requester_permission or spec.permission


def _operator_only_refusal() -> PlatformError:
    return PlatformError(
        "policy.denied",
        "A change of an operator permission is asked for and confirmed by operators only.",
        details={"reason": "scope.operator_only"},
    )


def _names_an_operator_permission(change: JsonObject) -> bool:
    """A binding change any entry of which — added, removed, suppressed or restored — names an operator
    permission or a wildcard that could match one (D2, 04 §4.7)."""
    parsed = BindingChange.model_validate(change)
    return any(is_operator_permission(ref.permission) for _, ref in parsed.entries())


def _masked_changes(changes: Sequence[JsonValue]) -> list[JsonValue]:
    return [
        {
            "key": c["key"],
            "old": _audit_value(str(c["key"]), c["old"]),
            "new": _audit_value(str(c["key"]), c["new"]),
        }
        for c in changes
        if isinstance(c, dict)
    ]


def _masked_settings_change(change: JsonObject) -> JsonObject:
    """The stored settings change with a webhook address in its patch replaced by the masked form."""
    patch = change.get("patch")
    if not isinstance(patch, dict):
        return change
    notifications = patch.get("notifications")
    if not isinstance(notifications, dict):
        return change
    url = notifications.get("webhook_url")
    if not isinstance(url, str) or is_masked_webhook(url):
        return change
    masked: JsonObject = {**notifications, "webhook_url": masked_webhook(url)}
    return {**change, "patch": {**patch, "notifications": masked}}
