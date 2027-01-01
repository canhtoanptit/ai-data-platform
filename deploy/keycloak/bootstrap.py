#!/usr/bin/env python3
"""Apply to the development realm what its import file does not carry — idempotently (07 §3.4, 04 §2).

`aep-realm.json` holds the realm, its clients, client scopes, realm roles, the organizations and the users.
This script converges, through the administrative REST API, what sits on top of them:

- each organization's groups — one group per realm role its members need, plus the team groups — with the
  realm role assigned **to the group**, never to a person (04 §2.3);
- each development user's organizations and the groups they are in, inside each organization (04 §2.4);
- the machine caller `kb-sync-acme`: a confidential client whose service account holds `knowledge_publisher`
  and whose own mappers put that role in `roles` and `aep-api` in `aud` (04 §2.1, §3.8);
- no client of the realm accepting the password grant: its tokens carry no `auth_time`, and development
  tokens come from a scripted browser sign-in instead (`aep.devtools.dev_token`, 04 §2.1).

Every write is printed; a second run prints none. `make aep-up` and `make aep-reset-identity` run it after
Keycloak is healthy. Pointed at another realm it is the reference for how a production tenant's groups are
built — but production membership comes from the enterprise directory, never from a script.

    python deploy/keycloak/bootstrap.py            # apply
    python deploy/keycloak/bootstrap.py --check    # print what would change; exit 1 if anything would

Environment: KEYCLOAK_URL (default http://localhost:8180), KEYCLOAK_ADMIN_USERNAME and KEYCLOAK_ADMIN_PASSWORD
(default admin / admin, the development stack's bootstrap administrator), KB_SYNC_ACME_CLIENT_SECRET (default
`kb-sync-acme-dev-secret`). Standard library and httpx only.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

REALM = "aep"

# alias -> display name
ORGANIZATIONS: dict[str, str] = {"acme": "Acme Finance", "globex": "Globex"}

# One group per realm role, at the same path in every organization whose members need it. The role is mapped
# to the group; the group's path is what a tenant may bind permissions to instead (`group:/…`, 04 §2.3).
# `knowledge_publisher` has no group: it is given to a service account, never to a person.
ROLE_GROUPS: dict[str, str] = {
    "employee": "/staff",
    "hr_staff": "/hr/staff",
    "procurement_requester": "/procurement/requesters",
    "approver": "/approvals/approvers",
    "collections_analyst": "/collections/analysts",
    "collections_team_lead": "/collections/team_leads",
    "collections_manager": "/collections/managers",
    "data_steward": "/data/stewards",
    "tenant_admin": "/administration/tenant_admins",
    "access_admin": "/administration/access_admins",
    "auditor": "/audit/auditors",
    "platform_admin": "/operators/platform_admins",
    "registry_approver": "/operators/registry_approvers",
    "usecase_owner": "/usecases/owners",
}

# Every realm role of 04 §2.3. None of them may be mapped to a user directly.
TENANT_ROLES: frozenset[str] = frozenset([*ROLE_GROUPS, "knowledge_publisher"])

# Groups that carry no role. `team` is the last segment of the one group a person is in under /teams
# (04 §2.2).
TEAM_GROUPS: dict[str, tuple[str, ...]] = {"acme": ("/teams/early_stage", "/teams/late_stage")}


@dataclass(frozen=True)
class Membership:
    roles: tuple[str, ...]
    team: str | None = None

    def group_paths(self) -> set[str]:
        paths = {ROLE_GROUPS[role] for role in self.roles}
        if self.team:
            paths.add(f"/teams/{self.team}")
        return paths


_ADMINS = ("employee", "platform_admin", "registry_approver", "tenant_admin", "access_admin")

# The nine development users of 04 §2.4: username -> organization alias -> membership.
USERS: dict[str, dict[str, Membership]] = {
    "alice": {
        "acme": Membership(
            ("employee", "collections_analyst", "procurement_requester", "data_steward"), team="early_stage"
        )
    },
    "bob": {
        "acme": Membership(
            ("employee", "collections_team_lead", "approver", "data_steward"), team="late_stage"
        )
    },
    "carol": {"acme": Membership((*_ADMINS, "auditor"))},
    "erin": {"acme": Membership(("employee", "hr_staff", "collections_manager"))},
    "frank": {"acme": Membership(_ADMINS)},
    "dave": {"globex": Membership(("employee",))},
    "grace": {"globex": Membership(("employee", "tenant_admin", "access_admin", "platform_admin"))},
    "olga": {"acme": Membership(("employee", "usecase_owner"))},
    "heidi": {
        "acme": Membership(("employee",)),
        "globex": Membership(("employee", "hr_staff", "procurement_requester")),
    },
}


@dataclass(frozen=True)
class ServiceClient:
    description: str
    realm_roles: tuple[str, ...]
    secret_env: str
    default_secret: str


SERVICE_CLIENTS: dict[str, ServiceClient] = {
    "kb-sync-acme": ServiceClient(
        description="Pushes documents and their permissions to a knowledge source of acme (04 §9.8)",
        realm_roles=("knowledge_publisher",),
        secret_env="KB_SYNC_ACME_CLIENT_SECRET",
        default_secret="kb-sync-acme-dev-secret",
    )
}

# What "every user flow off" means for a client of the pinned Keycloak: only the client-credentials grant.
_SERVICE_CLIENT_FIELDS: dict[str, Any] = {
    "enabled": True,
    "protocol": "openid-connect",
    "publicClient": False,
    "bearerOnly": False,
    "clientAuthenticatorType": "client-secret",
    "serviceAccountsEnabled": True,
    "standardFlowEnabled": False,
    "implicitFlowEnabled": False,
    "directAccessGrantsEnabled": False,
    "consentRequired": False,
    "frontchannelLogout": False,
    # Roles reach the token only if the client's scope allows them; with full scope off that is exactly the
    # roles mapped below, whatever else the service account is given later.
    "fullScopeAllowed": False,
}
_SERVICE_CLIENT_ATTRIBUTES: dict[str, str] = {
    "oauth2.device.authorization.grant.enabled": "false",
    "oidc.ciba.grant.enabled": "false",
    "standard.token.exchange.enabled": "false",
    "client_credentials.use_refresh_token": "false",
}
_SERVICE_CLIENT_DEFAULT_SCOPES = ("basic", "service_account")
_SERVICE_CLIENT_MAPPERS: dict[str, dict[str, Any]] = {
    "service account realm roles": {
        "protocolMapper": "oidc-usermodel-realm-role-mapper",
        "config": {
            "claim.name": "roles",
            "multivalued": "true",
            "jsonType.label": "String",
            "access.token.claim": "true",
            "id.token.claim": "false",
            "userinfo.token.claim": "false",
            "introspection.token.claim": "true",
            "lightweight.claim": "false",
        },
    },
    "audience aep-api": {
        "protocolMapper": "oidc-audience-mapper",
        "config": {
            "included.custom.audience": "aep-api",
            "access.token.claim": "true",
            "id.token.claim": "false",
            "introspection.token.claim": "true",
            "lightweight.claim": "false",
        },
    },
}


class BootstrapError(Exception):
    pass


class Admin:
    """The realm's administrative API, recording every write; in check mode, writes are recorded only."""

    def __init__(self, base_url: str, username: str, password: str, *, check: bool) -> None:
        self._base = base_url.rstrip("/")
        self._username = username
        self._password = password
        self._http = httpx.Client(timeout=30.0)
        self._token = ""
        self._expires_at = 0.0
        self.check = check
        self.changes: list[str] = []

    def _bearer(self) -> str:
        # The master realm's admin-cli tokens live 60 s by default; renew before one can expire mid-run.
        if time.monotonic() > self._expires_at - 10:
            response = self._http.post(
                f"{self._base}/realms/master/protocol/openid-connect/token",
                data={
                    "grant_type": "password",
                    "client_id": "admin-cli",
                    "username": self._username,
                    "password": self._password,
                },
            )
            if response.status_code != 200:
                raise BootstrapError(
                    f"cannot sign in as the Keycloak administrator: HTTP {response.status_code}"
                )
            body = response.json()
            self._token = body["access_token"]
            self._expires_at = time.monotonic() + float(body.get("expires_in", 60))
        return self._token

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        return self._http.request(
            method,
            f"{self._base}/admin/realms/{REALM}{path}",
            headers={"Authorization": f"Bearer {self._bearer()}"},
            **kwargs,
        )

    def get(self, path: str, **params: Any) -> Any:
        response = self._request("GET", path, params=params)
        if response.status_code != 200:
            raise BootstrapError(f"GET {path}: HTTP {response.status_code} {response.text[:200]}")
        return response.json()

    def find(self, path: str) -> Any | None:
        """GET that answers None for 404."""
        response = self._request("GET", path)
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise BootstrapError(f"GET {path}: HTTP {response.status_code} {response.text[:200]}")
        return response.json()

    def write(self, method: str, path: str, change: str, body: Any = None) -> httpx.Response | None:
        self.changes.append(change)
        print(f"  {change}")
        if self.check:
            return None
        response = self._request(method, path, json=body)
        if response.status_code >= 300:
            raise BootstrapError(
                f"{change}: {method} {path}: HTTP {response.status_code} {response.text[:300]}"
            )
        return response


