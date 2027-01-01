"""Releases in the database: submitting, the lifecycle, activation, the revision, the audit trail (WP-1.3).

Everything here runs as the platform's own roles — `aep_control` writes, `aep_app` reads — on `aep_test`; the
superuser connection only looks at what was written. A release is walked with the real installer and
lifecycle; where a human actor activates, the ports of the checks that later work packages build (signature,
evaluation runs, containment report) are given a double that says all met — the production placeholder says
none is, and
`test_activation_by_a_person_is_refused_until_the_later_checks_exist` shows it.
"""

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import insert

from aep.common.errors import PlatformError
from aep.observability.audit import AuditEvent
from aep.registry.installer import RegistryServices, build_registry
from aep.registry.lifecycle import ActivationContext, TransitionActor
from aep.registry.snapshot import DatabaseSnapshotSource, RegistryCache
from aep.runtime.container import Container
from aep.storage import tables
from aep.storage.session import control_session
from tests.support.audit_rows import audit_rows
from tests.support.db import admin_conn
from tests.support.packs import PACKS_DIR, PackBuilder, pack_builder
from tests.support.registry import bump_versions, copy_packs, install_packs

pytestmark = pytest.mark.integration

ALL_REGISTRY = frozenset(
    {
        "platform.registry.read",
        "platform.registry.submit",
        "platform.registry.review",
        "platform.registry.activate",
        "platform.killswitch",
    }
)


def operator(subject: str, *permissions: str) -> TransitionActor:
    return TransitionActor(subject, "acme", frozenset(permissions or ALL_REGISTRY))


class AllMet:
    """Test double for the checks later work packages build: every precondition is met."""

    async def unmet(self, context: ActivationContext) -> list[str]:
        return []


@pytest.fixture
def services(container: Container) -> RegistryServices:
    return container.registry


@pytest.fixture
def people(container: Container) -> RegistryServices:
    """The registry as a person meets it, with the later work packages' checks stood in for."""
    return build_registry(
        container.engines, container.settings, container.clock, container.audit, checks=AllMet()
    )


async def rows(sql: str, *params: object) -> list[tuple[Any, ...]]:
    async with admin_conn() as conn:
        cursor = await conn.execute(sql, list(params))
        return [tuple(row) for row in await cursor.fetchall()]


async def release_status(release_id: str) -> str:
    [(status,)] = await rows(
        "select status from control.domain_pack_releases where release_id = %s", release_id
    )
    return str(status)


async def item_statuses(release_id: str) -> set[str]:
    return {
        str(r[0])
        for r in await rows(
            "select status from control.registry_item_versions where release_id = %s", release_id
        )
    }


async def revision() -> int:
    [(value,)] = await rows("select revision from control.registry_revision")
    return int(value)


async def submit(services: RegistryServices, builder: PackBuilder, who: str = "sub-pipeline") -> Any:
    return await services.installer.submit(builder.load(), who)


async def to_review(people: RegistryServices, release_id: str, submitter: str = "sub-pipeline") -> None:
    await people.lifecycle.transition(release_id, "security_review", operator(submitter))


async def walk_to_active(people: RegistryServices, release_id: str, submitter: str = "sub-pipeline") -> None:
    await to_review(people, release_id, submitter)
    await people.lifecycle.transition(
        release_id, "approved", operator("sub-reviewer"), "checklist done; accepting K3"
    )
    await people.lifecycle.transition(release_id, "active", operator("sub-activator"))


def second_release(tmp_path: Path, name: str, version: str = "1.1.0") -> Path:
    """The packs directory of `install_packs`, with the pack's files carrying `version`."""
    root = tmp_path / "packs" / name
    bump_versions(root, version)
    return tmp_path / "packs"


# --- submitting ------------------------------------------------------------------------------------------


async def test_submit_validates_and_stores(services: RegistryServices, tmp_path: Path) -> None:
    builder = pack_builder(tmp_path)
    result = await submit(services, builder)
    assert result.created and result.status == "validated" and result.report.valid
    [(pack_id, version, status, tier, content_hash, submitted_by)] = await rows(
        "select pack_id, version, status, trust_tier, content_hash, submitted_by"
        " from control.domain_pack_releases"
    )
    assert (pack_id, version, status, tier, submitted_by) == (
        "valid_minimal",
        "1.0.0",
        "validated",
        "isolated_remote",
        "sub-pipeline",
    )
    assert content_hash == builder.load().content_hash
    stored = await rows(
        "select kind, item_id, version, status, contract_hash"
        " from control.registry_item_versions order by 1, 2"
    )
    assert {(k, i) for k, i, *_ in stored} == {
        ("capability", "weather.current.read"),
        ("tool", "weather_provider.current"),
        ("intent", "weather.current_conditions"),
        ("entity_type", "weather.location"),
        ("evaluation_suite", "weather.routing"),
    }
    assert {s for *_, s, _ in stored} == {"validated"}
    assert all(len(h) == 64 and set(h) <= set("0123456789abcdef") for *_, h in stored)
    # Two moves, two history rows' worth of facts: submitted, and draft → validated.
    assert await rows("select from_status, to_status, actor from control.registry_transitions") == [
        ("draft", "validated", "system:validator")
    ]
    assert [r["details"]["valid"] for r in await audit_rows("_platform", "registry.release_submitted")] == [
        True
    ]
    # Nothing is routable, and the registry's revision did not move: nothing that is routable changed.
    assert await revision() == 0
    snapshot = await services.cache.refresh()
    assert snapshot.capability("weather.current.read") is None


