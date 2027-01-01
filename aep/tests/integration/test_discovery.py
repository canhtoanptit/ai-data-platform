"""Discovery and pack enabling, through HTTP against the database as the platform's own roles (WP-1.3).

A capability is discovered only inside two scopes — the caller's tenant (the packs it has enabled, at their
active release) and the caller's own permissions — and a capability outside either is absent, never marked.
Each scope has a case that holds the other constant. The packs are the fixture packs (`sample_pack`, which
the work package's table names for the seed test, is WP-1.4's).
"""

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from typer.testing import CliRunner

from aep.cli import app as cli
from aep.common.settings import Settings
from aep.devtools.seed import seed
from aep.runtime.container import Container
from aep.storage.engine import Engines
from tests.conftest import AuditWritten, TokenHeaders
from tests.support.audit_rows import audit_rows
from tests.support.db import admin_conn, count
from tests.support.determinism import FixedClock
from tests.support.packs import PackBuilder, pack_builder
from tests.support.registry import EnablePack, bump_versions, copy_packs, install_packs
from tests.support.tokens import TokenFactory, bearer, organization_entry

pytestmark = pytest.mark.integration

EMPLOYEE_ONLY = ["employee"]


def entry(alias: str, *roles: str) -> dict[str, Any]:
    """An organization entry with any role names at all (the realm's groups are not needed for a role)."""
    return {
        "id": "00000000-0000-0000-0000-000000000000",
        "groups": [],
        "realm_access": {"roles": list(roles)},
    }


def as_roles(token_headers: TokenHeaders, tenant: str, *roles: str) -> dict[str, str]:
    return token_headers("alice", tenant, organization={tenant: entry(tenant, *roles)})


async def listed(client: httpx.AsyncClient, headers: dict[str, str], **query: str) -> list[str]:
    response = await client.get("/v1/capabilities", headers=headers, params=query)
    assert response.status_code == 200, response.text
    return [item["capability_id"] for item in response.json()]


async def permissions_of(client: httpx.AsyncClient, headers: dict[str, str]) -> list[str]:
    response = await client.get("/v1/me", headers=headers)
    assert response.status_code == 200, response.text
    permissions: list[str] = response.json()["permissions"]
    return permissions


Bind = Callable[..., Awaitable[None]]


@pytest.fixture
def bind(container: Container) -> Bind:
    """A binding written by another process: the row, the registry revision it bumps, and the time this
    process's cache takes to look (the poll interval): what a second process would see."""

    async def bind(tenant: str, principal: str, permission: str, source: str = "tenant_admin") -> None:
        async with admin_conn() as conn:
            await conn.execute(
                "insert into control.role_bindings (tenant_id, principal, permission, source, changed_by)"
                " values (%s, %s, %s, %s, 'sub:test') on conflict do nothing",
                [tenant, principal, permission, source],
            )
            await conn.execute("update control.registry_revision set revision = revision + 1")
        container.clock.advance(seconds=5.5)  # type: ignore[attr-defined]

    return bind


async def pack_bindings(tenant: str, pack_id: str) -> list[tuple[str, str, str]]:
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select principal, permission, status from control.role_bindings"
            " where tenant_id = %s and source = 'pack' and pack_id = %s order by 1, 2",
            [tenant, pack_id],
        )
        return [(str(a), str(b), str(c)) for a, b, c in await cursor.fetchall()]


@pytest.fixture
async def weather(container: Container, enable_pack: EnablePack, tmp_path: Path) -> None:
    """`valid_minimal` installed and active, enabled for acme and for nobody else."""
    await install_packs(container.registry, tmp_path, "valid_minimal")
    await enable_pack("acme", "valid_minimal")


# --- the two scopes
# -------------------------------------------------------------------------------------------------


