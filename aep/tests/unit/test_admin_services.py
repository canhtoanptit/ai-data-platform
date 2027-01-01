"""The administration services without a database: held changes, locks and machine callers (WP-1.5).

`ChangeService`, `LockService` and `ServiceClientAdmin` over `MemoryAdminStore`, which keeps the tables in
memory and enforces the database's own checks on who decides and who unlocks. The HTTP and the real
transactions, and the races between them, are `tests/integration/test_administration.py`; here each branch
of each decision is driven directly.
"""

from collections.abc import Iterable
from datetime import timedelta
from typing import Any

import pytest

from aep.auth.locks import AdminActor, LockCheck, LockService, ServiceClientAdmin
from aep.common.errors import PlatformError
from aep.common.ports import NoDurableWorkflows
from aep.common.settings import Settings
from aep.common.types import Actor, RequestContext
from aep.observability import counters
from aep.policies.bindings import count_admin_holders
from aep.policies.changes import (
    Applied,
    ChangeKind,
    ChangeService,
    Check,
    DryRun,
    Held,
    OwnChangeView,
    effective_status,
)
from aep.storage.repositories.admin import ChangeRecord, LockRecord
from tests.support.admin_store import CheckViolation, MemoryAdminStore, RecordingAudit
from tests.support.context import make_ctx
from tests.support.determinism import FixedClock, SequentialIds
from tests.support.policy import GrantedPermissions, static_policy
from tests.support.registry import registry_with
from tests.support.tokens import TokenFactory

pytestmark = pytest.mark.unit

ALICE = "094a665b-68f5-4654-aec7-d3cffbb77d5e"
CAROL = "0089c6dd-b740-47d8-85c9-78336aa12bf6"
FRANK = "f1597e5c-c098-4fc8-a181-e97e8d585e14"
DAVE = "4fe5fbf5-06b4-434c-b481-9db1ee1cb403"
GRACE = "656e97a8-c7bf-4a39-9564-09c94761b932"
SECOND = "7a0c5e2e-4f6b-4c1d-9a51-1f1d2b3c4d5e"
ADMIN = frozenset({"platform.access.admin", "platform.subjects.lock", "platform.tenant.admin"})
OPERATOR = ADMIN | {"platform.tenants.manage"}
PLAIN = {"principal": "role:hr_staff", "permission": "platform.insights.read"}
SENSITIVE = {"principal": "role:hr_staff", "permission": "platform.audit.read"}
REASON = "left the company on Friday"
CATALOGUE = registry_with(
    "valid_minimal", "valid_action", enabled={"globex": ["valid_minimal"], "acme": ["valid_minimal"]}
).catalogue


class Loader:
    def __init__(self, store: MemoryAdminStore) -> None:
        self.repo = store.repo

    async def active_subjects(self, tenant_id: str) -> frozenset[str]:
        return frozenset(
            lock.subject_id
            for lock in self.repo.locks
            if lock.tenant_id == tenant_id and lock.lifted_at is None
        )


class Clients:
    def __init__(self) -> None:
        self.invalidated: list[str | None] = []

    def invalidate(self, client_id: str | None = None) -> None:
        self.invalidated.append(client_id)


class World:
    """Two tenants as the seed leaves them: `globex` with one access administrator, `acme` with two."""

    def __init__(self, settings: Settings, *, two_person: bool = True) -> None:
        self.clock = FixedClock()
        self.tokens = TokenFactory(self.clock)
        self.store = MemoryAdminStore()
        self.repo = self.store.repo
        self.audit = RecordingAudit()
        self.settings = settings.model_copy(update={"admin_two_person": two_person})
        self.dropped: list[str] = []

        async def catalogue() -> Any:
            return CATALOGUE

        # The engine decides who may decide a change (WP-3.1): the static baseline, on the permissions each
        # context below is given — granted to its subject in its tenant.
        self.permissions = GrantedPermissions()
        self.policy, _, self.decisions = static_policy(self.settings, self.clock, self.permissions)
        self.changes = ChangeService(
            self.store,
            self.settings,
            self.clock,
            self.audit,
            policy=self.policy,
            catalogue=catalogue,
            on_bindings_changed=self.dropped.append,
            on_settings_changed=self.dropped.append,
            id_factory=SequentialIds(),
        )
        self.check = LockCheck(Loader(self.store), self.clock, cache_seconds=30)

        async def admins(conn: Any, tenant_id: str) -> int:
            return await count_admin_holders(
                conn, tenant_id, settings=self.settings, now=self.clock.now(), repository=self.repo
            )

        self.locks = LockService(
            self.store,
            self.clock,
            self.audit,
            self.check,
            changes=self.changes,
            admins=admins,
            canceller=NoDurableWorkflows(),
            id_factory=SequentialIds(),
        )
        self.clients = Clients()
        self.service_clients = ServiceClientAdmin(
            self.store,
            self.clock,
            self.audit,
            self.clients,  # type: ignore[arg-type]
            allowed_clients=["aep-portal"],
        )
        now = self.clock.now()
        for tenant in ("globex", "acme"):
            self.repo.tenant(tenant, bindings_version=3)
            self.repo.packs[tenant] = {"valid_minimal"}
            self.repo.bind(tenant, "role:access_admin", "platform.access.admin")
            self.repo.bind(tenant, "role:access_admin", "platform.subjects.lock")
            self.repo.bind(tenant, "role:tenant_admin", "platform.tenant.admin")
            self.repo.bind(tenant, "role:employee", "weather.read", source="pack", pack_id="valid_minimal")
        admin_roles = ("employee", "tenant_admin", "access_admin")
        self.repo.see("globex", GRACE, *admin_roles, at=now)
        self.repo.see("globex", DAVE, "employee", at=now)
        self.repo.bind("acme", "role:platform_admin", "platform.tenants.manage")  # the operator tenant's
        self.repo.see("acme", CAROL, *admin_roles, "platform_admin", at=now)
        self.repo.see("acme", FRANK, *admin_roles, at=now)
        self.repo.see("acme", ALICE, "employee", at=now)

    def ctx(self, user: str, permissions: Iterable[str] = (), **overrides: Any) -> RequestContext:
        """A person signed in just now on this world's clock, holding `permissions` in their tenant."""
        context = make_ctx(user, factory=self.tokens, **overrides)
        principal = context.principal.model_copy(update={"permissions": frozenset(permissions)})
        self.permissions.grant(principal.tenant_id, principal.principals()[0], principal.permissions)
        return context.model_copy(update={"principal": principal})

    def machine(self, user: str = "dave") -> RequestContext:
        context = self.ctx(user, ADMIN)
        return context.model_copy(
            update={"principal": context.principal.model_copy(update={"subject_type": "service"})}
        )

    def grace(self) -> RequestContext:
        return self.ctx("grace", ADMIN)

    def second(self) -> RequestContext:
        """A second access administrator of globex."""
        return self.ctx("grace", ADMIN, sub=SECOND, preferred_username="second-admin")

    def carol(self) -> RequestContext:
        return self.ctx("carol", OPERATOR)

    async def grant(
        self, ctx: RequestContext, *entries: dict[str, str], tenant: str = "globex", **kw: Any
    ) -> Any:
        version = self.repo.tenants[tenant].bindings_version
        return await self.changes.submit(
            "role_bindings", {"base_version": version, "add": list(entries)}, ctx, tenant, **kw
        )

    async def held(self, ctx: RequestContext | None = None, entry: dict[str, str] = SENSITIVE) -> str:
        result = await self.grant(ctx or self.grace(), entry)
        assert isinstance(result, Held), result
        return result.change_id

    def binding(self, tenant: str, entry: dict[str, str]) -> Any:
        return self.repo.bindings_.get((tenant, entry["principal"], entry["permission"]))