async def test_the_same_bundle_again_is_the_same_release_and_a_changed_one_needs_a_new_version(
    services: RegistryServices, tmp_path: Path
) -> None:
    builder = pack_builder(tmp_path)
    first = await submit(services, builder)
    again = await submit(services, builder)
    assert (again.release_id, again.created) == (first.release_id, False)
    assert await count_rows("control.domain_pack_releases") == 1
    builder.write_text("templates/weather-current.md.j2", "A different template.\n")
    with pytest.raises(PlatformError) as caught:
        await submit(services, builder)
    assert (caught.value.code, caught.value.details["reason"]) == ("conflict.state", "version_exists")
    assert await count_rows("control.domain_pack_releases") == 1


async def count_rows(table: str) -> int:
    [(n,)] = await rows(f"select count(*) from {table}")
    return int(n)


async def test_invalid_pack_stays_draft_with_report(services: RegistryServices, tmp_path: Path) -> None:
    builder = pack_builder(tmp_path)
    builder.delete("schemas/weather-current-input.json")  # rule V3: a file a manifest names is missing
    result = await submit(services, builder)
    assert not result.report.valid and result.status == "draft" and result.created
    assert {i.rule for i in result.report.errors} >= {"V3"}
    [(status, validation)] = await rows("select status, validation from control.domain_pack_releases")
    assert status == "draft" and validation["valid"] is False and validation["issues"]
    assert await count_rows("control.registry_item_versions") == 0  # no item of an invalid pack is stored
    assert await count_rows("control.registry_transitions") == 0
    snapshot = await services.cache.refresh()
    assert snapshot.capability("weather.current.read") is None and snapshot.capabilities_for("acme") == []
    # A draft goes nowhere: it is not validated, and nobody may say it is.
    with pytest.raises(PlatformError) as caught:
        await services.lifecycle.transition(result.release_id, "security_review", operator("sub-pipeline"))
    assert caught.value.details["reason"] == "illegal_transition"
    # Its author corrects it under the same version: a release that never validated is replaced, not burnt.
    builder.write_text(
        "schemas/weather-current-input.json",
        (PACKS_DIR / "valid_minimal" / "schemas" / "weather-current-input.json").read_text(encoding="utf-8"),
    )
    fixed = await submit(services, builder)
    assert fixed.created and fixed.status == "validated" and fixed.release_id != result.release_id
    assert await rows("select release_id, status from control.domain_pack_releases") == [
        (fixed.release_id, "validated")
    ]


async def test_a_bundle_that_names_no_pack_cannot_be_stored(
    services: RegistryServices, tmp_path: Path
) -> None:
    builder = pack_builder(tmp_path)
    builder.delete("pack.yaml")
    with pytest.raises(PlatformError) as caught:
        await submit(services, builder)
    assert (caught.value.code, caught.value.details["reason"]) == ("request.invalid", "no_pack")
    assert await count_rows("control.domain_packs") == 0


async def test_submission_validates_again_with_the_deployments_own_host_lists(
    services: RegistryServices, container: Container, tmp_path: Path
) -> None:
    """Rule SF27 reads the deployment's first-party and internal hosts: a pack that passed on an author's
    machine, with its own lists, is judged again here with this deployment's."""
    builder = pack_builder(tmp_path)
    assert builder.validate().valid  # on the author's side: `api`, `cube` and `localhost` are inside
    # The deployment says that `localhost` is not inside: the pack's tool now reaches an outside host.
    stricter = container.settings.model_copy(update={"internal_hosts": [], "first_party_hosts": ["cube"]})
    strict = build_registry(container.engines, stricter, container.clock, container.audit)
    bundle = builder.load()
    # The same bundle is valid under one deployment's lists and invalid under the other's.
    assert (await services.installer.validate(bundle)).valid
    report = await strict.installer.validate(bundle)
    assert not report.valid and {i.rule for i in report.errors} & {"SF27", "SF28", "SF29", "SF30"}
    result = await submit(strict, builder)
    assert not result.report.valid and result.status == "draft"
    # The release is what that deployment made of it: the same bundle submitted again is that release.
    again = await submit(services, builder)
    assert (again.release_id, again.created, again.report.valid) == (result.release_id, False, False)