async def test_discovery_is_tenant_and_subject_scoped(
    client: httpx.AsyncClient, token_headers: TokenHeaders, weather: None
) -> None:
    # alice (acme, employee): the pack is enabled in her tenant and her role holds its permission.
    assert await listed(client, token_headers("alice")) == ["weather.current.read"]
    # dave (globex): the pack is not enabled there.
    assert await listed(client, token_headers("dave")) == []
    # An acme user without the permission: the pack is enabled in her tenant, her roles do not hold it.
    no_permission = as_roles(token_headers, "acme", "hr_staff")
    assert await permissions_of(client, no_permission) == []
    assert await listed(client, no_permission) == []
    # No filter brings it back: absent is absent.
    assert await listed(client, no_permission, q="weather", domain="weather", tag="weather") == []


async def test_the_tenant_scope_holds_the_permission_constant(
    bind: Bind, client: httpx.AsyncClient, token_headers: TokenHeaders, weather: None
) -> None:
    """dave holds `weather.read` — a binding of his own tenant gives it — and still does not see the
    capability, because his tenant has not enabled the pack."""
    await bind("globex", "role:employee", "weather.read")
    dave = token_headers("dave")
    assert "weather.read" in await permissions_of(client, dave)
    assert await listed(client, dave) == []
    assert (await client.get("/v1/capabilities/weather.current.read", headers=dave)).status_code == 404


async def test_the_subject_scope_holds_the_tenant_constant(
    bind: Bind, client: httpx.AsyncClient, token_headers: TokenHeaders, weather: None
) -> None:
    """Same tenant, same pack, same registry: the answer follows the caller's permissions alone."""
    assert await listed(client, as_roles(token_headers, "acme", "employee")) == ["weather.current.read"]
    assert await listed(client, as_roles(token_headers, "acme", "procurement_requester")) == []
    await bind("acme", "role:procurement_requester", "weather.read")
    assert await listed(client, as_roles(token_headers, "acme", "procurement_requester")) == [
        "weather.current.read"
    ]


async def test_a_capability_is_listed_at_the_active_release_only(
    client: httpx.AsyncClient,
    token_headers: TokenHeaders,
    container: Container,
    tmp_path: Path,
    weather: None,
) -> None:
    packs = tmp_path / "packs"
    bump_versions(packs / "valid_minimal", "1.1.0")
    await container.registry.installer.autoload(packs, ["valid_minimal"])
    response = await client.get("/v1/capabilities", headers=token_headers("alice"))
    assert [(c["capability_id"], c["version"]) for c in response.json()] == [
        ("weather.current.read", "1.1.0")
    ]


async def test_an_item_a_tenant_switched_off_is_absent_for_that_tenant_only(
    client: httpx.AsyncClient,
    token_headers: TokenHeaders,
    container: Container,
    enable_pack: EnablePack,
    weather: None,
) -> None:
    await enable_pack("globex", "valid_minimal")
    async with admin_conn() as conn:
        await conn.execute(
            "insert into control.tenant_capability_overrides (tenant_id, capability_id, enabled, updated_by)"
            " values ('acme', 'weather.current.read', false, 'sub:test')"
        )
    container.registry.cache.invalidate()
    assert await listed(client, token_headers("alice")) == []
    assert await listed(client, token_headers("dave")) == ["weather.current.read"]


async def test_unlisted_capability_is_404_not_403(
    client: httpx.AsyncClient, token_headers: TokenHeaders, weather: None
) -> None:
    unauthorised = await client.get(
        "/v1/capabilities/weather.current.read", headers=as_roles(token_headers, "acme", "hr_staff")
    )
    other_tenant = await client.get("/v1/capabilities/weather.current.read", headers=token_headers("dave"))
    unknown = await client.get("/v1/capabilities/no.such.capability", headers=token_headers("alice"))
    for response in (unauthorised, other_tenant, unknown):
        assert response.status_code == 404
        assert response.json()["code"] == "resource.not_found"
    # Nothing tells "exists but not for you" from "does not exist": the bodies differ only in the request ids.
    bodies = [
        {k: v for k, v in r.json().items() if k not in ("request_id", "trace_id")}
        for r in (unauthorised, other_tenant, unknown)
    ]
    assert bodies[0] == bodies[1] == bodies[2]
    allowed = await client.get("/v1/capabilities/weather.current.read", headers=token_headers("alice"))
    assert allowed.status_code == 200
    body = allowed.json()
    assert body["capability_id"] == "weather.current.read" and body["input_schema"]["type"] == "object"
    assert set(body) == {
        "capability_id", "version", "title", "description", "domain", "execution_type", "risk_tier",
        "side_effect", "tags", "input_schema", "output_schema",
    }  # fmt: skip


