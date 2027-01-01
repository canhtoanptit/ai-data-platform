"""The committed development realm keeps the properties the design rests on (04 §2.1-§2.4), checked without a
running Keycloak. The end-to-end proof that tokens have this shape is tests/e2e/test_stack_smoke.py."""

import importlib.util
import json
import sys
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
REALM_FILE = REPO / "deploy" / "keycloak" / "aep-realm.json"
BOOTSTRAP = REPO / "deploy" / "keycloak" / "bootstrap.py"
PERSON_CLIENTS = ("aep-portal", "aep-console", "aep-dev-cli")


@cache
def realm() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(REALM_FILE.read_text())
    return loaded


@cache
def bootstrap() -> ModuleType:
    spec = importlib.util.spec_from_file_location("keycloak_bootstrap", BOOTSTRAP)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module through sys.modules
    spec.loader.exec_module(module)
    return module


def client(client_id: str) -> dict[str, Any]:
    found: dict[str, Any] = next(c for c in realm()["clients"] if c["clientId"] == client_id)
    return found


def scope(name: str) -> dict[str, Any]:
    found: dict[str, Any] = next(s for s in realm()["clientScopes"] if s["name"] == name)
    return found


def test_realm_file_carries_no_key_material() -> None:
    # Keycloak generates the realm's keys at import; a committed private key would sign tokens for anyone.
    assert "org.keycloak.keys.KeyProvider" not in realm().get("components", {})
    text = REALM_FILE.read_text()
    assert "privateKey" not in text


def test_organizations_are_enabled_and_defined() -> None:
    assert realm()["organizationsEnabled"] is True
    assert {o["alias"] for o in realm()["organizations"]} == {"acme", "globex"}
    assert realm()["accessTokenLifespan"] == 300
    assert realm()["revokeRefreshToken"] is True


def test_no_realm_role_is_mapped_to_a_person() -> None:
    tenant_roles = {r["name"] for r in realm()["roles"]["realm"]} - {
        "default-roles-aep",
        "offline_access",
        "uma_authorization",
    }
    for user in realm()["users"]:
        held = set(user.get("realmRoles", []))
        if user.get("serviceAccountClientId"):
            assert held == {"knowledge_publisher"}, user["username"]
        else:
            assert not held & tenant_roles, f"{user['username']} holds {held & tenant_roles} directly"
            assert user.get("groups", []) == [], f"{user['username']} is in a realm-wide group"


def test_members_and_group_roles_match_the_bootstrap() -> None:
    """The file and bootstrap.py declare the same organizations, groups, roles and memberships, so an import
    and a bootstrap run cannot pull a user two ways."""
    users: dict[str, dict[str, Any]] = bootstrap().USERS
    from_file: dict[str, dict[str, tuple[set[str], set[str]]]] = {}
    for organization in realm()["organizations"]:
        groups: dict[str, dict[str, Any]] = {}

        def walk(group: dict[str, Any], into: dict[str, dict[str, Any]] = groups) -> None:
            into[group["id"]] = group
            for child in group.get("subGroups", []):
                walk(child)

        for group in organization["groups"]:
            walk(group)
            for path, role in ((g["path"], g["realmRoles"]) for g in groups.values()):
                assert len(role) <= 1, f"{organization['alias']} {path} carries several roles"
        for member in organization["members"]:
            member_groups = [groups[gid] for gid in member.get("groups", [])]
            paths = {g["path"] for g in member_groups}
            roles = {r for g in member_groups for r in g["realmRoles"]}
            from_file.setdefault(member["username"], {})[organization["alias"]] = (paths, roles)

    declared = {
        name: {alias: (m.group_paths(), set(m.roles)) for alias, m in memberships.items()}
        for name, memberships in users.items()
    }
    assert from_file == declared


def test_aep_scope_carries_only_the_audience_mappers() -> None:
    mappers = scope("aep")["protocolMappers"]
    assert sorted((m["protocolMapper"], m["config"]["included.custom.audience"]) for m in mappers) == [
        ("oidc-audience-mapper", "aep-api"),
        ("oidc-audience-mapper", "collections-api"),
    ]


def test_organization_scope_has_both_mappers() -> None:
    mappers = {m["protocolMapper"]: m["config"] for m in scope("organization")["protocolMappers"]}
    assert mappers["oidc-organization-membership-mapper"]["addOrganizationId"] == "true"
    assert mappers["oidc-organization-group-membership-mapper"]["addGroupRoleMappings"] == "true"


def test_person_clients_put_no_role_or_attribute_at_the_top() -> None:
    assert "roles" not in realm()["defaultDefaultClientScopes"]
    for client_id in PERSON_CLIENTS:
        person_client = client(client_id)
        scopes = set(person_client["defaultClientScopes"]) | set(person_client["optionalClientScopes"])
        assert "roles" not in scopes, client_id
        assert person_client["optionalClientScopes"] == ["organization"], client_id
        assert {"basic", "aep"} <= set(person_client["defaultClientScopes"]), client_id
        assert not person_client.get("protocolMappers"), f"{client_id} has mappers of its own"


def test_service_client_has_only_client_credentials() -> None:
    service = client("kb-sync-acme")
    assert service["publicClient"] is False
    assert service["serviceAccountsEnabled"] is True
    assert service["standardFlowEnabled"] is False
    assert service["implicitFlowEnabled"] is False
    assert service["directAccessGrantsEnabled"] is False
    assert service["attributes"]["oauth2.device.authorization.grant.enabled"] == "false"
    assert service["attributes"]["oidc.ciba.grant.enabled"] == "false"
    assert service["attributes"]["standard.token.exchange.enabled"] == "false"
    mappers = {m["protocolMapper"]: m["config"] for m in service["protocolMappers"]}
    assert mappers["oidc-usermodel-realm-role-mapper"]["claim.name"] == "roles"
    assert mappers["oidc-audience-mapper"]["included.custom.audience"] == "aep-api"


def test_no_client_accepts_the_password_grant() -> None:
    # Its tokens carry no auth_time; development tokens come from a scripted browser sign-in instead.
    granting = [c["clientId"] for c in realm()["clients"] if c.get("directAccessGrantsEnabled")]
    assert granting == []


def test_dev_cli_signs_in_like_a_browser() -> None:
    dev_cli = client("aep-dev-cli")
    assert dev_cli["publicClient"] is True
    assert dev_cli["standardFlowEnabled"] is True
    assert dev_cli["implicitFlowEnabled"] is False
    assert dev_cli["attributes"]["pkce.code.challenge.method"] == "S256"
    assert dev_cli["redirectUris"] == ["http://127.0.0.1:8765/callback"]


def test_unmanaged_attributes_stay_disabled() -> None:
    for provider in realm()["components"].get("org.keycloak.userprofile.UserProfileProvider", []):
        for config in provider.get("config", {}).get("kc.user.profile.config", []):
            assert json.loads(config).get("unmanagedAttributePolicy") in (None, "DISABLED")
