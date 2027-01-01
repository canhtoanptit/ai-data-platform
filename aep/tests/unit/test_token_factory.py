"""`TokenFactory` matches the development realm: the nine users of 04 §2.4 with the realm file's subject ids
and bootstrap.py's memberships, and the claim shapes of 04 §2.2 and §3.8."""

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

from tests.support.token_shapes import SHAPES_FILE, load_shapes, shape_of
from tests.support.tokens import ORGANIZATION_IDS, ROLE_GROUPS, SERVICE_SUBJECTS, USERS, TokenFactory

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]


def _bootstrap() -> ModuleType:
    name = "keycloak_bootstrap_for_tokens"
    spec = importlib.util.spec_from_file_location(name, REPO / "deploy/keycloak/bootstrap.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module through sys.modules
    spec.loader.exec_module(module)
    return module


def test_presets_are_the_realms_users() -> None:
    realm = json.loads((REPO / "deploy/keycloak/aep-realm.json").read_text("utf-8"))
    ids = {user["username"]: user["id"] for user in realm["users"]}
    assert set(USERS) == {"alice", "bob", "carol", "erin", "frank", "dave", "grace", "olga", "heidi"}
    for name, user in USERS.items():
        assert user.subject == ids[name]
    assert SERVICE_SUBJECTS["kb-sync-acme"] == ids["service-account-kb-sync-acme"]
    assert {org["alias"]: org["id"] for org in realm["organizations"]} == ORGANIZATION_IDS


def test_presets_have_bootstraps_memberships() -> None:
    bootstrap = _bootstrap()
    assert ROLE_GROUPS == bootstrap.ROLE_GROUPS
    for name, user in USERS.items():
        expected = bootstrap.USERS[name]
        assert set(user.memberships) == set(expected)
        for alias, (roles, team) in user.memberships.items():
            assert set(roles) == set(expected[alias].roles)
            assert team == expected[alias].team


def test_a_persons_token_has_roles_only_inside_the_organization_entry() -> None:
    claims = TokenFactory().claims("alice")
    assert not {"roles", "realm_access", "groups", "team", "client_id"} & set(claims)
    entry = claims["organization"]["acme"]
    assert set(entry) == {"id", "groups", "realm_access"}
    assert "/teams/early_stage" in entry["groups"]
    assert claims["typ"] == "Bearer" and isinstance(claims["auth_time"], int)


def test_heidi_must_name_an_organization() -> None:
    with pytest.raises(ValueError):
        TokenFactory().claims("heidi")
    assert set(TokenFactory().claims("heidi", ["acme", "globex"])["organization"]) == {"acme", "globex"}
    # Naming an organization one is not a member of gives no claim at all, as Keycloak does (04 §2.1).
    assert "organization" not in TokenFactory().claims("dave", "acme")


def test_a_machines_token_has_its_own_shape() -> None:
    claims = TokenFactory().service_claims()
    assert claims["client_id"] == claims["azp"] == "kb-sync-acme"
    assert claims["roles"] == ["knowledge_publisher"]
    assert claims["aud"] == "aep-api"
    assert not {"organization", "auth_time", "preferred_username", "email"} & set(claims)


def test_token_factory_has_the_recorded_shapes_of_real_tokens() -> None:
    """Claim names and JSON types, recursively, as the realm issues them (`tests/fixtures/token_shapes.json`,
    recorded from real tokens by `python -m tests.support.token_shapes`; the e2e test checks it is
    current)."""
    shapes = load_shapes()
    assert set(shapes) == {"alice", "heidi", "service"}
    factory = TokenFactory()
    assert shape_of(factory.claims("alice")) == shapes["alice"]
    assert shape_of(factory.claims("heidi", "globex")) == shapes["heidi"]
    assert shape_of(factory.service_claims()) == shapes["service"]
    # Names and types only: no value of a real token is in the file.
    text = SHAPES_FILE.read_text(encoding="utf-8")
    for value in (*SERVICE_SUBJECTS.values(), *ORGANIZATION_IDS.values(), "http://", "@", "Bearer"):
        assert value not in text


def test_shape_of() -> None:
    assert shape_of({"b": [1, "x", 2], "a": {"c": None, "d": 1.5, "e": True}, "f": []}) == {
        "a": {"c": "null", "d": "number", "e": "boolean"},
        "b": ["integer", "string"],
        "f": [],
    }
    with pytest.raises(TypeError):
        shape_of({"a": object()})