def wait_for_realm(admin: Admin, timeout_s: float) -> None:
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            if admin.find("") is not None:
                return
            raise BootstrapError(f"realm {REALM!r} does not exist: the realm file was not imported")
        except (httpx.TransportError, BootstrapError) as exc:
            if isinstance(exc, BootstrapError) and "does not exist" in str(exc):
                raise
            if time.monotonic() > deadline:
                raise BootstrapError(f"Keycloak did not answer within {timeout_s:.0f} s: {exc}") from exc
            time.sleep(2)


def realm_role(admin: Admin, name: str, cache: dict[str, Any]) -> Any:
    if name not in cache:
        role = admin.find(f"/roles/{quote(name)}")
        if role is None:
            raise BootstrapError(f"realm role {name!r} is missing: it belongs in aep-realm.json")
        cache[name] = role
    return cache[name]


def ensure_organization(admin: Admin, alias: str, name: str) -> str | None:
    organizations = admin.get("/organizations", briefRepresentation="false", max=1000)
    for organization in organizations:
        if organization["alias"] == alias:
            if organization["name"] != name or not organization.get("enabled", False):
                updated = {**organization, "name": name, "enabled": True}
                admin.write("PUT", f"/organizations/{organization['id']}", f"~ organization {alias}", updated)
            return str(organization["id"])
    admin.write(
        "POST", "/organizations", f"+ organization {alias}", {"name": name, "alias": alias, "enabled": True}
    )
    if admin.check:
        return None
    for organization in admin.get("/organizations", search=alias, max=1000):
        if organization["alias"] == alias:
            return str(organization["id"])
    raise BootstrapError(f"organization {alias} was created but cannot be found")


