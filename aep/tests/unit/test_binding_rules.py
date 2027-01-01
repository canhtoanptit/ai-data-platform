"""The rules of a role-binding change (02 §21.2), one case per rule and per edge of its definition.

`check_change` is pure: each case states the tenant, its bindings, the people on record and the change, and
reads the problems. The order of the rules is the order of 02 §21.2, and one problem refuses the whole change.
"""

from collections.abc import Sequence
from datetime import timedelta

import pytest

from aep.common.errors import PlatformError
from aep.common.settings import Settings
from aep.common.types import TenantSettings
from aep.policies.bindings import (
    Binding,
    BindingChange,
    BindingRef,
    Holders,
    Problem,
    TenantState,
    admin_principals,
    after_change,
    check_change,
    grantable,
    holders_from,
    is_held,
    is_principal,
    refusal,
    summarise,
)
from aep.policies.scopes import OPERATOR_PERMISSIONS
from aep.storage.repositories.admin import SubjectRow
from tests.support.determinism import FixedClock
from tests.support.packs import pack_builder
from tests.support.registry import registry_with

pytestmark = pytest.mark.unit

NOW = FixedClock().now()
GRACE = frozenset({"role:employee", "role:tenant_admin", "role:access_admin"})
# The seed's tenant-plane rows (04 §2.3) that the cases lean on, and the minimal pack's default.
SEEDED = (
    Binding("role:access_admin", "platform.access.admin", "platform"),
    Binding("role:access_admin", "platform.subjects.lock", "platform"),
    Binding("role:tenant_admin", "platform.tenant.admin", "platform"),
    Binding("role:auditor", "platform.audit.read", "platform"),
    Binding("role:employee", "weather.read", "pack", "valid_minimal"),
    # The seed's operator binding: in the operator tenant it grants; elsewhere it grants nothing.
    Binding("role:platform_admin", "platform.tenants.manage", "platform"),
)


def catalogue() -> object:
    # globex has the minimal pack; acme — the operator tenant of the test settings — also the action pack.
    snapshot = registry_with(
        "valid_minimal",
        "valid_action",
        enabled={"globex": ["valid_minimal"], "acme": ["valid_minimal", "valid_action"]},
    )
    return snapshot.catalogue


CATALOGUE = catalogue()


def state(
    tenant: str = "globex",
    *,
    version: int = 3,
    packs: Sequence[str] = ("valid_minimal",),
    broad: Sequence[str] | None = None,
) -> TenantState:
    settings = (
        TenantSettings()
        if broad is None
        else TenantSettings.model_validate({"access": {"broad_principals": list(broad)}})
    )
    return TenantState(tenant, version, settings, frozenset(packs))


def ref(principal: str, permission: str) -> BindingRef:
    return BindingRef(principal=principal, permission=permission)


def change(version: int = 3, **lists: Sequence[tuple[str, str]]) -> BindingChange:
    return BindingChange(
        base_version=version, **{name: [ref(p, q) for p, q in pairs] for name, pairs in lists.items()}
    )


def check(
    settings: Settings,
    proposed: BindingChange,
    *,
    tenant: TenantState | None = None,
    current: Sequence[Binding] = SEEDED,
    clients: Sequence[str] = ("globex-sync",),
    holders: Holders | None = None,
) -> list[Problem]:
    return check_change(
        tenant or state(),
        list(current),
        proposed,
        CATALOGUE,  # type: ignore[arg-type]
        settings,
        service_clients=frozenset(clients),
        holders=holders if holders is not None else Holders((GRACE,), anyone_on_record=True),
    )


def reasons(problems: Sequence[Problem]) -> list[str]:
    return [p.reason for p in problems]


# --- rule 1 -----------------------------------------------------------------------------------------------