def person(subject_id: str) -> AdminActor:
    return AdminActor(subject_id, (Actor(type="user", id=subject_id),), subject_id)


def refused(error: pytest.ExceptionInfo[PlatformError]) -> tuple[str, Any]:
    return error.value.code, error.value.details.get("reason")


@pytest.fixture
def world(settings: Settings) -> World:
    return World(settings)


# --- submitting ---------------------------------------------------------------------------------------------


async def test_a_plain_grant_applies_under_the_tenants_lock(world: World) -> None:
    result = await world.grant(world.grace(), PLAIN)
    assert isinstance(result, Applied) and result.result == {"version": 4}
    assert world.binding("globex", PLAIN).source == "tenant_admin"
    assert world.repo.revision == 1 and world.dropped == ["globex"]
    assert world.repo.administration_locks == ["globex"]
    [event] = world.audit.of("tenant.role_bindings_changed")
    assert event.details["added"] == [PLAIN] and "change_id" not in event.details


async def test_a_sensitive_grant_is_held_with_who_asked(world: World) -> None:
    change_id = await world.held()
    record = world.repo.changes[change_id]
    assert record.status == "pending" and record.requested_by == GRACE and record.base_version == 3
    assert record.expires_at == world.clock.now() + timedelta(seconds=world.settings.admin_change_ttl_s)
    assert record.summary["requested_by"] == {
        "subject_id": GRACE,
        "username": "grace",
        "tenant_id": "globex",
        "operator": False,
    }
    assert world.binding("globex", SENSITIVE) is None and world.dropped == []
    [event] = world.audit.of("admin.change_requested")
    assert event.details["payload_hash"] == record.payload_hash and event.subject_id == GRACE


async def test_dry_run_writes_holds_and_audits_nothing(world: World) -> None:
    would_hold = await world.grant(world.grace(), SENSITIVE, dry_run=True)
    would_apply = await world.grant(world.grace(), PLAIN, dry_run=True)
    assert isinstance(would_hold, DryRun) and would_hold.would == "hold"
    assert isinstance(would_apply, DryRun) and would_apply.would == "apply"
    assert would_hold.summary["add"] == [{**SENSITIVE, "sensitive": True}]
    assert world.repo.changes == {} and world.audit.events == [] and world.binding("globex", PLAIN) is None


async def test_one_problem_refuses_the_change_and_nothing_is_written(world: World) -> None:
    with pytest.raises(PlatformError) as error:
        await world.grant(world.grace(), PLAIN, {"principal": "role:hr_staff", "permission": "platform.*"})
    assert refused(error) == ("request.invalid", "not_grantable")
    assert world.repo.changes == {} and world.audit.events == [] and world.binding("globex", PLAIN) is None


async def test_a_machine_does_not_administer(world: World) -> None:
    machine = world.machine()
    change_id = await world.held()
    for call in (
        world.grant(machine, PLAIN),
        world.changes.decide(change_id, "approve", "", machine, "globex"),
        world.changes.list_changes(machine, "globex"),
        world.changes.get(machine, "globex", change_id),
    ):
        with pytest.raises(PlatformError) as error:
            await call
        assert refused(error) == ("policy.denied", "service.not_permitted")


