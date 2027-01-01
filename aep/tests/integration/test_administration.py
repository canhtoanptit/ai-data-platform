"""Administration through HTTP against the database (WP-1.5; 02 §21.2 to §21.5, 04 §3.7, §4.7).

Grants applied at once and held for a second person; who may confirm, cancel or reject; what makes a held
change superseded or expired; settings and the If-Match they are made against; the tenant's capability switch;
locks that are never refused and never silent; machine callers; and the races between administrators, each
with a defined winner and real concurrent transactions.

Development users (04 §2.4): `grace` is the one access administrator of `globex`; `carol` and `frank` are
`acme`'s, and `acme` is the operator tenant of the test settings, so `carol` is also an operator.
"""

import ast
import asyncio
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from typer.testing import CliRunner

from aep.api.main import create_app
from aep.auth.jwks import StaticJwksProvider
from aep.cli import app as cli
from aep.common.settings import Settings
from aep.observability import counters
from aep.runtime.container import Container, build_container
from tests.support.admin import as_admin, confirm, decide, held, on_record
from tests.support.audit_rows import audit_rows
from tests.support.db import admin_conn, count
from tests.support.determinism import FixedClock
from tests.support.registry import EnablePack, install_packs
from tests.support.tokens import TokenFactory, bearer

pytestmark = pytest.mark.integration

ALICE = "094a665b-68f5-4654-aec7-d3cffbb77d5e"
CAROL = "0089c6dd-b740-47d8-85c9-78336aa12bf6"
FRANK = "f1597e5c-c098-4fc8-a181-e97e8d585e14"
DAVE = "4fe5fbf5-06b4-434c-b481-9db1ee1cb403"
GRACE = "656e97a8-c7bf-4a39-9564-09c94761b932"
HEIDI = "91257613-9474-49c7-8362-3004c7cb8756"
SECOND = "7a0c5e2e-4f6b-4c1d-9a51-1f1d2b3c4d5e"  # a second access administrator of globex, minted
REASON = "left the company on Friday"
PLAIN = ("role:hr_staff", "platform.insights.read")
SENSITIVE = ("role:hr_staff", "platform.audit.read")


# --- helpers ------------------------------------------------------------------------------------------------


async def read_bindings(client: httpx.AsyncClient, user: str, tenant: str) -> dict[str, Any]:
    response = await client.get(f"/v1/admin/tenants/{tenant}/role-bindings", headers=as_admin(client, user))
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def post_bindings(
    client: httpx.AsyncClient,
    user: str,
    tenant: str,
    *,
    version: int | None = None,
    dry_run: bool = False,
    headers: dict[str, str] | None = None,
    **lists: Sequence[tuple[str, str]],
) -> httpx.Response:
    if version is None:
        version = (await read_bindings(client, user, tenant))["version"]
    body = {
        "base_version": version,
        **{k: [{"principal": p, "permission": q} for p, q in v] for k, v in lists.items()},
    }
    return await client.post(
        f"/v1/admin/tenants/{tenant}/role-bindings",
        headers=headers or as_admin(client, user),
        json=body,
        params={"dry_run": "true"} if dry_run else None,
    )


async def permissions_of(client: httpx.AsyncClient, user: str, org: str | None = None) -> list[str]:
    response = await client.get("/v1/me", headers=as_admin(client, user, org))
    assert response.status_code == 200, response.text
    permissions: list[str] = response.json()["permissions"]
    return permissions


async def binding_row(tenant: str, principal: str, permission: str) -> tuple[str, str] | None:
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select source, status from control.role_bindings"
            " where tenant_id = %s and principal = %s and permission = %s",
            [tenant, principal, permission],
        )
        row = await cursor.fetchone()
        return None if row is None else (str(row[0]), str(row[1]))


async def change_row(change_id: str) -> dict[str, Any]:
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select status, decided_by, requested_by, tenant_id from control.admin_changes"
            " where change_id = %s",
            [change_id],
        )
        row = await cursor.fetchone()
        assert row is not None, change_id
        return dict(zip(("status", "decided_by", "requested_by", "tenant_id"), row, strict=True))


async def revision() -> int:
    async with admin_conn() as conn:
        return await count(conn, "select revision from control.registry_revision")