def test_stale_version(settings: Settings) -> None:
    proposed = change(version=2, add=[("role:hr_staff", "platform.insights.read")])
    problems = check(settings, proposed)
    assert reasons(problems) == ["stale"]
    assert problems[0].rule == 1 and problems[0].code == "conflict.state"
    assert check(settings, change(version=3, add=[("role:hr_staff", "platform.insights.read")])) == []
    # A version ahead of the tenant's is as stale as one behind it.
    assert reasons(check(settings, change(version=4, add=[("role:hr_staff", "platform.insights.read")]))) == [
        "stale"
    ]


# --- rule 2 -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "principal",
    ["user:656e97a8", "email:someone@example.org", "tenant:globex", "role:", "group:staff", "group:/",
     "service:Bad", "service:x", "role:-lead", "employee", "role:a b"],
)  # fmt: skip
def test_bad_principal(settings: Settings, principal: str) -> None:
    problems = check(settings, change(add=[(principal, "platform.insights.read")]))
    assert reasons(problems) == ["principal"] and problems[0].rule == 2
    assert problems[0].entry == {
        "list": "add",
        "principal": principal,
        "permission": "platform.insights.read",
    }


def test_good_principals_pass_the_grammar() -> None:
    for principal in ("role:hr_staff", "role:Collections.Lead-2", "group:/finance/collections-leads",
                      "group:/Finance Team/leads", "service:kb-sync-acme"):  # fmt: skip
        assert is_principal(principal), principal


def test_service_principal_of_another_tenant(settings: Settings) -> None:
    # `kb-sync-acme` is a client of acme: in globex it is nobody's, and binding it would grant nothing to
    # anyone but would read as if it did.
    problems = check(settings, change(add=[("service:kb-sync-acme", "weather.read")]))
    assert reasons(problems) == ["machine"]
    assert check(settings, change(add=[("service:globex-sync", "weather.read")])) == []
    # A restoration is a grant too; a removal grants nothing and is not a machine's question.
    current = [
        *SEEDED,
        Binding("service:kb-sync-acme", "weather.read", "pack", "valid_minimal", "suppressed"),
    ]
    assert reasons(
        check(settings, change(restore=[("service:kb-sync-acme", "weather.read")]), current=current)
    ) == ["machine"]


@pytest.mark.parametrize(
    "permission",
    ["platform.access.admin", "platform.tenant.admin", "platform.approvals.decide", "platform.*",
     "platform.tenant.*", "data.clearance.restricted", "data.*", "platform.tenants.manage"],
)  # fmt: skip
def test_service_principal_cannot_hold_an_administrative_permission(
    settings: Settings, permission: str
) -> None:
    assert "machine" in reasons(check(settings, change(add=[("service:globex-sync", permission)])))


def test_service_principal_may_hold_the_machine_permissions(settings: Settings) -> None:
    for permission in ("platform.subjects.lock", "platform.audit.read", "platform.knowledge.ingest"):
        assert check(settings, change(add=[("service:globex-sync", permission)])) == [], permission
    # The two registry ones are operator permissions: a machine may be bound them only in the operator
    # tenant, which rule 3 decides.
    assert reasons(check(settings, change(add=[("service:globex-sync", "platform.registry.submit")]))) == [
        "not_grantable"
    ]
    acme = state("acme", packs=("valid_minimal", "valid_action"))
    proposed = change(add=[("service:release-pipeline", "platform.registry.submit")])
    assert check(settings, proposed, tenant=acme, clients=("release-pipeline",)) == []


def test_add_of_an_existing_pair(settings: Settings) -> None:
    # A pack's default that exists, and one the tenant suppressed: neither is added again.
    assert reasons(check(settings, change(add=[("role:employee", "weather.read")]))) == ["exists"]
    current = [*SEEDED[:-1], Binding("role:employee", "weather.read", "pack", "valid_minimal", "suppressed")]
    assert reasons(check(settings, change(add=[("role:employee", "weather.read")]), current=current)) == [
        "exists"
    ]
    assert check(settings, change(restore=[("role:employee", "weather.read")]), current=current) == []


