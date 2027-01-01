"""The two planes of administration (S66, first half; 04 §4.7, 02 §21.1; ADR-024 decision 7).

An operator permission counts only for a subject of the operator tenant. `grace` is `platform_admin` of
`globex` — the role's name, which in that tenant is a word — and the seed has written a
`platform.killswitch` binding into
`globex` for exactly this: it must grant nothing. The rest of S66 — binding an operator permission, the second
person — is the administration endpoints of WP-1.5.
"""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from aep.api.errors import install_error_handlers
from aep.api.routers import admin
from aep.common.settings import Settings
from aep.policies.scopes import OPERATOR_PERMISSIONS, is_operator_permission
from aep.runtime.container import Container
from tests.conftest import TokenHeaders
from tests.support.db import admin_conn
from tests.support.packs import PACKS_DIR
from tests.support.registry import EnablePack, install_packs
from tests.support.tokens import TokenFactory, bearer

pytestmark = pytest.mark.security

RELEASE = "rel_00000000000000000000000001"
OPERATOR_ROUTES: list[tuple[str, str, dict[str, Any] | None]] = [
    ("POST", "/v1/registry/validate", {"files": {}}),
    ("POST", "/v1/registry/releases", {"files": {}}),
    ("GET", f"/v1/registry/releases/{RELEASE}", None),
    ("POST", f"/v1/registry/releases/{RELEASE}/transitions", {"to": "security_review"}),
]


async def me(client: httpx.AsyncClient, headers: dict[str, str]) -> dict[str, Any]:
    response = await client.get("/v1/me", headers=headers)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def is_policy_denied(response: httpx.Response) -> bool:
    return response.status_code == 403 and response.json()["code"] == "policy.denied"


