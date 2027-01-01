"""`build_principal`: a person's roles, groups and attributes come from the tenant's own entry of the
organization claim and from nothing else in the token (04 §2.2, ADR-024 decision 1); a machine's from its
roles claim.

Every principal here is built from a `TokenFactory` payload, so none has a shape the real tokens could not
have.
"""

import hashlib
from typing import Any

import pytest

from aep.auth.principal import (
    IdentityRules,
    build_principal,
    group_attributes,
    organization_entry,
    subject_ref,
)
from aep.auth.verifier import claims_from_payload
from aep.common.settings import Settings
from aep.common.types import Principal
from tests.support.context import make_ctx
from tests.support.tokens import TokenFactory
from tests.support.tokens import organization_entry as entry_of

pytestmark = pytest.mark.unit

MAPPING = {"team": "/teams", "department": "/departments", "region": "/regions"}


def _person(
    user: str = "alice", org: str | None = None, *, tenant: str | None = None, **overrides: Any
) -> Principal:
    payload = TokenFactory().claims(user, org, **overrides)
    tenant_id = tenant or org or next(iter(payload.get("organization", {"acme": None})))
    return build_principal(claims_from_payload(payload), tenant_id, "user", IdentityRules())


def _service(**overrides: Any) -> Principal:
    payload = TokenFactory().service_claims(**overrides)
    return build_principal(claims_from_payload(payload), "acme", "service", IdentityRules())


def test_principals_order() -> None:
    alice = _person("alice")
    assert alice.principals() == [
        "user:094a665b-68f5-4654-aec7-d3cffbb77d5e",
        "email:alice@acme.example",
        "role:collections_analyst",
        "role:data_steward",
        "role:employee",
        "role:procurement_requester",
        "group:/collections/analysts",
        "group:/data/stewards",
        "group:/procurement/requesters",
        "group:/staff",
        "group:/teams/early_stage",
        "tenant:acme",
    ]


def test_email_principal_only_when_verified() -> None:
    assert "email:alice@acme.example" not in _person("alice", email_verified=False).principals()
    assert not any(p.startswith("email:") for p in _person("alice", email_verified=None).principals())
    assert not any(p.startswith("email:") for p in _person("alice", email=None).principals())
    assert "email:alice@acme.example" in _person("alice").principals()


def test_email_principal_is_lower_cased() -> None:
    principal = _person("alice", email="Alice.Smith@ACME.Example")
    assert "email:alice.smith@acme.example" in principal.principals()
    assert principal.email == "Alice.Smith@ACME.Example"  # stored as given; only the principal is folded


def test_email_verified_non_boolean_is_false() -> None:
    for value in ("true", 1, "yes", [True], {"v": True}):
        principal = _person("alice", email_verified=value)
        assert principal.email_verified is False
        assert not any(p.startswith("email:") for p in principal.principals())


def test_roles_and_groups_come_from_the_tenants_entry() -> None:
    heidi_acme = _person("heidi", "acme")
    assert heidi_acme.roles == {"employee"}
    assert heidi_acme.groups == {"/staff"}
    heidi_globex = _person("heidi", "globex")
    assert heidi_globex.roles == {"employee", "hr_staff", "procurement_requester"}
    assert heidi_globex.groups == {"/staff", "/hr/staff", "/procurement/requesters"}
    assert heidi_acme.tenant_id == "acme" and heidi_globex.tenant_id == "globex"


def test_top_level_roles_claim_is_ignored() -> None:
    principal = _person("heidi", "acme", roles=["hr_staff", "procurement_requester"])
    assert principal.roles == {"employee"}


def test_top_level_realm_access_is_ignored() -> None:
    principal = _person("heidi", "acme", realm_access={"roles": ["hr_staff", "platform_admin"]})
    assert principal.roles == {"employee"}
    # An empty entry is a person with no roles, not a reason to look elsewhere in the token.
    empty = _person(
        "alice", organization={"acme": {}}, realm_access={"roles": ["employee"]}, roles=["employee"]
    )
    assert empty.roles == frozenset() and empty.groups == frozenset()


def test_top_level_team_claim_is_ignored() -> None:
    principal = _person("heidi", "acme", team="late_stage", department="finance", region="emea")
    assert principal.attributes == {}
    alice = _person("alice", team="late_stage")
    assert alice.attributes == {"team": "early_stage"}  # from her group, not from the claim


def test_array_form_of_the_claim_gives_no_roles() -> None:
    principal = _person("alice", organization=["acme"], roles=["employee"])
    assert principal.roles == frozenset() and principal.groups == frozenset() and principal.attributes == {}
    as_string = _person("alice", organization="acme")
    assert as_string.roles == frozenset()