async def settings_of(client: httpx.AsyncClient, user: str, tenant: str, **params: str) -> dict[str, Any]:
    response = await client.get(
        f"/v1/admin/tenants/{tenant}/settings", headers=as_admin(client, user), params=params or None
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def patch_settings(
    client: httpx.AsyncClient,
    user: str,
    tenant: str,
    patch: dict[str, Any],
    *,
    version: int | None = None,
    dry_run: bool = False,
) -> httpx.Response:
    if version is None:
        version = (await settings_of(client, user, tenant))["settings_version"]
    return await client.patch(
        f"/v1/admin/tenants/{tenant}/settings",
        headers={**as_admin(client, user), "If-Match": str(version)},
        json=patch,
        params={"dry_run": "true"} if dry_run else None,
    )


async def lock(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    subject: str,
    *,
    tenant_id: str | None = None,
    reason: str = REASON,
) -> httpx.Response:
    return await client.post(
        f"/v1/admin/subjects/{subject}/lock",
        headers=headers,
        json={"reason": reason},
        params={"tenant_id": tenant_id} if tenant_id else None,
    )


async def unlock(
    client: httpx.AsyncClient, headers: dict[str, str], subject: str, *, tenant_id: str | None = None
) -> httpx.Response:
    return await client.post(
        f"/v1/admin/subjects/{subject}/unlock",
        headers=headers,
        json={"reason": "back from leave, checked"},
        params={"tenant_id": tenant_id} if tenant_id else None,
    )


def second_admin(client: httpx.AsyncClient) -> dict[str, str]:
    """A second access administrator of globex: grace's memberships under another subject."""
    return as_admin(client, "grace", sub=SECOND, preferred_username="second-admin", email=None)


async def register_leaver(tenant: str = "globex", client_id: str = "globex-leaver") -> None:
    """A machine of the tenant given the one administrative permission a machine may hold."""
    async with admin_conn() as conn:
        await conn.execute(
            "insert into control.service_clients (client_id, tenant_id, purpose, changed_by)"
            " values (%s, %s, 'the leaver process', 'sub:test')",
            [client_id, tenant],
        )
        await conn.execute(
            "insert into control.role_bindings (tenant_id, principal, permission, source, changed_by)"
            " values (%s, %s, 'platform.subjects.lock', 'tenant_admin', 'sub:test')",
            [tenant, f"service:{client_id}"],
        )


def is_denied(response: httpx.Response, reason: str | None = None) -> bool:
    if response.status_code != 403 or response.json()["code"] != "policy.denied":
        return False
    return reason is None or response.json().get("reason") == reason


# --- grants ------------------------------------------------------------------------------------------------


async def test_plain_grant_applies_at_once(client: httpx.AsyncClient) -> None:
    assert "platform.insights.read" not in await permissions_of(client, "heidi", "globex")
    before = await read_bindings(client, "grace", "globex")
    moved_from = await revision()
    response = await post_bindings(client, "grace", "globex", add=[PLAIN])
    assert response.status_code == 200, response.text
    assert response.json() == {"version": before["version"] + 1}
    assert await revision() == moved_from + 1
    assert await binding_row("globex", *PLAIN) == ("tenant_admin", "active")
    # heidi is HR staff in globex: her next request carries the permission.
    assert "platform.insights.read" in await permissions_of(client, "heidi", "globex")
    [event] = await audit_rows("globex", "tenant.role_bindings_changed")
    assert event["details"]["added"] == [{"principal": PLAIN[0], "permission": PLAIN[1]}]
    assert event["subject_id"] == GRACE and event["actor"][0]["id"] == GRACE
    after = await read_bindings(client, "grace", "globex")
    [row] = [b for b in after["bindings"] if (b["principal"], b["permission"]) == PLAIN]
    assert row["source"] == "tenant_admin" and row["sensitive"] is False and row["changed_by"] == GRACE


async def test_sensitive_grant_is_held(client: httpx.AsyncClient) -> None:
    await on_record(client, as_admin(client, "heidi", "globex"), "dave", "grace")
    version = (await read_bindings(client, "grace", "globex"))["version"]
    response = await post_bindings(client, "grace", "globex", add=[SENSITIVE])
    change_id = held(response)
    summary = response.json()["summary"]
    assert summary["add"] == [{"principal": SENSITIVE[0], "permission": SENSITIVE[1], "sensitive": True}]
    # heidi, seen with the role, would gain it; nobody else on record holds the principal.
    assert summary["impact"]["permissions"] == [{"permission": "platform.audit.read", "gain": 1, "lose": 0}]
    assert summary["requested_by"]["subject_id"] == GRACE
    # Nothing is granted, and the version has not moved.
    assert await binding_row("globex", *SENSITIVE) is None
    assert "platform.audit.read" not in await permissions_of(client, "heidi", "globex")
    assert (await read_bindings(client, "grace", "globex"))["version"] == version
    assert (await change_row(change_id))["status"] == "pending"
    [requested] = await audit_rows("globex", "admin.change_requested")
    assert requested["details"]["change_id"] == change_id and requested["subject_id"] == GRACE


async def test_review_and_inspect_permissions_are_sensitive(client: httpx.AsyncClient) -> None:
    for permission in ("platform.quality.review", "platform.requests.inspect"):
        held(await post_bindings(client, "grace", "globex", add=[("role:hr_staff", permission)]))
        broad = await post_bindings(client, "grace", "globex", add=[("role:employee", permission)])
        assert broad.status_code == 422 and broad.json()["reason"] == "broad_principal", broad.text
        assert await binding_row("globex", "role:hr_staff", permission) is None
        assert await binding_row("globex", "role:employee", permission) is None


async def test_requester_cannot_confirm(client: httpx.AsyncClient) -> None:
    change_id = held(await post_bindings(client, "grace", "globex", add=[SENSITIVE]))
    response = await decide(client, change_id, "grace")
    assert is_denied(response, "change.self"), response.text
    assert (await change_row(change_id))["status"] == "pending"
    assert await binding_row("globex", *SENSITIVE) is None


async def denials_on_record(tenant: str, subject: str, action: str) -> list[tuple[list[str], int]]:
    """The stored denials of `action` by `subject`, each with how many `policy.evaluated` events name it."""
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select d.reasons, (select count(*) from audit.audit_events e"
            " where e.event_type = 'policy.evaluated' and e.policy_decision_id = d.decision_id)"
            " from runtime.policy_decisions d"
            " where d.tenant_id = %s and d.subject_id = %s and d.action = %s and not d.allow",
            [tenant, subject, action],
        )
        return [(list(row[0]), int(row[1])) for row in await cursor.fetchall()]


async def test_a_self_approval_is_on_record(client: httpx.AsyncClient) -> None:
    """Every `policy.denied` leaves a record (02 §12.5): the requester deciding their own change is refused
    by the engine first, stored and audited, and told `change.self` as before."""
    change_id = held(await post_bindings(client, "grace", "globex", add=[SENSITIVE]))
    assert is_denied(await decide(client, change_id, "grace"), "change.self")
    [(reasons, events)] = await denials_on_record("globex", GRACE, "admin_change.decide")
    assert "change.self" in reasons and events == 1


async def test_a_non_requesters_cancel_is_on_record(client: httpx.AsyncClient) -> None:
    change_id = held(await post_bindings(client, "carol", "acme", add=[SENSITIVE]))
    assert is_denied(await decide(client, change_id, "frank", "cancel"), "change.not_requester")
    assert await denials_on_record("acme", FRANK, "admin_change.cancel") == [(["change.not_requester"], 1)]


async def test_an_operator_permission_asked_for_from_outside_is_on_record(client: httpx.AsyncClient) -> None:
    """A binding change naming an operator permission, asked for in globex — the suppression of the seeded
    `role:platform_admin` binding of `platform.killswitch`, which has no effect there: the engine's
    `tenants.manage` on the tenant acted on refuses it (`scope.operator_only`), stored and audited."""
    refused = await post_bindings(
        client, "grace", "globex", suppress=[("role:platform_admin", "platform.killswitch")]
    )
    assert is_denied(refused, "scope.operator_only"), refused.text
    [(reasons, events)] = await denials_on_record("globex", GRACE, "tenants.manage")
    assert "scope.operator_only" in reasons and events == 1


async def test_second_admin_confirms(client: httpx.AsyncClient) -> None:
    assert "platform.audit.read" not in await permissions_of(client, "erin")
    change_id = held(await post_bindings(client, "carol", "acme", add=[SENSITIVE]))
    body = await confirm(client, change_id, "frank")
    assert body["decided_by"] == FRANK and "change" not in body  # the change itself is the requester's
    assert await binding_row("acme", *SENSITIVE) == ("tenant_admin", "active")
    assert "platform.audit.read" in await permissions_of(client, "erin")
    [requested] = await audit_rows("acme", "admin.change_requested")
    [decided] = await audit_rows("acme", "admin.change_decided")
    assert requested["subject_id"] == CAROL and decided["subject_id"] == FRANK
    assert decided["details"]["requested_by"] == CAROL and decided["details"]["decided_by"] == FRANK
    assert decided["details"]["payload_hash"] == requested["details"]["payload_hash"]
    [applied] = await audit_rows("acme", "tenant.role_bindings_changed")
    assert applied["details"]["change_id"] == change_id and applied["details"]["confirmed_by"] == FRANK
    assert applied["details"]["requested_by"] == CAROL


async def test_refusals_over_http(
    client: httpx.AsyncClient, container: Container, tmp_path: Path, reseed: Any
) -> None:
    # S67: another pack's permission, `platform.*`, a sensitive permission to everyone, the last
    # administrator.
    await install_packs(container.registry, tmp_path, "valid_action")  # installed; enabled for nobody
    before = await read_bindings(client, "grace", "globex")
    cases = [
        ({"add": [("role:collections_lead", "collections.promises.write")]}, 422, "not_grantable"),
        ({"add": [("role:hr_staff", "platform.*")]}, 422, "not_grantable"),
        ({"add": [("role:employee", "platform.audit.read")]}, 422, "broad_principal"),
        ({"suppress": [("role:access_admin", "platform.access.admin")]}, 409, "last_admin"),
    ]
    for lists, status, reason in cases:
        response = await post_bindings(client, "grace", "globex", **lists)
        assert response.status_code == status and response.json()["reason"] == reason, (lists, response.text)
    # The last binding of the permission removed, when it is the tenant's own: grace administers through her
    # group's binding once the seeded row is switched off.
    async with admin_conn() as conn:
        await conn.execute(
            "update control.role_bindings set status = 'suppressed' where tenant_id = 'globex'"
            " and principal = 'role:access_admin' and permission = 'platform.access.admin'"
        )
        await conn.execute(
            "insert into control.role_bindings (tenant_id, principal, permission, source, changed_by) values"
            " ('globex', 'group:/administration/access_admins', 'platform.access.admin', 'tenant_admin', 'x')"
        )
    try:
        removal = await post_bindings(
            client,
            "grace",
            "globex",
            remove=[("group:/administration/access_admins", "platform.access.admin")],
        )
        assert removal.status_code == 409 and removal.json()["reason"] == "last_admin", removal.text
    finally:
        async with admin_conn() as conn:
            await conn.execute(
                "delete from control.role_bindings where principal like 'group:/administration%'"
            )
        await reseed()
    # Nothing changed: no row, no version, no event.
    after = await read_bindings(client, "grace", "globex")
    assert after["version"] == before["version"] and len(after["bindings"]) == len(before["bindings"])
    assert await audit_rows("globex", "tenant.role_bindings_changed") == []
    assert await audit_rows("globex", "admin.change_requested") == []


async def test_requester_cancels_and_nobody_else_can(client: httpx.AsyncClient) -> None:
    change_id = held(await post_bindings(client, "carol", "acme", add=[SENSITIVE]))
    refused = await decide(client, change_id, "frank", "cancel")
    assert is_denied(refused, "change.not_requester"), refused.text
    assert (await change_row(change_id))["status"] == "pending"
    cancelled = await decide(client, change_id, "carol", "cancel")
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    assert (await change_row(change_id))["decided_by"] == CAROL
    again = await decide(client, change_id, "frank")
    assert again.status_code == 409 and again.json()["reason"] == "not_pending"


async def test_reject_by_a_second_person(client: httpx.AsyncClient) -> None:
    change_id = held(await post_bindings(client, "carol", "acme", add=[SENSITIVE]))
    rejected = await decide(client, change_id, "frank", "reject")
    assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"
    assert await binding_row("acme", *SENSITIVE) is None


async def test_operator_may_be_the_second_person(client: httpx.AsyncClient) -> None:
    change_id = held(await post_bindings(client, "grace", "globex", add=[SENSITIVE]))
    # Without the parameter the change is looked up in carol's own tenant; with another tenant's, in that one.
    for tenant in (None, "acme"):
        missing = await decide(client, change_id, "carol", tenant_id=tenant)
        assert missing.status_code == 404, (tenant, missing.text)
    await confirm(client, change_id, "carol", tenant_id="globex")
    assert await binding_row("globex", *SENSITIVE) == ("tenant_admin", "active")


async def test_leavers_request_is_not_confirmed(client: httpx.AsyncClient) -> None:
    # Locked after asking: the lock cancels the change.
    change_id = held(await post_bindings(client, "carol", "acme", add=[SENSITIVE]))
    assert (await lock(client, as_admin(client, "frank"), CAROL)).status_code == 200
    assert await change_row(change_id) | {"tenant_id": None} == {
        "status": "cancelled",
        "decided_by": "system:lock",
        "requested_by": CAROL,
        "tenant_id": None,
    }
    late = await decide(client, change_id, "frank")
    assert late.status_code == 409 and late.json()["reason"] == "not_pending"
    # Lost the role after asking (the subject record rewritten, as a new token would): superseded.
    other = held(await post_bindings(client, "grace", "globex", add=[SENSITIVE]))
    async with admin_conn() as conn:
        await conn.execute(
            "update runtime.subjects set roles = '{employee}', groups = '{/staff}'"
            " where tenant_id = 'globex' and subject_id = %s",
            [GRACE],
        )
    response = await decide(client, other, "frank", tenant_id="globex")  # an operator: carol is locked
    assert response.status_code == 409 and response.json()["reason"] == "superseded", response.text
    assert (await change_row(other))["status"] == "superseded"
    assert await binding_row("globex", *SENSITIVE) is None
    [decided] = [
        e for e in await audit_rows("globex", "admin.change_decided") if e["details"]["change_id"] == other
    ]
    assert decided["details"]["cause"] == "requester_not_entitled"


async def test_change_superseded_when_version_moved(client: httpx.AsyncClient) -> None:
    change_id = held(await post_bindings(client, "grace", "globex", add=[SENSITIVE]))
    assert (await post_bindings(client, "grace", "globex", add=[PLAIN])).status_code == 200
    response = await decide(client, change_id, "carol", tenant_id="globex")
    assert response.status_code == 409 and response.json()["reason"] == "superseded", response.text
    assert (await change_row(change_id))["status"] == "superseded"
    assert await binding_row("globex", *SENSITIVE) is None


async def test_change_superseded_when_its_pack_was_disabled(
    client: httpx.AsyncClient, container: Container, enable_pack: EnablePack, tmp_path: Path
) -> None:
    """Three days is long enough for a pack to be disabled under a held grant (WP-1.5 pitfalls)."""
    await install_packs(container.registry, tmp_path, "valid_action")
    await enable_pack("globex", "valid_action")
    change_id = held(
        await post_bindings(client, "grace", "globex", add=[("role:hr_staff", "collections.promises.write")])
    )
    off = await client.put(
        "/v1/admin/tenants/globex/packs/valid_action",
        headers=as_admin(client, "grace"),
        json={"enabled": False},
    )
    assert off.status_code == 200
    response = await decide(client, change_id, "carol", tenant_id="globex")
    assert response.status_code == 409 and response.json()["reason"] == "superseded", response.text
    [decided] = await audit_rows("globex", "admin.change_decided")
    assert decided["details"]["cause"] == "not_grantable"


async def test_change_expires(client: httpx.AsyncClient, container: Container, clock: FixedClock) -> None:
    first = held(await post_bindings(client, "grace", "globex", add=[SENSITIVE]))
    second = held(
        await post_bindings(client, "grace", "globex", add=[("role:hr_staff", "platform.guards.review")])
    )
    clock.advance(seconds=container.settings.admin_change_ttl_s)
    response = await decide(client, first, "carol", tenant_id="globex")
    assert response.status_code == 409 and response.json()["reason"] == "expired", response.text
    assert (await change_row(first))["status"] == "expired"
    listed = await client.get("/v1/admin/changes", headers=as_admin(client, "grace"))
    assert {c["change_id"]: c["status"] for c in listed.json()} == {first: "expired", second: "expired"}
    assert (await change_row(second))["status"] == "pending"  # shown expired; marked by the job
    assert await container.changes.expire_due("globex", clock.now()) == 1
    assert (await change_row(second))["status"] == "expired"
    assert await container.changes.expire_due("globex", clock.now()) == 0
    assert await binding_row("globex", *SENSITIVE) is None


async def test_dry_run_changes_nothing(client: httpx.AsyncClient) -> None:
    version = (await read_bindings(client, "grace", "globex"))["version"]
    would_hold = await post_bindings(client, "grace", "globex", add=[SENSITIVE], dry_run=True)
    assert would_hold.status_code == 200 and would_hold.json()["would"] == "hold", would_hold.text
    assert would_hold.json()["summary"]["add"][0]["sensitive"] is True
    would_apply = await post_bindings(client, "grace", "globex", add=[PLAIN], dry_run=True)
    assert would_apply.json()["would"] == "apply"
    refused = await post_bindings(client, "grace", "globex", add=[("role:x", "platform.*")], dry_run=True)
    assert refused.status_code == 422 and refused.json()["reason"] == "not_grantable"
    loosening = await patch_settings(
        client, "grace", "globex", {"guards": {"trusted_sources": ["s.a"]}}, dry_run=True
    )
    assert loosening.json()["would"] == "hold"
    assert loosening.json()["summary"]["changes"] == [
        {"key": "guards.trusted_sources", "old": [], "new": ["s.a"]}
    ]
    async with admin_conn() as conn:
        assert await count(conn, "select count(*) from control.admin_changes") == 0
        assert await count(conn, "select count(*) from audit.audit_events where tenant_id = 'globex'") == 0
    assert (await read_bindings(client, "grace", "globex"))["version"] == version
    assert await binding_row("globex", *PLAIN) is None


async def test_changes_are_shown_only_to_the_requester_and_who_could_decide(
    client: httpx.AsyncClient,
) -> None:
    change_id = held(await post_bindings(client, "grace", "globex", add=[SENSITIVE]))
    mine = await client.get(f"/v1/admin/changes/{change_id}", headers=as_admin(client, "grace"))
    assert mine.status_code == 200 and mine.json()["change"]["add"] == [
        {"principal": SENSITIVE[0], "permission": SENSITIVE[1]}
    ]
    # dave holds no administrative permission in globex: the change is not there for him.
    assert (
        await client.get(f"/v1/admin/changes/{change_id}", headers=as_admin(client, "dave"))
    ).status_code == 404
    assert (await client.get("/v1/admin/changes", headers=as_admin(client, "dave"))).json() == []
    # The operator sees it, with the summary and without the change as requested.
    seen = await client.get(
        f"/v1/admin/changes/{change_id}", headers=as_admin(client, "carol"), params={"tenant_id": "globex"}
    )
    assert seen.status_code == 200 and "change" not in seen.json() and seen.json()["summary"]["add"]
    pending = await client.get(
        "/v1/admin/changes",
        headers=as_admin(client, "carol"),
        params={"tenant_id": "globex", "status": "pending"},
    )
    assert [c["change_id"] for c in pending.json()] == [change_id]


async def test_operator_queue_lists_what_waits_for_an_operator(
    client: httpx.AsyncClient, container: Container, tmp_path: Path
) -> None:
    await install_packs(container.registry, tmp_path, "valid_action")
    response = await client.put(
        "/v1/admin/tenants/globex/packs/valid_action",
        headers=as_admin(client, "carol"),
        json={"enabled": True},
    )
    change_id = held(response)
    held(await post_bindings(client, "grace", "globex", add=[SENSITIVE]))  # a tenant's: not the operator's
    queue = await client.get(
        "/v1/admin/changes", headers=as_admin(client, "frank"), params={"scope": "operator"}
    )
    assert [(c["change_id"], c["tenant_id"], c["kind"]) for c in queue.json()] == [
        (change_id, "globex", "pack_enable")
    ]
    refused = await client.get(
        "/v1/admin/changes", headers=as_admin(client, "grace"), params={"scope": "operator"}
    )
    assert is_denied(refused, "scope.operator_only")


# --- pack defaults and enabling ----------------------------------------------------------------------------


async def test_suppress_pack_default(
    client: httpx.AsyncClient, container: Container, enable_pack: EnablePack, tmp_path: Path
) -> None:
    await install_packs(container.registry, tmp_path, "valid_minimal")
    await enable_pack("globex", "valid_minimal")
    assert "weather.read" in await permissions_of(client, "dave")
    response = await post_bindings(client, "grace", "globex", suppress=[("role:employee", "weather.read")])
    assert response.status_code == 200, response.text
    assert await binding_row("globex", "role:employee", "weather.read") == ("pack", "suppressed")
    assert "weather.read" not in await permissions_of(client, "dave")
    # Re-enabling the pack — the operator's act, at once for a pack with no sensitive default — keeps it so.
    again = await client.put(
        "/v1/admin/tenants/globex/packs/valid_minimal",
        headers=as_admin(client, "carol"),
        json={"enabled": True},
    )
    assert again.status_code == 200, again.text
    assert await binding_row("globex", "role:employee", "weather.read") == ("pack", "suppressed")
    assert "weather.read" not in await permissions_of(client, "dave")


async def test_restore_of_sensitive_default_is_held(
    client: httpx.AsyncClient, container: Container, enable_pack: EnablePack, tmp_path: Path
) -> None:
    await install_packs(container.registry, tmp_path, "valid_action")
    await enable_pack("globex", "valid_action")
    default = ("role:collections_team_lead", "collections.promises.write")  # gates a tier R3 capability
    suppressed = await post_bindings(client, "grace", "globex", suppress=[default])
    assert suppressed.status_code == 200, suppressed.text  # closing: one person, at once
    change_id = held(await post_bindings(client, "grace", "globex", restore=[default]))
    assert await binding_row("globex", *default) == ("pack", "suppressed")
    await confirm(client, change_id, "carol", tenant_id="globex")
    assert await binding_row("globex", *default) == ("pack", "active")


async def test_pack_with_sensitive_default_is_held_at_enable(
    client: httpx.AsyncClient, container: Container, tmp_path: Path
) -> None:
    await install_packs(container.registry, tmp_path, "valid_action", "valid_minimal")
    put = {"json": {"enabled": True}}
    response = await client.put(
        "/v1/admin/tenants/globex/packs/valid_action", headers=as_admin(client, "carol"), **put
    )
    change_id = held(response)
    summary = response.json()["summary"]
    assert summary["sensitive_defaults"] == [
        {"principal": "role:collections_team_lead", "permission": "collections.promises.write", "subjects": 0}
    ]
    assert (await container.registry.cache.refresh()).enabled_packs("globex") == frozenset()
    assert is_denied(await decide(client, change_id, "carol", tenant_id="globex"), "change.self")
    await confirm(client, change_id, "grace")  # the tenant's access administrator accepts who gets what
    assert (await container.registry.cache.refresh()).enabled_packs("globex") == {"valid_action"}
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select principal, permission, status from control.role_bindings"
            " where tenant_id = 'globex' and pack_id = 'valid_action' order by 1, 2"
        )
        rows = await cursor.fetchall()
    assert len(rows) == 3 and {status for *_, status in rows} == {"active"}
    # One transaction with the decision (D9): the event names the confirmer, with who asked and the change.
    [event] = await audit_rows("globex", "tenant.pack_changed")
    assert event["details"]["enabled"] is True and event["actor"][0]["id"] == GRACE
    assert event["subject_id"] == GRACE
    assert (event["details"]["requested_by"], event["details"]["confirmed_by"]) == (CAROL, GRACE)
    assert event["details"]["change_id"] == change_id
    # A pack with no sensitive default is enabled at once (S67, last clause).
    plain = await client.put(
        "/v1/admin/tenants/globex/packs/valid_minimal", headers=as_admin(client, "carol"), **put
    )
    assert plain.status_code == 200 and plain.json()["enabled"] is True and plain.json()["seeded"] == 1