async def test_a_kind_is_registered_once_and_an_unknown_one_is_refused(world: World) -> None:
    assert world.changes.kinds == {"role_bindings", "settings"}
    with pytest.raises(ValueError, match="registered already"):
        world.changes.register("settings", world.changes._kinds["settings"])
    with pytest.raises(PlatformError) as error:
        await world.changes.submit("tenant_purge", {}, world.grace(), "globex")
    assert refused(error) == ("conflict.state", "kind_not_available")


async def test_without_a_second_person_nothing_is_held(settings: Settings) -> None:
    world = World(settings, two_person=False)
    result = await world.grant(world.grace(), SENSITIVE)
    assert isinstance(result, Applied) and world.binding("globex", SENSITIVE) is not None
    assert world.repo.changes == {}


# --- deciding -----------------------------------------------------------------------------------------------


async def test_the_requester_cannot_confirm_and_another_can(world: World) -> None:
    change_id = await world.held()
    with pytest.raises(PlatformError) as error:
        await world.changes.decide(change_id, "approve", "", world.grace(), "globex")
    assert refused(error) == ("policy.denied", "change.self")
    view = await world.changes.decide(change_id, "approve", "looks right", world.second(), "globex")
    assert view.status == "applied" and view.decided_by == SECOND and view.comment == "looks right"
    assert not isinstance(view, OwnChangeView)
    assert world.binding("globex", SENSITIVE).changed_by == GRACE  # the row records who asked
    [applied] = world.audit.of("tenant.role_bindings_changed")
    assert applied.details["change_id"] == change_id and applied.details["confirmed_by"] == SECOND
    [decided] = world.audit.of("admin.change_decided")
    assert decided.outcome == "success" and decided.details["decision"] == "approve"
    assert world.dropped == ["globex"]


async def test_the_database_check_backs_the_requester_rule(world: World) -> None:
    change_id = await world.held()
    with pytest.raises(CheckViolation):
        await world.repo.decide_change(
            None,
            "globex",
            change_id,
            status="applied",
            decided_by=GRACE,
            decided_at=world.clock.now(),
            comment="",
        )


async def test_only_the_requester_withdraws(world: World) -> None:
    change_id = await world.held()
    with pytest.raises(PlatformError) as error:
        await world.changes.decide(change_id, "cancel", "", world.second(), "globex")
    assert refused(error) == ("policy.denied", "change.not_requester")
    view = await world.changes.decide(change_id, "cancel", "", world.grace(), "globex")
    assert view.status == "cancelled" and isinstance(view, OwnChangeView)
    with pytest.raises(PlatformError) as again:
        await world.changes.decide(change_id, "approve", "", world.second(), "globex")
    assert refused(again) == ("conflict.state", "not_pending")


async def test_a_rejection_is_recorded_as_denied(world: World) -> None:
    change_id = await world.held()
    view = await world.changes.decide(change_id, "reject", "not this quarter", world.second(), "globex")
    assert view.status == "rejected" and world.binding("globex", SENSITIVE) is None
    [decided] = world.audit.of("admin.change_decided")
    assert decided.outcome == "denied"


async def test_a_change_others_cannot_decide_is_not_there_for_them(world: World) -> None:
    change_id = await world.held()
    for ctx, tenant in ((world.ctx("dave"), "globex"), (world.ctx("frank", ADMIN), "globex")):
        with pytest.raises(PlatformError) as error:
            await world.changes.decide(change_id, "approve", "", ctx, tenant)
        assert error.value.code == "resource.not_found"
    with pytest.raises(PlatformError) as error:
        await world.changes.decide("chg_01ARZ3NDEKTSV4RRFFQ69G5FAV", "approve", "", world.second(), "globex")
    assert error.value.code == "resource.not_found"


async def test_a_confirmation_needs_a_recent_sign_in_and_a_withdrawal_does_not(world: World) -> None:
    change_id = await world.held()
    world.clock.advance(seconds=world.settings.admin_max_auth_age_s + 1)
    stale = make_ctx("grace", sub=SECOND, factory=TokenFactory(FixedClock()))
    stale = stale.model_copy(update={"principal": stale.principal.model_copy(update={"permissions": ADMIN})})
    with pytest.raises(PlatformError) as error:
        await world.changes.decide(change_id, "approve", "", stale, "globex")
    assert error.value.code == "auth.step_up_required"
    unknown = stale.model_copy(update={"principal": stale.principal.model_copy(update={"auth_time": None})})
    with pytest.raises(PlatformError):
        await world.changes.decide(change_id, "reject", "", unknown, "globex")
    old_grace = make_ctx("grace", factory=TokenFactory(FixedClock()))
    assert (await world.changes.decide(change_id, "cancel", "", old_grace, "globex")).status == "cancelled"


async def test_a_change_past_its_expiry_is_marked_expired_when_decided(world: World) -> None:
    change_id = await world.held()
    world.clock.advance(seconds=world.settings.admin_change_ttl_s)
    listed = await world.changes.list_changes(world.grace(), "globex")
    assert [v.status for v in listed] == ["expired"]
    assert world.repo.changes[change_id].status == "pending"
    with pytest.raises(PlatformError) as error:
        await world.changes.decide(change_id, "approve", "", world.second(), "globex")
    assert refused(error) == ("conflict.state", "expired")
    assert world.repo.changes[change_id].status == "expired"
    assert world.repo.changes[change_id].decided_by == "system:expiry"
    assert world.binding("globex", SENSITIVE) is None


