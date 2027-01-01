"""Tenant-scoped identity through HTTP (scenarios S64, S65, part of S69; 04 §2.2, §3.7, §3.8; ADR-024 1-3).

A role counts only in the tenant that granted it; which list a token's client is on decides whether the caller
is a person or a machine; a machine's tenant is its registration's; a lock is the same `403` everywhere.
"""

from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Annotated

import httpx
import pytest
from fastapi import Depends, FastAPI

from aep.api.deps import require_own_tenant, require_recent_sign_in
from aep.devtools.seed import SeedReport
from tests.conftest import AuditWritten, TokenHeaders
from tests.support.audit_rows import audit_rows, denial_reasons
from tests.support.db import admin_conn
from tests.support.tokens import TokenFactory, bearer

pytestmark = pytest.mark.security

ALICE = "094a665b-68f5-4654-aec7-d3cffbb77d5e"
HEIDI = "91257613-9474-49c7-8362-3004c7cb8756"
KB_SYNC_SUBJECT = "d27dcdcb-af9c-4071-a683-792cdfc145f7"

# Every route that authenticates, with a request that reaches it. A work package that adds a router adds its
# routes here; `test_every_authenticated_route_is_listed` fails until it does.
# (method, the path as the OpenAPI document writes it, a concrete path that reaches it, who may reach it, and
# someone else in the same tenant who may too). An operator's route is reached by `carol`, with `frank`
# beside her.
RELEASE = "rel_00000000000000000000000001"
REQUEST = "req_00000000000000000000000001"
CONVERSATION = "conv_00000000000000000000000001"
WORKFLOW = "wf_00000000000000000000000001"
CHANGE = "chg_00000000000000000000000001"
ERIN = "71f40b8a-c383-4e37-8744-436572dfd78b"
AUTHENTICATED_ROUTES: list[tuple[str, str, str, str, str]] = [
    ("GET", "/v1/me", "/v1/me", "alice", "bob"),
    ("GET", "/v1/capabilities", "/v1/capabilities", "alice", "bob"),
    ("GET", "/v1/capabilities/{capability_id}", "/v1/capabilities/weather.current.read", "alice", "bob"),
    ("GET", "/v1/agents", "/v1/agents", "alice", "bob"),
    # WP-2.1: the runtime API. A request without a body still authenticates first.
    ("POST", "/v1/requests", "/v1/requests", "alice", "bob"),
    ("GET", "/v1/requests/{request_id}", f"/v1/requests/{REQUEST}", "alice", "bob"),
    # WP-4.2: the progress stream and the workflow endpoints.
    ("GET", "/v1/requests/{request_id}/events", f"/v1/requests/{REQUEST}/events", "alice", "bob"),
    ("GET", "/v1/workflows/{workflow_id}", f"/v1/workflows/{WORKFLOW}", "alice", "bob"),
    ("POST", "/v1/workflows/{workflow_id}/cancel", f"/v1/workflows/{WORKFLOW}/cancel", "alice", "bob"),
    ("POST", "/v1/conversations", "/v1/conversations", "alice", "bob"),
    ("GET", "/v1/conversations", "/v1/conversations", "alice", "bob"),
    ("GET", "/v1/conversations/{conversation_id}", f"/v1/conversations/{CONVERSATION}", "alice", "bob"),
    (
        "GET",
        "/v1/conversations/{conversation_id}/messages",
        f"/v1/conversations/{CONVERSATION}/messages",
        "alice",
        "bob",
    ),
    ("DELETE", "/v1/conversations/{conversation_id}", f"/v1/conversations/{CONVERSATION}", "alice", "bob"),
    ("POST", "/v1/registry/validate", "/v1/registry/validate", "carol", "frank"),
    ("POST", "/v1/registry/releases", "/v1/registry/releases", "carol", "frank"),
    ("GET", "/v1/registry/releases/{release_id}", f"/v1/registry/releases/{RELEASE}", "carol", "frank"),
    (
        "POST",
        "/v1/registry/releases/{release_id}/transitions",
        f"/v1/registry/releases/{RELEASE}/transitions",
        "carol",
        "frank",
    ),
    ("GET", "/v1/admin/tenants", "/v1/admin/tenants", "carol", "frank"),
    ("POST", "/v1/admin/tenants", "/v1/admin/tenants", "carol", "frank"),
    (
        "PUT",
        "/v1/admin/tenants/{tenant_id}/packs/{pack_id}",
        "/v1/admin/tenants/acme/packs/x_pack",
        "carol",
        "frank",
    ),
    # WP-1.5: the administration of a tenant. A request without a body still authenticates first.
    ("GET", "/v1/admin/tenants/{tenant_id}/settings", "/v1/admin/tenants/acme/settings", "carol", "frank"),
    ("PATCH", "/v1/admin/tenants/{tenant_id}/settings", "/v1/admin/tenants/acme/settings", "carol", "frank"),
    (
        "PUT",
        "/v1/admin/tenants/{tenant_id}/capabilities/{capability_id}",
        "/v1/admin/tenants/acme/capabilities/weather.current.read",
        "carol",
        "frank",
    ),
    (
        "GET",
        "/v1/admin/tenants/{tenant_id}/role-bindings",
        "/v1/admin/tenants/acme/role-bindings",
        "carol",
        "frank",
    ),
    (
        "POST",
        "/v1/admin/tenants/{tenant_id}/role-bindings",
        "/v1/admin/tenants/acme/role-bindings",
        "carol",
        "frank",
    ),
    ("GET", "/v1/admin/changes", "/v1/admin/changes", "carol", "frank"),
    ("GET", "/v1/admin/changes/{change_id}", f"/v1/admin/changes/{CHANGE}", "carol", "frank"),
    (
        "POST",
        "/v1/admin/changes/{change_id}/decision",
        f"/v1/admin/changes/{CHANGE}/decision",
        "carol",
        "frank",
    ),
    ("GET", "/v1/admin/subjects", "/v1/admin/subjects", "carol", "frank"),
    ("POST", "/v1/admin/subjects/{subject_id}/lock", f"/v1/admin/subjects/{ERIN}/lock", "carol", "frank"),
    ("POST", "/v1/admin/subjects/{subject_id}/unlock", f"/v1/admin/subjects/{ERIN}/unlock", "carol", "frank"),
    (
        "GET",
        "/v1/admin/tenants/{tenant_id}/service-clients",
        "/v1/admin/tenants/acme/service-clients",
        "carol",
        "frank",
    ),
    (
        "PUT",
        "/v1/admin/tenants/{tenant_id}/service-clients/{client_id}",
        "/v1/admin/tenants/acme/service-clients/kb-sync-acme",
        "carol",
        "frank",
    ),
]
SUBJECTS = {"alice": ALICE, "carol": "0089c6dd-b740-47d8-85c9-78336aa12bf6"}
UNAUTHENTICATED_PATHS = frozenset({"/v1/health/live", "/v1/health/ready"})