async def test_an_item_version_belongs_to_one_release(services: RegistryServices, tmp_path: Path) -> None:
    builder = pack_builder(tmp_path)
    await submit(services, builder)
    # The pack's next version, with every item still at 1.0.0: those item versions are taken.
    builder.mutate("pack.yaml", lambda doc: doc["metadata"].update(version="1.1.0"))
    with pytest.raises(PlatformError) as caught:
        await submit(services, builder)
    assert (caught.value.code, caught.value.details["reason"]) == ("conflict.state", "item_version_exists")
    assert await count_rows("control.domain_pack_releases") == 1  # nothing of the refused one was kept
    bump_versions(builder.root, "1.1.0")
    assert (await submit(services, builder)).status == "validated"


# --- activation ------------------------------------------------------------------------------------------


async def test_activation_deprecates_previous_version(services: RegistryServices, tmp_path: Path) -> None:
    [first] = (await install_packs(services, tmp_path, "valid_minimal")).packs
    assert await release_status(first.release_id) == "active"
    bumped = second_release(tmp_path, "valid_minimal")
    [second] = (await services.installer.autoload(bumped, ["valid_minimal"])).packs
    assert (await release_status(first.release_id), await release_status(second.release_id)) == (
        "deprecated",
        "active",
    )
    assert await item_statuses(first.release_id) == {"deprecated"}
    assert await item_statuses(second.release_id) == {"active"}
    # The index of 03 §4 holds: at most one active version of an item, whoever tries.
    async with admin_conn() as conn:
        with pytest.raises(Exception, match="registry_one_active"):
            await conn.execute(
                "update control.registry_item_versions set status = 'active' where release_id = %s"
                " and kind = 'capability'",
                [first.release_id],
            )
    # v1 is served to a plan that pinned it, and only the active version to everyone else.
    snapshot = await services.cache.refresh()
    current = snapshot.capability("weather.current.read")
    pinned = snapshot.capability("weather.current.read", "1.0.0")
    assert current is not None and current.version == "1.1.0"
    assert pinned is not None and pinned.status == "deprecated"
    # The previous release's move has its own history row and its own audit event.
    assert await rows(
        "select from_status, to_status, actor from control.registry_transitions where release_id = %s"
        " order by created_at, transition_id",
        first.release_id,
    ) == [
        ("draft", "validated", "system:validator"),
        ("validated", "security_review", "system:autoload"),
        ("security_review", "approved", "system:autoload"),
        ("approved", "active", "system:autoload"),
        ("active", "deprecated", "system:autoload"),
    ]


async def test_breaking_change_needs_major_bump(services: RegistryServices, tmp_path: Path) -> None:
    await install_packs(services, tmp_path, "valid_minimal")
    builder = PackBuilder(tmp_path / "packs" / "valid_minimal")
    bump_versions(builder.root, "1.1.0")
    builder.mutate("schemas/weather-current-input.json", lambda doc: doc["properties"].pop("units"))
    result = await submit(services, builder)
    assert result.status == "draft" and not result.report.valid
    breaking = [i for i in result.report.errors if i.rule == "V2" and "breaking change" in i.message]
    assert breaking and "property removed" in breaking[0].message and "1.0.0" in breaking[0].message
    # With the capability's major raised, the same removal is a new major and passes V2.
    builder.mutate(
        "capabilities/weather-current-read.yaml", lambda doc: doc["metadata"].update(version="2.0.0")
    )
    builder.mutate("pack.yaml", lambda doc: doc["metadata"].update(version="1.2.0"))
    bump = await submit(services, builder)
    assert not [i for i in bump.report.errors if "breaking change" in i.message]


async def test_revision_bumps_and_cache_reloads(
    services: RegistryServices, container: Container, tmp_path: Path
) -> None:
    clock = container.clock
    cache = RegistryCache(DatabaseSnapshotSource(container.engines), clock)
    first = await cache.current()
    assert first.revision == 0 and first.capability("weather.current.read") is None
    await install_packs(services, tmp_path, "valid_minimal")
    assert await revision() > 0
    # Another process made the change: this cache looks again when its interval is over, and not before.
    assert await cache.current() is first
    clock.advance(seconds=4)  # type: ignore[attr-defined]
    assert await cache.current() is first
    clock.advance(seconds=1.5)  # type: ignore[attr-defined]
    second = await cache.current()
    assert second.revision == await revision() and second.capability("weather.current.read") is not None
    # And a change in a cache's own process shows at once.
    services.cache.invalidate()
    assert (await services.cache.current()).capability("weather.current.read") is not None


