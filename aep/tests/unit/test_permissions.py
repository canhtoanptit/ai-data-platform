"""The permission resolver's cache and its fail-closed behaviour, over a fake reader (02 §12.2). What the
bindings say is the database's, and `tests/integration/test_discovery.py` reads it from there."""

import pytest

from aep.common.errors import PlatformError
from aep.common.settings import Settings
from aep.policies.permissions import PermissionResolver, binding_principals, has_permission
from tests.support.determinism import FixedClock
from tests.support.fakes import FakeBindingReader

pytestmark = pytest.mark.unit

ALICE = ["user:u-1", "email:alice@acme.example", "role:employee", "group:/staff", "tenant:acme"]


def resolver(
    settings: Settings,
    reader: FakeBindingReader,
    clock: FixedClock | None = None,
    revision: list[int] | None = None,
) -> PermissionResolver:
    box = revision if revision is not None else [0]
    return PermissionResolver(reader, clock or FixedClock(), settings, revision=lambda: box[0])


def test_only_roles_groups_and_service_ids_are_asked_about() -> None:
    assert binding_principals(ALICE) == ["group:/staff", "role:employee"]
    assert binding_principals(["service:kb-sync-acme", "tenant:acme", "user:x"]) == ["service:kb-sync-acme"]
    assert binding_principals([]) == []


async def test_resolve_is_the_union_over_the_principals(settings: Settings) -> None:
    reader = FakeBindingReader(
        {
            ("acme", "role:employee"): ["weather.read"],
            ("acme", "group:/staff"): ["kb.general.read", "weather.read"],
        }
    )
    assert await resolver(settings, reader).resolve("acme", ALICE) == {"weather.read", "kb.general.read"}
    assert reader.reads == [("acme", ("group:/staff", "role:employee"))]


async def test_nothing_to_ask_is_no_permission_and_no_read(settings: Settings) -> None:
    reader = FakeBindingReader()
    assert await resolver(settings, reader).resolve("acme", ["user:u-1", "tenant:acme"]) == frozenset()
    assert reader.reads == []


async def test_an_operator_permission_is_dropped_outside_the_operator_tenant(settings: Settings) -> None:
    bound = [
        "platform.killswitch",
        "platform.registry.*",
        "platform.*",
        "platform.tenant.admin",
        "weather.read",
    ]
    reader = FakeBindingReader({(tenant, "role:platform_admin"): bound for tenant in ("acme", "globex")})
    resolve = resolver(settings, reader)
    assert await resolve.resolve("globex", ["role:platform_admin"]) == {
        "platform.tenant.admin",
        "weather.read",
    }
    assert await resolve.resolve("acme", ["role:platform_admin"]) == frozenset(bound)


async def test_resolutions_are_cached_for_sixty_seconds_by_the_clock(settings: Settings) -> None:
    clock, reader = FixedClock(), FakeBindingReader({("acme", "role:employee"): ["weather.read"]})
    resolve = resolver(settings, reader, clock)
    await resolve.resolve("acme", ALICE)
    clock.advance(seconds=59)
    await resolve.resolve("acme", ALICE)
    assert len(reader.reads) == 1
    clock.advance(seconds=1)
    await resolve.resolve("acme", ALICE)
    assert len(reader.reads) == 2


async def test_the_cache_key_holds_the_service_id_and_the_tenant(settings: Settings) -> None:
    reader = FakeBindingReader(
        {
            ("acme", "service:kb-sync-acme"): ["platform.knowledge.ingest"],
            ("acme", "role:employee"): ["weather.read"],
        }
    )
    resolve = resolver(settings, reader)
    machine = await resolve.resolve("acme", ["service:kb-sync-acme", "tenant:acme"])
    other = await resolve.resolve("acme", ["service:other-client", "tenant:acme"])
    person = await resolve.resolve("acme", ["role:employee"])
    assert (machine, other, person) == ({"platform.knowledge.ingest"}, frozenset(), {"weather.read"})
    await resolve.resolve("globex", ["role:employee"])
    assert len(reader.reads) == 4  # four different keys, four reads