async def test_pack_enable_is_superseded_by_a_new_release(
    client: httpx.AsyncClient, container: Container, tmp_path: Path
) -> None:
    await install_packs(container.registry, tmp_path, "valid_action")
    change_id = held(
        await client.put(
            "/v1/admin/tenants/globex/packs/valid_action",
            headers=as_admin(client, "carol"),
            json={"enabled": True},
        )
    )
    # The release it was asked for is no longer the active one (suspended under it).
    async with admin_conn() as conn:
        await conn.execute(
            "update control.domain_pack_releases set status = 'suspended' where pack_id = 'valid_action'"
        )
        await conn.execute(
            "update control.registry_item_versions set status = 'suspended' where pack_id = 'valid_action'"
        )
        await conn.execute("update control.registry_revision set revision = revision + 1")
    response = await decide(client, change_id, "grace")
    assert response.status_code == 409 and response.json()["reason"] == "superseded", response.text
    assert (await container.registry.cache.refresh()).enabled_packs("globex") == frozenset()


# --- settings ----------------------------------------------------------------------------------------------


async def test_settings_loosening_is_held_and_tightening_is_not(client: httpx.AsyncClient) -> None:
    # S68.
    held(await patch_settings(client, "grace", "globex", {"guards": {"trusted_sources": ["src.partner"]}}))
    tightened = await patch_settings(client, "grace", "globex", {"guards": {"strict_sources": True}})
    assert tightened.status_code == 200 and tightened.json()["settings"]["guards"]["strict_sources"] is True
    on = await patch_settings(client, "grace", "globex", {"approvals": {"r2_requires_approval": True}})
    assert on.status_code == 200, on.text
    held(await patch_settings(client, "grace", "globex", {"approvals": {"r2_requires_approval": False}}))
    current = await settings_of(client, "grace", "globex")
    assert current["settings"]["approvals"]["r2_requires_approval"] is True
    assert current["settings"]["guards"]["trusted_sources"] == []
    # A secret reference: held, confirmed by an operator, and in the trail by name only.
    ref = "vault:kv/aep/globex-webhook"
    change_id = held(await patch_settings(client, "grace", "globex", {"notifications": {"secret_ref": ref}}))
    await confirm(client, change_id, "carol", tenant_id="globex")
    assert (await settings_of(client, "grace", "globex"))["settings"]["notifications"]["secret_ref"] == ref
    events = await audit_rows("globex", "tenant.settings_changed")
    assert [[c["key"] for c in e["details"]["changes"]] for e in events] == [
        ["guards.strict_sources"],
        ["approvals.r2_requires_approval"],
        ["notifications.secret_ref"],
    ]
    assert events[-1]["details"]["changes"] == [{"key": "notifications.secret_ref", "old": None, "new": ref}]
    assert events[-1]["details"]["confirmed_by"] == CAROL and events[-1]["details"]["requested_by"] == GRACE