def test_entries_must_name_a_row_they_may_act_on(settings: Settings) -> None:
    mine = Binding("role:hr_staff", "platform.insights.read", "tenant_admin")
    current = [*SEEDED, mine]
    # A row that is not there.
    assert reasons(check(settings, change(remove=[("role:nobody", "weather.read")]), current=current)) == [
        "row"
    ]
    # A tenant's own row is removed, not suppressed or restored.
    assert reasons(
        check(settings, change(suppress=[("role:hr_staff", "platform.insights.read")]), current=current)
    ) == ["row"]
    assert (
        check(settings, change(remove=[("role:hr_staff", "platform.insights.read")]), current=current) == []
    )
    # A row already in the state asked for.
    assert reasons(check(settings, change(restore=[("role:employee", "weather.read")]))) == ["row"]


# --- rule 3: the ceiling --------------------------------------------------------------------------------


def test_not_grantable_other_packs_permission(settings: Settings) -> None:
    # `valid_action` is installed and enabled for acme, not for globex.
    problems = check(settings, change(add=[("role:collections_lead", "collections.promises.write")]))
    assert reasons(problems) == ["not_grantable"] and problems[0].rule == 3
    assert reasons(check(settings, change(add=[("role:collections_lead", "collections.*")]))) == [
        "not_grantable"
    ]
    # Its permission and its domain's wildcard, where the pack is enabled.
    acme = state("acme", packs=("valid_minimal", "valid_action"))
    for permission in ("collections.case.read", "collections.*", "weather.*"):
        assert "not_grantable" not in reasons(
            check(settings, change(add=[("role:x", permission)]), tenant=acme)
        )
    # A permission nobody declares, and a wildcard deeper than a domain.
    for permission in ("weather.forecast.read", "weather.current.*"):
        assert reasons(check(settings, change(add=[("role:x", permission)]))) == ["not_grantable"], permission


def test_not_grantable_platform_wildcard(settings: Settings) -> None:
    for permission in ("platform.*", "platform.registry.*", "platform.tenant.*", "data.*"):
        assert reasons(check(settings, change(add=[("role:hr_staff", permission)]))) == ["not_grantable"], (
            permission
        )
    # In the operator tenant too: a wildcard that could match an operator permission is not on the list.
    acme = state("acme", packs=("valid_minimal", "valid_action"))
    for permission in ("platform.*", "platform.registry.*"):
        assert "not_grantable" in reasons(check(settings, change(add=[("role:x", permission)]), tenant=acme))


def test_operator_permission_only_in_operator_tenant(settings: Settings) -> None:
    for permission in sorted(OPERATOR_PERMISSIONS):
        assert reasons(check(settings, change(add=[("role:ops_staff", permission)]))) == ["not_grantable"]
        acme = state("acme", packs=("valid_minimal", "valid_action"))
        assert check(settings, change(add=[("role:ops_staff", permission)]), tenant=acme) == []


def test_grantable_never_reaches_a_platform_permission_through_a_pack(
    settings: Settings, tmp_path: object
) -> None:
    from pathlib import Path

    # A pack that declares a permission under `platform.` and one whose capabilities have the domain
    # `data`: neither the declaration nor the domain wildcard `data.*` (which would match the clearance)
    # makes anything of the platform's grantable.
    built = pack_builder(Path(str(tmp_path)) / "odd", "valid_minimal")
    built.mutate(
        "pack.yaml",
        lambda doc: doc["spec"]["permissions"].append({"id": "platform.tenants.manage", "description": "x"}),
    )
    snapshot = registry_with(built.root, enabled={"globex": ["valid_minimal"]})
    allowed = grantable("globex", snapshot.catalogue, settings)
    assert "platform.tenants.manage" not in allowed and "weather.read" in allowed and "weather.*" in allowed
    assert "data.clearance.restricted" in allowed  # the tenant-plane clearance itself is grantable