async def test_internal_capabilities_are_hidden(
    client: httpx.AsyncClient,
    token_headers: TokenHeaders,
    container: Container,
    enable_pack: EnablePack,
    tmp_path: Path,
) -> None:
    await install_packs(container.registry, tmp_path, "valid_action")
    await enable_pack("acme", "valid_action")
    agent = as_roles(token_headers, "acme", "collections_agent", "collections_team_lead")
    held = await permissions_of(client, agent)
    assert {"collections.case.read", "collections.advice.read", "collections.promises.write"} <= set(held)
    visible = await listed(client, agent)
    assert visible == ["collections.case.advise", "collections.promise.record"]
    # `collections.case.read` is `routable: false` and its permission is held: it is still not discoverable.
    for internal in ("collections.case.read", "collections.promise.find", "collections.promise.create"):
        assert (await client.get(f"/v1/capabilities/{internal}", headers=agent)).status_code == 404
    # The agent behind a visible capability is listed, and only for someone who can reach it.
    agents = await client.get("/v1/agents", headers=agent)
    assert [a["agent_id"] for a in agents.json()] == ["collections.case_advisor"]
    assert set(agents.json()[0]) == {"agent_id", "version", "title", "description", "purpose"}
    assert (await client.get("/v1/agents", headers=token_headers("alice"))).json() == []
    assert (await client.get("/v1/agents", headers=token_headers("dave"))).json() == []


async def test_filters_narrow_what_is_discoverable(
    client: httpx.AsyncClient,
    token_headers: TokenHeaders,
    container: Container,
    enable_pack: EnablePack,
    tmp_path: Path,
) -> None:
    await install_packs(container.registry, tmp_path, "valid_minimal", "valid_knowledge")
    await enable_pack("acme", "valid_minimal")
    await enable_pack("acme", "valid_knowledge")
    alice = token_headers("alice")
    assert sorted(await listed(client, alice)) == [
        "kb.collections.search",
        "kb.policies.search",
        "weather.current.read",
    ]
    assert await listed(client, alice, domain="weather") == ["weather.current.read"]
    assert await listed(client, alice, q="POLICIES") == ["kb.policies.search"]
    assert await listed(client, alice, tag="no-such-tag") == []


# --- enabling and the role bindings it seeds
# -------------------------------------------------------------------------


async def test_enabling_pack_seeds_role_bindings(
    client: httpx.AsyncClient,
    token_headers: TokenHeaders,
    container: Container,
    enable_pack: EnablePack,
    tmp_path: Path,
) -> None:
    await install_packs(container.registry, tmp_path, "valid_minimal")
    alice = token_headers("alice")
    assert "weather.read" not in await permissions_of(client, alice)
    await enable_pack("acme", "valid_minimal")
    assert await pack_bindings("acme", "valid_minimal") == [("role:employee", "weather.read", "active")]
    assert "weather.read" in await permissions_of(client, alice)
    # A pack's bindings are a pack's: no other tenant has them.
    assert await pack_bindings("globex", "valid_minimal") == []
    # Disabled, the rows stay and grant nothing.
    assert await container.registry.installer.disable("acme", "valid_minimal", "system:test")
    assert await pack_bindings("acme", "valid_minimal") == [("role:employee", "weather.read", "active")]
    assert "weather.read" not in await permissions_of(client, alice)
    assert await listed(client, alice) == []
    # Enabled again, they grant again.
    await enable_pack("acme", "valid_minimal")
    assert "weather.read" in await permissions_of(client, alice)
    assert await listed(client, alice) == ["weather.current.read"]
    # Disabling what is not enabled changes nothing and says so.
    assert not await container.registry.installer.disable("globex", "valid_minimal", "system:test")
    events = [e["details"] for e in await audit_rows("acme", "tenant.pack_changed")]
    assert [(e["enabled"], e.get("seeded")) for e in events] == [(True, 1), (False, None), (True, 0)]
    assert [e["details"]["added"] for e in await audit_rows("acme", "tenant.role_bindings_changed")] == [
        [{"principal": "role:employee", "permission": "weather.read"}]
    ]


