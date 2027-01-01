"""The registry snapshot and its cache, with no database: what each accessor answers, what a pinned look-up
raises, and when the cache looks at the revision (WP-1.3)."""

import pytest

from aep.common.errors import PlatformError
from aep.registry.snapshot import RegistryCache, RegistrySnapshot
from tests.support.determinism import FixedClock
from tests.support.fakes import FakeSnapshotSource
from tests.support.registry import registry_with

pytestmark = pytest.mark.unit

ENABLED = {"acme": ["valid_minimal"]}


def test_look_ups_without_a_version_find_the_active_one_only() -> None:
    active = registry_with("valid_minimal", enabled=ENABLED)
    found = active.capability("weather.current.read")
    assert found is not None and found.status == "active" and found.version == "1.0.0"
    deprecated = registry_with("valid_minimal", status="deprecated")
    assert deprecated.capability("weather.current.read") is None
    # A pinned look-up of a deprecated version still finds it: a plan that pinned it may run.
    pinned = deprecated.capability("weather.current.read", "1.0.0")
    assert pinned is not None and pinned.status == "deprecated"
    assert deprecated.capability("weather.current.read", "9.9.9") is None
    assert active.capability("no.such.capability") is None


def test_tool_look_up_is_by_major_and_may_return_a_deprecated_tool() -> None:
    active = registry_with("valid_minimal")
    tool = active.tool("weather_provider.current", 1)
    assert tool is not None and tool.status == "active" and tool.implementation_type == "http"
    assert active.tool("weather_provider.current", "1") == tool
    assert active.tool("weather_provider.current", 2) is None
    deprecated = registry_with("valid_minimal", status="deprecated")
    old = deprecated.tool("weather_provider.current", 1)
    assert old is not None and old.status == "deprecated"


def test_a_suspended_item_is_not_served_and_a_pinned_look_up_says_revoked() -> None:
    base = registry_with("valid_minimal")
    revoked = [("capability", "weather.current.read", "1.0.0"), ("tool", "weather_provider.current", "1.0.0")]
    snapshot = RegistrySnapshot(2, [], [], {}, revoked)
    assert snapshot.capability("weather.current.read") is None  # nothing is served
    with pytest.raises(PlatformError) as caught:
        snapshot.capability("weather.current.read", "1.0.0")
    assert caught.value.code == "capability.revoked"
    with pytest.raises(PlatformError) as tool_error:
        snapshot.tool("weather_provider.current", 1)
    assert tool_error.value.code == "capability.revoked"
    # The look-up of something that never existed is not "revoked".
    assert snapshot.capability("weather.current.read", "2.0.0") is None
    assert base.capability("weather.current.read", "1.0.0") is not None


def test_tenant_views_hold_only_enabled_packs_and_respect_the_tenants_switch() -> None:
    snapshot = registry_with("valid_minimal", enabled=ENABLED)
    assert [c.capability_id for c in snapshot.capabilities_for("acme")] == ["weather.current.read"]
    assert snapshot.capabilities_for("globex") == []
    assert [i.intent_id for i in snapshot.intents_for("acme")] == ["weather.current_conditions"]
    assert snapshot.intents_for("globex") == []
    assert snapshot.is_enabled("acme", "weather.current.read")
    assert not snapshot.is_enabled("globex", "weather.current.read")
    assert not snapshot.is_enabled("acme", "no.such.capability")
    # A tenant's own switch removes the capability for that tenant and for no other.
    both = {"acme": ["valid_minimal"], "globex": ["valid_minimal"]}
    switched = registry_with("valid_minimal", enabled=both, switched_off={"acme": ["weather.current.read"]})
    assert switched.capabilities_for("acme") == [] and not switched.is_enabled("acme", "weather.current.read")
    assert switched.is_enabled("globex", "weather.current.read")


def test_agents_and_evaluators_are_served_with_the_same_rules() -> None:
    action = registry_with("valid_action", enabled={"acme": ["valid_action"]})
    assert [a.agent_id for a in action.agents_for("acme")] == ["collections.case_advisor"]
    assert action.agents_for("globex") == []
    assert action.agent("collections.case_advisor") is not None
    evaluator = registry_with("valid_evaluator", enabled={"acme": ["valid_evaluator"]})
    assert [e.evaluator_id for e in evaluator.evaluators_for("acme")] == [
        "sample.judge.unsupported_statement"
    ]
    assert evaluator.evaluators_for("globex") == []
    found = evaluator.evaluator("sample.judge.unsupported_statement")
    assert (
        found is not None
        and found.failure_mode == "unsupported_statement"
        and found.profile == "judge-default"
    )