# --- rule 4 -----------------------------------------------------------------------------------------------


def test_sensitive_to_broad_principal(settings: Settings) -> None:
    problems = check(settings, change(add=[("role:employee", "platform.audit.read")]))
    assert reasons(problems) == ["broad_principal"] and problems[0].rule == 4
    # Not sensitive: allowed to everyone. Sensitive to a narrow principal: allowed (and held, elsewhere).
    assert check(settings, change(add=[("role:employee", "platform.insights.read")])) == []
    assert check(settings, change(add=[("role:hr_staff", "platform.audit.read")])) == []
    # A tenant that calls its all-staff group broad.
    tenant = state(broad=["role:employee", "group:/staff"])
    assert reasons(check(settings, change(add=[("group:/staff", "platform.audit.read")]), tenant=tenant)) == [
        "broad_principal"
    ]
    # Restoring a sensitive binding of a broad principal is refused as adding it would be.
    current = [*SEEDED, Binding("role:employee", "platform.audit.read", "platform", None, "suppressed")]
    assert reasons(
        check(settings, change(restore=[("role:employee", "platform.audit.read")]), current=current)
    ) == ["broad_principal"]
    # A removal or suppression of one is fine: closing is never refused for it.
    current = [*SEEDED, Binding("role:employee", "platform.audit.read", "platform")]
    assert check(settings, change(suppress=[("role:employee", "platform.audit.read")]), current=current) == []


def test_review_and_inspect_are_sensitive_and_never_broad(settings: Settings) -> None:
    for permission in ("platform.quality.review", "platform.requests.inspect"):
        assert reasons(check(settings, change(add=[("role:employee", permission)]))) == ["broad_principal"]
        proposed = change(add=[("role:hr_staff", permission)])
        assert check(settings, proposed) == [] and is_held(proposed, CATALOGUE, "globex")  # type: ignore[arg-type]


# --- rule 5: the last administrator ----------------------------------------------------------------------


def test_last_admin_binding_removed(settings: Settings) -> None:
    # The seeded row is the only binding of the permission: suppressing it leaves none.
    problems = check(settings, change(suppress=[("role:access_admin", "platform.access.admin")]))
    assert (
        reasons(problems) == ["last_admin"] and problems[0].rule == 5 and problems[0].code == "conflict.state"
    )
    # And a tenant's own last binding of it, removed.
    current = [b for b in SEEDED if b.permission != "platform.access.admin"] + [
        Binding("group:/it/admins", "platform.access.admin", "tenant_admin")
    ]
    holders = Holders((frozenset({"group:/it/admins"}),), anyone_on_record=True)
    proposed = change(remove=[("group:/it/admins", "platform.access.admin")])
    assert reasons(check(settings, proposed, current=current, holders=holders)) == ["last_admin"]


def test_last_admin_when_remaining_binding_has_no_holder(settings: Settings) -> None:
    current = [*SEEDED, Binding("group:/it/admins", "platform.access.admin", "tenant_admin")]
    proposed = change(suppress=[("role:access_admin", "platform.access.admin")])
    # A binding on a group nobody on record is in is not an administrator.
    assert reasons(check(settings, proposed, current=current)) == ["last_admin"]
    # One person on record in it is enough.
    holders = Holders((GRACE, frozenset({"group:/it/admins"})), anyone_on_record=True)
    assert check(settings, proposed, current=current, holders=holders) == []


def test_last_admin_counts_the_requesters_own_removal(settings: Settings) -> None:
    # The requester holds the role of both bindings; removing one leaves them an administrator through the
    # other, removing both does not — they are not counted through a binding the change takes away.
    both = frozenset({"role:access_admin", "role:hr_admin"})
    current = [*SEEDED, Binding("role:hr_admin", "platform.access.admin", "tenant_admin")]
    holders = Holders((both,), anyone_on_record=True)
    one = change(remove=[("role:hr_admin", "platform.access.admin")])
    assert check(settings, one, current=current, holders=holders) == []
    two = change(
        remove=[("role:hr_admin", "platform.access.admin")],
        suppress=[("role:access_admin", "platform.access.admin")],
    )
    assert reasons(check(settings, two, current=current, holders=holders)) == ["last_admin"]