async def test_enabling_is_all_or_nothing(
    container: Container, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await install_packs(container.registry, tmp_path, "valid_knowledge")
    repository = container.registry.repository
    original = repository.seed_default_bindings

    async def failing(conn: Any, **kwargs: Any) -> Any:
        await original(conn, **kwargs)  # the rows are written; then the transaction fails
        raise RuntimeError("the connection dropped")

    monkeypatch.setattr(repository, "seed_default_bindings", failing)
    with pytest.raises(RuntimeError):
        await container.registry.installer.enable("acme", "valid_knowledge", "system:test")
    monkeypatch.undo()
    # No row of `tenant_packs`, no binding, no revision bump, no audit event: not half enabled.
    assert await pack_bindings("acme", "valid_knowledge") == []
    async with admin_conn() as conn:
        assert await count(conn, "select count(*) from control.tenant_packs") == 0
        assert await count(conn, "select count(*) from audit.audit_events where tenant_id = 'acme'") == 0
    assert (await container.registry.cache.refresh()).enabled_packs("acme") == frozenset()


async def test_enabling_a_pack_that_is_not_active_or_not_there_is_refused(container: Container) -> None:
    from aep.common.errors import PlatformError

    for pack in ("no_such_pack",):
        with pytest.raises(PlatformError) as caught:
            await container.registry.installer.enable("acme", pack, "system:test")
        assert caught.value.code == "resource.not_found"
    with pytest.raises(PlatformError) as unknown:
        await container.registry.installer.enable("no-such-tenant", "no_such_pack", "system:test")
    assert unknown.value.code == "resource.not_found"


async def test_suppressed_default_survives_reenable_and_upgrade(
    client: httpx.AsyncClient,
    token_headers: TokenHeaders,
    container: Container,
    enable_pack: EnablePack,
    tmp_path: Path,
    weather: None,
) -> None:
    alice = token_headers("alice")
    assert await listed(client, alice) == ["weather.current.read"]
    async with admin_conn() as conn:  # the tenant's access administrator suppresses the pack's default
        await conn.execute(
            "update control.role_bindings set status = 'suppressed'"
            " where tenant_id = 'acme' and source = 'pack'"
        )
    container.permissions.invalidate()
    assert await listed(client, alice) == [] and "weather.read" not in await permissions_of(client, alice)
    # Disable and enable again: the row keeps its status.
    await container.registry.installer.disable("acme", "valid_minimal", "system:test")
    await enable_pack("acme", "valid_minimal")
    assert await pack_bindings("acme", "valid_minimal") == [("role:employee", "weather.read", "suppressed")]
    assert await listed(client, alice) == []
    # Upgrade: a new release states the same default again; it stays suppressed and grants nothing.
    packs = tmp_path / "packs"
    bump_versions(packs / "valid_minimal", "1.1.0")
    await container.registry.installer.autoload(packs, ["valid_minimal"])
    assert await pack_bindings("acme", "valid_minimal") == [("role:employee", "weather.read", "suppressed")]
    assert await listed(client, alice) == [] and "weather.read" not in await permissions_of(client, alice)
    # Nothing was added by the upgrade, so nothing is said about it (the enable above is the only event).
    changes = await audit_rows("acme", "tenant.role_bindings_changed")
    assert [e["details"]["version"] for e in changes] == ["1.0.0"]


async def test_permission_wildcard(
    bind: Bind,
    client: httpx.AsyncClient,
    token_headers: TokenHeaders,
    container: Container,
    enable_pack: EnablePack,
    tmp_path: Path,
) -> None:
    await install_packs(container.registry, tmp_path, "valid_knowledge")
    await enable_pack("acme", "valid_knowledge")
    requester = as_roles(token_headers, "acme", "procurement_requester")
    assert await listed(client, requester) == []
    await bind("acme", "role:procurement_requester", "kb.*")
    assert "kb.*" in await permissions_of(client, requester)
    # `kb.*` grants `kb.general.read` and `kb.collections.read`, which gate the two capabilities.
    assert sorted(await listed(client, requester)) == ["kb.collections.search", "kb.policies.search"]
    # It is a prefix and not a pattern: another domain's permission is not granted by it.
    await bind("acme", "role:hr_staff", "kbx.*")
    assert await listed(client, as_roles(token_headers, "acme", "hr_staff")) == []


async def test_service_principal_binding(
    bind: Bind, client: httpx.AsyncClient, tokens: TokenFactory, token_headers: TokenHeaders, weather: None
) -> None:
    async with admin_conn() as conn:
        await conn.execute(
            "insert into control.service_clients (client_id, tenant_id, purpose, changed_by)"
            " values ('other-sync', 'acme', 'another pipeline', 'sub:test')"
        )
    await bind("acme", "service:kb-sync-acme", "weather.read")
    mine = bearer(tokens.mint_service("kb-sync-acme"))
    other = bearer(tokens.mint_service("other-sync", roles=[]))
    # The binding is the client's: it, and nobody else — not another client of the tenant with the same
    # role, and not a person.
    assert await listed(client, mine) == ["weather.current.read"]
    assert await listed(client, other) == []
    assert "weather.read" not in await permissions_of(client, other)
    assert await listed(client, as_roles(token_headers, "acme", "hr_staff")) == []
    assert "weather.read" in await permissions_of(client, mine)


async def test_the_operator_plane_is_the_operator_tenants(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    carol = await permissions_of(client, token_headers("carol"))
    # The seed binds `platform_admin` to `platform.registry.*`, the kill switch and the tenant list.
    assert {"platform.registry.*", "platform.killswitch", "platform.tenants.manage"} <= set(carol)
    grace = await permissions_of(client, token_headers("grace"))
    assert not any(
        p.startswith("platform.registry") or p in ("platform.killswitch", "platform.tenants.manage")
        for p in grace
    )
    assert (await client.get("/v1/me", headers=token_headers("carol"))).json()["plane"] == "operator"
    assert (await client.get("/v1/me", headers=token_headers("grace"))).json()["plane"] == "tenant"


# --- enabling through the interface: the refusal when a default is sensitive
# ----------------------------------------


async def put_pack(
    client: httpx.AsyncClient, headers: dict[str, str], tenant: str, pack: str, enabled: bool = True
) -> httpx.Response:
    return await client.put(
        f"/v1/admin/tenants/{tenant}/packs/{pack}", headers=headers, json={"enabled": enabled}
    )


async def test_enable_refused_when_a_default_is_sensitive(
    client: httpx.AsyncClient, token_headers: TokenHeaders, container: Container, tmp_path: Path
) -> None:
    flagged = pack_builder(tmp_path / "flagged", "valid_semantic")
    flagged.mutate(
        "pack.yaml",
        lambda doc: doc["spec"]["roleBindings"].append(
            {"principal": "role:collections_lead", "permissions": ["collections.pii.read_all"]}
        ),
    )
    packs = copy_packs(tmp_path, "valid_action")
    # a pack whose default carries the flag, and one whose default is sensitive only through its R3 capability
    import shutil

    shutil.copytree(flagged.root, packs / "valid_semantic")
    await container.registry.installer.autoload(packs, ["valid_action", "valid_semantic"])
    carol = token_headers("carol")
    # WP-1.5 turned WP-1.3's refusal (`409 needs_second_person`) into a change held for a second person: one
    # operator alone still enables nothing that hands out a sensitive permission.
    for pack in ("valid_action", "valid_semantic"):
        response = await put_pack(client, carol, "acme", pack)
        assert response.status_code == 202, response.text
        summary = response.json()["summary"]
        assert response.json()["change_id"].startswith("chg_") and summary["pack_id"] == pack
        assert summary["sensitive_defaults"], summary
        assert await pack_bindings("acme", pack) == []  # nothing seeded
    async with admin_conn() as conn:
        assert await count(conn, "select count(*) from control.tenant_packs") == 0
        assert await count(conn, "select count(*) from control.admin_changes where status = 'pending'") == 2
    # The installer called directly is the act itself: it seeds everything, for the tests that are not about
    # this.
    result = await container.registry.installer.enable("acme", "valid_action", "system:test")
    assert result.seeded == 3 and len(await pack_bindings("acme", "valid_action")) == 3


async def test_enabling_a_plain_pack_through_the_interface_seeds_and_audits(
    client: httpx.AsyncClient, token_headers: TokenHeaders, container: Container, tmp_path: Path
) -> None:
    await install_packs(container.registry, tmp_path, "valid_minimal")
    response = await put_pack(client, token_headers("carol"), "globex", "valid_minimal")
    assert response.status_code == 200, response.text
    assert (
        response.json()["enabled"]
        and response.json()["seeded"] == 1
        and response.json()["version"] == "1.0.0"
    )
    assert await listed(client, token_headers("dave")) == ["weather.current.read"]
    [event] = await audit_rows("globex", "tenant.pack_changed")
    assert event["actor"][0] == {
        "type": "user",
        "id": "0089c6dd-b740-47d8-85c9-78336aa12bf6",
        "version": None,
    }
    # The tenant switches it off itself, at once: grace administers globex.
    response = await put_pack(client, token_headers("grace"), "globex", "valid_minimal", enabled=False)
    assert response.status_code == 200 and response.json()["enabled"] is False
    assert await listed(client, token_headers("dave")) == []


# --- upgrades: what a new release does in the tenants that have the pack
# --------------------------------------------


async def test_upgrade_audits_new_defaults_in_each_tenant(
    container: Container, enable_pack: EnablePack, tmp_path: Path
) -> None:
    await install_packs(container.registry, tmp_path, "valid_minimal")
    for tenant in ("acme", "globex"):
        await enable_pack(tenant, "valid_minimal")
    packs = tmp_path / "packs"
    builder = PackBuilder(packs / "valid_minimal")
    bump_versions(builder.root, "1.1.0")
    builder.mutate(
        "pack.yaml",
        lambda doc: doc["spec"]["roleBindings"].append(
            {"principal": "role:procurement_requester", "permissions": ["weather.read"]}
        ),
    )
    [loaded] = (await container.registry.installer.autoload(packs, ["valid_minimal"])).packs
    for tenant in ("acme", "globex"):
        assert await pack_bindings(tenant, "valid_minimal") == [
            ("role:employee", "weather.read", "active"),
            ("role:procurement_requester", "weather.read", "active"),
        ]
        upgrade = [
            e
            for e in await audit_rows(tenant, "tenant.role_bindings_changed")
            if e["details"]["version"] == "1.1.0"
        ]
        assert len(upgrade) == 1, tenant
        assert upgrade[0]["details"]["source"] == "pack"
        assert upgrade[0]["details"]["release_id"] == loaded.release_id
        assert upgrade[0]["details"]["added"] == [
            {"principal": "role:procurement_requester", "permission": "weather.read"}
        ]
    # A tenant that does not have the pack is not told about it.
    async with admin_conn() as conn:
        await conn.execute(
            "insert into control.tenants (tenant_id, display_name, status)"
            " values ('initech', 'Initech', 'active')"
        )
    assert await audit_rows("initech", "tenant.role_bindings_changed") == []
    # Re-running the same sync changes nothing: the defaults are there.
    after = container.registry.cache
    snapshot = await after.refresh()
    sync = container.registry.lifecycle._follow_up
    assert sync is not None and loaded.pack_id == "valid_minimal"
    release = await _release(loaded.release_id, container)
    await sync.sync_tenant("acme", release, snapshot, snapshot, "system:test")  # type: ignore[attr-defined]
    assert (
        len(
            [
                e
                for e in await audit_rows("acme", "tenant.role_bindings_changed")
                if e["details"]["version"] == "1.1.0"
            ]
        )
        == 1
    )


async def _release(release_id: str, container: Container) -> Any:
    from aep.storage.session import PLATFORM_TENANT, control_session

    async with control_session(container.engines, PLATFORM_TENANT) as conn:
        return await container.registry.repository.get_release(conn, release_id)


def _gate_by_case_read(builder: PackBuilder) -> None:
    """`valid_action` with the two tier R3 capabilities behind `collections.case.read` instead of
    `collections.promises.write`: a release before the one that moves them (a changed permission is a breaking
    change, so it raises their major version). `collections.promises.write` then gates R2 writes only."""
    for name in ("promise-create", "promise-record"):
        builder.mutate(
            f"capabilities/{name}.yaml",
            lambda doc: doc["spec"]["authorization"].update(permission="collections.case.read"),
        )


async def test_upgrade_reports_bindings_that_became_sensitive(
    bind: Bind,
    client: httpx.AsyncClient,
    token_headers: TokenHeaders,
    container: Container,
    enable_pack: EnablePack,
    tmp_path: Path,
) -> None:
    before = pack_builder(tmp_path / "v1", "valid_action")
    _gate_by_case_read(before)
    assert before.validate().valid
    packs = tmp_path / "packs"
    packs.mkdir()
    import shutil

    shutil.copytree(before.root, packs / "valid_action")
    await container.registry.installer.autoload(packs, ["valid_action"])
    await enable_pack("acme", "valid_action")
    # Until the next release `collections.promises.write` gates R2 writes only: not sensitive. A broad role
    # holds it too, bound by the tenant itself.
    await bind("acme", "role:employee", "collections.promises.write")
    employee = token_headers("alice")
    assert "collections.promises.write" in await permissions_of(client, employee)
    assert await audit_rows("acme", "access.binding_became_sensitive") == []
    # The release that puts the tier R3 capabilities behind it: their major versions rise with the permission
    # they ask for (a changed permission is a breaking change, ADR-004).
    shutil.rmtree(packs / "valid_action")
    after = pack_builder(tmp_path / "v2", "valid_action")
    bump_versions(after.root, "1.1.0")
    for name in ("promise-create", "promise-record"):
        after.mutate(f"capabilities/{name}.yaml", lambda doc: doc["metadata"].update(version="2.0.0"))
    shutil.copytree(after.root, packs / "valid_action")
    [loaded] = (await container.registry.installer.autoload(packs, ["valid_action"])).packs
    assert loaded.outcome == "installed"
    events = await audit_rows("acme", "access.binding_became_sensitive")
    assert sorted(
        (e["details"]["principal"], e["details"]["permission"], e["details"]["broad"]) for e in events
    ) == [
        ("role:collections_team_lead", "collections.promises.write", False),
        ("role:employee", "collections.promises.write", True),
    ]
    assert {e["details"]["release_id"] for e in events} == {loaded.release_id}
    # Nothing was suspended: the bindings still grant.
    assert "collections.promises.write" in await permissions_of(client, employee)
    async with admin_conn() as conn:
        assert (
            await count(
                conn,
                "select count(*) from control.role_bindings"
                " where status <> 'active' and source <> 'platform'",
            )
            == 0
        )
    # A tenant that did not bind it is told nothing.
    assert await audit_rows("globex", "access.binding_became_sensitive") == []


# --- the seed
# ---------------------------------------------------------------------------------------------------


def _seed_settings(db: Settings, packs: Path, names: list[str]) -> Settings:
    return db.model_copy(update={"packs_dir": str(packs), "packs_autoload": names})


async def test_seed_installs_then_enables_autoloaded_packs(
    db: Settings, clean_db: Settings, tmp_path: Path
) -> None:
    """With `valid_minimal` standing in for `sample_pack`, which WP-1.4 creates: the seed leaves the pack
    active and enabled for `acme` and not for `globex`."""
    packs = copy_packs(tmp_path, "valid_minimal")
    settings = _seed_settings(clean_db, packs, ["valid_minimal"])
    engines = Engines(settings)
    try:
        first = await seed(engines, settings)
        assert (first.packs, first.pack_enablements) == (1, 1)
        async with admin_conn() as conn:
            assert (
                await count(conn, "select count(*) from control.domain_pack_releases where status = 'active'")
                == 1
            )
            cursor = await conn.execute("select tenant_id, enabled from control.tenant_packs order by 1")
            assert await cursor.fetchall() == [("acme", True)]
        assert await pack_bindings("acme", "valid_minimal") == [("role:employee", "weather.read", "active")]
        # A second run adds nothing — not a release, not an enablement, not a binding, not an audit event.
        async with admin_conn() as conn:
            events = await count(conn, "select count(*) from audit.audit_events")
        second = await seed(engines, settings)
        assert (second.packs, second.pack_enablements, second.role_bindings, second.tenants) == (0, 0, 0, 0)
        async with admin_conn() as conn:
            assert await count(conn, "select count(*) from audit.audit_events") == events
        # A default a person suppressed is left suppressed by the seed.
        async with admin_conn() as conn:
            await conn.execute("update control.role_bindings set status = 'suppressed' where source = 'pack'")
        await seed(engines, settings)
        assert await pack_bindings("acme", "valid_minimal") == [
            ("role:employee", "weather.read", "suppressed")
        ]
    finally:
        await engines.dispose()


def test_seed_stops_on_a_name_with_no_directory_and_writes_nothing(
    db: Settings, clean_db: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    packs = copy_packs(tmp_path, "valid_minimal")
    for name, value in (
        ("AEP_ENV", "test"),
        ("AEP_DB_CONTROL_URL", clean_db.db_control_url),
        ("AEP_DB_OPS_URL", clean_db.db_ops_url),
        ("AEP_DB_RUNTIME_URL", clean_db.db_runtime_url),
        ("AEP_PACKS_DIR", str(packs)),
        ("AEP_PACKS_AUTOLOAD", "valid_minimal,valid_minimall"),
    ):
        monkeypatch.setenv(name, value)
    result = CliRunner().invoke(cli, ["dev", "seed"])
    assert result.exit_code == 2
    lines = [line for line in result.output.splitlines() if line.strip()]
    assert len(lines) == 1 and lines[0].startswith("refused: AEP_PACKS_AUTOLOAD names 'valid_minimall'")
    with admin_sync() as conn:
        assert conn.execute("select count(*) from control.domain_packs").fetchone() == (0,)
    monkeypatch.setenv("AEP_PACKS_AUTOLOAD", "valid_minimal")
    ok = CliRunner().invoke(cli, ["dev", "seed"])
    assert ok.exit_code == 0, ok.output
    assert "1 packs installed, 1 enabled for acme" in ok.output


def admin_sync() -> Any:
    from tests.support.db import admin_conn_sync

    return admin_conn_sync()


_ = (FastAPI, Awaitable, Callable, AuditWritten, FixedClock, organization_entry)