async def test_the_expiry_job_marks_each_due_change_once(world: World) -> None:
    first = await world.held()
    await world.grant(world.grace(), PLAIN)  # applied: nothing to expire
    world.clock.advance(hours=1)
    second = await world.held(entry={"principal": "role:hr_staff", "permission": "platform.guards.review"})
    world.clock.advance(seconds=world.settings.admin_change_ttl_s - 1800)
    assert await world.changes.expire_due("globex", world.clock.now()) == 1
    assert (world.repo.changes[first].status, world.repo.changes[second].status) == ("expired", "pending")
    assert await world.changes.expire_due("globex", world.clock.now()) == 0
    world.clock.advance(hours=1)
    assert await world.changes.expire_due("globex", world.clock.now()) == 1
    assert [e.details["decision"] for e in world.audit.of("admin.change_decided")] == ["expire", "expire"]


@pytest.mark.parametrize("cause", ["stale", "requester_locked", "requester_not_entitled", "payload_mismatch"])
async def test_a_change_is_superseded_rather_than_applied_to_a_moved_state(world: World, cause: str) -> None:
    change_id = await world.held()
    if cause == "stale":
        await world.grant(world.grace(), PLAIN)
    elif cause == "requester_locked":
        world.repo.locks.append(
            LockRecord(
                lock_id="lck_01ARZ3NDEKTSV4RRFFQ69G5FAV", tenant_id="globex", subject_id=GRACE, reason=REASON,
                source="admin", locked_by=DAVE, locked_at=world.clock.now(), lifted_by=None, lifted_at=None,
                lift_reason=None,
            )
        )  # fmt: skip
    elif cause == "requester_not_entitled":
        world.repo.see("globex", GRACE, "employee", at=world.clock.now())
    else:
        record = world.repo.changes[change_id]
        tampered = {
            **record.change,
            "add": [{"principal": "role:employee", "permission": "platform.audit.read"}],
        }
        world.repo.changes[change_id] = record.model_copy(update={"change": tampered})
    with pytest.raises(PlatformError) as error:
        await world.changes.decide(change_id, "approve", "", world.second(), "globex")
    assert refused(error) == ("conflict.state", "superseded") and error.value.details["cause"] == cause
    assert world.repo.changes[change_id].status == "superseded"
    assert world.binding("globex", SENSITIVE) is None
    [decided] = world.audit.of("admin.change_decided")
    assert decided.details["cause"] == cause and decided.outcome == "denied"


async def test_an_operators_request_is_rechecked_in_the_operators_own_tenant(world: World) -> None:
    patch = {"guards": {"trusted_sources": ["src.partner"]}}
    first = await world.changes.submit(
        "settings", {"patch": patch, "settings_version": 1}, world.carol(), "globex"
    )
    assert isinstance(first, Held) and first.summary["requested_by"]["tenant_id"] == "acme"
    view = await world.changes.decide(first.change_id, "approve", "", world.grace(), "globex")
    assert view.status == "applied"
    # Locked at home after asking: superseded, though nothing about her in globex changed.
    patch = {"guards": {"trusted_sources": ["src.partner", "src.other"]}}
    second = await world.changes.submit(
        "settings", {"patch": patch, "settings_version": 2}, world.carol(), "globex"
    )
    assert isinstance(second, Held)
    await world.locks.lock("acme", CAROL, REASON, "admin", person(FRANK), cancel_running=False)
    with pytest.raises(PlatformError) as error:
        await world.changes.decide(second.change_id, "approve", "", world.grace(), "globex")
    assert error.value.details["cause"] == "requester_locked"
    # No longer holding the permission at home.
    world.repo.locks.clear()
    third = await world.changes.submit(
        "settings", {"patch": patch, "settings_version": 2}, world.carol(), "globex"
    )
    assert isinstance(third, Held)
    world.repo.see("acme", CAROL, "employee", at=world.clock.now())
    with pytest.raises(PlatformError) as error:
        await world.changes.decide(third.change_id, "approve", "", world.grace(), "globex")
    assert error.value.details["cause"] == "requester_not_entitled"
    # A requester whose home cannot be read is not confirmed.
    fourth = await world.changes.submit(
        "settings", {"patch": patch, "settings_version": 2}, world.carol(), "globex"
    )
    assert isinstance(fourth, Held)
    record = world.repo.changes[fourth.change_id]
    summary = {
        **record.summary,
        "requested_by": {**record.summary["requested_by"], "tenant_id": "Not A Tenant"},
    }
    world.repo.changes[fourth.change_id] = record.model_copy(update={"summary": summary})
    with pytest.raises(PlatformError) as error:
        await world.changes.decide(fourth.change_id, "approve", "", world.grace(), "globex")
    assert error.value.details["cause"] == "requester_unknown"


async def test_a_change_of_a_kind_no_longer_registered(world: World) -> None:
    record = ChangeRecord(
        change_id="chg_01ARZ3NDEKTSV4RRFFQ69G5FAV", tenant_id="globex", kind="tenant_purge", change={},
        summary={}, payload_hash="0" * 64, base_version=0, status="pending", requested_by=GRACE,
        requested_at=world.clock.now(), expires_at=world.clock.now() + timedelta(days=1), decided_by=None,
        decided_at=None, comment="",
    )  # fmt: skip
    world.repo.changes[record.change_id] = record
    with pytest.raises(
        PlatformError
    ) as error:  # the second administrator cannot see a kind nobody can decide
        await world.changes.decide(record.change_id, "approve", "", world.second(), "globex")
    assert error.value.code == "resource.not_found"
    with pytest.raises(PlatformError) as error:  # the operator can, and is told it cannot be applied
        await world.changes.decide(record.change_id, "approve", "", world.carol(), "globex")
    assert refused(error) == ("conflict.state", "kind_not_available")