def test_a_machine_holding_the_role_is_not_an_administrator(settings: Settings) -> None:
    def subject(
        kind: str, *roles: str, locked: bool = False, days: int = 0, groups: bool = False
    ) -> SubjectRow:
        at = NOW - timedelta(days=days)
        return SubjectRow(
            tenant_id="globex", subject_id=f"{kind}-{roles}-{locked}-{days}-{groups}", subject_type=kind,  # type: ignore[arg-type]
            username=None, roles=list(roles), groups=["/it/admins"] if groups else [], first_seen_at=at,
            last_seen_at=at, locked=locked,
        )  # fmt: skip

    # Two bindings of the permission: one on a role, one on a group. Taking the group's away leaves only
    # the role's — whose holders are what each case below says.
    current = [*SEEDED, Binding("group:/it/admins", "platform.access.admin", "tenant_admin")]
    proposed = change(remove=[("group:/it/admins", "platform.access.admin")])

    def holders(*subjects: SubjectRow) -> Holders:
        found = holders_from(subjects, now=NOW, anyone_on_record=True)
        it = holders_from([subject("user", groups=True)], now=NOW, anyone_on_record=True)
        return Holders((*found.people, *it.people), anyone_on_record=True)

    machine = holders(subject("service", "access_admin"))
    assert reasons(check(settings, proposed, current=current, holders=machine)) == ["last_admin"]
    # Neither is a person who is locked, nor one last seen more than 90 days ago; one seen 89 days ago is.
    locked = holders(subject("user", "access_admin", locked=True))
    dormant = holders(subject("user", "access_admin", days=91))
    recent = holders(subject("user", "access_admin", days=89))
    assert reasons(check(settings, proposed, current=current, holders=locked)) == ["last_admin"]
    assert reasons(check(settings, proposed, current=current, holders=dormant)) == ["last_admin"]
    assert check(settings, proposed, current=current, holders=recent) == []


def test_new_tenant_with_no_subject_on_record_counts_bindings(settings: Settings) -> None:
    proposed = change(add=[("role:hr_staff", "platform.insights.read")])
    nobody = Holders((), anyone_on_record=False)
    assert check(settings, proposed, holders=nobody) == []
    # ... but a binding must still exist.
    suppress = change(suppress=[("role:access_admin", "platform.access.admin")])
    assert reasons(check(settings, suppress, holders=nobody)) == ["last_admin"]
    # Somebody on record, nobody of them an administrator: the count cannot get worse, so it refuses nothing.
    seen = Holders((), anyone_on_record=True)
    assert check(settings, proposed, holders=seen) == []


# --- rule 5 after the last administrator is gone (D3) -----------------------------------------------------


NOBODY = Holders((), anyone_on_record=True)  # people on record, none of them holding the permission


def test_a_tenant_whose_only_administrator_is_locked_can_still_be_cleaned_up(settings: Settings) -> None:
    """With nobody left who administers (the last one locked), an operator removes, suppresses and adds
    unrelated bindings: the count of administrators cannot get worse, so rule 5 does not freeze the tenant."""
    attacker = Binding("role:hr_staff", "platform.audit.read", "tenant_admin")
    current = [*SEEDED, attacker]
    for proposed in (
        change(remove=[("role:hr_staff", "platform.audit.read")]),
        change(suppress=[("role:auditor", "platform.audit.read")]),
        change(add=[("role:hr_staff", "platform.insights.read")]),
    ):
        assert check(settings, proposed, current=current, holders=NOBODY) == [], proposed