def ensure_group(admin: Admin, org_id: str, alias: str, path: str) -> str | None:
    """The id of the organization group at `path`, creating it and its parents if missing."""
    parent_id: str | None = None
    current = ""
    for segment in path.strip("/").split("/"):
        current = f"{current}/{segment}"
        group = admin.find(f"/organizations/{org_id}/groups/group-by-path{quote(current)}")
        if group is None:
            target = f"/organizations/{org_id}/groups" + (f"/{parent_id}/children" if parent_id else "")
            admin.write("POST", target, f"+ group {alias} {current}", {"name": segment})
            if admin.check:
                return None
            group = admin.find(f"/organizations/{org_id}/groups/group-by-path{quote(current)}")
            if group is None:
                raise BootstrapError(f"group {alias} {current} was created but cannot be found")
        parent_id = str(group["id"])
    return parent_id


def ensure_group_roles(
    admin: Admin, org_id: str, alias: str, path: str, group_id: str, wanted: set[str], roles: dict[str, Any]
) -> None:
    """The group's realm roles are exactly `wanted`."""
    mapped = admin.get(f"/organizations/{org_id}/groups/{group_id}/role-mappings/realm")
    have = {role["name"] for role in mapped}
    endpoint = f"/organizations/{org_id}/groups/{group_id}/role-mappings/realm"
    for name in sorted(wanted - have):
        admin.write(
            "POST", endpoint, f"+ role {name} on group {alias} {path}", [realm_role(admin, name, roles)]
        )
    extra = [role for role in mapped if role["name"] not in wanted]
    for role in extra:
        admin.write("DELETE", endpoint, f"- role {role['name']} on group {alias} {path}", [role])