# --- reading ------------------------------------------------------------------------------------------------


async def test_a_change_is_shown_to_its_requester_and_who_could_decide(world: World) -> None:
    change_id = await world.held()
    own = await world.changes.get(world.grace(), "globex", change_id)
    assert isinstance(own, OwnChangeView) and own.change["add"] == [SENSITIVE]
    other = await world.changes.get(world.second(), "globex", change_id)
    assert not isinstance(other, OwnChangeView) and other.summary["add"]
    assert not isinstance(await world.changes.get(world.carol(), "globex", change_id), OwnChangeView)
    with pytest.raises(PlatformError):
        await world.changes.get(world.ctx("dave"), "globex", change_id)
    with pytest.raises(PlatformError):
        await world.changes.get(world.grace(), "globex", "chg_01ARZ3NDEKTSV4RRFFQ69G5FAV")
    assert await world.changes.list_changes(world.ctx("dave"), "globex") == []
    assert [
        v.change_id for v in await world.changes.list_changes(world.second(), "globex", status="pending")
    ] == [change_id]
    assert await world.changes.list_changes(world.second(), "globex", status="applied") == []


async def test_the_operator_queue(world: World) -> None:
    async def summarise(conn: Any, tenant_id: str, payload: Any) -> Any:
        return {"pack": payload["pack_id"]}

    async def recheck(conn: Any, tenant_id: str, payload: Any) -> Check:
        return Check([], True, 0)

    async def apply(conn: Any, tenant_id: str, payload: Any, actor: Any) -> Any:
        return {"enabled": True}

    world.changes.register(
        "pack_enable",
        ChangeKind(
            "platform.access.admin", summarise, recheck, apply, requester_permission="platform.tenants.manage"
        ),
    )
    held = await world.changes.submit("pack_enable", {"pack_id": "valid_action"}, world.carol(), "globex")
    assert isinstance(held, Held)
    await world.held()  # a tenant's own change: not the operator's to see in the queue
    queue = await world.changes.operator_queue(world.carol())
    assert [(v.change_id, v.kind, v.tenant_id) for v in queue] == [(held.change_id, "pack_enable", "globex")]
    with pytest.raises(PlatformError) as error:
        await world.changes.operator_queue(world.grace())
    assert refused(error) == ("policy.denied", "scope.operator_only")
    # The operator who asked cannot confirm; the tenant's access administrator can.
    with pytest.raises(PlatformError):
        await world.changes.decide(held.change_id, "approve", "", world.carol(), "globex")
    assert (
        await world.changes.decide(held.change_id, "approve", "", world.grace(), "globex")
    ).status == "applied"
    world.clock.advance(seconds=world.settings.admin_change_ttl_s)
    assert await world.changes.operator_queue(world.carol()) == []


async def test_effective_status(world: World) -> None:
    change_id = await world.held()
    record = world.repo.changes[change_id]
    assert effective_status(record, record.expires_at - timedelta(seconds=1)) == "pending"
    assert effective_status(record, record.expires_at) == "expired"
    assert effective_status(record.model_copy(update={"status": "applied"}), record.expires_at) == "applied"


# --- the settings kind --------------------------------------------------------------------------------------


async def test_settings_tightening_applies_and_loosening_waits(world: World) -> None:
    tightened = await world.changes.submit(
        "settings",
        {"patch": {"guards": {"strict_sources": True}}, "settings_version": 1},
        world.grace(),
        "globex",
    )
    assert isinstance(tightened, Applied) and tightened.result["settings_version"] == 2
    assert world.repo.tenants["globex"].settings == {"guards": {"strict_sources": True}}
    [event] = world.audit.of("tenant.settings_changed")
    assert event.details["class"] == "security_tightening" and event.details["requested_by"] == GRACE
    loosened = await world.changes.submit(
        "settings",
        {"patch": {"guards": {"strict_sources": False}}, "settings_version": 2},
        world.grace(),
        "globex",
    )
    assert isinstance(loosened, Held) and loosened.summary["class"] == "security"
    assert loosened.summary["changes"] == [{"key": "guards.strict_sources", "old": True, "new": False}]
    view = await world.changes.decide(loosened.change_id, "approve", "", world.second(), "globex")
    assert view.status == "applied" and world.repo.tenants["globex"].settings_version == 3
    assert world.audit.of("tenant.settings_changed")[-1].details["confirmed_by"] == SECOND


async def test_settings_refusals(world: World) -> None:
    async def submit(payload: dict[str, Any], tenant: str = "globex") -> Any:
        return await world.changes.submit("settings", payload, world.grace(), tenant)

    cases: list[tuple[dict[str, Any], str, str]] = [
        ({"patch": {"default_locale": "de"}, "settings_version": 7}, "conflict.state", "stale"),
        ({"patch": {"default_locale": "de"}, "settings_version": "1"}, "request.invalid", "version"),
        ({"patch": {"default_locale": "de"}, "settings_version": True}, "request.invalid", "version"),
        ({"patch": ["default_locale"], "settings_version": 1}, "request.invalid", "patch"),
        (
            {"patch": {"approvals": {"authz_window_seconds": 5}}, "settings_version": 1},
            "request.invalid",
            "invalid",
        ),
    ]
    for payload, code, reason in cases:
        with pytest.raises(PlatformError) as error:
            await submit(payload)
        assert refused(error) == (code, reason), payload
    with pytest.raises(PlatformError) as error:
        await submit({"patch": {}, "settings_version": 1}, tenant="initech")
    assert error.value.code == "resource.not_found"