def test_a_change_that_takes_the_administrators_from_one_to_none_is_refused(settings: Settings) -> None:
    current = [*SEEDED, Binding("group:/it/admins", "platform.access.admin", "tenant_admin")]
    proposed = change(suppress=[("role:access_admin", "platform.access.admin")])
    one = Holders((GRACE,), anyone_on_record=True)
    assert reasons(check(settings, proposed, current=current, holders=one)) == ["last_admin"]
    # The same change with nobody holding either binding before: not worse, allowed.
    assert check(settings, proposed, current=current, holders=NOBODY) == []


def test_the_last_binding_of_the_permission_is_kept_even_with_nobody_holding_it(settings: Settings) -> None:
    proposed = change(suppress=[("role:access_admin", "platform.access.admin")])
    assert reasons(check(settings, proposed, holders=NOBODY)) == ["last_admin"]
    assert reasons(check(settings, proposed, holders=Holders((), anyone_on_record=False))) == ["last_admin"]


def test_the_operator_tenant_keeps_an_operator(settings: Settings) -> None:
    acme = state("acme", packs=("valid_minimal", "valid_action"))
    operator = frozenset({"role:platform_admin", "role:access_admin"})
    suppress = change(suppress=[("role:platform_admin", "platform.tenants.manage")])
    # The last binding of `platform.tenants.manage`, whoever holds it.
    assert reasons(check(settings, suppress, tenant=acme, holders=NOBODY)) == ["last_operator"]
    assert reasons(check(settings, suppress, tenant=acme, holders=Holders((operator,), True))) == [
        "last_operator"
    ]
    # With a second binding: refused when it takes the operators from one to none, allowed when nobody held
    # it before, and allowed while someone still holds the other.
    current = [*SEEDED, Binding("group:/ops", "platform.tenants.manage", "tenant_admin")]
    assert reasons(
        check(settings, suppress, tenant=acme, current=current, holders=Holders((operator,), True))
    ) == ["last_operator"]
    assert check(settings, suppress, tenant=acme, current=current, holders=NOBODY) == []
    both = Holders((operator, frozenset({"group:/ops", "role:access_admin"})), True)
    assert check(settings, suppress, tenant=acme, current=current, holders=both) == []
    # Outside the operator tenant the permission grants nothing and the rule does not apply.
    assert check(settings, suppress, holders=Holders((GRACE,), True)) == []


def test_an_operator_wildcard_is_no_administrator_outside_the_operator_tenant(settings: Settings) -> None:
    # `platform.*` would grant `platform.access.admin` — in the operator tenant. In globex it grants nothing.
    current = [b for b in SEEDED if b.permission != "platform.access.admin"]
    current += [Binding("role:access_admin", "platform.*", "platform")]
    proposed = change(add=[("role:hr_staff", "platform.insights.read")])
    assert reasons(check(settings, proposed, current=current)) == ["last_admin"]
    acme = state("acme", packs=("valid_minimal", "valid_action"))
    assert check(settings, proposed, tenant=acme, current=current) == []


def test_a_pack_default_counts_only_while_its_pack_is_enabled(settings: Settings) -> None:
    current = [b for b in SEEDED if b.permission != "platform.access.admin"]
    current += [Binding("role:access_admin", "platform.access.admin", "pack", "valid_action")]
    proposed = change(add=[("role:hr_staff", "platform.insights.read")])
    assert reasons(check(settings, proposed, current=current)) == ["last_admin"]
    assert admin_principals(current, state(packs=("valid_minimal", "valid_action")), settings) == {
        "role:access_admin"
    }


# --- what is held, and the change as a whole ---------------------------------------------------------------