def find_user(admin: Admin, username: str) -> Any:
    users = admin.get("/users", username=username, exact="true")
    if not users:
        raise BootstrapError(f"user {username!r} is missing: it belongs in aep-realm.json")
    return users[0]


def ensure_user(
    admin: Admin,
    username: str,
    wanted: dict[str, Membership],
    org_ids: dict[str, str | None],
    group_ids: dict[tuple[str, str], str | None],
) -> None:
    user = find_user(admin, username)
    user_id = user["id"]

    # A realm role mapped to a person directly would hold in every organization they belong to (04 §2.1).
    direct = admin.get(f"/users/{user_id}/role-mappings/realm")
    for role in direct:
        if role["name"] in TENANT_ROLES:
            admin.write(
                "DELETE",
                f"/users/{user_id}/role-mappings/realm",
                f"- role {role['name']} mapped directly to {username}",
                [role],
            )

    current = {o["alias"]: o for o in admin.get(f"/organizations/members/{user_id}/organizations")}
    for alias in sorted(wanted):
        org_id = org_ids[alias]
        if alias not in current:
            # The body is the user's id as a JSON string.
            admin.write(
                "POST", f"/organizations/{org_id}/members", f"+ member {username} of {alias}", user_id
            )
    for alias in sorted(set(current) - set(wanted)):
        if alias not in ORGANIZATIONS:
            continue
        # Removing a *managed* member deletes the account; only an unmanaged membership is removed here.
        member = admin.get(f"/organizations/{current[alias]['id']}/members/{user_id}")
        if member.get("membershipType", "UNMANAGED") != "UNMANAGED":
            raise BootstrapError(f"{username} is a managed member of {alias}; remove the membership by hand")
        admin.write(
            "DELETE",
            f"/organizations/{current[alias]['id']}/members/{user_id}",
            f"- member {username} of {alias}",
        )

    for alias, membership in sorted(wanted.items()):
        org_id = org_ids[alias]
        wanted_paths = membership.group_paths()
        have: dict[str, str] = {}
        if org_id is not None and alias in current:
            for group in admin.get(
                f"/organizations/{org_id}/members/{user_id}/groups", briefRepresentation="true"
            ):
                have[group["path"]] = group["id"]
        for path in sorted(wanted_paths - set(have)):
            group_id = group_ids[(alias, path)]
            admin.write(
                "PUT",
                f"/organizations/{org_id}/groups/{group_id}/members/{user_id}",
                f"+ {username} in group {alias} {path}",
            )
        for path in sorted(set(have) - wanted_paths):
            admin.write(
                "DELETE",
                f"/organizations/{org_id}/groups/{have[path]}/members/{user_id}",
                f"- {username} in group {alias} {path}",
            )


def _scope_ids(admin: Admin) -> dict[str, str]:
    return {scope["name"]: scope["id"] for scope in admin.get("/client-scopes")}