async def test_a_settings_change_applied_after_the_version_moved_is_stale(world: World) -> None:
    held = await world.changes.submit(
        "settings",
        {"patch": {"guards": {"trusted_sources": ["a.b"]}}, "settings_version": 1},
        world.grace(),
        "globex",
    )
    assert isinstance(held, Held)
    actor = type("A", (), {"subject_id": SECOND, "chain": (), "requested_by": GRACE, "change_id": None})()
    world.repo.tenant("globex", settings_version=5)
    with pytest.raises(PlatformError) as error:
        await world.changes._settings_apply(None, "globex", world.repo.changes[held.change_id].change, actor)
    assert refused(error) == ("conflict.state", "stale")
    with pytest.raises(PlatformError) as error:
        await world.changes._settings_apply(None, "initech", world.repo.changes[held.change_id].change, actor)
    assert error.value.code == "resource.not_found"


async def test_a_webhook_address_reaches_the_trail_as_host_and_hash(world: World) -> None:
    address = "https://hooks.globex.example/services/T0/B0/s3cr3t"
    held = await world.changes.submit(
        "settings",
        {"patch": {"notifications": {"webhook_url": address}}, "settings_version": 1},
        world.grace(),
        "globex",
    )
    assert isinstance(held, Held)
    await world.changes.decide(held.change_id, "approve", "", world.second(), "globex")
    [event] = world.audit.of("tenant.settings_changed")
    [change] = event.details["changes"]
    assert change["old"] is None and str(change["new"]).startswith("https://hooks.globex.example sha256:")
    assert "s3cr3t" not in str(event.details)


# --- locks --------------------------------------------------------------------------------------------------


async def test_lock_unlock_and_who_may_lift(world: World) -> None:
    counters.reset()
    frank, carol = person(FRANK), person(CAROL)
    assert not await world.check.is_locked("acme", ALICE)
    result = await world.locks.lock("acme", ALICE, f"  {REASON}  ", "admin", frank, cancel_running=True)
    assert result.created and not result.leaves_no_administrator and result.workflows_cancelled == 0
    assert result.lock.reason == REASON and result.lock.locked_by == FRANK
    assert await world.check.is_locked("acme", ALICE)
    again = await world.locks.lock(
        "acme", ALICE, "a second reason given", "operator", carol, cancel_running=False
    )
    assert not again.created and again.lock == result.lock
    assert len(world.audit.of("subject.locked")) == 1
    with pytest.raises(PlatformError) as error:
        await world.locks.unlock("acme", ALICE, "checked with HR", frank, operator=False)
    assert refused(error) == ("policy.denied", "lock.self")
    lifted = await world.locks.unlock("acme", ALICE, "checked with HR", carol, operator=False)
    assert lifted.lifted_by == CAROL and lifted.lift_reason == "checked with HR"
    assert not await world.check.is_locked("acme", ALICE)
    with pytest.raises(PlatformError) as error:
        await world.locks.unlock("acme", ALICE, "checked with HR", carol, operator=True)
    assert refused(error) == ("conflict.state", "not_locked")
    [unlocked] = world.audit.of("subject.unlocked")
    assert unlocked.details["locked_by"] == FRANK and unlocked.details["lifted_by"] == CAROL
    assert counters.value("aep_subject_locks_total", source="admin", action="locked", last_admin="false") == 1
    assert (
        counters.value("aep_subject_locks_total", source="admin", action="unlocked", last_admin="false") == 1
    )


async def test_nobody_locks_themselves_and_a_reason_is_required(world: World) -> None:
    carol = person(CAROL)
    for call in (
        world.locks.lock("acme", CAROL, REASON, "admin", carol, cancel_running=False),
        world.locks.unlock("acme", CAROL, REASON, carol, operator=False),
        world.locks.lock(
            "acme", "cli:ops", REASON, "operator", AdminActor.command_line("ops"), cancel_running=False
        ),
    ):
        with pytest.raises(PlatformError) as error:
            await call
        assert refused(error) == ("policy.denied", "lock.self")
    for reason in ("too short", "x" * 501, "         a         "):
        with pytest.raises(PlatformError) as error:
            await world.locks.lock("acme", ALICE, reason, "admin", carol, cancel_running=False)
        assert refused(error) == ("request.invalid", "reason_length")
    assert world.repo.locks == []


async def test_a_lock_that_leaves_no_administrator_is_set_and_reported_to_the_platform(world: World) -> None:
    counters.reset()
    machine = AdminActor("svc-leaver", (Actor(type="service", id="svc-leaver"),), "svc-leaver")
    await world.held()  # grace's pending change goes with her lock
    result = await world.locks.lock("globex", GRACE, REASON, "admin", machine, cancel_running=False)
    assert result.created and result.leaves_no_administrator and result.changes_cancelled == 1
    [tenant_event] = world.audit.of("subject.locked", "globex")
    [platform_event] = world.audit.of("subject.locked", "_platform")
    assert platform_event.details == tenant_event.details and tenant_event.details["leaves_no_administrator"]
    assert counters.value("aep_subject_locks_total", source="admin", action="locked", last_admin="true") == 1
    [cancelled] = world.audit.of("admin.change_decided")
    assert cancelled.details["decided_by"] == "system:lock" and cancelled.actor[0].id == "system:lock"