async def test_a_webhook_address_is_in_the_trail_by_host_and_hash(client: httpx.AsyncClient) -> None:
    address = "https://hooks.globex.example/services/T000/B000/s3cr3t-path-token"
    change_id = held(
        await patch_settings(client, "grace", "globex", {"notifications": {"webhook_url": address}})
    )
    await confirm(client, change_id, "carol", tenant_id="globex")
    removed = await patch_settings(client, "grace", "globex", {"notifications": {"webhook_url": None}})
    assert removed.status_code == 200  # removing the webhook is a tightening
    trail = str(await audit_rows("globex", "tenant.settings_changed"))
    assert "s3cr3t" not in trail and "https://hooks.globex.example sha256:" in trail


async def test_settings_if_match(client: httpx.AsyncClient) -> None:
    current = await settings_of(client, "grace", "globex")
    patch = {"default_locale": "en-GB"}
    missing = await client.patch(
        "/v1/admin/tenants/globex/settings", headers=as_admin(client, "grace"), json=patch
    )
    assert missing.status_code == 422 and missing.json()["reason"] == "if_match", missing.text
    for bad in ("", "seven", "-1"):
        response = await client.patch(
            "/v1/admin/tenants/globex/settings",
            headers={**as_admin(client, "grace"), "If-Match": bad},
            json=patch,
        )
        assert response.status_code == 422, bad
    stale = await patch_settings(client, "grace", "globex", patch, version=current["settings_version"] - 1)
    assert stale.status_code == 409 and stale.json()["reason"] == "stale"
    applied = await patch_settings(client, "grace", "globex", patch, version=current["settings_version"])
    assert (
        applied.status_code == 200 and applied.json()["settings_version"] == current["settings_version"] + 1
    )
    again = await patch_settings(
        client, "grace", "globex", {"default_locale": "fr"}, version=current["settings_version"]
    )
    assert again.status_code == 409  # the version it was made against has moved
    invalid = await patch_settings(client, "grace", "globex", {"approvals": {"authz_window_seconds": 5}})
    assert invalid.status_code == 422 and invalid.json()["reason"] == "invalid"


async def test_operator_keys_need_operator(client: httpx.AsyncClient) -> None:
    refused = await patch_settings(client, "grace", "globex", {"budget": {"monthly_cost_usd": 5000.0}})
    assert is_denied(refused), refused.text
    # The operator sets them, at once, for any tenant.
    version = (await settings_of(client, "carol", "globex"))["settings_version"]
    response = await client.patch(
        "/v1/admin/tenants/globex/settings",
        headers={**as_admin(client, "carol"), "If-Match": str(version)},
        json={"budget": {"monthly_cost_usd": 5000.0}},
    )
    assert response.status_code == 200 and response.json()["settings"]["budget"]["monthly_cost_usd"] == 5000.0
    # ... and never the tenant's own keys of another tenant, nor both kinds at once.
    own_keys = await client.patch(
        "/v1/admin/tenants/globex/settings",
        headers={**as_admin(client, "carol"), "If-Match": str(version + 1)},
        json={"default_locale": "de"},
    )
    assert is_denied(own_keys)
    mixed = await patch_settings(
        client, "carol", "acme", {"budget": {"daily_cost_usd": 1.0}, "default_locale": "de"}
    )
    assert mixed.status_code == 422 and mixed.json()["reason"] == "mixed_owners"


# --- the capability switch ---------------------------------------------------------------------------------


async def test_capability_switch_off_and_on(
    client: httpx.AsyncClient, container: Container, enable_pack: EnablePack, tmp_path: Path
) -> None:
    await install_packs(container.registry, tmp_path, "valid_minimal", "valid_action")
    await enable_pack("globex", "valid_minimal")
    path = "/v1/admin/tenants/globex/capabilities/weather.current.read"
    dave = as_admin(client, "dave")

    async def discovered() -> list[str]:
        return [c["capability_id"] for c in (await client.get("/v1/capabilities", headers=dave)).json()]

    # On without an earlier off: nothing to undo.
    early = await client.put(
        path, headers=as_admin(client, "grace"), json={"enabled": True, "reason": "turn it on now"}
    )
    assert early.status_code == 409 and early.json()["reason"] == "not_switched_off"
    assert await discovered() == ["weather.current.read"]
    off = await client.put(
        path, headers=as_admin(client, "grace"), json={"enabled": False, "reason": "vendor outage today"}
    )
    assert off.status_code == 200 and off.json()["enabled"] is False
    assert await discovered() == []
    assert (await client.get("/v1/capabilities/weather.current.read", headers=dave)).status_code == 404
    on = await client.put(
        path, headers=as_admin(client, "grace"), json={"enabled": True, "reason": "vendor is back up"}
    )
    assert on.status_code == 200 and on.json()["enabled"] is True
    assert await discovered() == ["weather.current.read"]
    [first, second] = await audit_rows("globex", "tenant.capability_switched")
    assert (first["details"]["enabled"], second["details"]["enabled"]) == (False, True)
    # A capability of a pack the tenant has not enabled is not there; nor for someone without the permission.
    other = await client.put(
        "/v1/admin/tenants/globex/capabilities/collections.case.read",
        headers=as_admin(client, "grace"),
        json={"enabled": False, "reason": "not ours to switch"},
    )
    assert other.status_code == 404
    assert is_denied(
        await client.put(path, headers=dave, json={"enabled": False, "reason": "dave is no admin"})
    )


# --- locks -------------------------------------------------------------------------------------------------


async def test_lock_and_unlock(client: httpx.AsyncClient) -> None:
    alice = as_admin(client, "alice")
    assert (await client.get("/v1/me", headers=alice)).status_code == 200
    locked = await lock(client, as_admin(client, "frank"), ALICE)
    assert locked.status_code == 200, locked.text
    assert locked.json()["created"] is True and locked.json()["source"] == "admin"
    assert locked.json()["locked_by"] == FRANK
    # In this process the lock is seen at once (S69, request half).
    refused = await client.get("/v1/me", headers=as_admin(client, "alice"))
    assert refused.status_code == 403 and refused.json()["code"] == "auth.subject_locked"
    by_locker = await unlock(client, as_admin(client, "frank"), ALICE)
    assert is_denied(by_locker, "lock.self"), by_locker.text
    by_other = await unlock(client, as_admin(client, "carol"), ALICE)
    assert by_other.status_code == 200 and by_other.json()["lifted_by"] == CAROL
    assert (await client.get("/v1/me", headers=as_admin(client, "alice"))).status_code == 200
    not_locked = await unlock(client, as_admin(client, "frank"), ALICE)
    assert not_locked.status_code == 409 and not_locked.json()["reason"] == "not_locked"
    assert [e["details"]["reason"] for e in await audit_rows("acme", "subject.locked")] == [REASON]
    [lifted] = await audit_rows("acme", "subject.unlocked")
    assert lifted["details"]["locked_by"] == FRANK and lifted["details"]["lifted_by"] == CAROL


async def test_nobody_locks_or_unlocks_themselves(client: httpx.AsyncClient) -> None:
    assert is_denied(await lock(client, as_admin(client, "carol"), CAROL), "lock.self")
    assert is_denied(await unlock(client, as_admin(client, "carol"), CAROL), "lock.self")
    async with admin_conn() as conn:
        assert await count(conn, "select count(*) from control.subject_locks") == 0