async def _lock(tenant_id: str, subject_id: str, lock_id: str = "slk_test_lock") -> None:
    async with admin_conn() as conn:
        await conn.execute(
            "insert into control.subject_locks (lock_id, tenant_id, subject_id, reason, source, locked_by)"
            " values (%s, %s, %s, 'left the company', 'admin', 'sub:carol')",
            [lock_id, tenant_id, subject_id],
        )


async def test_s64_member_of_two_organizations_has_only_this_tenants_roles(
    client: httpx.AsyncClient, tokens: TokenFactory
) -> None:
    plain = await client.get("/v1/me", headers=bearer(tokens.mint("heidi", "acme")))
    assert plain.status_code == 200
    assert plain.json()["tenant_id"] == "acme"
    assert plain.json()["roles"] == ["employee"]
    # The same token with globex's roles and a team added at the top: nothing at the top is read.
    padded = tokens.mint(
        "heidi",
        "acme",
        roles=["hr_staff"],
        team="late_stage",
        realm_access={"roles": ["hr_staff", "procurement_requester"]},
    )
    stuffed = await client.get("/v1/me", headers=bearer(padded))
    assert stuffed.status_code == 200
    assert stuffed.json() == plain.json()
    # In globex she is HR staff and may request purchases — there, and only there.
    globex = await client.get("/v1/me", headers=bearer(tokens.mint("heidi", "globex")))
    assert globex.json()["tenant_id"] == "globex"
    assert globex.json()["roles"] == ["employee", "hr_staff", "procurement_requester"]


