"""Smoke test of the local stack (WP-0.2): every subsystem answers, and Keycloak issues the tokens the design
rests on (04 §2.1-§2.4, §3.8).

Needs `make stack-up && make aep-up`. A test whose service is unreachable skips and says so. People's tokens
come from a scripted browser sign-in, `aep.devtools.dev_token` — through `make aep-token` where the work
package names it, so the Makefile target is exercised too. No client of the realm accepts the password grant.
Nothing here changes the realm except `bootstrap.py`, which is idempotent.
"""

import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest

from aep.devtools.dev_token import DevTokenError, decode_claims, fetch_user_token

pytestmark = pytest.mark.e2e

REPO = Path(__file__).resolve().parents[3]
REALM_FILE = REPO / "deploy" / "keycloak" / "aep-realm.json"
BOOTSTRAP = REPO / "deploy" / "keycloak" / "bootstrap.py"

POSTGRES_PORT = int(os.environ.get("POSTGRES_PORT", "5432"))
KEYCLOAK_PORT = int(os.environ.get("KEYCLOAK_PORT", "8180"))
OPA_PORT = int(os.environ.get("OPA_PORT", "8181"))
LITELLM_PORT = int(os.environ.get("LITELLM_PORT", "4001"))
VALKEY_PORT = int(os.environ.get("VALKEY_PORT", "6379"))

KEYCLOAK = f"http://localhost:{KEYCLOAK_PORT}"
ISSUER = f"{KEYCLOAK}/realms/aep"
TOKEN_URL = f"{ISSUER}/protocol/openid-connect/token"
LITELLM_MASTER_KEY = os.environ.get("LITELLM_MASTER_KEY", "sk-aep-dev-master")
# The development realm's values (04 §2.1, 07 §2.3; deploy/keycloak/bootstrap.py).
DEV_SECRETS = {"aep-console": "aep-console-dev-secret", "kb-sync-acme": "kb-sync-acme-dev-secret"}

ROOT_DSN = "host=localhost port={port} dbname={db} user={user} password={password} connect_timeout=3"
POSTGRES_USER = os.environ.get("POSTGRES_USER", "platform")
POSTGRES_PASSWORD = os.environ.get("POSTGRES_PASSWORD", "platform")
POSTGRES_DB = os.environ.get("POSTGRES_DB", "platform")

UP = "run `make stack-up && make aep-up`"


# --- reaching the stack -----------------------------------------------------------------------------------


@cache
def _listening(port: int) -> bool:
    try:
        with socket.create_connection(("localhost", port), timeout=1):
            return True
    except OSError:
        return False


def require(service: str, port: int) -> None:
    if not _listening(port):
        pytest.skip(f"{service} unreachable on localhost:{port} — {UP}")


@cache
def _realm_exists() -> bool:
    try:
        return httpx.get(ISSUER, timeout=5).status_code == 200
    except httpx.HTTPError:
        return False


def require_realm() -> None:
    require("keycloak", KEYCLOAK_PORT)
    if not _realm_exists():
        pytest.skip(f"realm aep missing at {ISSUER} — run `make aep-reset-identity`")