async def test_a_lock_needs_its_permission_and_a_reason(client: httpx.AsyncClient) -> None:
    assert is_denied(await lock(client, as_admin(client, "alice"), FRANK))  # alice holds no lock permission
    short = await lock(client, as_admin(client, "frank"), ALICE, reason="bye")
    assert short.status_code == 422


async def test_pack_enable_kind_is_registered_by_the_container(settings: Settings) -> None:
    container = build_container(settings, keys=StaticJwksProvider(TokenFactory.jwks()))
    try:
        assert container.changes.kinds == {"role_bindings", "settings", "pack_enable"}
    finally:
        await container.aclose()
    # `policies` reads the registry only through the `PermissionCatalogue` port (05 §1).
    package = Path(__file__).resolve().parents[2] / "src" / "aep" / "policies"  # noqa: ASYNC240
    for source in sorted(package.glob("*.py")):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            assert not [n for n in names if n == "aep.registry" or n.startswith("aep.registry.")], source.name


async def test_lock_that_leaves_no_administrator_is_set_and_reported(
    client: httpx.AsyncClient, tokens: TokenFactory
) -> None:
    counters.reset()
    await register_leaver()
    await on_record(client, "grace", second_admin(client))
    # The second administrator locks grace: an ordinary lock, one administrator remains on record.
    first = await lock(client, second_admin(client), GRACE)
    assert first.status_code == 200 and first.json()["leaves_no_administrator"] is False, first.text
    # The leaver process locks the second: set, never refused — and reported.
    leaver = bearer(tokens.mint_service("globex-leaver", roles=[]))
    last = await lock(client, leaver, SECOND)
    assert last.status_code == 200, last.text
    assert last.json()["leaves_no_administrator"] is True and last.json()["source"] == "admin"
    [tenant_event] = [
        e for e in await audit_rows("globex", "subject.locked") if e["details"]["subject_id"] == SECOND
    ]
    [platform_event] = await audit_rows("_platform", "subject.locked")
    assert tenant_event["details"]["leaves_no_administrator"] is True
    assert platform_event["details"] == tenant_event["details"]
    assert counters.value("aep_subject_locks_total", source="admin", action="locked", last_admin="true") == 1
    assert counters.value("aep_subject_locks_total", source="admin", action="locked", last_admin="false") == 1
    # Nobody in globex can unlock: both administrators are locked, dave holds no permission, a machine
    # unlocks nothing.
    for headers in (as_admin(client, "grace"), second_admin(client)):
        response = await unlock(client, headers, SECOND)
        assert response.status_code == 403 and response.json()["code"] == "auth.subject_locked"
    assert is_denied(await unlock(client, as_admin(client, "dave"), SECOND))
    assert is_denied(await unlock(client, leaver, SECOND), "service.not_permitted")
    # The way back is outside the tenant: an operator (S69, last clause).
    back = await unlock(client, as_admin(client, "carol"), SECOND, tenant_id="globex")
    assert back.status_code == 200, back.text
    assert (await client.get("/v1/me", headers=second_admin(client))).status_code == 200


async def test_concurrent_locks_of_the_last_two_administrators(
    client: httpx.AsyncClient, tokens: TokenFactory, container: Container, monkeypatch: pytest.MonkeyPatch
) -> None:
    await register_leaver()
    await on_record(client, "grace", second_admin(client))
    leaver = bearer(tokens.mint_service("globex-leaver", roles=[]))
    # A rendezvous where the count is made: two transactions that both reach it wait for each other, so if
    # nothing serialised them each would count the other's subject as remaining. Under the tenant's
    # administration lock the second cannot arrive while the first is open; the first waits out the timeout.
    count_admins = container.lock_service._admins
    inside: list[str] = []
    most_inside = 0
    together = asyncio.Event()

    async def rendezvous(conn: Any, tenant_id: str) -> int:
        nonlocal most_inside
        inside.append(tenant_id)
        most_inside = max(most_inside, len(inside))
        if len(inside) == 2:
            together.set()
        try:
            await asyncio.wait_for(together.wait(), timeout=0.5)
        except TimeoutError:
            pass
        try:
            return await count_admins(conn, tenant_id)
        finally:
            inside.pop()

    monkeypatch.setattr(container.lock_service, "_admins", rendezvous)
    answers = await asyncio.gather(lock(client, leaver, GRACE), lock(client, leaver, SECOND))
    assert [a.status_code for a in answers] == [200, 200], [a.text for a in answers]
    assert sorted(a.json()["leaves_no_administrator"] for a in answers) == [False, True]
    assert most_inside == 1  # they never counted at the same time
    async with admin_conn() as conn:
        assert await count(conn, "select count(*) from control.subject_locks where lifted_at is null") == 2


async def test_lock_cancels_the_subjects_pending_changes(client: httpx.AsyncClient) -> None:
    bindings_change = held(await post_bindings(client, "carol", "acme", add=[SENSITIVE]))
    settings_change = held(
        await patch_settings(client, "carol", "acme", {"guards": {"trusted_sources": ["x.y"]}})
    )
    frank_change = held(
        await post_bindings(client, "frank", "acme", add=[("role:hr_staff", "platform.guards.review")])
    )
    locked = await lock(client, as_admin(client, "frank"), CAROL)
    assert locked.status_code == 200 and locked.json()["changes_cancelled"] == 2, locked.text
    for change_id in (bindings_change, settings_change):
        assert (await change_row(change_id))["decided_by"] == "system:lock"
        assert (await change_row(change_id))["status"] == "cancelled"
    assert (await change_row(frank_change))["status"] == "pending"
    decided = await audit_rows("acme", "admin.change_decided")
    assert sorted(e["details"]["change_id"] for e in decided) == sorted([bindings_change, settings_change])
    assert {e["actor"][0]["id"] for e in decided} == {"system:lock"}


async def test_lock_is_idempotent(client: httpx.AsyncClient) -> None:
    first = await lock(client, as_admin(client, "frank"), ALICE)
    second = await lock(client, as_admin(client, "carol"), ALICE, reason="locking alice a second time")
    assert first.status_code == second.status_code == 200
    assert (first.json()["created"], second.json()["created"]) == (True, False)
    assert first.json()["lock_id"] == second.json()["lock_id"] and second.json()["locked_by"] == FRANK
    async with admin_conn() as conn:
        assert await count(conn, "select count(*) from control.subject_locks") == 1
    assert len(await audit_rows("acme", "subject.locked")) == 1


async def test_the_database_refuses_an_unlock_by_the_locker(
    client: httpx.AsyncClient, container: Container
) -> None:
    """The service refuses first; the check constraint is the backstop (03 §3)."""
    from sqlalchemy.exc import IntegrityError

    assert (await lock(client, as_admin(client, "frank"), ALICE)).status_code == 200
    async with admin_conn() as conn:
        cursor = await conn.execute("select lock_id from control.subject_locks")
        row = await cursor.fetchone()
        assert row is not None
    with pytest.raises(IntegrityError):
        async with container.admin.session("acme") as conn:
            await container.admin.repo.lift_lock(
                conn, "acme", str(row[0]), lifted_by=FRANK, now=container.clock.now(), reason="x"
            )


async def test_subjects_list(client: httpx.AsyncClient, clock: FixedClock) -> None:
    await on_record(client, "alice", "carol")
    clock.advance(days=40)
    await on_record(client, "frank")
    listed = await client.get("/v1/admin/subjects", headers=as_admin(client, "carol"))
    assert listed.status_code == 200
    items = {i["subject_id"]: i for i in listed.json()["items"]}
    assert set(items) == {ALICE, CAROL, FRANK} and items[ALICE]["username"] == "alice"
    assert set(items[ALICE]) == {
        "subject_id", "subject_type", "username", "roles", "groups", "first_seen_at", "last_seen_at", "locked"
    }  # fmt: skip
    dormant = await client.get(
        "/v1/admin/subjects", headers=as_admin(client, "carol"), params={"dormant_days": 30}
    )
    assert {i["subject_id"] for i in dormant.json()["items"]} == {
        ALICE
    }  # carol is seen again by this call later
    assert (await lock(client, as_admin(client, "frank"), ALICE)).status_code == 200
    only_locked = await client.get(
        "/v1/admin/subjects", headers=as_admin(client, "carol"), params={"locked": "true"}
    )
    assert [i["subject_id"] for i in only_locked.json()["items"]] == [ALICE]
    page = await client.get("/v1/admin/subjects", headers=as_admin(client, "carol"), params={"limit": 1})
    assert len(page.json()["items"]) == 1 and page.json()["next_cursor"] is not None
    # An operator lists another tenant's subjects; a member without the permission lists nothing.
    await on_record(client, "dave")
    theirs = await client.get(
        "/v1/admin/subjects", headers=as_admin(client, "carol"), params={"tenant_id": "globex"}
    )
    assert [i["subject_id"] for i in theirs.json()["items"]] == [DAVE]
    assert is_denied(await client.get("/v1/admin/subjects", headers=as_admin(client, "dave")))


# --- machine callers ---------------------------------------------------------------------------------------


async def test_service_client_register_and_disable(client: httpx.AsyncClient, tokens: TokenFactory) -> None:
    path = "/v1/admin/tenants/acme/service-clients/acme-reporting"
    body = {"purpose": "nightly report of usage", "status": "active"}
    registered = await client.put(path, headers=as_admin(client, "carol"), json=body)
    assert registered.status_code == 200 and registered.json()["created"] is True, registered.text
    token = bearer(tokens.mint_service("acme-reporting", roles=[]))
    me = await client.get("/v1/me", headers=token)
    assert me.status_code == 200 and me.json()["tenant_id"] == "acme"
    listed = await client.get("/v1/admin/tenants/acme/service-clients", headers=as_admin(client, "frank"))
    assert "acme-reporting" in [c["client_id"] for c in listed.json()]
    disabled = await client.put(path, headers=as_admin(client, "carol"), json={"status": "disabled"})
    assert disabled.status_code == 200 and disabled.json()["status"] == "disabled"
    assert disabled.json()["purpose"] == body["purpose"]
    refused = await client.get("/v1/me", headers=token)
    assert refused.status_code == 403 and refused.json()["code"] == "auth.subject_locked"
    assert len(await audit_rows("acme", "service_client.changed")) == 2
    assert len(await audit_rows("_platform", "service_client.changed")) == 2
    # Registering is the operator's: a tenant administrator of the tenant cannot.
    assert is_denied(
        await client.put(
            "/v1/admin/tenants/globex/service-clients/globex-x", headers=as_admin(client, "grace"), json=body
        ),
        "scope.operator_only",
    )
    new_without_purpose = await client.put(
        "/v1/admin/tenants/acme/service-clients/acme-other", headers=as_admin(client, "carol"), json={}
    )
    assert new_without_purpose.status_code == 422


