"""Role bindings: what a tenant's access administrators may change, and how (02 §21.2, 04 §4.7).

A change is a set of additions, removals, suppressions and restorations made against the version it was
computed from. `check_change` applies the five rules of 02 §21.2 in their order and returns every problem it
finds; **one problem refuses the whole change** — nothing of it is applied. The rules, in short:

1. `base_version` is the tenant's `bindings_version` (a concurrent change is a `409`, not an overwrite);
2. every principal is well formed, a `service:` principal names a client registered to this tenant and is
   given no platform permission outside `MACHINE_PERMISSIONS`, no `add` repeats a pair that exists, and each
   entry names a row it may act on (`add`/`remove`: the tenant's own rows; `suppress`/`restore`: the rows a
   pack or the platform wrote, which a tenant switches off but never deletes);
3. the ceiling: an added permission is declared by a pack enabled for the tenant, is that pack's domain
   wildcard, is a tenant-plane platform permission — or, in the operator tenant only, an operator permission;
4. no sensitive permission is added or restored for a principal the tenant calls broad;
5. afterwards someone can still administer access: an active binding grants `platform.access.admin`, and,
   once the platform has seen anyone for the tenant, a **person** on record — seen in 90 days, not locked —
   holds one of its principals. A binding on a group nobody is in is not an administrator; neither is a
   machine.

`check_change` is pure: the caller reads the state (`load_state`, `load_holders`) in the transaction that
will apply the change, under the tenant's administration lock, so what was checked is what is changed.
`apply_change` writes the rows, bumps `bindings_version` and the registry revision (so every permission
cache drops) and audits `tenant.role_bindings_changed`, in the caller's transaction.
"""

import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal

from pydantic import ConfigDict, Field, JsonValue, model_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.errors import PlatformError
from aep.common.ports import PermissionCatalogue
from aep.common.settings import Settings
from aep.common.types import Actor, ContractModel, TenantSettings, TrimmedComment
from aep.observability.audit import AuditEmitter, AuditEvent
from aep.policies.scopes import (
    OPERATOR_PERMISSIONS,
    PLATFORM_PERMISSIONS,
    effective_permissions,
    has_permission,
    is_operator,
    is_sensitive,
    machine_may_hold,
    reaches_platform,
)
from aep.storage.repositories.admin import AdminRepository, BindingRecord, BindingStatus, SubjectRow

ACCESS_ADMIN: Final = "platform.access.admin"
TENANTS_MANAGE: Final = "platform.tenants.manage"
MAX_PUBLIC_PROBLEMS: Final = 20
# Who counts as an administrator who remains (04 §3.7, §4.7), and whose access a change's preview counts.
ADMIN_WINDOW: Final = timedelta(days=90)
IMPACT_WINDOW: Final = timedelta(days=30)