def pack_files(name: str = "valid_minimal") -> dict[str, str]:
    root = PACKS_DIR / name
    return {
        str(p.relative_to(root)): p.read_text(encoding="utf-8")
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


async def test_operator_permission_dropped_outside_operator_tenant(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    # The seed planted it: a row that exists, in a tenant that is not the operator's.
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select principal, permission, source, status from control.role_bindings"
            " where tenant_id = 'globex' and permission = 'platform.killswitch'"
        )
        assert await cursor.fetchall() == [
            ("role:platform_admin", "platform.killswitch", "platform", "active")
        ]
        # And more of the same, written the way a careless administrator would: every kind of operator grant.
        for permission in (
            "platform.registry.*",
            "platform.*",
            "platform.tenants.manage",
            "platform.registry.submit",
        ):
            await conn.execute(
                "insert into control.role_bindings (tenant_id, principal, permission, source, changed_by)"
                " values ('globex', 'role:platform_admin', %s, 'tenant_admin', 'sub:test')",
                [permission],
            )
    grace = await me(client, token_headers("grace"))
    assert "platform_admin" in grace["roles"]  # a role, by name, in her token
    assert not [p for p in grace["permissions"] if is_operator_permission(p)], grace["permissions"]
    assert grace["plane"] == "tenant"
    # Her tenant-plane permissions are there: the resolver dropped what is not hers, not everything.
    assert {"platform.tenant.admin", "platform.access.admin", "platform.subjects.lock"} <= set(
        grace["permissions"]
    )
    # In the operator tenant the same role holds them.
    carol = await me(client, token_headers("carol"))
    assert {"platform.killswitch", "platform.registry.*", "platform.tenants.manage"} <= set(
        carol["permissions"]
    )
    assert carol["plane"] == "operator"


async def test_registry_endpoints_refuse_non_operator(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    for method, path, body in OPERATOR_ROUTES:
        for user in ("grace", "dave"):  # `grace` is a platform_admin by name; `dave` is nobody
            response = await client.request(method, path, headers=token_headers(user), json=body)
            assert is_policy_denied(response), (method, path, user, response.status_code, response.text)
        # In the operator tenant without the permission: `alice` holds none of the registry's.
        response = await client.request(method, path, headers=token_headers("alice"), json=body)
        assert is_policy_denied(response), (method, path, response.status_code)
    # The operator reaches the same routes: validate answers, the release is unknown, the move is refused by
    # state.
    carol = token_headers("carol")
    assert (
        await client.post("/v1/registry/validate", headers=carol, json={"files": pack_files()})
    ).status_code == 200
    assert (await client.get(f"/v1/registry/releases/{RELEASE}", headers=carol)).status_code == 404
    assert (await client.get("/v1/registry/releases/not-an-id", headers=carol)).status_code == 404


async def test_a_machine_with_a_registry_permission_is_still_a_tenants_machine(
    client: httpx.AsyncClient, tokens: TokenFactory
) -> None:
    """A pipeline of the operator tenant may submit and read (08 §9); the same permission bound to a client of
    another tenant — `globex`'s, say — is dropped like a person's."""
    async with admin_conn() as conn:
        await conn.execute(
            "insert into control.service_clients (client_id, tenant_id, purpose, changed_by)"
            " values ('release-pipeline', 'acme', 'releases', 'sub:test'),"
            " ('stray-pipeline', 'globex', 'x', 'sub:test')"
        )
        for tenant, client_id in (("acme", "release-pipeline"), ("globex", "stray-pipeline")):
            await conn.execute(
                "insert into control.role_bindings (tenant_id, principal, permission, source, changed_by)"
                " values (%s, %s, 'platform.registry.submit', 'platform', 'sub:test'),"
                " (%s, %s, 'platform.registry.review', 'platform', 'sub:test')",
                [tenant, f"service:{client_id}", tenant, f"service:{client_id}"],
            )
    mine = bearer(tokens.mint_service("release-pipeline", roles=[]))
    stray = bearer(tokens.mint_service("stray-pipeline", roles=[]))
    body = {"files": pack_files()}
    assert (await client.post("/v1/registry/validate", headers=mine, json=body)).status_code == 200
    assert is_policy_denied(await client.post("/v1/registry/validate", headers=stray, json=body))
    # It submits; it does not review, though it was bound the permission: a machine administers nothing.
    submitted = await client.post("/v1/registry/releases", headers=mine, json=body)
    assert submitted.status_code == 201, submitted.text
    release = submitted.json()["release_id"]
    # A machine has no sign-in and needs none: the move below is a write that a person would be asked to
    # sign in again for.
    moved = await client.post(
        f"/v1/registry/releases/{release}/transitions", headers=mine, json={"to": "security_review"}
    )
    assert moved.status_code == 200, moved.text  # it is the submitter
    refused = await client.post(
        f"/v1/registry/releases/{release}/transitions",
        headers=mine,
        json={"to": "approved", "comment": "K3 accepted"},
    )
    assert is_policy_denied(refused) and refused.json()["reason"] == "service.not_permitted"


async def test_tenant_listing_and_creation_refuse_non_operator(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    for user in ("grace", "dave", "alice"):
        listing = await client.get("/v1/admin/tenants", headers=token_headers(user))
        creation = await client.post(
            "/v1/admin/tenants",
            headers=token_headers(user),
            json={"tenant_id": "initech", "display_name": "Initech"},
        )
        assert is_policy_denied(listing) and is_policy_denied(creation), user
    async with admin_conn() as conn:
        cursor = await conn.execute("select count(*) from control.tenants where tenant_id = 'initech'")
        assert await cursor.fetchone() == (0,)
    # The operator lists every tenant but the platform's own, and creates one — the placeholder of dev and
    # test.
    carol = token_headers("carol")
    listing = await client.get("/v1/admin/tenants", headers=carol)
    assert [t["tenant_id"] for t in listing.json()] == ["acme", "globex"]
    assert set(listing.json()[0]) == {
        "tenant_id", "display_name", "status", "status_reason", "status_changed_at", "purge_after",
        "data_residency", "provisioning",
    }  # fmt: skip
    created = await client.post(
        "/v1/admin/tenants", headers=carol, json={"tenant_id": "initech", "display_name": "Initech"}
    )
    assert created.status_code == 201 and created.json()["status"] == "active"
    duplicate = await client.post(
        "/v1/admin/tenants", headers=carol, json={"tenant_id": "initech", "display_name": "Again"}
    )
    assert duplicate.status_code == 409
    for bad in ("_platform", "Not A Tenant", ""):
        refused = await client.post(
            "/v1/admin/tenants", headers=carol, json={"tenant_id": bad, "display_name": "x"}
        )
        assert refused.status_code == 422, bad


async def test_pack_enable_is_operator_only_and_disable_is_the_tenants(
    client: httpx.AsyncClient, token_headers: TokenHeaders, container: Container, tmp_path: Path
) -> None:
    await install_packs(container.registry, tmp_path, "valid_minimal")

    async def put(user: str, tenant: str, enabled: bool) -> httpx.Response:
        return await client.put(
            f"/v1/admin/tenants/{tenant}/packs/valid_minimal",
            headers=token_headers(user),
            json={"enabled": enabled},
        )

    # grace administers globex, and cannot enable a pack there: that is the operator's act — nor in acme.
    assert is_policy_denied(await put("grace", "globex", True))
    assert is_policy_denied(await put("grace", "acme", True))
    assert is_policy_denied(await put("dave", "globex", True))
    assert (await put("carol", "globex", True)).status_code == 200
    # Disabling is the tenant's own, at once: its administrator may, a member without the permission may not.
    assert is_policy_denied(await put("dave", "globex", False))
    off = await put("grace", "globex", False)
    assert off.status_code == 200 and off.json()["enabled"] is False
    # The operator may disable too (it holds the permission and names any tenant).
    assert (await put("carol", "globex", True)).status_code == 200
    assert (await put("carol", "globex", False)).status_code == 200
    # `grace` holds `platform.tenant.admin` in globex only: in acme she is not even seen.
    assert (await put("grace", "acme", False)).status_code == 404


async def test_other_tenants_path_is_404(
    client: httpx.AsyncClient,
    token_headers: TokenHeaders,
    container: Container,
    enable_pack: EnablePack,
    tmp_path: Path,
) -> None:
    await install_packs(container.registry, tmp_path, "valid_minimal")
    await enable_pack("acme", "valid_minimal")
    grace = token_headers("grace")
    for tenant in ("acme", "no-such-tenant", "_platform", "Not-A-Tenant"):
        response = await client.put(
            f"/v1/admin/tenants/{tenant}/packs/valid_minimal", headers=grace, json={"enabled": False}
        )
        assert response.status_code == 404 and response.json()["code"] == "resource.not_found", tenant
    # And nothing happened to acme's pack.
    assert (await container.registry.cache.refresh()).enabled_packs("acme") == {"valid_minimal"}
    # The operator names any tenant (an unknown one is still a 404).
    carol = token_headers("carol")
    assert (
        await client.put(
            "/v1/admin/tenants/globex/packs/valid_minimal", headers=carol, json={"enabled": False}
        )
    ).status_code == 200
    unknown = await client.put(
        "/v1/admin/tenants/no-such-tenant/packs/valid_minimal", headers=carol, json={"enabled": True}
    )
    assert unknown.status_code == 404


async def test_admin_write_needs_recent_sign_in(
    client: httpx.AsyncClient,
    token_headers: TokenHeaders,
    tokens: TokenFactory,
    container: Container,
    tmp_path: Path,
) -> None:
    await install_packs(container.registry, tmp_path, "valid_minimal")
    now = int(tokens.clock.now().timestamp())
    stale = token_headers("carol", auth_time=now - 3600)
    never = token_headers("carol", auth_time=None)
    writes: list[tuple[str, str, dict[str, Any]]] = [
        ("PUT", "/v1/admin/tenants/globex/packs/valid_minimal", {"enabled": True}),
        ("POST", "/v1/admin/tenants", {"tenant_id": "initech", "display_name": "Initech"}),
        (
            "POST",
            f"/v1/registry/releases/{RELEASE}/transitions",
            {"to": "security_review"},
        ),  # not under /v1/admin
    ]
    for method, path, body in writes:
        for headers in (stale, never):
            response = await client.request(method, path, headers=headers, json=body)
            assert response.status_code == 401, (method, path, response.text)
            assert response.json()["code"] == "auth.step_up_required"
            assert response.headers["www-authenticate"].startswith(
                'Bearer error="insufficient_user_authentication"'
            )
            assert 'max_age="900"' in response.headers["www-authenticate"]
    async with admin_conn() as conn:
        cursor = await conn.execute("select count(*) from control.tenant_packs")
        assert await cursor.fetchone() == (0,)
    # Reads need none, and a write inside the window passes.
    assert (await client.get("/v1/admin/tenants", headers=stale)).status_code == 200
    assert (await client.get(f"/v1/registry/releases/{RELEASE}", headers=never)).status_code == 404
    recent = token_headers("carol", auth_time=now - 899)
    assert (
        await client.put(
            "/v1/admin/tenants/globex/packs/valid_minimal", headers=recent, json={"enabled": True}
        )
    ).status_code == 200


def test_wildcard_that_could_match_operator_permission_is_operator() -> None:
    for wildcard in ("platform.*", "platform.registry.*"):
        assert is_operator_permission(wildcard)
    assert all(is_operator_permission(p) for p in OPERATOR_PERMISSIONS)
    assert not is_operator_permission("platform.tenant.*")


async def test_a_wildcard_that_could_match_one_is_dropped_outside_the_operator_tenant_too(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    async with admin_conn() as conn:
        for tenant in ("acme", "globex"):
            await conn.execute(
                "insert into control.role_bindings (tenant_id, principal, permission, source, changed_by)"
                " values (%s, 'role:employee', 'platform.*', 'tenant_admin', 'sub:test')",
                [tenant],
            )
    # Held in the operator tenant (by whoever bound it there), and dropped in any other: it could match
    # `platform.killswitch`, and the resolver does not weigh it.
    assert "platform.*" in (await me(client, token_headers("alice")))["permissions"]
    assert "platform.*" not in (await me(client, token_headers("dave")))["permissions"]
    assert is_policy_denied(
        await client.post("/v1/registry/validate", headers=token_headers("dave"), json={"files": {}})
    )


# --- the placeholder tenant route is not there outside dev and test
# ------------------------------------------------


async def test_tenant_creation_is_404_outside_dev_and_test_before_any_authentication(
    settings: Settings,
) -> None:
    for env in ("staging", "prod"):
        app = FastAPI()
        app.state.settings = settings.model_copy(update={"env": env})
        install_error_handlers(app)
        app.include_router(admin.router)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
            # No credentials at all: a `401` would say the route exists.
            response = await http.post(
                "/v1/admin/tenants", json={"tenant_id": "initech", "display_name": "x"}
            )
        assert response.status_code == 404 and response.json()["code"] == "resource.not_found", env


# --- the lifecycle over HTTP, as two operators
# --------------------------------------------------------------------


async def test_two_operators_walk_a_release_and_the_checks_not_yet_built_stop_the_activation(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    carol, frank = token_headers("carol"), token_headers("frank")
    submitted = await client.post("/v1/registry/releases", headers=carol, json={"files": pack_files()})
    assert submitted.status_code == 201, submitted.text
    body = submitted.json()
    release = body["release_id"]
    assert (body["status"], body["created"], body["validation"]["valid"]) == ("validated", True, True)
    again = await client.post("/v1/registry/releases", headers=carol, json={"files": pack_files()})
    assert (
        again.status_code == 200
        and again.json()["release_id"] == release
        and again.json()["created"] is False
    )

    path = f"/v1/registry/releases/{release}/transitions"
    # Frank cannot move it on: that is its submitter's step.
    assert is_policy_denied(await client.post(path, headers=frank, json={"to": "security_review"}))
    assert (await client.post(path, headers=carol, json={"to": "security_review"})).status_code == 200
    # Carol cannot review her own submission.
    own = await client.post(path, headers=carol, json={"to": "approved", "comment": "K3 accepted"})
    assert is_policy_denied(own) and own.json()["reason"] == "separation_of_duties"
    # Frank must accept the warning by rule id.
    unaccepted = await client.post(path, headers=frank, json={"to": "approved", "comment": "fine"})
    assert unaccepted.status_code == 409 and unaccepted.json()["reason"] == "warnings_not_accepted"
    approved = await client.post(
        path,
        headers=frank,
        json={"to": "approved", "comment": "checklist done; K3 accepted", "trust_tier": "isolated_remote"},
    )
    assert approved.status_code == 200 and approved.json()["release"]["status"] == "approved"
    assert approved.json()["release"]["trust_tier"] == "isolated_remote"
    # Until signatures, evaluation runs and the containment report exist, a person cannot activate anything.
    blocked = await client.post(path, headers=frank, json={"to": "active"})
    assert blocked.status_code == 409 and blocked.json()["reason"] == "activation_preconditions"
    assert "containment_report_missing" in blocked.json()["detail"]
    # The page of the release shows the walk.
    page = await client.get(f"/v1/registry/releases/{release}", headers=carol)
    assert page.status_code == 200
    detail = page.json()
    assert detail["release"]["status"] == "approved" and detail["release"]["signed"] is False
    assert [(t["from_status"], t["to_status"]) for t in detail["transitions"]] == [
        ("draft", "validated"),
        ("validated", "security_review"),
        ("security_review", "approved"),
    ]
    assert json.dumps(detail).count("password") == 0
    # A move the table does not list is `409`, whatever the permission.
    illegal = await client.post(path, headers=frank, json={"to": "retired"})
    assert illegal.status_code == 409 and illegal.json()["reason"] == "illegal_transition"
    unknown = await client.post(path, headers=frank, json={"to": "published"})
    assert unknown.status_code == 422


# --- the administration endpoints (WP-1.5) -----------------------------------------------------------------

CAROL = "0089c6dd-b740-47d8-85c9-78336aa12bf6"
ALICE = "094a665b-68f5-4654-aec7-d3cffbb77d5e"
DAVE = "4fe5fbf5-06b4-434c-b481-9db1ee1cb403"
REASON = {"reason": "left the company on Friday"}


async def bindings_version(client: httpx.AsyncClient, headers: dict[str, str], tenant: str) -> int:
    response = await client.get(f"/v1/admin/tenants/{tenant}/role-bindings", headers=headers)
    assert response.status_code == 200, response.text
    version: int = response.json()["version"]
    return version


def grant(version: int, principal: str, permission: str) -> dict[str, Any]:
    return {"base_version": version, "add": [{"principal": principal, "permission": permission}]}


async def test_non_operator_cannot_bind_operator_permission(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    grace = token_headers("grace")
    version = await bindings_version(client, grace, "globex")
    for permission in [*sorted(OPERATOR_PERMISSIONS), "platform.*", "platform.registry.*"]:
        response = await client.post(
            "/v1/admin/tenants/globex/role-bindings",
            headers=grace,
            json=grant(version, "role:ops_staff", permission),
        )
        assert response.status_code == 422 and response.json()["reason"] == "not_grantable", permission
    # The operator tenant's administrator may: an operator permission is grantable there, and held.
    carol = token_headers("carol")
    response = await client.post(
        "/v1/admin/tenants/acme/role-bindings",
        headers=carol,
        json=grant(
            await bindings_version(client, carol, "acme"), "role:release_manager", "platform.registry.review"
        ),
    )
    assert response.status_code == 202, response.text
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select count(*) from control.role_bindings"
            " where tenant_id = 'globex' and source = 'tenant_admin'"
        )
        assert await cursor.fetchone() == (0,)


async def test_other_tenants_bindings_settings_locks_are_404(
    client: httpx.AsyncClient,
    token_headers: TokenHeaders,
    container: Container,
    enable_pack: EnablePack,
    tmp_path: Path,
) -> None:
    await install_packs(container.registry, tmp_path, "valid_minimal")
    await enable_pack("acme", "valid_minimal")
    carol = token_headers("carol")
    held = await client.post(
        "/v1/admin/tenants/acme/role-bindings",
        headers=carol,
        json=grant(await bindings_version(client, carol, "acme"), "role:hr_staff", "platform.audit.read"),
    )
    assert held.status_code == 202, held.text
    change_id = held.json()["change_id"]
    grace = token_headers("grace")
    for method, path, body in [
        ("GET", "/v1/admin/tenants/acme/role-bindings", None),
        ("POST", "/v1/admin/tenants/acme/role-bindings", grant(1, "role:hr_staff", "weather.read")),
        ("GET", "/v1/admin/tenants/acme/settings", None),
        ("GET", "/v1/admin/tenants/acme/service-clients", None),
        ("PUT", "/v1/admin/tenants/acme/capabilities/weather.current.read", {"enabled": False, **REASON}),
        ("GET", f"/v1/admin/changes/{change_id}", None),
        ("POST", f"/v1/admin/changes/{change_id}/decision", {"decision": "approve"}),
        ("POST", f"/v1/admin/changes/{change_id}/decision", {"decision": "cancel"}),
    ]:
        response = await client.request(method, path, headers=grace, json=body)
        assert response.status_code == 404 and response.json()["code"] == "resource.not_found", (method, path)
    patch = await client.patch(
        "/v1/admin/tenants/acme/settings", headers={**grace, "If-Match": "1"}, json={"default_locale": "de"}
    )
    assert patch.status_code == 404
    # A lock is about a subject of the caller's own tenant: naming acme locks nobody in acme.
    locked = await client.post(
        f"/v1/admin/subjects/{CAROL}/lock", headers=grace, params={"tenant_id": "acme"}, json=REASON
    )
    assert locked.status_code == 200 and locked.json()["tenant_id"] == "globex"
    async with admin_conn() as conn:
        cursor = await conn.execute("select count(*) from control.subject_locks where tenant_id = 'acme'")
        assert await cursor.fetchone() == (0,)
        cursor = await conn.execute(
            "select status from control.admin_changes where change_id = %s", [change_id]
        )
        assert await cursor.fetchone() == ("pending",)
    assert (await client.get("/v1/me", headers=token_headers("carol"))).status_code == 200


async def test_tenant_id_parameter_is_ignored_for_a_non_operator(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    for user in ("alice", "dave"):
        assert (await client.get("/v1/me", headers=token_headers(user))).status_code == 200
    grace = token_headers("grace")
    subjects = await client.get("/v1/admin/subjects", headers=grace, params={"tenant_id": "acme"})
    assert subjects.status_code == 200
    assert {i["subject_id"] for i in subjects.json()["items"]} >= {DAVE}
    assert ALICE not in {i["subject_id"] for i in subjects.json()["items"]}
    plain = await client.get("/v1/admin/tenants/globex/role-bindings", headers=grace)
    named = await client.get(
        "/v1/admin/tenants/globex/role-bindings", headers=grace, params={"tenant_id": "acme"}
    )
    assert named.status_code == 200 and named.json() == plain.json()
    # An operator's names the tenant; an unknown one is a 404.
    carol = token_headers("carol")
    theirs = await client.get("/v1/admin/subjects", headers=carol, params={"tenant_id": "globex"})
    assert {i["subject_id"] for i in theirs.json()["items"]} >= {DAVE}
    assert ALICE not in {i["subject_id"] for i in theirs.json()["items"]}
    unknown = await client.get("/v1/admin/subjects", headers=carol, params={"tenant_id": "initech"})
    assert unknown.status_code == 404


async def test_service_identity_cannot_administer(
    client: httpx.AsyncClient, tokens: TokenFactory, container: Container, tmp_path: Path
) -> None:
    # Even with every administrative role in its token, a machine is refused before any policy (04 §3.8).
    machine = bearer(
        tokens.mint_service("kb-sync-acme", roles=["access_admin", "tenant_admin", "platform_admin"])
    )
    for method, path, body in [
        ("GET", "/v1/admin/tenants/acme/role-bindings", None),
        ("POST", "/v1/admin/tenants/acme/role-bindings", grant(1, "role:hr_staff", "platform.insights.read")),
        ("GET", "/v1/admin/tenants/acme/settings", None),
        ("PUT", "/v1/admin/tenants/acme/capabilities/weather.current.read", {"enabled": False, **REASON}),
        ("GET", "/v1/admin/changes", None),
        ("POST", "/v1/admin/changes/chg_01ARZ3NDEKTSV4RRFFQ69G5FAV/decision", {"decision": "approve"}),
        ("GET", "/v1/admin/subjects", None),
        ("POST", f"/v1/admin/subjects/{ALICE}/unlock", REASON),
        ("GET", "/v1/admin/tenants/acme/service-clients", None),
        (
            "PUT",
            "/v1/admin/tenants/acme/service-clients/acme-x",
            {"purpose": "a machine of acme", "status": "active"},
        ),
        ("PUT", "/v1/admin/tenants/acme/packs/valid_minimal", {"enabled": False}),
        ("GET", "/v1/admin/tenants", None),
    ]:
        response = await client.request(method, path, headers=machine, json=body)
        assert response.status_code == 403, (method, path, response.text)
        assert response.json()["reason"] == "service.not_permitted", (method, path)
    patch = await client.patch(
        "/v1/admin/tenants/acme/settings", headers={**machine, "If-Match": "1"}, json={"default_locale": "de"}
    )
    assert patch.status_code == 403 and patch.json()["reason"] == "service.not_permitted"
    # Without the one permission it may hold (no binding of it, nor of a role its account holds), it
    # locks nobody either. The roles above do grant it: `role:access_admin` is bound the lock (04 §3.8).
    bare = bearer(tokens.mint_service("kb-sync-acme", roles=[]))
    refused = await client.post(f"/v1/admin/subjects/{ALICE}/lock", headers=bare, json=REASON)
    assert is_policy_denied(refused), refused.text
    async with admin_conn() as conn:
        cursor = await conn.execute("select count(*) from control.subject_locks")
        assert await cursor.fetchone() == (0,)


async def test_service_identity_may_lock_with_the_one_permission(
    client: httpx.AsyncClient, tokens: TokenFactory, token_headers: TokenHeaders
) -> None:
    async with admin_conn() as conn:
        await conn.execute(
            "insert into control.role_bindings (tenant_id, principal, permission, source, changed_by)"
            " values ('acme', 'service:kb-sync-acme', 'platform.subjects.lock', 'tenant_admin', 'sub:test')"
        )
    machine = bearer(tokens.mint_service("kb-sync-acme", roles=[]))
    locked = await client.post(f"/v1/admin/subjects/{ALICE}/lock", headers=machine, json=REASON)
    assert locked.status_code == 200, locked.text
    itself = (await client.get("/v1/me", headers=machine)).json()["subject_id"]
    assert locked.json()["locked_by"] == itself and locked.json()["source"] == "admin"
    refused = await client.get("/v1/me", headers=token_headers("alice"))
    assert refused.status_code == 403 and refused.json()["code"] == "auth.subject_locked"
    # The same permission does not unlock: a machine unlocks nothing.
    unlocked = await client.post(f"/v1/admin/subjects/{ALICE}/unlock", headers=machine, json=REASON)
    assert unlocked.status_code == 403 and unlocked.json()["reason"] == "service.not_permitted"


ADMIN_WRITES: list[tuple[str, str, dict[str, Any]]] = [
    ("POST", "/v1/admin/tenants", {"tenant_id": "initech", "display_name": "Initech"}),
    ("PUT", "/v1/admin/tenants/acme/packs/valid_minimal", {"enabled": False}),
    ("PATCH", "/v1/admin/tenants/acme/settings", {"default_locale": "de"}),
    ("PUT", "/v1/admin/tenants/acme/capabilities/weather.current.read", {"enabled": False, **REASON}),
    ("POST", "/v1/admin/tenants/acme/role-bindings", grant(1, "role:hr_staff", "platform.insights.read")),
    ("POST", "/v1/admin/changes/chg_01ARZ3NDEKTSV4RRFFQ69G5FAV/decision", {"decision": "approve"}),
    ("POST", f"/v1/admin/subjects/{ALICE}/lock", REASON),
    ("POST", f"/v1/admin/subjects/{ALICE}/unlock", REASON),
    (
        "PUT",
        "/v1/admin/tenants/acme/service-clients/acme-x",
        {"purpose": "a machine of acme", "status": "active"},
    ),
]


@pytest.mark.parametrize(
    ("method", "path", "body"), ADMIN_WRITES, ids=[f"{m} {p}" for m, p, _ in ADMIN_WRITES]
)
async def test_every_admin_write_needs_recent_sign_in(
    client: httpx.AsyncClient,
    token_headers: TokenHeaders,
    tokens: TokenFactory,
    method: str,
    path: str,
    body: dict[str, Any],
) -> None:
    now = int(tokens.clock.now().timestamp())
    for headers in (token_headers("carol", auth_time=now - 901), token_headers("carol", auth_time=None)):
        response = await client.request(method, path, headers={**headers, "If-Match": "1"}, json=body)
        assert response.status_code == 401, response.text
        assert response.json()["code"] == "auth.step_up_required"
    async with admin_conn() as conn:
        for table in (
            "control.subject_locks",
            "control.admin_changes",
            "control.tenant_capability_overrides",
        ):
            cursor = await conn.execute(f"select count(*) from {table}")
            assert await cursor.fetchone() == (0,), table


def test_every_admin_write_route_declares_recent_sign_in() -> None:
    """A write added under `/v1/admin` without the dependency fails here, not in production."""
    from fastapi.routing import APIRoute

    from aep.api.deps import require_recent_sign_in

    writes = [
        route
        for route in admin.router.routes
        if isinstance(route, APIRoute) and route.methods & {"POST", "PUT", "PATCH", "DELETE"}
    ]
    assert len(writes) == len(ADMIN_WRITES)
    for route in writes:
        declared = {dependency.call for dependency in route.dependant.dependencies}
        assert require_recent_sign_in in declared, (route.methods, route.path)


async def test_a_machine_resolves_only_what_a_machine_may_hold(
    client: httpx.AsyncClient,
    tokens: TokenFactory,
    container: Container,
    enable_pack: EnablePack,
    tmp_path: Path,
) -> None:
    """D1 (04 §3.8): bindings of a role a machine's account holds — written straight into the database, so
    the binding rules play no part — give it no platform permission outside `MACHINE_PERMISSIONS`, in the
    operator tenant no operator permission either; the machine permissions and a pack's permission stay."""
    await install_packs(container.registry, tmp_path, "valid_minimal")
    await enable_pack("acme", "valid_minimal")  # role:employee → weather.read, a pack default
    forbidden = [
        "platform.tenant.admin",
        "platform.approvals.decide",
        "data.clearance.restricted",
        "platform.tenants.manage",  # acme is the operator tenant
        "platform.access.admin",
        "platform.*",
        "data.*",
    ]
    async with admin_conn() as conn:
        for permission in forbidden:
            await conn.execute(
                "insert into control.role_bindings (tenant_id, principal, permission, source, changed_by)"
                " values ('acme', 'role:employee', %s, 'tenant_admin', 'sub:test')",
                [permission],
            )
    machine = bearer(tokens.mint_service("kb-sync-acme", roles=["knowledge_publisher", "employee"]))
    held = set((await me(client, machine))["permissions"])
    assert held & set(forbidden) == set(), held
    assert {"platform.knowledge.ingest", "weather.read"} <= held
    # A person holding the same role still gets them: the ceiling is a machine's.
    person = bearer(tokens.mint("alice"))
    assert set(forbidden) <= set((await me(client, person))["permissions"])