async def test_service_client_cannot_move_tenants(client: httpx.AsyncClient) -> None:
    response = await client.put(
        "/v1/admin/tenants/globex/service-clients/kb-sync-acme",
        headers=as_admin(client, "carol"),
        json={"purpose": "taken over by globex", "status": "active"},
    )
    assert response.status_code == 409 and response.json()["reason"] == "other_tenant", response.text
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select tenant_id from control.service_clients where client_id = 'kb-sync-acme'"
        )
        assert await cursor.fetchone() == ("acme",)


async def test_service_client_cannot_be_an_allowed_application(client: httpx.AsyncClient) -> None:
    response = await client.put(
        "/v1/admin/tenants/acme/service-clients/aep-portal",
        headers=as_admin(client, "carol"),
        json={"purpose": "the portal, by mistake", "status": "active"},
    )
    assert response.status_code == 422 and response.json()["reason"] == "allowed_client", response.text


# --- the development switch --------------------------------------------------------------------------------


@pytest.fixture
async def two_person_off(clean_db: Settings, clock: FixedClock) -> AsyncIterator[httpx.AsyncClient]:
    settings = clean_db.model_copy(update={"admin_two_person": False})
    container = build_container(settings, clock=clock, keys=StaticJwksProvider(TokenFactory.jwks()))
    application: FastAPI = create_app(container)
    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            yield http


async def test_two_person_off_holds_nothing_but_refuses_the_same(two_person_off: httpx.AsyncClient) -> None:
    client = two_person_off
    granted = await post_bindings(client, "grace", "globex", add=[SENSITIVE])
    assert granted.status_code == 200, granted.text
    assert await binding_row("globex", *SENSITIVE) == ("tenant_admin", "active")
    loosened = await patch_settings(client, "grace", "globex", {"guards": {"trusted_sources": ["src.a"]}})
    assert loosened.status_code == 200
    for lists, status, reason in [
        ({"add": [("role:hr_staff", "platform.*")]}, 422, "not_grantable"),
        ({"add": [("role:employee", "platform.guards.review")]}, 422, "broad_principal"),
        ({"suppress": [("role:access_admin", "platform.access.admin")]}, 409, "last_admin"),
        ({"add": [("service:kb-sync-acme", "weather.read")]}, 422, "machine"),
    ]:
        response = await post_bindings(client, "grace", "globex", **lists)
        assert response.status_code == status and response.json()["reason"] == reason, (lists, response.text)
    stale = await post_bindings(client, "grace", "globex", version=1, add=[PLAIN])
    assert stale.status_code == 409 and stale.json()["reason"] == "stale"
    assert is_denied(await lock(client, as_admin(client, "grace"), GRACE), "lock.self")


# --- races: each has one winner ----------------------------------------------------------------------------


async def test_two_administrators_changing_the_same_tenant_at_once(client: httpx.AsyncClient) -> None:
    version = (await read_bindings(client, "carol", "acme"))["version"]
    answers = await asyncio.gather(
        post_bindings(client, "carol", "acme", version=version, add=[PLAIN]),
        post_bindings(
            client, "frank", "acme", version=version, add=[("role:auditor", "platform.insights.read")]
        ),
    )
    statuses = sorted(a.status_code for a in answers)
    assert statuses == [200, 409], [a.text for a in answers]
    [loser] = [a for a in answers if a.status_code == 409]
    assert loser.json()["reason"] == "stale"
    assert (await read_bindings(client, "carol", "acme"))["version"] == version + 1


async def test_a_confirmation_racing_a_cancellation(client: httpx.AsyncClient) -> None:
    for permission in ("audit.read", "guards.review", "knowledge.review", "understanding.review"):
        change_id = held(
            await post_bindings(client, "carol", "acme", add=[("role:hr_staff", f"platform.{permission}")])
        )
        approve, cancel = await asyncio.gather(
            decide(client, change_id, "frank"), decide(client, change_id, "carol", "cancel")
        )
        winners = [r for r in (approve, cancel) if r.status_code == 200]
        assert len(winners) == 1, (approve.text, cancel.text)
        loser = cancel if winners[0] is approve else approve
        assert loser.status_code == 409 and loser.json()["reason"] == "not_pending"
        final = (await change_row(change_id))["status"]
        assert final == ("applied" if winners[0] is approve else "cancelled")


async def test_a_confirmation_racing_the_expiry(
    client: httpx.AsyncClient, container: Container, clock: FixedClock
) -> None:
    change_id = held(await post_bindings(client, "carol", "acme", add=[SENSITIVE]))
    clock.advance(seconds=container.settings.admin_change_ttl_s + 1)
    response, expired = await asyncio.gather(
        decide(client, change_id, "frank"), container.changes.expire_due("acme", clock.now())
    )
    assert response.status_code == 409 and response.json()["reason"] in ("expired", "not_pending")
    assert (await change_row(change_id))["status"] == "expired"
    assert expired + (response.json()["reason"] == "expired") == 1  # marked once, by one of the two
    assert len(await audit_rows("acme", "admin.change_decided")) == 1
    assert await binding_row("acme", *SENSITIVE) is None


async def test_a_lock_racing_an_unlock(client: httpx.AsyncClient) -> None:
    for _ in range(4):
        locking, unlocking = await asyncio.gather(
            lock(client, as_admin(client, "frank"), ALICE), unlock(client, as_admin(client, "carol"), ALICE)
        )
        assert locking.status_code == 200, locking.text
        async with admin_conn() as conn:
            active = await count(
                conn,
                "select count(*) from control.subject_locks where subject_id = %s and lifted_at is null",
                ALICE,
            )
        if unlocking.status_code == 200:  # the lock went first and the unlock lifted it
            assert active == 0
        else:  # the unlock found nothing to lift, then the lock was set
            assert unlocking.status_code == 409 and unlocking.json()["reason"] == "not_locked" and active == 1
            assert (await unlock(client, as_admin(client, "carol"), ALICE)).status_code == 200


# --- the command line (break-glass, 04 §5.3) -------------------------------------------------------------