async def test_evaluator_is_stored_and_served(
    services: RegistryServices, enable_pack: Callable[[str, str], Any], tmp_path: Path
) -> None:
    await install_packs(services, tmp_path, "valid_evaluator")
    [(kind, hash_)] = await rows(
        "select kind, contract_hash from control.registry_item_versions where kind = 'evaluator'"
    )
    assert kind == "evaluator" and len(hash_) == 64
    await enable_pack("acme", "valid_evaluator")
    snapshot = await services.cache.refresh()
    evaluator = snapshot.evaluator("sample.judge.unsupported_statement")
    assert (
        evaluator is not None
        and evaluator.status == "active"
        and evaluator.target_capability == "weather.current.read"
    )
    assert [e.evaluator_id for e in snapshot.evaluators_for("acme")] == ["sample.judge.unsupported_statement"]
    assert snapshot.evaluators_for("globex") == []


async def test_an_evaluators_contract_covers_its_target_failure_mode_shows_and_validation(
    services: RegistryServices, tmp_path: Path
) -> None:
    from aep.registry.contract_hash import contract_hash

    builder = pack_builder(tmp_path, "valid_evaluator")
    await submit(services, builder)
    [(stored,)] = await rows(
        "select contract_hash from control.registry_item_versions where kind = 'evaluator'"
    )
    spec = builder.load().of_kind("Evaluator")[0].raw["spec"]
    covered = {key: spec[key] for key in ("target", "failureMode", "shows", "validation")}
    assert stored == contract_hash(covered, None, None)
    assert stored != contract_hash(
        spec, None, None
    )  # the prompt's wording and the sampling are not the contract


async def test_model_profiles_have_pin_columns(container: Container) -> None:
    columns = await rows(
        "select column_name, data_type, is_nullable from information_schema.columns"
        " where table_schema = 'control' and table_name = 'model_profiles'"
        " and column_name in ('provider_model', 'retires_on') order by 1"
    )
    assert columns == [("provider_model", "text", "YES"), ("retires_on", "date", "YES")]
    async with control_session(container.engines) as conn:
        await conn.execute(
            insert(tables.model_profiles).values(
                name="chat-default", gateway_model="chat-default", purpose="chat"
            )
        )
    # The seven rows of the development seed are there too (WP-2.2); this test is about the row it adds.
    assert await rows(
        "select provider_model, retires_on from control.model_profiles where name = 'chat-default'"
    ) == [(None, None)]


async def test_transitions_are_audited(services: RegistryServices, tmp_path: Path) -> None:
    [pack] = (await install_packs(services, tmp_path, "valid_minimal")).packs
    events = await audit_rows("_platform", "registry.transition")
    moves = await rows("select from_status, to_status from control.registry_transitions order by created_at")
    assert [(e["details"]["from"], e["details"]["to"]) for e in events] == moves
    assert len(events) == 4
    assert {e["tenant_id"] for e in events} == {"_platform"}
    assert {(e["outcome"], e["target"]["id"]) for e in events} == {("success", pack.release_id)}
    assert [e["actor"][0]["id"] for e in events] == ["system:validator"] + ["system:autoload"] * 3
    # The activation's event says which revision it made.
    assert events[-1]["details"]["registry_revision"] == await revision()
    # Nothing of any tenant's trail: the platform's own rows are under `_platform`.
    assert await audit_rows("acme", "registry.transition") == []


async def test_suspended_item_not_resolvable(
    services: RegistryServices, people: RegistryServices, tmp_path: Path
) -> None:
    [pack] = (await install_packs(services, tmp_path, "valid_minimal")).packs
    await people.lifecycle.transition(
        pack.release_id, "suspended", operator("sub-operator", "platform.killswitch"), "provider breach"
    )
    assert await item_statuses(pack.release_id) == {"suspended"}
    snapshot = await services.cache.refresh()
    assert snapshot.capability("weather.current.read") is None
    with pytest.raises(PlatformError) as caught:
        snapshot.capability("weather.current.read", "1.0.0")
    assert caught.value.code == "capability.revoked"
    # Re-activation is by someone other than the person who suspended it, with a comment.
    with pytest.raises(PlatformError) as same:
        await people.lifecycle.transition(pack.release_id, "active", operator("sub-operator"), "all clear")
    assert same.value.details["rule"] == "reactivator_is_suspender"
    await people.lifecycle.transition(pack.release_id, "active", operator("sub-other"), "all clear")
    assert await item_statuses(pack.release_id) == {"active"}
    assert (await services.cache.refresh()).capability("weather.current.read") is not None


# --- who may do what, in the database
# ----------------------------------------------------------------------------


async def test_activation_by_a_person_is_refused_until_the_later_checks_exist(
    services: RegistryServices, tmp_path: Path
) -> None:
    result = await submit(services, pack_builder(tmp_path))
    await to_review(services, result.release_id)
    await services.lifecycle.transition(
        result.release_id, "approved", operator("sub-reviewer"), "ok, accepting K3"
    )
    with pytest.raises(PlatformError) as caught:
        await services.lifecycle.transition(result.release_id, "active", operator("sub-activator"))
    assert (caught.value.code, caught.value.details["reason"]) == (
        "conflict.state",
        "activation_preconditions",
    )
    assert caught.value.details["unmet"] == ["evaluation_runs_missing", "containment_report_missing"]
    assert await release_status(result.release_id) == "approved"
    assert await item_statuses(result.release_id) == {"approved"}
    # Outside dev and test the signature is one more thing that is not there to check.
    prod = services.lifecycle._checks  # the placeholder as built from the test settings
    assert await prod.unmet(ActivationContext(None, 0, operator("x"))) == ["containment_report_missing"]  # type: ignore[arg-type]