async def test_the_database_check_backs_the_unlocker_rule(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    frank = person(FRANK)
    await world.locks.lock("acme", ALICE, REASON, "admin", frank, cancel_running=False)

    async def refuse(*args: Any, **kwargs: Any) -> None:
        raise CheckViolation("subject_locks_check")

    monkeypatch.setattr(world.repo, "lift_lock", refuse)
    with pytest.raises(PlatformError) as error:
        await world.locks.unlock("acme", ALICE, "checked with HR", person(CAROL), operator=False)
    assert refused(error) == ("policy.denied", "lock.self")


async def test_cancel_for_subject_in_its_own_transaction(world: World) -> None:
    await world.held()
    await world.held(entry={"principal": "role:hr_staff", "permission": "platform.guards.review"})
    await world.held(world.second())
    assert await world.changes.cancel_for_subject("globex", GRACE) == 2
    statuses = sorted((r.requested_by, r.status) for r in world.repo.changes.values())
    assert statuses == [(GRACE, "cancelled"), (GRACE, "cancelled"), (SECOND, "pending")]


async def test_nothing_durable_to_cancel_yet() -> None:
    canceller = NoDurableWorkflows()
    assert await canceller.cancel_for_subject("acme", ALICE, "subject_locked") == 0
    assert await canceller.cancel_for_tenant("acme", "tenant_suspended") == 0


# --- machine callers ----------------------------------------------------------------------------------------


async def test_service_client_register_change_and_disable(world: World) -> None:
    operator = person(CAROL)
    row, created = await world.service_clients.put(
        "acme", "acme-reporting", purpose="  nightly usage report  ", status="active", actor=operator
    )
    assert created and row.purpose == "nightly usage report" and row.tenant_id == "acme"
    row, created = await world.service_clients.put(
        "acme", "acme-reporting", purpose=None, status="disabled", actor=operator
    )
    assert not created and row.status == "disabled" and row.purpose == "nightly usage report"
    events = world.audit.of("service_client.changed", "acme")
    assert [(e.details["created"], e.details["previous_status"]) for e in events] == [
        (True, None),
        (False, "active"),
    ]
    assert len(world.audit.of("service_client.changed", "_platform")) == 2
    assert world.clients.invalidated == ["acme-reporting", "acme-reporting"]
    renamed, _ = await world.service_clients.put(
        "acme", "acme-reporting", purpose="nightly usage and cost report", status="active", actor=operator
    )
    assert world.audit.of("service_client.changed", "acme")[-1].details["purpose_changed"] is True
    assert renamed.status == "active"


async def test_service_client_refusals(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    operator = person(CAROL)
    world.repo.register("acme", "kb-sync-acme")
    cases: list[tuple[str, str, str | None, str, str]] = [
        ("acme", "Bad Id!", "a machine of acme", "request.invalid", "client_id"),
        ("acme", "aep-portal", "a machine of acme", "request.invalid", "allowed_client"),
        ("acme", "acme-x", "short", "request.invalid", "purpose_length"),
        ("acme", "acme-x", None, "request.invalid", "purpose_length"),
        ("globex", "kb-sync-acme", "taken over by globex", "conflict.state", "other_tenant"),
        ("initech", "initech-x", "a machine of initech", "resource.not_found", ""),
    ]
    for tenant, client_id, purpose, code, reason in cases:
        with pytest.raises(PlatformError) as error:
            await world.service_clients.put(
                tenant, client_id, purpose=purpose, status="active", actor=operator
            )
        assert error.value.code == code and error.value.details.get("reason", "") == reason, client_id

    async def raced(*args: Any, **kwargs: Any) -> None:
        return None  # registered to another tenant between the read and the write

    monkeypatch.setattr(world.repo, "put_service_client", raced)
    with pytest.raises(PlatformError) as error:
        await world.service_clients.put(
            "acme", "acme-new", purpose="a new machine of acme", status="active", actor=operator
        )
    assert refused(error) == ("conflict.state", "other_tenant")
    assert world.audit.events == []


# --- follow-up decisions ------------------------------------------------------------------------------


def acme_admin(world: World) -> RequestContext:
    """A person of the operator tenant with `platform.access.admin` and not `platform.tenants.manage`."""
    return world.ctx(
        "frank", ADMIN, sub="3c1d9e7a-5b2f-4e8c-9a6d-0f1e2d3c4b5a", preferred_username="acme-admin"
    )


async def test_an_operator_permission_change_is_asked_and_confirmed_by_operators(world: World) -> None:
    """D2: any list naming an operator permission; the request, its dry run and the decision."""
    world.repo.bind("acme", "role:platform_admin", "platform.killswitch")
    entry = {"principal": "role:release_manager", "permission": "platform.registry.review"}
    admin = acme_admin(world)
    version = world.repo.tenants["acme"].bindings_version
    for change in (
        {"base_version": version, "add": [entry]},
        {
            "base_version": version,
            "suppress": [{"principal": "role:platform_admin", "permission": "platform.killswitch"}],
        },
    ):
        for dry_run in (True, False):
            with pytest.raises(PlatformError) as error:
                await world.changes.submit("role_bindings", change, admin, "acme", dry_run=dry_run)
            assert refused(error) == ("policy.denied", "scope.operator_only"), (change, dry_run)
    held = await world.grant(world.carol(), entry, tenant="acme")
    assert isinstance(held, Held)
    # Not shown to the non-operator administrator, so neither listed nor decidable by them.
    assert await world.changes.list_changes(admin, "acme") == []
    with pytest.raises(PlatformError) as error:
        await world.changes.decide(held.change_id, "approve", "", admin, "acme")
    assert error.value.code == "resource.not_found"
    frank = world.ctx("frank", OPERATOR)
    assert (await world.changes.decide(held.change_id, "approve", "", frank, "acme")).status == "applied"
    # An ordinary change by the same person still applies.
    assert isinstance(await world.grant(admin, PLAIN, tenant="acme"), Applied)


async def test_an_operator_permission_change_rechecks_the_operator_role(world: World) -> None:
    held = await world.grant(
        world.carol(),
        {"principal": "role:release_manager", "permission": "platform.registry.review"},
        tenant="acme",
    )
    assert isinstance(held, Held)
    world.repo.see(
        "acme", CAROL, "employee", "access_admin", at=world.clock.now()
    )  # no longer platform_admin
    with pytest.raises(PlatformError) as error:
        await world.changes.decide(held.change_id, "approve", "", world.ctx("frank", OPERATOR), "acme")
    assert error.value.details["cause"] == "requester_not_entitled"


async def test_a_closed_settings_change_keeps_only_the_masked_address(world: World) -> None:
    """D6: applied, rejected, cancelled, expired — each closes the stored change with the masked form; the
    hash stays the one of the change as asked; the requester's own view is masked while it is pending."""
    address = "https://hooks.globex.example/services/T0/B0/s3cr3t"

    async def ask(n: int) -> Held:
        version = world.repo.tenants["globex"].settings_version
        patch = {"notifications": {"webhook_url": f"{address}-{n}"}}
        held = await world.changes.submit(
            "settings", {"patch": patch, "settings_version": version}, world.grace(), "globex"
        )
        assert isinstance(held, Held)
        return held

    def stored(change_id: str) -> str:
        return str(world.repo.changes[change_id].change["patch"]["notifications"]["webhook_url"])  # type: ignore[index]

    first = await ask(1)
    assert "s3cr3t" in stored(first.change_id)  # pending: the real value is needed to apply it
    own = await world.changes.get(world.grace(), "globex", first.change_id)
    assert (
        isinstance(own, OwnChangeView)
        and "s3cr3t" not in str(own.change)
        and "s3cr3t" not in str(own.summary)
    )
    hashed = world.repo.changes[first.change_id].payload_hash
    await world.changes.decide(first.change_id, "approve", "", world.second(), "globex")
    assert "s3cr3t" not in stored(first.change_id) and stored(first.change_id).endswith(
        world.repo.changes[first.change_id].change["patch"]["notifications"]["webhook_url"][-16:]  # type: ignore[index]
    )
    assert world.repo.changes[first.change_id].payload_hash == hashed
    assert "s3cr3t" in str(world.repo.tenants["globex"].settings)  # the one place it lives
    second = await ask(2)
    await world.changes.decide(second.change_id, "reject", "", world.second(), "globex")
    third = await ask(3)
    await world.changes.decide(third.change_id, "cancel", "", world.grace(), "globex")
    fourth = await ask(4)
    world.clock.advance(seconds=world.settings.admin_change_ttl_s)
    await world.changes.expire_due("globex", world.clock.now())
    for held in (second, third, fourth):
        assert "s3cr3t" not in stored(held.change_id), world.repo.changes[held.change_id].status


async def test_reserved_and_reasoned_service_clients(world: World) -> None:
    """D7 and D12: the identity provider's clients are refused by default; a reason is trimmed, held to its
    length and recorded."""
    operator = person(CAROL)
    for client_id in ("admin-cli", "account", "realm-management"):
        with pytest.raises(PlatformError) as error:
            await world.service_clients.put(
                "acme", client_id, purpose="a machine of acme", status="active", actor=operator
            )
        assert refused(error) == ("request.invalid", "reserved_client")
    with pytest.raises(PlatformError) as error:
        await world.service_clients.put(
            "acme",
            "acme-x",
            purpose="a machine of acme",
            status="active",
            actor=operator,
            reason="   short    ",
        )
    assert refused(error) == ("request.invalid", "reason_length")
    await world.service_clients.put(
        "acme",
        "acme-x",
        purpose="a machine of acme",
        status="active",
        actor=operator,
        reason="  the nightly job  ",
    )
    [event] = world.audit.of("service_client.changed", "acme")
    assert event.details["reason"] == "the nightly job"


async def test_a_sensitive_grant_to_an_everyone_group_is_held_not_refused(world: World) -> None:
    """D13: rule 4 is about names. `group:/staff` is not in `access.broad_principals`, so a sensitive grant
    to it is held — and its summary shows that every person seen in 30 days would gain the permission."""
    now = world.clock.now()
    for subject in (
        GRACE,
        DAVE,
        "b0b0b0b0-0000-4000-8000-000000000001",
        "b0b0b0b0-0000-4000-8000-000000000002",
    ):
        world.repo.see("globex", subject, "employee", groups=["/staff"], at=now)
    result = await world.grant(
        world.grace(), {"principal": "group:/staff", "permission": "platform.audit.read"}
    )
    assert isinstance(result, Held)
    impact = result.summary["impact"]
    assert impact["subjects_seen"] == 4  # type: ignore[index]
    assert impact["permissions"] == [{"permission": "platform.audit.read", "gain": 4, "lose": 0}]  # type: ignore[index]