def _cli_env(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    for name, value in (
        ("AEP_ENV", "test"),
        ("AEP_DB_CONTROL_URL", settings.db_control_url),
        ("AEP_DB_OPS_URL", settings.db_ops_url),
        ("AEP_DB_RUNTIME_URL", settings.db_runtime_url),
    ):
        monkeypatch.setenv(name, value)


def test_command_line_lists_bindings_locks_and_registers(
    clean_db: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cli_env(monkeypatch, clean_db)
    runner = CliRunner()
    listed = runner.invoke(cli, ["access", "bindings", "--tenant", "globex"])
    assert listed.exit_code == 0, listed.output
    assert "bindings of globex: version" in listed.output
    assert "role:access_admin" in listed.output and "sensitive" in listed.output
    lock_args = [
        "subjects",
        "lock",
        "--tenant",
        "acme",
        "--subject",
        ALICE,
        "--actor",
        "ops-oncall",
        "--reason",
        REASON,
    ]
    locked = runner.invoke(cli, lock_args)
    assert locked.exit_code == 0 and locked.output.startswith("locked:"), locked.output
    assert "already locked" in runner.invoke(cli, lock_args).output
    unlock_args = [
        "subjects",
        "unlock",
        "--tenant",
        "acme",
        "--subject",
        ALICE,
        "--reason",
        "verified by phone call",
    ]
    same = runner.invoke(cli, [*unlock_args, "--actor", "ops-oncall"])
    assert same.exit_code == 2 and "lock.self" in same.output
    other = runner.invoke(cli, [*unlock_args, "--actor", "ops-second"])
    assert other.exit_code == 0 and other.output.startswith("unlocked:"), other.output
    added = runner.invoke(
        cli,
        ["tenants", "service-client", "add", "--tenant", "globex", "--client", "globex-sync",
         "--purpose", "pushes globex documents", "--actor", "ops-oncall",
         "--reason", "the globex sync job goes live"],
    )  # fmt: skip
    assert added.exit_code == 0 and added.output.startswith("registered: globex-sync of globex"), added.output
    disabled = runner.invoke(
        cli,
        [
            "tenants",
            "service-client",
            "disable",
            "--tenant",
            "globex",
            "--client",
            "globex-sync",
            "--actor",
            "ops",
            "--reason",
            "the sync job is retired",
        ],
    )
    assert disabled.exit_code == 0 and "disabled" in disabled.output
    reasons = [e["details"]["reason"] for e in asyncio.run(audit_rows("globex", "service_client.changed"))]
    assert reasons == ["the globex sync job goes live", "the sync job is retired"]
    # The reason is required, and held to 10 to 500 characters after trimming (D12).
    base = [
        "tenants",
        "service-client",
        "disable",
        "--tenant",
        "globex",
        "--client",
        "globex-sync",
        "--actor",
        "ops",
    ]
    assert runner.invoke(cli, base).exit_code == 2
    short = runner.invoke(cli, [*base, "--reason", "   too short    "])
    assert short.exit_code == 2 and "reason_length" in short.output
    # The identity provider's own clients and the API's audience are never a tenant's machine (D7).
    for reserved in ("admin-cli", "aep-api"):
        refused = runner.invoke(
            cli,
            ["tenants", "service-client", "add", "--tenant", "globex", "--client", reserved,
             "--purpose", "not a machine of globex", "--actor", "ops", "--reason", "trying a reserved id"],
        )  # fmt: skip
        assert refused.exit_code == 2 and "reserved_client" in refused.output, refused.output
    moved = runner.invoke(
        cli,
        ["tenants", "service-client", "add", "--tenant", "acme", "--client", "globex-sync",
         "--purpose", "taken by acme now", "--actor", "ops", "--reason", "moving it to acme"],
    )  # fmt: skip
    assert moved.exit_code == 2 and "other_tenant" in moved.output
    bad_actor = ["subjects", "lock", "--tenant", "acme", "--subject", ALICE, "--actor", "bad actor!"]
    for bad in (["access", "bindings", "--tenant", "Not A Tenant"], [*bad_actor, "--reason", REASON]):
        assert runner.invoke(cli, bad).exit_code == 2
    unknown = runner.invoke(cli, ["access", "bindings", "--tenant", "initech"])
    assert unknown.exit_code == 2
    rows = asyncio.run(audit_rows("acme", "subject.locked"))
    assert rows[0]["actor"] == [{"type": "platform", "id": "cli:ops-oncall", "version": None}]
    assert rows[0]["details"]["source"] == "operator"


# --- follow-up decisions (D2 to D12) ----------------------------------------------------------------------

NOT_OPERATOR = "3c1d9e7a-5b2f-4e8c-9a6d-0f1e2d3c4b5a"  # an acme access administrator who is no operator


def acme_access_admin(client: httpx.AsyncClient) -> dict[str, str]:
    """A person of the operator tenant holding `platform.access.admin` and not `platform.tenants.manage`:
    frank's token with only the employee and access-administrator roles, under another subject."""
    from tests.support.tokens import organization_entry

    return as_admin(
        client,
        "frank",
        sub=NOT_OPERATOR,
        preferred_username="acme-access-admin",
        email=None,
        organization={"acme": organization_entry("acme", ("employee", "access_admin"))},
    )


async def test_operator_permission_changes_are_the_operator_planes(client: httpx.AsyncClient) -> None:
    """D2: a binding change naming an operator permission — in any list — is asked for and confirmed by
    operators only; the same person's ordinary change still works."""
    admin = acme_access_admin(client)
    assert "platform.tenants.manage" not in (await client.get("/v1/me", headers=admin)).json()["permissions"]
    operator_grant = [("role:release_manager", "platform.registry.review")]
    for lists in (
        {"add": operator_grant},
        {"suppress": [("role:platform_admin", "platform.killswitch")]},
    ):
        for dry_run in (True, False):
            refused = await post_bindings(client, "frank", "acme", headers=admin, dry_run=dry_run, **lists)
            assert is_denied(refused, "scope.operator_only"), (lists, dry_run, refused.text)
    # Two operators: carol asks, frank confirms.
    change_id = held(await post_bindings(client, "carol", "acme", add=operator_grant))
    # The non-operator administrator does not see it, so cannot decide it.
    hidden = await client.get(f"/v1/admin/changes/{change_id}", headers=admin)
    assert hidden.status_code == 404
    assert change_id not in [
        c["change_id"] for c in (await client.get("/v1/admin/changes", headers=admin)).json()
    ]
    decided = await client.post(
        f"/v1/admin/changes/{change_id}/decision", headers=admin, json={"decision": "approve"}
    )
    assert decided.status_code == 404
    await confirm(client, change_id, "frank")
    assert await binding_row("acme", *operator_grant[0]) == ("tenant_admin", "active")
    # An ordinary change by the same person.
    ordinary = await post_bindings(client, "frank", "acme", headers=admin, add=[PLAIN])
    assert ordinary.status_code == 200, ordinary.text


async def test_an_operator_requester_who_lost_the_operator_role_is_not_confirmed(
    client: httpx.AsyncClient,
) -> None:
    """D2: an operator-plane change is re-checked for `platform.tenants.manage` on the requester's record."""
    change_id = held(
        await post_bindings(
            client, "carol", "acme", add=[("role:release_manager", "platform.registry.review")]
        )
    )
    async with admin_conn() as conn:
        await conn.execute(
            "update runtime.subjects set roles = '{employee,access_admin}'"
            " where tenant_id = 'acme' and subject_id = %s",
            [CAROL],
        )
    response = await decide(client, change_id, "frank")
    assert response.status_code == 409 and response.json()["cause"] == "requester_not_entitled", response.text


async def test_a_tenant_with_nobody_on_record_as_administrator_is_not_frozen(
    client: httpx.AsyncClient, reseed: Any
) -> None:
    """D3 over HTTP: globex's only administrator is on record as dormant (last seen 100 days ago), so the
    count of administrators is already none. Her unrelated changes apply — they cannot make it worse — and
    the last binding of `platform.access.admin` is still kept. (The old rule refused every change here.)"""
    await on_record(client, "grace")  # written once; this process will not rewrite it within the interval
    async with admin_conn() as conn:
        await conn.execute(
            "update runtime.subjects set last_seen_at = last_seen_at - interval '100 days'"
            " where tenant_id = 'globex' and subject_id = %s",
            [GRACE],
        )
    try:
        for lists in (
            {"add": [PLAIN]},
            {"remove": [PLAIN]},
            {"suppress": [("role:auditor", "platform.audit.read")]},
        ):
            applied = await post_bindings(client, "grace", "globex", **lists)
            assert applied.status_code == 200, (lists, applied.text)
        last = await post_bindings(
            client, "grace", "globex", suppress=[("role:access_admin", "platform.access.admin")]
        )
        assert last.status_code == 409 and last.json()["reason"] == "last_admin"
    finally:
        await reseed()


async def test_the_operator_tenant_keeps_its_operator_binding(client: httpx.AsyncClient) -> None:
    """D3: in the operator tenant the last binding of `platform.tenants.manage` cannot be suppressed."""
    response = await post_bindings(
        client, "carol", "acme", suppress=[("role:platform_admin", "platform.tenants.manage")]
    )
    assert response.status_code == 409 and response.json()["reason"] == "last_operator", response.text
    assert response.json()["problems"] == [{"rule": 5, "reason": "last_operator"}]


async def test_numbers_a_request_may_carry(client: httpx.AsyncClient) -> None:
    """D4: a non-finite number, an overflowing literal or an integer outside 64 bits is `422` on any route."""
    headers = {**as_admin(client, "grace"), "Content-Type": "application/json"}
    version = (await read_bindings(client, "grace", "globex"))["version"]
    grant = '"add": [{"principal": "role:hr_staff", "permission": "platform.insights.read"}]'
    for literal in ("NaN", "Infinity", "-Infinity", "1e999", str(2**63), str(-(2**63) - 1)):
        body = f'{{"base_version": {literal}, {grant}}}'
        for params in (None, {"dry_run": "true"}):
            response = await client.post(
                "/v1/admin/tenants/globex/role-bindings", headers=headers, content=body, params=params
            )
            assert response.status_code == 422 and response.json()["code"] == "request.invalid", (
                literal,
                response.text,
            )
        settings_version = (await settings_of(client, "grace", "globex"))["settings_version"]
        patch = await client.patch(
            "/v1/admin/tenants/globex/settings",
            headers={**headers, "If-Match": str(settings_version)},
            content=f'{{"budget": {{"monthly_cost_usd": {literal}}}}}',
            params={"dry_run": "true"},
        )
        assert patch.status_code == 422, (literal, patch.text)
        switch = await client.put(
            "/v1/admin/tenants/globex/packs/valid_minimal",
            headers=headers,
            content=f'{{"enabled": {literal}}}',
        )
        assert switch.status_code == 422, (literal, switch.text)
    # The edges that are numbers: the largest 64-bit integer passes parsing (and is a stale version).
    edge = await client.post(
        "/v1/admin/tenants/globex/role-bindings",
        headers=headers,
        content=f'{{"base_version": {2**63 - 1}, {grant}}}',
    )
    assert edge.status_code == 409 and edge.json()["reason"] == "stale"
    assert (await read_bindings(client, "grace", "globex"))["version"] == version
    # If-Match: 1 to 18 digits.
    for value, status in (("1" * 19, 422), ("9" * 18, 409), ("0", 409)):
        response = await client.patch(
            "/v1/admin/tenants/globex/settings",
            headers={**headers, "If-Match": value},
            json={"default_locale": "de"},
        )
        assert response.status_code == status, (value, response.text)
        if status == 422:
            assert response.json()["reason"] == "if_match"


async def test_switching_a_pack_of_a_tenant_that_does_not_exist_is_404(
    client: httpx.AsyncClient, container: Container, tmp_path: Path
) -> None:
    """An operator enabling or disabling a pack for a tenant that does not exist: `404` both ways (disabling
    answered 200 before), and no decision about a tenant that is not there."""
    await install_packs(container.registry, tmp_path, "valid_minimal")
    carol = as_admin(client, "carol")
    for enabled in (True, False):
        response = await client.put(
            "/v1/admin/tenants/initech/packs/valid_minimal", headers=carol, json={"enabled": enabled}
        )
        assert (response.status_code, response.json()["code"]) == (404, "resource.not_found"), enabled
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select count(*) from runtime.policy_decisions where resource_id = 'initech'"
        )
        assert (await cursor.fetchone()) == (0,)


async def test_no_coercion_in_request_bodies(
    client: httpx.AsyncClient, container: Container, enable_pack: EnablePack, tmp_path: Path
) -> None:
    """D5: a string is never a boolean or a number, nor a number a boolean; sentences are measured trimmed."""
    await install_packs(container.registry, tmp_path, "valid_minimal")
    await enable_pack("globex", "valid_minimal")
    grace, carol = as_admin(client, "grace"), as_admin(client, "carol")
    for enabled in ("yes", "true", 1, 0):
        response = await client.put(
            "/v1/admin/tenants/globex/packs/valid_minimal", headers=carol, json={"enabled": enabled}
        )
        assert response.status_code == 422, (enabled, response.text)
    version = (await read_bindings(client, "grace", "globex"))["version"]
    as_text = await client.post(
        "/v1/admin/tenants/globex/role-bindings",
        headers=grace,
        json={"base_version": str(version), "add": [{"principal": PLAIN[0], "permission": PLAIN[1]}]},
    )
    assert as_text.status_code == 422, as_text.text
    for patch in (
        {"approvals": {"r2_requires_approval": "true"}},
        {"approvals": {"authz_window_seconds": "7200"}},
    ):
        refused = await patch_settings(client, "grace", "globex", patch)
        assert refused.status_code == 422 and refused.json()["reason"] == "invalid", (patch, refused.text)
    path = "/v1/admin/tenants/globex/capabilities/weather.current.read"
    padded = await client.put(path, headers=grace, json={"enabled": False, "reason": "    eight ch    "})
    assert padded.status_code == 422, padded.text
    stored = await client.put(
        path, headers=grace, json={"enabled": False, "reason": "   vendor outage today   "}
    )
    assert stored.status_code == 200 and stored.json()["reason"] == "vendor outage today"
    cancel = await client.post(
        f"/v1/admin/subjects/{ALICE}/lock", headers=carol, json={"reason": REASON, "cancel_running": "no"}
    )
    assert cancel.status_code == 422


async def test_the_webhook_address_is_write_only(client: httpx.AsyncClient) -> None:
    """D6: the address leaves the platform only masked — settings, summaries, change views — and a closed
    change keeps only the masked form; the masked form cannot be sent back."""
    address = "https://hooks.globex.example/services/T000/B000/s3cr3t-path-token"
    response = await patch_settings(client, "grace", "globex", {"notifications": {"webhook_url": address}})
    change_id = held(response)
    masked = response.json()["summary"]["changes"][0]["new"]
    assert masked.startswith("https://hooks.globex.example sha256:") and "s3cr3t" not in response.text
    own = await client.get(f"/v1/admin/changes/{change_id}", headers=as_admin(client, "grace"))
    assert own.json()["change"]["patch"]["notifications"]["webhook_url"] == masked
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select change, payload_hash from control.admin_changes where change_id = %s", [change_id]
        )
        stored, hash_before = await cursor.fetchone()  # type: ignore[misc]
    assert stored["patch"]["notifications"]["webhook_url"] == address  # pending: the real value, still needed
    await confirm(client, change_id, "carol", tenant_id="globex")
    for user, params in (("grace", None), ("carol", {"tenant_id": "globex"})):
        got = await client.get(
            "/v1/admin/tenants/globex/settings", headers=as_admin(client, user), params=params
        )
        assert got.json()["settings"]["notifications"]["webhook_url"] == masked, user
        assert "s3cr3t" not in got.text
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select change, payload_hash from control.admin_changes where change_id = %s", [change_id]
        )
        closed, hash_after = await cursor.fetchone()  # type: ignore[misc]
        cursor = await conn.execute("select settings from control.tenants where tenant_id = 'globex'")
        (settings,) = await cursor.fetchone()  # type: ignore[misc]
    assert closed["patch"]["notifications"]["webhook_url"] == masked and hash_after == hash_before
    assert settings["notifications"]["webhook_url"] == address  # the one place it lives
    # A patch that does not name it leaves it; sending the masked form back is refused.
    other = await patch_settings(client, "grace", "globex", {"default_locale": "en-GB"})
    assert other.status_code == 200
    back = await patch_settings(client, "grace", "globex", {"notifications": {"webhook_url": masked}})
    assert back.status_code == 422 and back.json()["reason"] == "invalid" and back.json()["fields"]
    # A rejected change keeps only the masked form too.
    second = held(
        await patch_settings(client, "grace", "globex", {"notifications": {"webhook_url": address + "-2"}})
    )
    assert (await decide(client, second, "carol", "reject", tenant_id="globex")).status_code == 200
    async with admin_conn() as conn:
        cursor = await conn.execute("select change from control.admin_changes where change_id = %s", [second])
        (rejected,) = await cursor.fetchone()  # type: ignore[misc]
    assert "s3cr3t" not in str(rejected)