def make_token(**variables: str) -> dict[str, Any]:
    """`make aep-token` with the given variables, decoded."""
    args = [f"{name}={value}" for name, value in variables.items()]
    result = subprocess.run(
        ["make", "-s", "-C", str(REPO), "aep-token", *args], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, f"make aep-token {' '.join(args)} failed: {result.stderr}"
    return decode_claims(result.stdout.strip())


def user_token(user: str, **kwargs: Any) -> dict[str, Any]:
    """A person's token from the scripted browser sign-in, decoded."""
    return decode_claims(fetch_user_token(user, issuer=ISSUER, **kwargs))


@cache
def admin_token() -> str:
    response = httpx.post(
        f"{KEYCLOAK}/realms/master/protocol/openid-connect/token",
        data={"grant_type": "password", "client_id": "admin-cli", "username": "admin", "password": "admin"},
        timeout=10,
    )
    response.raise_for_status()
    token: str = response.json()["access_token"]
    return token


def admin_get(path: str) -> Any:
    response = httpx.get(
        f"{KEYCLOAK}/admin/realms/aep{path}", headers={"Authorization": f"Bearer {admin_token()}"}, timeout=10
    )
    response.raise_for_status()
    return response.json()


def org_entry(token_claims: dict[str, Any], alias: str) -> dict[str, Any]:
    entry: dict[str, Any] = token_claims["organization"][alias]
    return entry


def org_roles(token_claims: dict[str, Any], alias: str) -> set[str]:
    return set(org_entry(token_claims, alias).get("realm_access", {}).get("roles", []))


def audiences(token_claims: dict[str, Any]) -> list[str]:
    aud = token_claims.get("aud", [])
    return [aud] if isinstance(aud, str) else list(aud)


# --- databases ----------------------------------------------------------------------------------------------


def test_databases_and_roles_exist() -> None:
    require("postgres", POSTGRES_PORT)
    dsn = ROOT_DSN.format(port=POSTGRES_PORT, db=POSTGRES_DB, user=POSTGRES_USER, password=POSTGRES_PASSWORD)
    with psycopg.connect(dsn) as conn:
        databases = {row[0] for row in conn.execute("select datname from pg_database")}
        assert {"aep", "aep_test", "keycloak", "litellm"} <= databases

        roles = dict(
            conn.execute(
                "select rolname, rolbypassrls from pg_roles"
                " where rolname like 'aep\\_%' or rolname = 'cube_reader'"
            ).fetchall()
        )
        platform_roles = {"aep_migrator", "aep_app", "aep_control", "aep_ops", "aep_auditor", "aep_purge"}
        assert {name for name in roles if name.startswith("aep_")} == platform_roles
        assert "cube_reader" in roles
        assert roles["aep_ops"] is True
        assert [name for name, bypass in roles.items() if bypass and name != "aep_ops"] == []

        memberships = conn.execute(
            "select m.rolname, r.rolname from pg_auth_members a"
            " join pg_roles m on m.oid = a.member join pg_roles r on r.oid = a.roleid"
            " where m.rolname in ('aep_app', 'aep_control', 'aep_purge')"
        ).fetchall()
        assert memberships == [], f"request-path roles must inherit nothing: {memberships}"

    with psycopg.connect(
        ROOT_DSN.format(port=POSTGRES_PORT, db="aep", user=POSTGRES_USER, password=POSTGRES_PASSWORD)
    ) as conn:
        assert conn.execute("select 1 from pg_extension where extname = 'vector'").fetchone() == (1,)


# --- identity -----------------------------------------------------------------------------------------------


def test_keycloak_token_shape() -> None:
    require_realm()
    token = make_token(USER="alice")
    assert token["iss"] == ISSUER
    assert "aep-api" in audiences(token)
    assert list(token["organization"]) == ["acme"]
    assert "collections_analyst" in org_roles(token, "acme")
    assert "/teams/early_stage" in org_entry(token, "acme")["groups"]
    # The sign-in age the platform checks before an administrative write or a fresh-sign-in approval
    # (02 §6, §13.3 rule 7). A password-grant token would have none; aep-dev-cli signs in like a browser.
    auth_time = token.get("auth_time")
    assert isinstance(auth_time, int), f"no auth_time in aep-dev-cli's token: {sorted(token)}"
    assert abs(time.time() - auth_time) <= 60


def test_browser_sign_in_carries_auth_time() -> None:
    """The browser clients — the portal (public) and the console (confidential) — get `auth_time` from the
    sign-in, through the realm's `basic` scope."""
    require_realm()
    for client_id, redirect_uri in (
        ("aep-portal", "http://localhost:3000/"),
        ("aep-console", "http://localhost:3100/auth/callback"),
    ):
        token = user_token(
            "alice",
            client_id=client_id,
            redirect_uri=redirect_uri,
            scope="openid organization",
            client_secret=DEV_SECRETS.get(client_id),
        )
        assert token["azp"] == client_id
        assert isinstance(token.get("auth_time"), int), f"{client_id}: no auth_time"
        assert abs(time.time() - token["auth_time"]) <= 60
        assert list(token["organization"]) == ["acme"]
        assert "aep-api" in audiences(token)


def test_no_realm_wide_role_or_attribute_claims() -> None:
    require_realm()
    tokens = {
        "alice": make_token(USER="alice"),
        "heidi in acme": make_token(USER="heidi", ORG="acme"),
        "heidi in globex": make_token(USER="heidi", ORG="globex"),
    }
    for who, token in tokens.items():
        top = {"roles", "realm_access", "resource_access", "team", "department"} & set(token)
        assert top == set(), f"{who}: realm-wide claims at the top of the token: {top}"


def test_console_client_and_owner_exist() -> None:
    realm = json.loads(REALM_FILE.read_text())
    console = next(c for c in realm["clients"] if c["clientId"] == "aep-console")
    assert console["publicClient"] is False
    assert console["redirectUris"] == ["http://localhost:3100/auth/callback"]
    assert console["standardFlowEnabled"] is True
    assert console["directAccessGrantsEnabled"] is False
    assert console["attributes"]["pkce.code.challenge.method"] == "S256"
    assert console["attributes"]["post.logout.redirect.uris"] == "http://localhost:3100/"
    assert (
        console["attributes"]["backchannel.logout.url"] == "http://aep-console:3100/auth/backchannel-logout"
    )
    assert console["attributes"]["backchannel.logout.session.required"] == "true"
    assert set(console["defaultClientScopes"]) >= {"profile", "aep"}
    assert console["optionalClientScopes"] == ["organization"]

    require_realm()
    olga = make_token(USER="olga")
    roles = org_roles(olga, "acme")
    assert "usecase_owner" in roles
    assert roles - {"usecase_owner"} <= {"employee"}, (
        f"olga holds more than usecase_owner and employee: {roles}"
    )


def test_dave_is_in_globex() -> None:
    require_realm()
    assert list(make_token(USER="dave")["organization"]) == ["globex"]


def test_member_of_two_organizations_gets_each_ones_roles_only() -> None:
    require_realm()
    in_acme = make_token(USER="heidi", ORG="acme")
    assert list(in_acme["organization"]) == ["acme"]
    assert org_roles(in_acme, "acme") == {"employee"}

    in_globex = make_token(USER="heidi", ORG="globex")
    assert list(in_globex["organization"]) == ["globex"]
    assert "hr_staff" in org_roles(in_globex, "globex")

    token = make_token(USER="heidi", ORG="acme globex")
    assert set(token["organization"]) == {"acme", "globex"}
    # Each organization's entry carries that organization's roles and no other's.
    assert org_roles(token, "acme") == {"employee"}
    assert "hr_staff" in org_roles(token, "globex")


def test_member_of_two_organizations_must_name_one() -> None:
    """With a bare `organization` scope Keycloak shows a member of two organizations a chooser; the scripted
    sign-in stops there with one line instead of picking for her. Hence `ORG=` for heidi."""
    require_realm()
    with pytest.raises(DevTokenError, match="organization"):
        fetch_user_token("heidi", issuer=ISSUER)


def test_naming_an_organization_one_is_not_in_gives_no_tenant() -> None:
    """Keycloak does not reject `organization:<alias>` for a non-member (its guide says it does): the token
    simply carries no organization claim, which the platform refuses (`auth.tenant_unresolved`, 04 §3.2)."""
    require_realm()
    token = user_token("alice", org="globex")
    assert token.get("organization") in (None, {}), token.get("organization")


def test_user_cannot_change_own_groups() -> None:
    require_realm()
    before = make_token(USER="alice")
    groups_before = sorted(org_entry(before, "acme")["groups"])

    acme = next(o for o in admin_get("/organizations?briefRepresentation=true") if o["alias"] == "acme")
    hr_staff = admin_get(f"/organizations/{acme['id']}/groups/group-by-path/hr/staff")["id"]
    user_id = before["sub"]

    # Her account-console token — the one the account console itself holds — and her platform token.
    console_token = fetch_user_token(
        "alice", issuer=ISSUER, client_id="account-console", redirect_uri=f"{ISSUER}/account/", scope="openid"
    )
    platform_token = fetch_user_token("alice", issuer=ISSUER)

    with httpx.Client(base_url=KEYCLOAK, timeout=10) as http:
        # The token works for the account API: the refusals below are not a bad token.
        listed = http.get("/realms/aep/account/groups", headers={"Authorization": f"Bearer {console_token}"})
        assert listed.status_code == 200, listed.text

        attempts = [
            ("POST", "/realms/aep/account/groups", {"id": hr_staff}),
            ("PUT", "/realms/aep/account/groups", [{"id": hr_staff}]),
            ("PUT", f"/realms/aep/account/groups/{hr_staff}", None),
            ("DELETE", f"/realms/aep/account/groups/{hr_staff}", None),
            ("POST", "/realms/aep/account/organizations", {"alias": "globex"}),
            ("DELETE", f"/realms/aep/account/organizations/{acme['id']}", None),
            ("PUT", f"/admin/realms/aep/users/{user_id}/groups/{hr_staff}", None),
            (
                "PUT",
                f"/admin/realms/aep/organizations/{acme['id']}/groups/{hr_staff}/members/{user_id}",
                None,
            ),
            ("DELETE", f"/admin/realms/aep/organizations/{acme['id']}/members/{user_id}", None),
        ]
        for token in (console_token, platform_token):
            headers = {"Authorization": f"Bearer {token}"}
            for method, path, body in attempts:
                response = http.request(method, path, headers=headers, json=body)
                assert response.status_code in (401, 403, 404, 405), (
                    f"{method} {path}: {response.status_code}"
                )

        # A profile update is allowed; attributes the realm does not manage are dropped, not stored.
        # (Without the Accept header the same path serves the account console's page.)
        headers = {"Authorization": f"Bearer {console_token}", "Accept": "application/json"}
        profile = http.get("/realms/aep/account/", headers=headers)
        assert profile.status_code == 200, profile.text
        update = {
            key: profile.json()[key]
            for key in ("username", "email", "firstName", "lastName")
            if key in profile.json()
        }
        update["attributes"] = {"groups": ["/hr/staff"], "organization": ["globex"], "team": ["late_stage"]}
        posted = http.post("/realms/aep/account/", headers=headers, json=update)
        assert posted.status_code in (204, 400), posted.text
        stored = http.get("/realms/aep/account/", headers=headers).json().get("attributes") or {}
        assert not {"groups", "organization", "team"} & set(stored), stored

    after = make_token(USER="alice")
    assert sorted(org_entry(after, "acme")["groups"]) == groups_before
    assert org_roles(after, "acme") == org_roles(before, "acme")
    assert list(after["organization"]) == ["acme"]


def test_service_client_token_shape(record_property: Callable[[str, object], None]) -> None:
    require_realm()
    token = make_token(CLIENT="kb-sync-acme")
    assert token["client_id"] == token["azp"] == "kb-sync-acme"
    assert "knowledge_publisher" in token["roles"]
    assert "aep-api" in audiences(token)
    record_property("organization_claim_present", "organization" in token)
    print(f"kb-sync-acme token carries an organization claim: {'organization' in token}")


def test_person_tokens_carry_no_client_id() -> None:
    """`client_id` comes from the client-credentials session only: no person's sign-in puts it in a token, so
    `client_id == azp` tells a machine's own token apart (04 §3.8)."""
    require_realm()
    assert "client_id" not in make_token(USER="alice")
    portal = user_token("alice", client_id="aep-portal", redirect_uri="http://localhost:3000/")
    assert "client_id" not in portal


def test_password_grant_is_refused_for_every_client() -> None:
    """No client of the realm issues a token for a password — Keycloak's built-in clients included. A
    confidential client is sent its secret, so the refusal is the grant's, not a failed client login."""
    require_realm()
    clients = admin_get("/clients?max=1000")
    assert {"aep-dev-cli", "aep-portal", "aep-console", "kb-sync-acme", "admin-cli"} <= {
        c["clientId"] for c in clients
    }
    for client in clients:
        form = {"grant_type": "password", "client_id": client["clientId"], "username": "alice"}
        form["password"] = "password"
        if client["clientId"] in DEV_SECRETS:
            form["client_secret"] = DEV_SECRETS[client["clientId"]]
        response = httpx.post(f"{ISSUER}/protocol/openid-connect/token", data=form, timeout=10)
        assert response.status_code >= 400, f"{client['clientId']}: HTTP {response.status_code}"
        assert "access_token" not in response.text, f"{client['clientId']} issued a token for a password"


def test_bootstrap_is_idempotent() -> None:
    require_realm()
    env = {**os.environ, "KEYCLOAK_URL": KEYCLOAK}
    first = subprocess.run(
        [sys.executable, str(BOOTSTRAP)], capture_output=True, text=True, env=env, timeout=120
    )
    assert first.returncode == 0, first.stdout + first.stderr
    second = subprocess.run(
        [sys.executable, str(BOOTSTRAP)], capture_output=True, text=True, env=env, timeout=120
    )
    assert second.returncode == 0, second.stdout + second.stderr
    assert "up to date, 0 changes" in second.stdout, second.stdout
    check = subprocess.run(
        [sys.executable, str(BOOTSTRAP), "--check"], capture_output=True, text=True, env=env, timeout=120
    )
    assert check.returncode == 0, check.stdout


# --- policy, gateway, cache ---------------------------------------------------------------------------------


def test_opa_answers() -> None:
    require("opa", OPA_PORT)
    response = httpx.post(
        f"http://localhost:{OPA_PORT}/v1/data/aep/authz/decision", json={"input": {}}, timeout=5
    )
    assert response.status_code == 200
    # An empty input is not the whole document of 02 §12.1: denied, and said so (04 §4.3).
    result = response.json()["result"]
    assert result["allow"] is False
    assert "input.invalid" in result["reasons"]


def test_the_engine_refuses_writes() -> None:
    """The engine's interface is closed (04 §4.5): nobody who reaches the port writes a policy or data, lists
    or reads anything but the decision and the bundle's description, or runs a query."""
    from tests.support.engine_interface import REFUSED, SERVED, answers

    require("opa", OPA_PORT)
    refused, served = answers(f"http://localhost:{OPA_PORT}")
    assert refused == {str(call): 401 for call in REFUSED}
    assert served == {str(call): 200 for call in SERVED}


def test_litellm_live() -> None:
    require("litellm", LITELLM_PORT)
    assert httpx.get(f"http://localhost:{LITELLM_PORT}/health/liveliness", timeout=10).status_code == 200


def test_litellm_routes_to_mock() -> None:
    require("litellm", LITELLM_PORT)
    response = httpx.post(
        f"http://localhost:{LITELLM_PORT}/v1/chat/completions",
        headers={"Authorization": f"Bearer {LITELLM_MASTER_KEY}"},
        json={"model": "general-reasoning", "messages": [{"role": "user", "content": "ping"}]},
        timeout=30,
    )
    assert response.status_code >= 400, response.text
    assert "no fixture matched" in response.text


def test_valkey_ping() -> None:
    require("valkey", VALKEY_PORT)
    with socket.create_connection(("localhost", VALKEY_PORT), timeout=3) as conn:
        conn.sendall(b"*1\r\n$4\r\nPING\r\n")
        assert conn.recv(64) == b"+PONG\r\n"