# 02 §2. A permission: two to five dotted lower-case segments, or one to four ending in `.*`.
PERMISSION_PATTERN: Final = (
    r"^(?:[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*){1,4}|[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*){0,3}\.\*)$"
)
# A binding principal (02 §2): `role:<name>`, `group:<path within the organization>`, `service:<client id>`.
_ROLE = re.compile(r"role:[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
_GROUP = re.compile(r"group:(/[A-Za-z0-9_.-]+(?: [A-Za-z0-9_.-]+)*){1,10}")
_SERVICE = re.compile(r"service:[a-z0-9][a-z0-9_-]{1,62}")

ListName = Literal["add", "remove", "suppress", "restore"]
Reason = Literal[
    "stale",
    "principal",
    "machine",
    "exists",
    "row",
    "not_grantable",
    "broad_principal",
    "last_admin",
    "last_operator",
]
_LISTS: Final[tuple[ListName, ...]] = ("add", "remove", "suppress", "restore")


class BindingRef(ContractModel):
    principal: str = Field(min_length=1, max_length=300)
    permission: str = Field(min_length=1, max_length=200, pattern=PERMISSION_PATTERN)

    def pair(self) -> tuple[str, str]:
        return self.principal, self.permission


class BindingChange(ContractModel):
    """`POST /v1/admin/tenants/{tenant_id}/role-bindings` (02 §21.2)."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)  # no "3" for 3 (02 §5)

    base_version: int = Field(ge=0)
    add: list[BindingRef] = Field(default_factory=list, max_length=100)
    remove: list[BindingRef] = Field(default_factory=list, max_length=100)
    suppress: list[BindingRef] = Field(default_factory=list, max_length=100)
    restore: list[BindingRef] = Field(default_factory=list, max_length=100)
    comment: TrimmedComment = ""

    @model_validator(mode="after")
    def _each_pair_once(self) -> "BindingChange":
        pairs = [ref.pair() for _, ref in self.entries()]
        if not pairs:
            raise ValueError("a change names at least one binding")
        if len(set(pairs)) != len(pairs):
            raise ValueError("a binding may appear only once in a change")
        return self

    def entries(self) -> list[tuple[ListName, BindingRef]]:
        return [(name, ref) for name in _LISTS for ref in getattr(self, name)]

    def opening(self) -> list[BindingRef]:
        """What the change gives: the additions and the restorations."""
        return [*self.add, *self.restore]


@dataclass(frozen=True)
class Binding:
    """A row of `control.role_bindings`, as the rules see it."""

    principal: str
    permission: str
    source: str
    pack_id: str | None = None
    status: str = "active"

    @classmethod
    def of(cls, record: BindingRecord) -> "Binding":
        return cls(record.principal, record.permission, record.source, record.pack_id, record.status)


@dataclass(frozen=True)
class TenantState:
    """What the rules need to know about the tenant, read in the transaction that applies the change."""

    tenant_id: str
    bindings_version: int
    settings: TenantSettings
    enabled_packs: frozenset[str]


class Problem(ContractModel):
    """One reason a change is refused. `rule` is the row of 02 §21.2 that refuses it."""

    rule: int
    reason: str
    message: str
    entry: dict[str, str] | None = None
    code: Literal["conflict.state", "request.invalid", "resource.not_found"] = "request.invalid"


def refusal(problems: Sequence[Problem]) -> PlatformError:
    """The answer to a refused change: the first problem (in the order of the rules) decides the code and
    the reason; `problems` lists each problem's rule, reason and the entry it is about, in rule order, at
    most twenty — about the caller's own request, so the problem body carries them (02 §4.1)."""
    first = problems[0]
    public: list[JsonValue] = []
    for p in problems[:MAX_PUBLIC_PROBLEMS]:
        item: dict[str, JsonValue] = {"rule": p.rule, "reason": p.reason}
        if p.entry is not None:
            item["entry"] = dict(p.entry)
        public.append(item)
    return PlatformError(first.code, first.message, details={"reason": first.reason, "problems": public})


@dataclass(frozen=True)
class Holders:
    """The people on record — seen in the last 90 days, not locked — each as the set of binding principals
    their latest token gave them; and whether the platform has seen anyone at all for the tenant.

    `holders(principals)` is the number of those people who hold any of `principals` (02 §21.2).
    """

    people: tuple[frozenset[str], ...] = ()
    anyone_on_record: bool = False

    def __call__(self, principals: Collection[str]) -> int:
        wanted = frozenset(principals)
        return sum(1 for person in self.people if person & wanted)


def is_principal(value: str) -> bool:
    return any(p.fullmatch(value) for p in (_ROLE, _GROUP, _SERVICE))


TENANT_PLANE: Final[frozenset[str]] = frozenset(
    p for p, scope in PLATFORM_PERMISSIONS.items() if scope.plane == "tenant"
)


def grantable(tenant_id: str, catalogue: PermissionCatalogue, settings: Settings) -> frozenset[str]:
    """The ceiling (04 §4.7, 02 §21.2 rule 3): what a binding in this tenant may grant.

    The permissions declared by the packs enabled for the tenant and each such pack's domain wildcard —
    never one that reaches a platform permission, whatever a pack declares — the tenant-plane platform
    permissions (`data.clearance.restricted` among them), and, in the operator tenant only, the operator
    permissions. Not `platform.*`, not `platform.registry.*`, not another pack's permissions: they are not on
    the list at all.
    """
    from_packs = set(catalogue.declared_permissions(tenant_id))
    from_packs |= {f"{domain}.*" for domain in catalogue.domains(tenant_id)}
    allowed = {p for p in from_packs if not reaches_platform(p)} | TENANT_PLANE
    if is_operator(tenant_id, settings):
        allowed |= OPERATOR_PERMISSIONS
    return frozenset(allowed)


def _is_machine_forbidden(permission: str) -> bool:
    """A platform permission a `service:` principal may not be bound (02 §21.1)."""
    return not machine_may_hold(permission)


def _grants(binding: Binding, wanted: str, state: TenantState, settings: Settings) -> bool:
    """Whether a binding grants `wanted` now: active, its pack enabled when it is a pack's, and the
    permission still effective in this tenant — an operator wildcard grants nothing outside the operator
    tenant (02 §21.1)."""
    if binding.status != "active":
        return False
    if binding.source == "pack" and binding.pack_id not in state.enabled_packs:
        return False
    effective = effective_permissions([binding.permission], state.tenant_id, settings)
    return has_permission(effective, wanted)


def after_change(current: Iterable[Binding], change: BindingChange) -> list[Binding]:
    """The tenant's bindings as they would be after the change (entries that name no usable row are left
    out: rule 2 refuses them)."""
    rows = {(b.principal, b.permission): b for b in current}
    for ref in change.remove:
        row = rows.get(ref.pair())
        if row is not None and row.source == "tenant_admin":
            del rows[ref.pair()]
    for ref, status in [(r, "suppressed") for r in change.suppress] + [(r, "active") for r in change.restore]:
        row = rows.get(ref.pair())
        if row is not None and row.source != "tenant_admin":
            rows[ref.pair()] = Binding(row.principal, row.permission, row.source, row.pack_id, status)
    for ref in change.add:
        rows.setdefault(ref.pair(), Binding(ref.principal, ref.permission, "tenant_admin"))
    return list(rows.values())


def admin_principals(
    bindings: Iterable[Binding], state: TenantState, settings: Settings, permission: str = ACCESS_ADMIN
) -> frozenset[str]:
    """The principals of the active bindings that grant `permission` — by default `platform.access.admin` —
    in this tenant."""
    return frozenset(b.principal for b in bindings if _grants(b, permission, state, settings))


def _last_holder(
    permission: str,
    reason: Reason,
    message: str,
    current: list[Binding],
    after: list[Binding],
    tenant: TenantState,
    settings: Settings,
    holders: Callable[[frozenset[str]], int],
) -> Problem | None:
    """Rule 5 for one permission. Always: an active binding still grants it. And the people who hold it may
    not go from some to none: a change that leaves a tenant with nobody on record holding it is refused only
    when somebody held it before — a tenant that already has nobody (a new tenant, or one whose last
    administrator was locked) is not made worse by a change, and the operator cleaning it up is not
    blocked."""
    remaining = admin_principals(after, tenant, settings, permission)
    if not remaining:
        return Problem(rule=5, reason=reason, code="conflict.state", message=message)
    before = admin_principals(current, tenant, settings, permission)
    if holders(remaining) < 1 and before and holders(before) >= 1:
        return Problem(rule=5, reason=reason, code="conflict.state", message=message)
    return None


def _entry(name: ListName, ref: BindingRef) -> dict[str, str]:
    return {"list": name, "principal": ref.principal, "permission": ref.permission}


def _rule_two(
    current: Mapping[tuple[str, str], Binding], change: BindingChange, service_clients: Collection[str]
) -> list[Problem]:
    problems: list[Problem] = []
    for name, ref in change.entries():
        entry = _entry(name, ref)

        def problem(reason: str, message: str, entry: dict[str, str] = entry) -> None:
            problems.append(Problem(rule=2, reason=reason, message=message, entry=entry))

        if not is_principal(ref.principal):
            problem("principal", "A principal is role:<name>, group:<path> or service:<client id>.")
            continue
        if name in ("add", "restore") and ref.principal.startswith("service:"):
            client = ref.principal.removeprefix("service:")
            if client not in service_clients:
                problem("machine", "A service principal must name a client registered to this tenant.")
                continue
            if _is_machine_forbidden(ref.permission):
                problem("machine", "A machine may be bound no platform permission but the five of 02 §21.1.")
                continue
        row = current.get(ref.pair())
        if name == "add":
            if row is not None:
                problem("exists", "This binding exists; a suppressed one is restored, not added again.")
        elif name == "remove":
            if row is None or row.source != "tenant_admin":
                problem(
                    "row",
                    "Only a binding the tenant made can be removed; suppress a pack's or the platform's.",
                )
        elif row is None or row.source == "tenant_admin":
            problem("row", "Only a binding a pack or the platform made is suppressed or restored.")
        elif (name == "suppress") != (row.status == "active"):
            problem("row", f"This binding is already {row.status}.")
    return problems


def check_change(
    tenant: TenantState,
    current: Sequence[Binding],
    change: BindingChange,
    catalogue: PermissionCatalogue,
    settings: Settings,
    *,
    service_clients: Collection[str],
    holders: Callable[[Collection[str]], int],
) -> list[Problem]:
    """The rules of 02 §21.2 in their order. Every problem is returned; any one refuses the whole change.

    `holders(principals)` counts the people on record (seen in 90 days, not locked, `subject_type = user`)
    who hold any of `principals`. Rule 5 refuses a change that leaves no active binding of
    `platform.access.admin`, or that takes the people holding it from at least one to none; in the operator
    tenant the same for `platform.tenants.manage` (`last_operator`).
    """
    problems: list[Problem] = []
    tenant_id = tenant.tenant_id
    # 1. The version it was computed from.
    if change.base_version != tenant.bindings_version:
        problems.append(
            Problem(
                rule=1,
                reason="stale",
                code="conflict.state",
                message="The bindings changed since they were read; read them again.",
            )
        )
    # 2. Principals, machines, pairs and rows.
    rows = {(b.principal, b.permission): b for b in current}
    problems += _rule_two(rows, change, service_clients)
    # 3. The ceiling.
    allowed = grantable(tenant_id, catalogue, settings)
    for ref in change.add:
        if ref.permission not in allowed:
            problems.append(
                Problem(
                    rule=3,
                    reason="not_grantable",
                    message="This permission cannot be granted in this tenant.",
                    entry=_entry("add", ref),
                )
            )
    # 4. No sensitive permission for a broad principal.
    broad = set(tenant.settings.access.broad_principals)
    for name, ref in change.entries():
        if (
            name in ("add", "restore")
            and ref.principal in broad
            and is_sensitive(ref.permission, catalogue, tenant_id)
        ):
            problems.append(
                Problem(
                    rule=4,
                    reason="broad_principal",
                    message="A sensitive permission cannot be given to a principal the tenant calls broad.",
                    entry=_entry(name, ref),
                )
            )
    # 5. Someone can still administer access afterwards — counted as people, not as rows — and, in the
    # operator tenant, someone can still act as an operator.
    after = after_change(current, change)
    last = _last_holder(
        ACCESS_ADMIN,
        "last_admin",
        "After this change nobody could administer access in this tenant.",
        list(current),
        after,
        tenant,
        settings,
        holders,
    )
    if last is not None:
        problems.append(last)
    if is_operator(tenant_id, settings):
        last = _last_holder(
            TENANTS_MANAGE,
            "last_operator",
            "After this change nobody could act as an operator.",
            list(current),
            after,
            tenant,
            settings,
            holders,
        )
        if last is not None:
            problems.append(last)
    return problems


def is_held(change: BindingChange, catalogue: PermissionCatalogue, tenant_id: str) -> bool:
    """A change that gives a sensitive permission — an `add` or a `restore` — waits for a second person.
    A removal or a suppression never does: closing takes one person."""
    return any(is_sensitive(ref.permission, catalogue, tenant_id) for ref in change.opening())


def summarise(change: BindingChange, catalogue: PermissionCatalogue, tenant_id: str) -> dict[str, JsonValue]:
    """What a confirmer is shown: the four lists, each entry marked sensitive or not. Computed by the
    platform; the requester's own comment is not part of it (a confirmer must not confirm a sentence)."""

    def listed(refs: Sequence[BindingRef]) -> list[JsonValue]:
        return [
            {
                "principal": ref.principal,
                "permission": ref.permission,
                "sensitive": is_sensitive(ref.permission, catalogue, tenant_id),
            }
            for ref in refs
        ]

    return {
        "base_version": change.base_version,
        "add": listed(change.add),
        "remove": listed(change.remove),
        "suppress": listed(change.suppress),
        "restore": listed(change.restore),
    }


# ------------------------------------------------------------------------------------- reading the state


def subject_principals(subject: SubjectRow) -> frozenset[str]:
    """The binding principals a subject's latest token gave it, as the record holds them. (A machine's
    `service:<client id>` principal is not on its record; only its account's roles are.)"""
    return frozenset(
        [f"role:{role}" for role in subject.roles] + [f"group:{group}" for group in subject.groups]
    )


async def load_state(
    conn: AsyncConnection, tenant_id: str, repository: AdminRepository | None = None
) -> tuple[TenantState, list[Binding]]:
    repo = repository or AdminRepository()
    versions = await repo.tenant_versions(conn, tenant_id)
    if versions is None:
        raise PlatformError("resource.not_found")
    state = TenantState(
        tenant_id=tenant_id,
        bindings_version=versions.bindings_version,
        settings=TenantSettings.model_validate(versions.settings),
        enabled_packs=await repo.enabled_packs(conn, tenant_id),
    )
    return state, [Binding.of(record) for record in await repo.bindings(conn, tenant_id)]


def holders_from(subjects: Iterable[SubjectRow], *, now: datetime, anyone_on_record: bool) -> Holders:
    """The administrators who could remain, from the subject record: people — `subject_type = 'user'`, a
    machine never administers — seen in the last 90 days and not locked."""
    since = now - ADMIN_WINDOW
    people = tuple(
        subject_principals(subject)
        for subject in subjects
        if subject.subject_type == "user" and not subject.locked and subject.last_seen_at >= since
    )
    return Holders(people=people, anyone_on_record=anyone_on_record)


async def load_holders(
    conn: AsyncConnection, tenant_id: str, *, now: datetime, repository: AdminRepository | None = None
) -> Holders:
    repo = repository or AdminRepository()
    subjects = await repo.subjects_seen_since(conn, tenant_id, seen_since=now - ADMIN_WINDOW)
    return holders_from(subjects, now=now, anyone_on_record=await repo.any_subject(conn, tenant_id))


async def admin_holders(
    conn: AsyncConnection,
    tenant_id: str,
    bindings: Iterable[Binding],
    *,
    state: TenantState,
    settings: Settings,
    now: datetime,
    repository: AdminRepository | None = None,
) -> int:
    """People on record — `subject_type = 'user'` — seen in 90 days and not locked, holding a principal of
    an active binding of `platform.access.admin` among `bindings`."""
    holders = await load_holders(conn, tenant_id, now=now, repository=repository)
    return holders(admin_principals(bindings, state, settings))


async def count_admin_holders(
    conn: AsyncConnection,
    tenant_id: str,
    *,
    settings: Settings,
    now: datetime,
    repository: AdminRepository | None = None,
) -> int:
    """`admin_holders` over the tenant's bindings as they are in this transaction: what a lock reports."""
    state, current = await load_state(conn, tenant_id, repository)
    return await admin_holders(
        conn, tenant_id, current, state=state, settings=settings, now=now, repository=repository
    )


def _granted(
    principals: frozenset[str], bindings: Iterable[Binding], state: TenantState, settings: Settings
) -> list[str]:
    raw = [
        b.permission
        for b in bindings
        if b.principal in principals
        and b.status == "active"
        and (b.source != "pack" or b.pack_id in state.enabled_packs)
    ]
    return sorted(effective_permissions(raw, state.tenant_id, settings))


async def holds_by_record(
    conn: AsyncConnection,
    tenant_id: str,
    subject_id: str,
    permission: str,
    *,
    settings: Settings,
    repository: AdminRepository | None = None,
) -> bool:
    """Whether a subject, by its record (the roles and groups of its latest token), holds `permission` under
    the bindings in force now. No record, no permission: a leaver's request is not confirmed after they
    left."""
    repo = repository or AdminRepository()
    subject = await repo.subject(conn, tenant_id, subject_id)
    if subject is None:
        return False
    state, current = await load_state(conn, tenant_id, repo)
    return has_permission(_granted(subject_principals(subject), current, state, settings), permission)


async def impact(
    conn: AsyncConnection,
    tenant_id: str,
    change: BindingChange,
    *,
    settings: Settings,
    now: datetime,
    repository: AdminRepository | None = None,
) -> dict[str, JsonValue]:
    """For each permission the change touches, how many subjects seen in the last 30 days would gain it and
    how many would lose it (04 §4.7) — through any of their principals, wildcards included."""
    repo = repository or AdminRepository()
    state, current = await load_state(conn, tenant_id, repo)
    subjects = await repo.subjects_seen_since(conn, tenant_id, seen_since=now - IMPACT_WINDOW)
    after = after_change(current, change)
    touched = sorted({ref.permission for _, ref in change.entries()})
    gain = dict.fromkeys(touched, 0)
    lose = dict.fromkeys(touched, 0)
    for subject in subjects:
        principals = subject_principals(subject)
        before_set, after_set = (
            _granted(principals, current, state, settings),
            _granted(principals, after, state, settings),
        )
        for permission in touched:
            had, has = has_permission(before_set, permission), has_permission(after_set, permission)
            gain[permission] += int(has and not had)
            lose[permission] += int(had and not has)
    return {
        "window_days": IMPACT_WINDOW.days,
        "subjects_seen": len(subjects),
        "permissions": [{"permission": p, "gain": gain[p], "lose": lose[p]} for p in touched],
    }


# ---------------------------------------------------------------------------------------------- applying


@dataclass(frozen=True)
class ApplyActor:
    """Who applies a change: the person whose act makes it take effect (the requester, or the second person
    who confirmed a held change), the requester, and the held change it came from."""

    subject_id: str
    chain: tuple[Actor, ...]
    requested_by: str
    change_id: str | None = None


async def apply_change(
    conn: AsyncConnection,
    tenant_id: str,
    change: BindingChange,
    actor: ApplyActor,
    *,
    audit: AuditEmitter,
    now: datetime,
    repository: AdminRepository | None = None,
) -> dict[str, JsonValue]:
    """Write the change in the caller's transaction: the rows (`changed_by` is the requester), the tenant's
    `bindings_version` and the registry revision, and the audit event with the four lists. Returns the new
    version. The tenant's row is taken `for update`, and a version that moved is a `409`: a check made under
    an older version is not applied."""
    repo = repository or AdminRepository()
    versions = await repo.tenant_versions(conn, tenant_id, for_update=True)
    if versions is None:
        raise PlatformError("resource.not_found")
    if versions.bindings_version != change.base_version:
        raise PlatformError(
            "conflict.state", "The bindings changed since they were read.", details={"reason": "stale"}
        )
    author = actor.requested_by
    for ref in change.remove:
        if not await repo.delete_tenant_binding(conn, tenant_id, ref.principal, ref.permission):
            raise PlatformError("conflict.state", details={"reason": "stale"})
    switches: tuple[tuple[list[BindingRef], BindingStatus], ...] = (
        (change.suppress, "suppressed"),
        (change.restore, "active"),
    )
    for refs, status in switches:
        for ref in refs:
            if not await repo.set_binding_status(
                conn, tenant_id, ref.principal, ref.permission, status, author, now
            ):
                raise PlatformError("conflict.state", details={"reason": "stale"})
    for ref in change.add:
        await repo.insert_binding(conn, tenant_id, ref.principal, ref.permission, author, now)
    version = await repo.bump_bindings_version(conn, tenant_id, now)
    revision = await repo.bump_registry_revision(conn, now)

    def pairs(refs: Sequence[BindingRef]) -> list[JsonValue]:
        return [{"principal": r.principal, "permission": r.permission} for r in refs]

    details: dict[str, JsonValue] = {
        "source": "tenant_admin",
        "added": pairs(change.add),
        "removed": pairs(change.remove),
        "suppressed": pairs(change.suppress),
        "restored": pairs(change.restore),
        "base_version": change.base_version,
        "version": version,
        "registry_revision": revision,
        "requested_by": actor.requested_by,
    }
    if actor.change_id is not None:
        details |= {"change_id": actor.change_id, "confirmed_by": actor.subject_id}
    await audit.emit(
        conn,
        AuditEvent(
            tenant_id=tenant_id,
            event_type="tenant.role_bindings_changed",
            outcome="success",
            actor=list(actor.chain),
            subject_id=actor.subject_id,
            target={"type": "tenant", "id": tenant_id},
            details=details,
        ),
    )
    return {"version": version}