async def test_a_new_registry_revision_drops_what_was_cached(settings: Settings) -> None:
    reader, revision = FakeBindingReader({("acme", "role:employee"): ["weather.read"]}), [1]
    resolve = resolver(settings, reader, revision=revision)
    await resolve.resolve("acme", ALICE)
    await resolve.resolve("acme", ALICE)
    assert len(reader.reads) == 1
    revision[0] = 2  # another process changed a binding and bumped the revision
    reader.grants[("acme", "role:employee")] = frozenset({"weather.read", "kb.general.read"})
    assert await resolve.resolve("acme", ALICE) == {"weather.read", "kb.general.read"}


async def test_invalidate_drops_one_tenant_or_all(settings: Settings) -> None:
    reader = FakeBindingReader({("acme", "role:employee"): ["a.b"], ("globex", "role:employee"): ["a.b"]})
    resolve = resolver(settings, reader)
    for tenant in ("acme", "globex"):
        await resolve.resolve(tenant, ALICE)
    resolve.invalidate("acme")
    for tenant in ("acme", "globex"):
        await resolve.resolve(tenant, ALICE)
    assert [tenant for tenant, _ in reader.reads] == ["acme", "globex", "acme"]
    resolve.invalidate()
    for tenant in ("acme", "globex"):
        await resolve.resolve(tenant, ALICE)
    assert len(reader.reads) == 5


async def test_a_reader_that_fails_is_unavailable_and_an_expired_entry_is_not_used_in_its_place(
    settings: Settings,
) -> None:
    clock, reader = FixedClock(), FakeBindingReader({("acme", "role:employee"): ["weather.read"]})
    resolve = resolver(settings, reader, clock)
    assert await resolve.resolve("acme", ALICE) == {"weather.read"}
    clock.advance(seconds=61)
    reader.fail = True
    with pytest.raises(PlatformError) as caught:
        await resolve.resolve("acme", ALICE)
    assert caught.value.code == "policy.unavailable"
    # And it did not keep the old answer: the next call, with the database back, reads again.
    reader.fail = False
    reader.grants[("acme", "role:employee")] = frozenset()
    assert await resolve.resolve("acme", ALICE) == frozenset()


def test_has_permission_is_reexported() -> None:
    assert has_permission(["collections.*"], "collections.metrics.read")


async def test_a_machine_resolves_only_what_a_machine_may_hold(settings: Settings) -> None:
    """D1: whatever binding gave it — its `service:` principal, a role of its account — a service subject
    keeps only permissions that reach no platform permission, and the machine permissions."""
    bound = [
        "platform.tenant.admin",
        "platform.approvals.decide",
        "data.clearance.restricted",
        "platform.tenants.manage",
        "platform.registry.*",
        "data.*",
        "platform.knowledge.ingest",
        "platform.registry.submit",
        "weather.read",
        "weather.*",
    ]
    reader = FakeBindingReader(
        {("acme", "role:knowledge_publisher"): bound, ("acme", "service:kb-sync-acme"): bound}
    )
    principals = ["service:kb-sync-acme", "role:knowledge_publisher", "tenant:acme"]
    machine = await resolver(settings, reader).resolve("acme", principals, subject_type="service")
    assert machine == {"platform.knowledge.ingest", "platform.registry.submit", "weather.read", "weather.*"}
    # A person with the same principals keeps them all (acme is the operator tenant of the test settings),
    # and the two are cached apart.
    shared = resolver(settings, reader)
    assert await shared.resolve("acme", principals, subject_type="service") == machine
    assert await shared.resolve("acme", principals) == set(bound)


def test_machine_may_hold_is_the_one_predicate() -> None:
    from aep.policies.scopes import MACHINE_PERMISSIONS, machine_may_hold

    assert all(machine_may_hold(p) for p in MACHINE_PERMISSIONS)
    for refused in (
        "platform.access.admin",
        "platform.*",
        "platform.registry.*",
        "data.*",
        "platform.anything",
    ):
        assert not machine_may_hold(refused), refused
    for allowed in ("weather.read", "weather.*", "collections.case.read"):
        assert machine_may_hold(allowed), allowed