def test_the_catalogue_of_a_snapshot_answers_for_a_tenant_and_for_a_pack() -> None:
    snapshot = registry_with("valid_action", "valid_knowledge", enabled={"acme": ["valid_action"]})
    catalogue = snapshot.catalogue
    assert "collections.case.read" in catalogue.declared_permissions("acme")
    assert "kb.general.read" not in catalogue.declared_permissions("acme")  # not enabled for acme
    assert catalogue.declared_sensitive("acme") == {"collections.quality.review"}
    assert catalogue.domains("acme") == {"collections"}
    assert catalogue.domains("globex") == frozenset()
    refs = catalogue.capabilities_for("acme", "collections.promises.write")
    assert sorted((r.capability_id, r.tier) for r in refs) == [
        ("collections.note.add", "R2"),
        ("collections.promise.cancel", "R2"),
        ("collections.promise.create", "R3"),
        ("collections.promise.record", "R3"),
    ]
    assert catalogue.capabilities_for("globex", "collections.promises.write") == []
    # The pack-level view needs no tenant.
    assert catalogue.active_release_id("valid_knowledge") is not None
    assert catalogue.active_release_id("no_such_pack") is None
    assert catalogue.pack_declared_sensitive("valid_action") == {"collections.quality.review"}
    assert len(catalogue.pack_capabilities_for("valid_action", "collections.promises.write")) == 4
    assert [(b.principal, b.permission) for b in catalogue.default_bindings("valid_knowledge")] == [
        ("role:employee", "kb.general.read"),
        ("role:collections_analyst", "kb.collections.read"),
    ]
    assert catalogue.shared_credential_tools("acme") == []


def test_shared_credential_tools_are_those_with_a_credential_of_their_own() -> None:
    snapshot = registry_with("valid_action", enabled={"acme": ["valid_action"]})
    modes = {t.tool_id: t.auth_mode for t in snapshot.active_tools_of("valid_action")}
    expected = sorted(t for t, mode in modes.items() if mode in ("api_key", "oauth_client_credentials"))
    assert sorted(t.tool_id for t in snapshot.catalogue.shared_credential_tools("acme")) == expected
    assert snapshot.catalogue.shared_credential_tools("globex") == []


async def test_the_cache_looks_at_the_revision_every_five_seconds_and_reloads_when_it_moves() -> None:
    clock = FixedClock()
    source = FakeSnapshotSource(RegistrySnapshot(1, [], []))
    cache = RegistryCache(source, clock)
    first = await cache.current()
    assert (first.revision, cache.revision, source.loads, source.revision_reads) == (1, 1, 1, 1)
    assert (
        await cache.current() is first and source.revision_reads == 1
    )  # not asked again within the interval
    source.snapshot = registry_with("valid_minimal", enabled=ENABLED, revision=2)
    clock.advance(seconds=4.9)
    assert (await cache.current()) is first  # still inside the interval: nothing noticed yet
    clock.advance(seconds=0.2)
    second = await cache.current()
    assert (second.revision, source.loads) == (2, 2)
    assert (
        second.capability("weather.current.read") is not None
        and first.capability("weather.current.read") is None
    )
    # The revision unchanged: asked, not reloaded.
    clock.advance(seconds=5)
    assert await cache.current() is second
    assert (source.loads, source.revision_reads) == (2, 3)


async def test_invalidate_makes_the_next_call_look_at_once() -> None:
    clock, source = FixedClock(), FakeSnapshotSource(RegistrySnapshot(1, [], []))
    cache = RegistryCache(source, clock)
    await cache.current()
    source.snapshot = RegistrySnapshot(2, [], [])
    assert (await cache.current()).revision == 1
    cache.invalidate()
    assert (await cache.current()).revision == 2
    source.snapshot = RegistrySnapshot(3, [], [])
    assert (await cache.refresh()).revision == 3


async def test_a_failed_reload_keeps_serving_the_last_snapshot_and_a_cold_cache_fails_closed() -> None:
    clock, source = FixedClock(), FakeSnapshotSource(RegistrySnapshot(1, [], []))
    cold = RegistryCache(source, clock)
    source.fail = True
    with pytest.raises(PlatformError) as caught:
        await cold.current()
    assert caught.value.code == "policy.unavailable"
    source.fail = False
    cache = RegistryCache(source, clock)
    first = await cache.current()
    source.fail = True
    clock.advance(seconds=6)
    assert await cache.current() is first  # the last known registry, not none
    reads = source.revision_reads
    assert (
        await cache.current() is first and source.revision_reads == reads
    )  # and no hammering of a dead database
    source.fail = False
    source.snapshot = RegistrySnapshot(2, [], [])
    clock.advance(seconds=6)
    assert (await cache.current()).revision == 2