def test_other_organizations_entry_is_never_read() -> None:
    payload = TokenFactory().claims("heidi", ["acme", "globex"])
    claims = claims_from_payload(payload)
    # Were a token for two organizations ever accepted, only the resolved tenant's entry would count.
    principal = build_principal(claims, "acme", "user", IdentityRules())
    assert principal.roles == {"employee"}
    assert "hr_staff" not in principal.roles
    # A tenant whose entry is absent gives nothing, whatever the other entries hold.
    stranger = build_principal(claims, "initech", "user", IdentityRules())
    assert stranger.roles == frozenset() and stranger.groups == frozenset()
    # Non-object entries carry nothing.
    odd = claims_from_payload(TokenFactory().claims("alice", organization={"acme": ["employee"]}))
    assert build_principal(odd, "acme", "user", IdentityRules()).roles == frozenset()
    odd_roles = {"acme": {"realm_access": ["employee"], "groups": "/staff"}}
    odd2 = claims_from_payload(TokenFactory().claims("alice", organization=odd_roles))
    assert build_principal(odd2, "acme", "user").roles == frozenset()
    assert organization_entry(odd2, "organization", "globex") == {}


def test_team_from_single_group_under_prefix() -> None:
    assert group_attributes(["/staff", "/teams/early_stage"], MAPPING) == {"team": "early_stage"}
    assert group_attributes(["/teams/a", "/departments/finance", "/regions/emea"], MAPPING) == {
        "team": "a",
        "department": "finance",
        "region": "emea",
    }
    assert group_attributes(["/teams/a"], {"team": "/teams/"}) == {
        "team": "a"
    }  # a trailing slash is the same


def test_no_team_when_in_two_team_groups() -> None:
    assert group_attributes(["/teams/early_stage", "/teams/late_stage"], MAPPING) == {}
    organization = {"acme": entry_of("acme", ["employee"], "early_stage")}
    organization["acme"]["groups"].append("/teams/late_stage")
    assert _person("alice", organization=organization).attributes == {}


def test_nested_group_under_prefix_does_not_count() -> None:
    assert group_attributes(["/teams/a/b"], MAPPING) == {}
    assert group_attributes(["/teams/a", "/teams/a/b"], MAPPING) == {"team": "a"}
    assert group_attributes(["/teams", "/teams/", "/teamsx/a", "teams/a"], MAPPING) == {}


def test_claim_mode_reads_top_level() -> None:
    rules = IdentityRules(roles_source="claim")
    payload = TokenFactory().claims("alice", roles=["auditor", 3], team="late_stage", department=7, region="")
    principal = build_principal(claims_from_payload(payload), "acme", "user", rules)
    assert principal.roles == {"auditor"}
    assert principal.groups == frozenset()
    assert principal.attributes == {"team": "late_stage"}
    # The setting's own names are used.
    settings = Settings(env="test", auth_roles_source="claim", auth_roles_claim="groups_roles")
    named = IdentityRules.from_settings(settings)
    payload = TokenFactory().claims("alice", groups_roles=["approver"])
    assert build_principal(claims_from_payload(payload), "acme", "user", named).roles == {"approver"}


def test_service_principal_starts_with_service_prefix() -> None:
    principal = _service()
    assert principal.subject_type == "service"
    assert principal.principals() == ["service:kb-sync-acme", "role:knowledge_publisher", "tenant:acme"]
    assert principal.roles == {"knowledge_publisher"}


def test_service_has_no_groups_or_attributes() -> None:
    principal = _service(
        organization={"acme": entry_of("acme", ["employee"], "early_stage")}, team="x", groups=["/staff"]
    )
    assert principal.groups == frozenset()
    assert principal.attributes == {}
    assert principal.roles == {"knowledge_publisher"}  # its roles claim, not the organization entry


# --- further ----------------------------------------------------------------------------------------------


def test_principal_carries_the_tokens_identifiers_and_no_token() -> None:
    principal = _person("alice")
    assert principal.username == "alice"
    assert principal.authorized_party == "aep-portal"
    assert principal.token_id is not None and principal.auth_time is not None
    assert principal.permissions == frozenset()  # WP-1.3
    assert "token" not in Principal.model_fields


def test_subject_ref_is_pseudonymous_and_tenant_scoped() -> None:
    ref = subject_ref("acme", "094a665b-68f5-4654-aec7-d3cffbb77d5e")
    assert len(ref) == 16 and all(c in "0123456789abcdef" for c in ref)
    assert ref != subject_ref("globex", "094a665b-68f5-4654-aec7-d3cffbb77d5e")
    assert "094a665b" not in ref
    # 02 §15: sha256(tenant_id + ":" + subject_id)[:16], hex.
    expected = hashlib.sha256(b"acme:094a665b-68f5-4654-aec7-d3cffbb77d5e").hexdigest()[:16]
    assert ref == expected
    # The separator keeps two different pairs apart even when their concatenations are equal.
    assert subject_ref("acme", "x-1") != subject_ref("acmex", "-1")
    assert subject_ref("ab", "c") != subject_ref("a", "bc")


def test_identity_rules_follow_the_settings() -> None:
    rules = IdentityRules.from_settings(Settings(env="test", auth_group_attributes="team=/squads"))
    assert rules.group_attributes == {"team": "/squads"}
    assert rules.roles_source == "organization"


def test_make_ctx_builds_through_the_factory() -> None:
    ctx = make_ctx("heidi", org="globex")
    assert ctx.tenant_id == "globex"
    assert ctx.principal.roles == {"employee", "hr_staff", "procurement_requester"}
    assert ctx.origin == "invoke"
    assert make_ctx("alice", origin="text").origin == "text"
    with pytest.raises(ValueError):
        make_ctx("heidi", org=["acme", "globex"])