async def test_the_warnings_of_the_report_are_accepted_by_rule_id_in_the_review_comment(
    services: RegistryServices, tmp_path: Path
) -> None:
    result = await submit(services, pack_builder(tmp_path))
    assert {i.rule for i in result.report.warnings} == {"K3"}
    await to_review(services, result.release_id)
    with pytest.raises(PlatformError) as caught:
        await services.lifecycle.transition(
            result.release_id, "approved", operator("sub-reviewer"), "looks fine"
        )
    assert caught.value.details["reason"] == "warnings_not_accepted" and caught.value.details["rules"] == [
        "K3"
    ]
    assert await release_status(result.release_id) == "security_review"
    moved = await services.lifecycle.transition(
        result.release_id,
        "approved",
        operator("sub-reviewer"),
        "looks fine; K3 accepted",
        trust_tier="trusted_in_process",
    )
    assert (moved.release.status, moved.release.trust_tier, moved.release.reviewed_by) == (
        "approved",
        "trusted_in_process",
        "sub-reviewer",
    )
    assert moved.release.reviewed_at is not None


async def test_a_refused_move_changes_nothing_and_is_audited_as_denied(
    services: RegistryServices, tmp_path: Path
) -> None:
    result = await submit(services, pack_builder(tmp_path))
    await to_review(services, result.release_id)
    before = await revision(), await count_rows("control.registry_transitions")
    with pytest.raises(PlatformError) as caught:
        await services.lifecycle.transition(
            result.release_id, "approved", operator("sub-pipeline"), "approving my own, K3"
        )
    assert caught.value.code == "policy.denied"
    assert (await revision(), await count_rows("control.registry_transitions")) == before
    assert await release_status(result.release_id) == "security_review"
    denied = [e for e in await audit_rows("_platform", "registry.transition") if e["outcome"] == "denied"]
    assert [(e["subject_id"], e["details"]["reason"], e["details"]["to"]) for e in denied] == [
        ("sub-pipeline", "separation_of_duties", "approved")
    ]
    # An unknown release is `404`, and not audited as a denial of anything.
    with pytest.raises(PlatformError) as missing:
        await services.lifecycle.transition(
            "rel_00000000000000000000000000", "approved", operator("sub-reviewer"), "x"
        )
    assert missing.value.code == "resource.not_found"