async def test_token_naming_two_organizations_is_refused(
    client: httpx.AsyncClient, tokens: TokenFactory, audit_written: AuditWritten
) -> None:
    both = await client.get("/v1/me", headers=bearer(tokens.mint("heidi", ["acme", "globex"])))
    assert both.status_code == 403
    assert both.json()["code"] == "auth.tenant_unresolved"
    none = await client.get("/v1/me", headers=bearer(tokens.mint("alice", organization=None)))
    assert none.status_code == 403 and none.json()["code"] == "auth.tenant_unresolved"
    await audit_written()
    rows = await audit_rows("_platform")
    assert [row["details"]["reason"] for row in rows] == ["tenant_unresolved", "tenant_unresolved"]
    assert rows[0]["subject_id"] == HEIDI  # a verified token: its subject is on record


async def test_unknown_and_suspended_tenants(
    client: httpx.AsyncClient,
    tokens: TokenFactory,
    reseed: Callable[[], Awaitable[SeedReport]],
    audit_written: AuditWritten,
) -> None:
    unknown = await client.get("/v1/me", headers=bearer(tokens.mint("alice", organization={"initech": {}})))
    assert (unknown.status_code, unknown.json()["code"]) == (403, "auth.tenant_unresolved")
    async with admin_conn() as conn:
        await conn.execute("update control.tenants set status = 'suspended' where tenant_id = 'globex'")
    try:
        suspended = await client.get("/v1/me", headers=bearer(tokens.mint("dave")))
        assert (suspended.status_code, suspended.json()["code"]) == (403, "auth.tenant_suspended")
    finally:
        await reseed()
    await audit_written()
    assert await denial_reasons() == ["tenant_unresolved", "tenant_suspended"]


async def test_s65_unlisted_azp_is_401(
    client: httpx.AsyncClient, tokens: TokenFactory, audit_written: AuditWritten
) -> None:
    for azp in ("some-other-application", "aep-api", "collections-api", None):
        response = await client.get("/v1/me", headers=bearer(tokens.mint("alice", azp=azp)))
        assert response.status_code == 401
        assert response.json()["code"] == "auth.invalid_token"
    await audit_written()
    assert set(await denial_reasons()) == {"client_not_allowed"}


async def test_s65_unregistered_service_client_is_401(
    client: httpx.AsyncClient, tokens: TokenFactory, audit_written: AuditWritten
) -> None:
    token = tokens.mint_service("kb-sync-unknown")
    response = await client.get("/v1/me", headers=bearer(token))
    assert response.status_code == 401
    assert response.json()["code"] == "auth.invalid_token"
    await audit_written()
    assert await denial_reasons() == ["client_not_allowed"]


async def test_s65_service_client_resolves_without_organization_claim(
    client: httpx.AsyncClient, tokens: TokenFactory
) -> None:
    token = tokens.mint_service("kb-sync-acme")
    assert "organization" not in tokens.service_claims("kb-sync-acme")
    response = await client.get("/v1/me", headers=bearer(token))
    assert response.status_code == 200
    body = response.json()
    assert body["tenant_id"] == "acme"
    assert body["subject_id"] == KB_SYNC_SUBJECT
    assert body["roles"] == ["knowledge_publisher"]
    assert body["auth_time"] is None


async def test_s65_service_organization_mismatch_is_403(
    client: httpx.AsyncClient, tokens: TokenFactory
) -> None:
    for claim in ({"globex": {}}, {"acme": {}, "globex": {}}, ["globex"]):
        response = await client.get("/v1/me", headers=bearer(tokens.mint_service(organization=claim)))
        assert response.status_code == 403
        assert response.json()["code"] == "auth.tenant_unresolved"
    agrees = await client.get("/v1/me", headers=bearer(tokens.mint_service(organization={"acme": {}})))
    assert agrees.status_code == 200 and agrees.json()["tenant_id"] == "acme"