def ensure_service_client(admin: Admin, client_id: str, spec: ServiceClient, roles: dict[str, Any]) -> None:
    secret = os.environ.get(spec.secret_env) or spec.default_secret
    found = admin.get("/clients", clientId=client_id)
    desired = {**_SERVICE_CLIENT_FIELDS, "clientId": client_id, "description": spec.description}
    if not found:
        body = {
            **desired,
            "secret": secret,
            "attributes": dict(_SERVICE_CLIENT_ATTRIBUTES),
            "defaultClientScopes": list(_SERVICE_CLIENT_DEFAULT_SCOPES),
            "optionalClientScopes": [],
        }
        admin.write("POST", "/clients", f"+ client {client_id}", body)
        if admin.check:
            return
        found = admin.get("/clients", clientId=client_id)
    client = found[0]
    uuid = client["id"]

    drift = {key for key, value in desired.items() if client.get(key) != value}
    attributes = client.get("attributes") or {}
    drift |= {key for key, value in _SERVICE_CLIENT_ATTRIBUTES.items() if attributes.get(key) != value}
    if drift:
        updated = {**client, **desired, "attributes": {**attributes, **_SERVICE_CLIENT_ATTRIBUTES}}
        admin.write("PUT", f"/clients/{uuid}", f"~ client {client_id} ({', '.join(sorted(drift))})", updated)

    current_secret = admin.get(f"/clients/{uuid}/client-secret").get("value")
    if current_secret != secret:
        with_secret = None if admin.check else {**admin.get(f"/clients/{uuid}"), "secret": secret}
        admin.write("PUT", f"/clients/{uuid}", f"~ client {client_id} secret", with_secret)

    # Default scopes: `basic` (sub) and `service_account` (client_id); none of a person's token's scopes.
    scope_ids = _scope_ids(admin)
    have_default = {scope["name"] for scope in admin.get(f"/clients/{uuid}/default-client-scopes")}
    have_optional = {scope["name"] for scope in admin.get(f"/clients/{uuid}/optional-client-scopes")}
    for name in sorted(set(_SERVICE_CLIENT_DEFAULT_SCOPES) - have_default):
        admin.write(
            "PUT",
            f"/clients/{uuid}/default-client-scopes/{scope_ids[name]}",
            f"+ default scope {name} on {client_id}",
        )
    for name in sorted(have_default - set(_SERVICE_CLIENT_DEFAULT_SCOPES)):
        admin.write(
            "DELETE",
            f"/clients/{uuid}/default-client-scopes/{scope_ids[name]}",
            f"- default scope {name} on {client_id}",
        )
    for name in sorted(have_optional):
        admin.write(
            "DELETE",
            f"/clients/{uuid}/optional-client-scopes/{scope_ids[name]}",
            f"- optional scope {name} on {client_id}",
        )

    mappers = {m["name"]: m for m in admin.get(f"/clients/{uuid}/protocol-mappers/models")}
    for name, want in _SERVICE_CLIENT_MAPPERS.items():
        model = {"name": name, "protocol": "openid-connect", **want}
        have_mapper = mappers.get(name)
        if have_mapper is None:
            admin.write(
                "POST", f"/clients/{uuid}/protocol-mappers/models", f"+ mapper {name} on {client_id}", model
            )
        elif have_mapper["protocolMapper"] != want["protocolMapper"] or any(
            have_mapper.get("config", {}).get(key) != value for key, value in want["config"].items()
        ):
            admin.write(
                "PUT",
                f"/clients/{uuid}/protocol-mappers/models/{have_mapper['id']}",
                f"~ mapper {name} on {client_id}",
                {**model, "id": have_mapper["id"]},
            )
    for name, have_mapper in mappers.items():
        if name not in _SERVICE_CLIENT_MAPPERS:
            admin.write(
                "DELETE",
                f"/clients/{uuid}/protocol-mappers/models/{have_mapper['id']}",
                f"- mapper {name} on {client_id}",
            )

    wanted_roles = set(spec.realm_roles)
    # The roles the client may put in a token…
    scoped = admin.get(f"/clients/{uuid}/scope-mappings/realm")
    for name in sorted(wanted_roles - {r["name"] for r in scoped}):
        admin.write(
            "POST",
            f"/clients/{uuid}/scope-mappings/realm",
            f"+ role {name} in the scope of {client_id}",
            [realm_role(admin, name, roles)],
        )
    for role in [r for r in scoped if r["name"] not in wanted_roles]:
        admin.write(
            "DELETE",
            f"/clients/{uuid}/scope-mappings/realm",
            f"- role {role['name']} in the scope of {client_id}",
            [role],
        )
    # …and the roles its service account holds: exactly its own, not the realm's default role for people.
    account = admin.get(f"/clients/{uuid}/service-account-user")
    held = admin.get(f"/users/{account['id']}/role-mappings/realm")
    for name in sorted(wanted_roles - {r["name"] for r in held}):
        admin.write(
            "POST",
            f"/users/{account['id']}/role-mappings/realm",
            f"+ role {name} on the service account of {client_id}",
            [realm_role(admin, name, roles)],
        )
    for role in [r for r in held if r["name"] not in wanted_roles]:
        admin.write(
            "DELETE",
            f"/users/{account['id']}/role-mappings/realm",
            f"- role {role['name']} on the service account of {client_id}",
            [role],
        )