async def test_the_transition_and_its_audit_event_commit_together(
    services: RegistryServices, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = await submit(services, pack_builder(tmp_path))
    audit = services.lifecycle._audit
    original = audit.emit

    async def failing(conn: Any, event: AuditEvent) -> Any:
        if event.event_type == "registry.transition":
            raise RuntimeError("the audit trail is unavailable")
        return await original(conn, event)

    monkeypatch.setattr(audit, "emit", failing)
    with pytest.raises(RuntimeError):
        await to_review(services, result.release_id, "sub-pipeline")
    monkeypatch.undo()
    assert await release_status(result.release_id) == "validated"
    assert await item_statuses(result.release_id) == {"validated"}
    assert (
        await count_rows("control.registry_transitions") == 1
    )  # only the installer's own, from the submission
    assert len(await audit_rows("_platform", "registry.transition")) == 1


async def test_two_concurrent_transitions_of_one_release_cannot_both_win(
    services: RegistryServices, tmp_path: Path
) -> None:
    result = await submit(services, pack_builder(tmp_path))
    await to_review(services, result.release_id)

    async def attempt(to: str, who: str) -> str:
        try:
            await services.lifecycle.transition(
                result.release_id, to, operator(who, "platform.registry.review"), "K3 accepted"
            )
        except PlatformError as exc:
            return f"{exc.code}:{exc.details.get('reason')}"
        return "moved"

    outcomes = await asyncio.gather(
        *(attempt(to, f"sub-{i}") for i, to in enumerate(["approved", "rejected"] * 4))
    )
    assert outcomes.count("moved") == 1
    assert set(outcomes) - {"moved"} == {"conflict.state:illegal_transition"}
    final = await release_status(result.release_id)
    assert final in ("approved", "rejected")
    # One move, one history row, one audit event.
    assert await rows(
        "select to_status from control.registry_transitions where from_status = 'security_review'"
    ) == [(final,)]
    moves = [
        e
        for e in await audit_rows("_platform", "registry.transition")
        if e["details"]["from"] == "security_review"
    ]
    assert len(moves) == 1
    assert await item_statuses(result.release_id) == {final}


async def test_two_concurrent_activations_of_one_packs_releases_leave_one_active(
    people: RegistryServices, tmp_path: Path
) -> None:
    # Two releases of one pack, both approved; both are activated at once.
    one = pack_builder(tmp_path / "one")
    two = pack_builder(tmp_path / "two")
    bump_versions(two.root, "1.1.0")
    # The directory of a pack is its id: `two` is a copy under another parent with the same name.
    first, second = await submit(people, one), await submit(people, two)
    for release_id in (first.release_id, second.release_id):
        await to_review(people, release_id, "sub-pipeline")
        await people.lifecycle.transition(release_id, "approved", operator("sub-reviewer"), "K3 accepted")

    async def activate(release_id: str) -> str:
        try:
            await people.lifecycle.transition(release_id, "active", operator("sub-activator"))
        except PlatformError as exc:
            return exc.code
        return "moved"

    outcomes = await asyncio.gather(activate(first.release_id), activate(second.release_id))
    assert outcomes == ["moved", "moved"]  # both are legal; the second deprecates the first, in turn
    statuses = {
        str(r[0])
        for r in await rows("select status from control.domain_pack_releases where status = 'active'")
    }
    assert statuses == {"active"}
    assert await count_rows("control.domain_pack_releases where status = 'active'") == 1
    assert (
        await count_rows("control.registry_item_versions where status = 'active' and kind = 'capability'")
        == 1
    )
    deprecated = await rows("select release_id from control.domain_pack_releases where status = 'deprecated'")
    assert len(deprecated) == 1


async def test_a_pack_another_pack_already_owns_is_a_collision_at_activation(
    services: RegistryServices, people: RegistryServices, tmp_path: Path
) -> None:
    """R4, checked again at activation: the validator saw nothing when both were only submitted."""
    mine = pack_builder(tmp_path / "a", "valid_minimal")
    theirs = pack_builder(tmp_path / "b", "valid_evaluator")  # the same weather items under another pack
    bump_versions(theirs.root, "1.1.0")  # at other versions: an item version is stored once, whoever owns it
    for judge in (theirs.root / "evaluations" / "evaluators").glob("*.yaml"):
        theirs.mutate(
            f"evaluations/evaluators/{judge.name}", lambda doc: doc["metadata"].update(version="1.0.0")
        )
    first, second = await submit(people, mine), await submit(people, theirs)
    assert first.report.valid and second.report.valid  # nothing was active yet
    await walk_to_active(people, first.release_id)
    await to_review(people, second.release_id)
    await people.lifecycle.transition(second.release_id, "approved", operator("sub-reviewer"), "K3 accepted")
    with pytest.raises(PlatformError) as caught:
        await people.lifecycle.transition(second.release_id, "active", operator("sub-activator"))
    assert (caught.value.code, caught.value.details["reason"]) == ("conflict.state", "collision")
    assert await release_status(second.release_id) == "approved"
    # And once the first is active, a new submission of the second is refused by the validator itself.
    third = await submit(people, pack_builder(tmp_path / "c", "valid_evaluator"))
    assert not third.report.valid and "R4" in {i.rule for i in third.report.errors}


async def test_a_release_cannot_be_deprecated_by_hand_or_retired_while_work_pins_it(
    people: RegistryServices, tmp_path: Path
) -> None:
    result = await submit(people, pack_builder(tmp_path))
    await walk_to_active(people, result.release_id)
    with pytest.raises(PlatformError) as caught:
        await people.lifecycle.transition(result.release_id, "deprecated", operator("sub-activator"))
    assert caught.value.details["reason"] == "no_newer_version_active"
    # Retiring needs a deprecated release; take it there by activating the next version.
    builder = PackBuilder(tmp_path / "valid_minimal")
    bump_versions(builder.root, "1.1.0")
    nxt = await submit(people, builder)
    await walk_to_active(people, nxt.release_id)
    assert await release_status(result.release_id) == "deprecated"

    class Pinned:
        async def in_flight(self, release_id: str) -> int:
            return 3

    people.lifecycle._pins = Pinned()
    with pytest.raises(PlatformError) as pinned:
        await people.lifecycle.transition(result.release_id, "retired", operator("sub-activator"))
    assert pinned.value.details == {"reason": "in_flight_workflows", "count": 3}
    with pytest.raises(PlatformError) as bare:
        await people.lifecycle.transition(
            result.release_id, "retired", operator("sub-activator"), "", force=True
        )
    assert bare.value.details["reason"] == "comment_required"
    await people.lifecycle.transition(
        result.release_id, "retired", operator("sub-activator"), "the owner agreed", force=True
    )
    assert await item_statuses(result.release_id) == {"retired"}
    with pytest.raises(PlatformError) as revoked:
        (await people.cache.refresh()).capability("weather.current.read", "1.0.0")
    assert revoked.value.code == "capability.revoked"


# --- the autoload ----------------------------------------------------------------------------------------


async def test_autoload_is_idempotent_and_never_undoes_a_decision(
    services: RegistryServices, people: RegistryServices, tmp_path: Path
) -> None:
    names = ["valid_minimal", "valid_knowledge"]
    packs = copy_packs(tmp_path, *names)
    first = await services.installer.autoload(packs, names)
    assert [p.outcome for p in first.packs] == ["installed", "installed"] and first.active() == names
    transitions = await count_rows("control.registry_transitions")
    again = await services.installer.autoload(packs, names)
    assert [p.outcome for p in again.packs] == ["unchanged", "unchanged"]
    assert await count_rows("control.registry_transitions") == transitions
    # A person suspends one; the autoload leaves it suspended.
    await people.lifecycle.transition(
        first.packs[0].release_id, "suspended", operator("sub-operator", "platform.killswitch"), "stop"
    )
    after = await services.installer.autoload(packs, names)
    assert [p.outcome for p in after.packs] == ["skipped:suspended", "unchanged"] and after.active() == [
        "valid_knowledge"
    ]
    assert await release_status(first.packs[0].release_id) == "suspended"


async def test_autoload_stops_at_a_missing_directory_before_it_writes_anything(
    services: RegistryServices, tmp_path: Path
) -> None:
    from aep.registry.installer import PackAutoloadError

    packs = copy_packs(tmp_path, "valid_minimal")
    with pytest.raises(PackAutoloadError, match="names 'valid_minimall' but there is no such directory"):
        await services.installer.autoload(packs, ["valid_minimal", "valid_minimall"])
    assert await count_rows("control.domain_packs") == 0  # not even the pack before the typo


async def test_autoload_stops_at_a_pack_that_does_not_validate_and_at_a_changed_version(
    services: RegistryServices, tmp_path: Path
) -> None:
    from aep.registry.installer import PackAutoloadError

    packs = copy_packs(tmp_path, "valid_minimal")
    (packs / "valid_minimal" / "schemas" / "weather-current-input.json").unlink()
    with pytest.raises(PackAutoloadError, match=r"does not validate .* V3"):
        await services.installer.autoload(packs, ["valid_minimal"])
    assert await count_rows("control.domain_packs") == 0  # nothing of a pack that does not validate is kept
    # A pack edited on disk without raising its version is not a new release: the registry says so.
    fixed = copy_packs(tmp_path / "again", "valid_minimal")
    await services.installer.autoload(fixed, ["valid_minimal"])
    PackBuilder(fixed / "valid_minimal").write_text("templates/weather-current.md.j2", "Edited.\n")
    with pytest.raises(PackAutoloadError, match=r"raise `metadata\.version`"):
        await services.installer.autoload(fixed, ["valid_minimal"])


async def test_autoload_is_refused_outside_dev_and_test(container: Container, tmp_path: Path) -> None:
    from aep.registry.installer import PackAutoloadError

    prod = build_registry(
        container.engines,
        container.settings.model_copy(update={"env": "staging", "registry_auto_approve": False}),
        container.clock,
        container.audit,
    )
    with pytest.raises(PackAutoloadError, match="AEP_REGISTRY_AUTO_APPROVE"):
        await prod.installer.autoload(copy_packs(tmp_path, "valid_minimal"), ["valid_minimal"])
    assert await count_rows("control.domain_packs") == 0
    assert (await prod.installer.autoload(tmp_path, [])).packs == ()  # nothing named, nothing to refuse


# --- reinstating: back to the last good release (08 §9, §10.1) ---

# --- reinstating: back to the last good release (08 §9, §10.1) ---


class Refusing:
    """The activation checks of a deployment that could not activate the release today."""

    async def unmet(self, context: ActivationContext) -> list[str]:
        return ["signature_not_verified"]


async def two_releases(
    services: RegistryServices,
    people: RegistryServices,
    tmp_path: Path,
    *,
    suspend_second: bool = True,
    enable: Callable[..., Any] | None = None,
) -> tuple[str, str]:
    """v1 active, then v2 active (v1 deprecated), then v2 suspended by the kill switch."""
    [first] = (await install_packs(services, tmp_path, "valid_minimal")).packs
    if enable is not None:
        await enable("acme", "valid_minimal")
    bumped = second_release(tmp_path, "valid_minimal")
    [second] = (await services.installer.autoload(bumped, ["valid_minimal"])).packs
    if suspend_second:
        await people.lifecycle.transition(
            second.release_id, "suspended", operator("sub-operator", "platform.killswitch"), "bad release"
        )
    return first.release_id, second.release_id


async def test_reinstate_returns_to_the_previous_release(
    services: RegistryServices, people: RegistryServices, tmp_path: Path, enable_pack: Callable[..., Any]
) -> None:
    v1, v2 = await two_releases(services, people, tmp_path, enable=enable_pack)
    assert (await release_status(v1), await release_status(v2)) == ("deprecated", "suspended")
    before = await revision()
    result = await people.lifecycle.transition(
        v1, "active", operator("sub-activator", "platform.registry.activate"), "back to the last good one"
    )
    assert result.from_status == "deprecated" and result.superseded is None
    assert (await release_status(v1), await release_status(v2)) == ("active", "suspended")
    assert await item_statuses(v1) == {"active"} and await item_statuses(v2) == {"suspended"}
    assert await revision() > before
    snapshot = await services.cache.refresh()
    served = snapshot.capability("weather.current.read")
    assert served is not None and served.version == "1.0.0"
    assert [c.version for c in snapshot.capabilities_for("acme")] == ["1.0.0"]
    [event] = [
        e
        for e in await audit_rows("_platform", "registry.transition")
        if e["details"]["from"] == "deprecated" and e["details"]["to"] == "active"
    ]
    assert event["details"]["version"] == "1.0.0" and event["details"]["has_comment"] is True
    # The suspended release keeps its own exits: it was never good, so it was not deprecated by this.
    assert await release_status(v2) == "suspended"


async def test_reinstate_is_refused_while_another_release_is_active(
    services: RegistryServices, people: RegistryServices, tmp_path: Path
) -> None:
    v1, v2 = await two_releases(services, people, tmp_path, suspend_second=False)
    with pytest.raises(PlatformError) as caught:
        await people.lifecycle.transition(v1, "active", operator("sub-activator"), "back")
    assert (caught.value.code, caught.value.details["reason"]) == ("conflict.state", "another_release_active")
    assert caught.value.details["release_id"] == v2
    assert (await release_status(v1), await release_status(v2)) == ("deprecated", "active")


async def test_reinstate_needs_the_activation_permission_and_a_comment(
    services: RegistryServices, people: RegistryServices, tmp_path: Path
) -> None:
    v1, _ = await two_releases(services, people, tmp_path)
    with pytest.raises(PlatformError) as no_permission:
        await people.lifecycle.transition(v1, "active", operator("sub-x", "platform.registry.review"), "back")
    assert no_permission.value.details["reason"] == "permission"
    with pytest.raises(PlatformError) as no_comment:
        await people.lifecycle.transition(v1, "active", operator("sub-activator"), "  ")
    assert no_comment.value.details["reason"] == "comment_required"
    machine = TransitionActor("svc", "acme", frozenset(ALL_REGISTRY), "service")
    with pytest.raises(PlatformError) as by_machine:
        await people.lifecycle.transition(v1, "active", machine, "back")
    assert by_machine.value.details["reason"] == "service.not_permitted"
    assert await release_status(v1) == "deprecated"


async def test_reinstate_reruns_the_activation_checks(
    services: RegistryServices, people: RegistryServices, container: Container, tmp_path: Path
) -> None:
    v1, v2 = await two_releases(services, people, tmp_path)
    strict = build_registry(
        container.engines, container.settings, container.clock, container.audit, checks=Refusing()
    )
    with pytest.raises(PlatformError) as caught:
        await strict.lifecycle.transition(v1, "active", operator("sub-activator"), "back")
    assert (caught.value.code, caught.value.details["reason"]) == (
        "conflict.state",
        "activation_preconditions",
    )
    assert caught.value.details["unmet"] == ["signature_not_verified"]
    assert (await release_status(v1), await release_status(v2)) == ("deprecated", "suspended")


async def test_a_retired_release_cannot_be_reinstated(
    services: RegistryServices, people: RegistryServices, tmp_path: Path
) -> None:
    v1, _ = await two_releases(services, people, tmp_path)
    await people.lifecycle.transition(v1, "retired", operator("sub-activator"), "")
    with pytest.raises(PlatformError) as caught:
        await people.lifecycle.transition(v1, "active", operator("sub-activator"), "back")
    assert caught.value.details["reason"] == "illegal_transition"
    assert await release_status(v1) == "retired"


async def test_reinstate_and_lift_cannot_both_win(
    services: RegistryServices, people: RegistryServices, tmp_path: Path
) -> None:
    v1, v2 = await two_releases(services, people, tmp_path)

    async def attempt(release_id: str, who: str) -> str:
        try:
            await people.lifecycle.transition(release_id, "active", operator(who), "decided")
        except PlatformError as exc:
            return f"{exc.code}:{exc.details.get('reason')}"
        return "moved"

    outcomes = await asyncio.gather(
        attempt(v1, "sub-a"), attempt(v2, "sub-b"), attempt(v1, "sub-c"), attempt(v2, "sub-d")
    )
    assert outcomes.count("moved") == 1
    assert set(outcomes) - {"moved"} <= {
        "conflict.state:another_release_active",
        "conflict.state:illegal_transition",
    }
    assert await count_rows("control.domain_pack_releases where status = 'active'") == 1
    assert (
        await count_rows("control.registry_item_versions where status = 'active' and kind = 'capability'")
        == 1
    )