async def test_s65_disabled_service_client_is_locked(
    client: httpx.AsyncClient,
    tokens: TokenFactory,
    reseed: Callable[[], Awaitable[SeedReport]],
    audit_written: AuditWritten,
) -> None:
    async with admin_conn() as conn:
        await conn.execute(
            "update control.service_clients set status = 'disabled' where client_id = 'kb-sync-acme'"
        )
    try:
        response = await client.get("/v1/me", headers=bearer(tokens.mint_service()))
        assert response.status_code == 403
        assert response.json()["code"] == "auth.subject_locked"
        assert response.json()["detail"] == "This account cannot be used."
    finally:
        await reseed()
    await audit_written()
    rows = await audit_rows("acme")
    assert [row["details"] for row in rows] == [{"reason": "subject_locked", "count": 1}]
    assert rows[0]["actor"][0] == {"type": "service", "id": "kb-sync-acme", "version": None}


async def test_s65_user_token_through_a_service_client_is_401(
    client: httpx.AsyncClient, tokens: TokenFactory, audit_written: AuditWritten
) -> None:
    # A person's token obtained through a machine's client: no `client_id` claim, or another one.
    for client_id in (None, "aep-portal", "kb-sync-other"):
        token = tokens.mint("alice", azp="kb-sync-acme", client_id=client_id)
        response = await client.get("/v1/me", headers=bearer(token))
        assert response.status_code == 401
        assert response.json()["code"] == "auth.invalid_token"
    await audit_written()
    assert set(await denial_reasons()) == {"client_not_allowed"}


async def test_person_token_carrying_client_id_is_still_a_person(
    client: httpx.AsyncClient, tokens: TokenFactory
) -> None:
    token = tokens.mint("alice", azp="aep-portal", client_id="aep-portal", roles=["knowledge_publisher"])
    response = await client.get("/v1/me", headers=bearer(token))
    assert response.status_code == 200
    body = response.json()
    assert body["subject_id"] == ALICE
    assert body["roles"] == ["collections_analyst", "data_steward", "employee", "procurement_requester"]


async def test_client_on_both_lists_is_refused(
    client: httpx.AsyncClient,
    tokens: TokenFactory,
    reseed: Callable[[], Awaitable[SeedReport]],
    audit_written: AuditWritten,
) -> None:
    async with admin_conn() as conn:
        await conn.execute(
            "insert into control.service_clients (client_id, tenant_id, purpose, changed_by)"
            " values ('aep-portal', 'acme', 'registered by mistake', 'test')"
        )
    response = await client.get("/v1/me", headers=bearer(tokens.mint("alice")))
    assert response.status_code == 401
    await audit_written()
    assert await denial_reasons() == ["client_not_allowed"]


@pytest.mark.parametrize(("method", "template", "path", "user", "other"), AUTHENTICATED_ROUTES)
async def test_locked_subject_is_403_on_every_endpoint(
    client: httpx.AsyncClient,
    token_headers: TokenHeaders,
    method: str,
    template: str,
    path: str,
    user: str,
    other: str,
    audit_written: AuditWritten,
) -> None:
    assert (await client.request(method, path, headers=token_headers(user))).status_code != 403
    await _lock("acme", SUBJECTS[user])
    container = client._transport.app.state.container  # type: ignore[attr-defined]
    container.locks.invalidate("acme")  # as the process that sets a lock does (WP-1.5)
    response = await client.request(method, path, headers=token_headers(user))
    assert response.status_code == 403
    assert response.json()["code"] == "auth.subject_locked"
    assert response.json()["detail"] == "This account cannot be used."
    # Someone else in the tenant is not locked.
    assert (await client.request(method, path, headers=token_headers(other))).status_code != 403
    await audit_written()
    rows = await audit_rows("acme")
    assert [(row["subject_id"], row["details"]["reason"]) for row in rows] == [
        (SUBJECTS[user], "subject_locked")
    ]