def ensure_no_password_grant(admin: Admin) -> None:
    """Every client of the realm refuses the password grant — Keycloak's built-in `admin-cli` included."""
    for found in admin.get("/clients", max=1000):
        if found.get("directAccessGrantsEnabled"):
            client = admin.get(f"/clients/{found['id']}")
            admin.write(
                "PUT",
                f"/clients/{found['id']}",
                f"~ client {found['clientId']}: password grant off",
                {**client, "directAccessGrantsEnabled": False},
            )


def bootstrap(admin: Admin) -> None:
    roles: dict[str, Any] = {}
    for name in sorted(TENANT_ROLES):
        realm_role(admin, name, roles)

    org_ids: dict[str, str | None] = {}
    group_ids: dict[tuple[str, str], str | None] = {}
    for alias, name in ORGANIZATIONS.items():
        org_id = ensure_organization(admin, alias, name)
        org_ids[alias] = org_id
        role_by_path = {
            ROLE_GROUPS[role]: role
            for memberships in USERS.values()
            if alias in memberships
            for role in memberships[alias].roles
        }
        paths = set(role_by_path) | set(TEAM_GROUPS.get(alias, ()))
        # Parents first, so each is created once and checked for roles like any other group.
        with_parents = {
            f"/{'/'.join(p.strip('/').split('/')[: i + 1])}" for p in paths for i in range(p.count("/"))
        }
        for path in sorted(with_parents):
            group_id = ensure_group(admin, org_id, alias, path) if org_id is not None else None
            group_ids[(alias, path)] = group_id
            if org_id is not None and group_id is not None:
                wanted = {role_by_path[path]} if path in role_by_path else set()
                ensure_group_roles(admin, org_id, alias, path, group_id, wanted, roles)

    for username, memberships in USERS.items():
        ensure_user(admin, username, memberships, org_ids, group_ids)

    for client_id, spec in SERVICE_CLIENTS.items():
        ensure_service_client(admin, client_id, spec, roles)

    ensure_no_password_grant(admin)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Apply the development realm's groups, memberships and clients."
    )
    parser.add_argument("--url", default=os.environ.get("KEYCLOAK_URL", "http://localhost:8180"))
    parser.add_argument("--check", action="store_true", help="print what would change, change nothing")
    parser.add_argument("--wait", type=float, default=60.0, help="seconds to wait for Keycloak (default 60)")
    args = parser.parse_args(argv)

    admin = Admin(
        args.url,
        os.environ.get("KEYCLOAK_ADMIN_USERNAME", "admin"),
        os.environ.get("KEYCLOAK_ADMIN_PASSWORD", "admin"),
        check=args.check,
    )
    print(f"bootstrap: realm {REALM} at {args.url}{' (check only)' if args.check else ''}")
    try:
        wait_for_realm(admin, args.wait)
        bootstrap(admin)
    except BootstrapError as exc:
        print(f"bootstrap: error: {exc}", file=sys.stderr)
        return 2
    count = len(admin.changes)
    if count == 0:
        print("bootstrap: up to date, 0 changes")
        return 0
    print(f"bootstrap: {count} change{'s' if count != 1 else ''} {'needed' if args.check else 'applied'}")
    return 1 if args.check else 0


if __name__ == "__main__":
    sys.exit(main())