async def test_reserved_client_ids_are_refused(client: httpx.AsyncClient) -> None:
    """D7: the API's audience and the identity provider's clients are never a tenant's machine."""
    for client_id in ("aep-api", "account", "account-console", "admin-cli", "broker", "realm-management",
                      "security-admin-console"):  # fmt: skip
        response = await client.put(
            f"/v1/admin/tenants/acme/service-clients/{client_id}",
            headers=as_admin(client, "carol"),
            json={"purpose": "not a machine of acme", "status": "active"},
        )
        assert response.status_code == 422 and response.json()["reason"] == "reserved_client", client_id
    async with admin_conn() as conn:
        assert (
            await count(
                conn, "select count(*) from control.service_clients where client_id <> 'kb-sync-acme'"
            )
            == 0
        )


async def test_pack_enable_commits_with_its_decision(
    client: httpx.AsyncClient, container: Container, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D9: a failure after the installer's writes and before the change is closed leaves the pack not
    enabled, no default seeded, no event, and the change pending."""
    await install_packs(container.registry, tmp_path, "valid_action")
    change_id = held(
        await client.put(
            "/v1/admin/tenants/globex/packs/valid_action",
            headers=as_admin(client, "carol"),
            json={"enabled": True},
        )
    )
    repo = container.admin.repo
    real = repo.decide_change

    async def broken(*args: Any, **kwargs: Any) -> bool:
        raise RuntimeError("injected after the installer wrote")

    monkeypatch.setattr(repo, "decide_change", broken)
    with pytest.raises(RuntimeError, match="injected"):
        await decide(client, change_id, "grace")
    monkeypatch.setattr(repo, "decide_change", real)
    assert (await container.registry.cache.refresh()).enabled_packs("globex") == frozenset()
    async with admin_conn() as conn:
        assert (
            await count(conn, "select count(*) from control.role_bindings where pack_id = 'valid_action'")
            == 0
        )
        assert await count(conn, "select count(*) from control.tenant_packs where tenant_id = 'globex'") == 0
    assert await audit_rows("globex", "tenant.pack_changed") == []
    assert (await change_row(change_id))["status"] == "pending"
    # And it can still be confirmed, all at once.
    await confirm(client, change_id, "grace")
    assert (await container.registry.cache.refresh()).enabled_packs("globex") == {"valid_action"}
    assert len(await audit_rows("globex", "tenant.pack_changed")) == 1
    assert [e["details"]["status"] for e in await audit_rows("globex", "admin.change_decided")] == ["applied"]


async def test_a_refusal_tells_the_caller_about_its_own_request(client: httpx.AsyncClient) -> None:
    """D11: `problems` on a refused binding change, `cause` on a superseded one, `fields` on invalid
    settings — and nothing else from the server's details."""
    version = (await read_bindings(client, "grace", "globex"))["version"]
    refused = await post_bindings(
        client,
        "grace",
        "globex",
        version=version - 1,
        add=[("user:x", "platform.insights.read"), ("role:employee", "platform.audit.read")],
    )
    body = refused.json()
    assert refused.status_code == 409 and body["reason"] == "stale"
    assert body["problems"] == [
        {"rule": 1, "reason": "stale"},
        {"rule": 2, "reason": "principal",
         "entry": {"list": "add", "principal": "user:x", "permission": "platform.insights.read"}},
        {"rule": 4, "reason": "broad_principal",
         "entry": {"list": "add", "principal": "role:employee", "permission": "platform.audit.read"}},
    ]  # fmt: skip
    assert set(body) == {
        "type",
        "title",
        "status",
        "code",
        "detail",
        "request_id",
        "trace_id",
        "reason",
        "problems",
    }
    change_id = held(await post_bindings(client, "grace", "globex", add=[SENSITIVE]))
    assert (await post_bindings(client, "grace", "globex", add=[PLAIN])).status_code == 200
    superseded = (await decide(client, change_id, "carol", tenant_id="globex")).json()
    assert superseded["reason"] == "superseded" and superseded["cause"] == "stale"
    invalid = (
        await patch_settings(client, "grace", "globex", {"approvals": {"authz_window_seconds": 5}})
    ).json()
    assert invalid["fields"] == ["approvals.authz_window_seconds"]
    not_pending = (await decide(client, change_id, "carol", tenant_id="globex")).json()
    # `details.status` stays on the server: the body has the reason and nothing else of the details.
    base = {"type", "title", "status", "code", "detail", "request_id", "trace_id"}
    assert not_pending["reason"] == "not_pending" and set(not_pending) == base | {"reason"}
    assert set(superseded) == base | {"reason", "cause"}


async def test_several_approvals_of_one_change_apply_it_once(client: httpx.AsyncClient) -> None:
    """The race the review could not find: approvals fired together — exactly one applies, the others are
    `409 not_pending`, and the binding is written once."""
    change_id = held(await post_bindings(client, "grace", "globex", add=[SENSITIVE]))
    answers = await asyncio.gather(
        *(
            decide(client, change_id, user, tenant_id="globex")
            for user in ("carol", "frank", "carol", "frank")
        )
    )
    statuses = sorted(a.status_code for a in answers)
    assert statuses == [200, 409, 409, 409], [a.text for a in answers]
    assert {a.json()["reason"] for a in answers if a.status_code == 409} == {"not_pending"}
    assert len([e for e in await audit_rows("globex", "tenant.role_bindings_changed")]) == 1
    assert len(await audit_rows("globex", "admin.change_decided")) == 1