async def test_a_lock_holds_in_its_tenant_only(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    await _lock("acme", HEIDI)
    assert (await client.get("/v1/me", headers=token_headers("heidi", "acme"))).status_code == 403
    assert (await client.get("/v1/me", headers=token_headers("heidi", "globex"))).status_code == 200


async def test_a_lock_is_seen_within_the_cache_time(
    client: httpx.AsyncClient, token_headers: TokenHeaders, tokens: TokenFactory
) -> None:
    assert (await client.get("/v1/me", headers=token_headers("alice"))).status_code == 200
    await _lock("acme", ALICE)  # set by another process: no invalidate here
    assert (await client.get("/v1/me", headers=token_headers("alice"))).status_code == 200
    tokens.clock.advance(seconds=30)  # type: ignore[attr-defined]
    assert (await client.get("/v1/me", headers=token_headers("alice"))).status_code == 403


def test_every_authenticated_route_is_listed(app: FastAPI) -> None:
    # The application's own description of its routes: every operation but the health probes authenticates.
    operations = {
        (method.upper(), path)
        for path, item in app.openapi()["paths"].items()
        if path not in UNAUTHENTICATED_PATHS
        for method in item
    }
    assert operations == {(method, template) for method, template, *_ in AUTHENTICATED_ROUTES}


async def test_require_recent_sign_in(app: FastAPI, client: httpx.AsyncClient, tokens: TokenFactory) -> None:
    @app.post("/v1/test/admin-write", dependencies=[Depends(require_recent_sign_in)])
    async def admin_write() -> dict[str, bool]:
        return {"ok": True}

    now = int(tokens.clock.now().timestamp())  # the clock is at .123 of a second: 899 s ago is 899.123 s
    fresh = await client.post(
        "/v1/test/admin-write", headers=bearer(tokens.mint("carol", auth_time=now - 899))
    )
    assert fresh.status_code == 200
    ahead = await client.post(
        "/v1/test/admin-write", headers=bearer(tokens.mint("carol", auth_time=now + 20))
    )
    assert ahead.status_code == 200  # within the clock-skew tolerance
    for token in (
        tokens.mint("carol", auth_time=now - 900),
        tokens.mint("carol", auth_time=None),
        tokens.mint("carol", auth_time=now + 3600),
    ):
        response = await client.post("/v1/test/admin-write", headers=bearer(token))
        assert response.status_code == 401
        assert response.json()["code"] == "auth.step_up_required"
        assert response.headers["www-authenticate"] == (
            'Bearer error="insufficient_user_authentication", max_age="900"'
        )
    service = await client.post("/v1/test/admin-write", headers=bearer(tokens.mint_service()))
    assert service.status_code == 200  # what a machine may do is decided by policy


async def test_require_own_tenant_is_404(
    app: FastAPI, client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    @app.get("/v1/test/tenants/{tenant_id}/thing")
    async def thing(tenant_id: Annotated[str, Depends(require_own_tenant)]) -> dict[str, str]:
        return {"tenant_id": tenant_id}

    own = await client.get("/v1/test/tenants/acme/thing", headers=token_headers("alice"))
    assert own.status_code == 200 and own.json() == {"tenant_id": "acme"}
    other = await client.get("/v1/test/tenants/globex/thing", headers=token_headers("alice"))
    unknown = await client.get("/v1/test/no-such-route", headers=token_headers("alice"))
    assert other.status_code == 404 == unknown.status_code
    assert {k: v for k, v in other.json().items() if k not in ("request_id", "trace_id")} == {
        k: v for k, v in unknown.json().items() if k not in ("request_id", "trace_id")
    }


async def test_expired_session_is_refused_after_its_lifetime(
    client: httpx.AsyncClient, tokens: TokenFactory, audit_written: AuditWritten
) -> None:
    token = tokens.mint("alice")
    assert (await client.get("/v1/me", headers=bearer(token))).status_code == 200
    tokens.clock.advance(seconds=timedelta(minutes=6).total_seconds())  # type: ignore[attr-defined]
    response = await client.get("/v1/me", headers=bearer(token))
    assert response.status_code == 401
    await audit_written()
    assert await denial_reasons() == ["expired"]