def test_remove_and_suppress_are_never_sensitive() -> None:
    cat = CATALOGUE
    closing = change(
        remove=[("role:hr_staff", "platform.audit.read")],
        suppress=[("role:access_admin", "platform.access.admin"), ("role:auditor", "platform.audit.read")],
    )
    assert not is_held(closing, cat, "globex")  # type: ignore[arg-type]
    assert is_held(change(add=[("role:hr_staff", "platform.audit.read")]), cat, "globex")  # type: ignore[arg-type]
    assert is_held(change(restore=[("role:auditor", "platform.audit.read")]), cat, "globex")  # type: ignore[arg-type]
    assert not is_held(change(add=[("role:hr_staff", "weather.read")]), cat, "globex")  # type: ignore[arg-type]
    # One sensitive grant holds the whole change.
    mixed = change(add=[("role:hr_staff", "weather.read"), ("role:hr_staff", "platform.audit.read")])
    assert is_held(mixed, cat, "globex")  # type: ignore[arg-type]


def test_platform_row_can_be_suppressed_not_removed(settings: Settings) -> None:
    current = [*SEEDED, Binding("group:/it/admins", "platform.access.admin", "tenant_admin")]
    holders = Holders((GRACE, frozenset({"group:/it/admins"})), anyone_on_record=True)
    removal = change(remove=[("role:auditor", "platform.audit.read")])
    assert reasons(check(settings, removal, current=current, holders=holders)) == ["row"]
    suppression = change(suppress=[("role:auditor", "platform.audit.read")])
    assert check(settings, suppression, current=current, holders=holders) == []
    # A pack's default likewise.
    assert reasons(check(settings, change(remove=[("role:employee", "weather.read")]))) == ["row"]
    assert check(settings, change(suppress=[("role:employee", "weather.read")])) == []
    after = after_change(current, suppression)
    assert Binding("role:auditor", "platform.audit.read", "platform", None, "suppressed") in after


def test_whole_change_refused_on_one_problem(settings: Settings) -> None:
    good, bad = ("role:hr_staff", "platform.insights.read"), ("role:hr_staff", "platform.*")
    problems = check(settings, change(add=[good, bad]))
    assert [(p.reason, p.entry) for p in problems] == [
        ("not_grantable", {"list": "add", "principal": "role:hr_staff", "permission": "platform.*"})
    ]
    error = refusal(problems)
    assert isinstance(error, PlatformError) and error.code == "request.invalid"
    assert error.details["reason"] == "not_grantable"
    # Problems of several rules come in the order of the rules, and the first decides the answer.
    many = check(
        settings,
        change(version=1, add=[("user:x", "weather.read"), ("role:employee", "platform.audit.read")]),
    )
    assert reasons(many) == ["stale", "principal", "broad_principal"]
    assert refusal(many).code == "conflict.state" and refusal(many).details["reason"] == "stale"


def test_a_change_names_something_and_each_pair_once() -> None:
    with pytest.raises(ValueError, match="at least one"):
        BindingChange(base_version=1)
    with pytest.raises(ValueError, match="only once"):
        BindingChange(
            base_version=1,
            add=[ref("role:a", "weather.read")],
            remove=[ref("role:a", "weather.read")],
        )
    for bad in ("Weather.read", "weather", "weather..read", "weather.read.", "*", ".*", "a.b.c.d.e.f"):
        with pytest.raises(ValueError):
            ref("role:a", bad)
    for good in ("weather.read", "collections.*", "a.b.c.d.e", "a.b.c.d.*"):
        assert ref("role:a", good).permission == good


def test_summary_marks_each_entry_and_leaves_out_the_requesters_words() -> None:
    proposed = BindingChange(
        base_version=3,
        add=[ref("role:hr_staff", "platform.audit.read"), ref("role:hr_staff", "weather.read")],
        comment="trust me, this is routine",
    )
    summary = summarise(proposed, CATALOGUE, "globex")  # type: ignore[arg-type]
    assert summary["add"] == [
        {"principal": "role:hr_staff", "permission": "platform.audit.read", "sensitive": True},
        {"principal": "role:hr_staff", "permission": "weather.read", "sensitive": False},
    ]
    assert "trust me" not in str(summary)
