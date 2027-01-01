"""Permission scopes and what makes a permission sensitive (02 §21.1, §21.2), with no database.

`is_sensitive` has five clauses and each has a case on the edge of its definition: the one that holds, and the
nearest thing to it that does not.
"""

import re
from collections.abc import Sequence
from pathlib import Path

import pytest

from aep.common.ports import CapabilityRef, DefaultBinding
from aep.common.settings import Settings
from aep.policies.scopes import (
    MACHINE_PERMISSIONS,
    OPERATOR_PERMISSIONS,
    PLATFORM_PERMISSIONS,
    ActiveBinding,
    effective_permissions,
    has_permission,
    is_operator,
    is_operator_permission,
    is_sensitive,
    is_wildcard,
    newly_sensitive,
    sensitive_defaults,
    sensitive_reason,
)
from tests.support.packs import pack_builder
from tests.support.registry import registry_with

pytestmark = pytest.mark.unit

CONTRACTS = Path(__file__).resolve().parents[3] / "docs" / "platform" / "02-contracts.md"


class Catalogue:
    """A `PermissionCatalogue` of dicts: what each clause reads, and nothing else."""

    def __init__(
        self,
        *,
        sensitive: Sequence[str] = (),
        capabilities: Sequence[tuple[str, CapabilityRef]] = (),
        bindings: Sequence[DefaultBinding] = (),
    ) -> None:
        self.sensitive = frozenset(sensitive)
        self.capabilities = list(capabilities)
        self.bindings = list(bindings)

    def declared_permissions(self, tenant_id: str) -> frozenset[str]:
        return self.sensitive

    def declared_sensitive(self, tenant_id: str) -> frozenset[str]:
        return self.sensitive

    def capabilities_for(self, tenant_id: str, permission: str) -> Sequence[CapabilityRef]:
        return [ref for p, ref in self.capabilities if p == permission]

    def shared_credential_tools(self, tenant_id: str) -> Sequence[object]:
        return []

    def domains(self, tenant_id: str) -> frozenset[str]:
        return frozenset()

    def default_bindings(self, pack_id: str) -> Sequence[DefaultBinding]:
        return self.bindings

    def pack_declared_sensitive(self, pack_id: str) -> frozenset[str]:
        return self.sensitive

    def pack_capabilities_for(self, pack_id: str, permission: str) -> Sequence[CapabilityRef]:
        return self.capabilities_for("", permission)

    def active_release_id(self, pack_id: str) -> str | None:
        return "rel_x"


def cap(tier: str = "R0", classification: str = "internal") -> CapabilityRef:
    return CapabilityRef("pack.cap.read", tier, classification)


# --- the table of 02 §21.1 -------------------------------------------------------------------------


def _documented_table() -> dict[str, tuple[str, bool]]:
    text = CONTRACTS.read_text(encoding="utf-8")
    start = text.index("### 21.1 Scopes of permission")
    section = text[start : text.index("```python", start)]
    found: dict[str, tuple[str, bool]] = {}
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 3 and cells[1] in ("operator", "tenant") and cells[2] in ("yes", "no"):
            for permission in re.findall(r"`([^`]+)`", cells[0]):
                # `platform.registry.read` · `.submit` · `.review` · `.activate` is four permissions in a row
                found[permission] = (cells[1], cells[2] == "yes")
    return found


def test_platform_permissions_are_the_table_of_the_document() -> None:
    documented = _documented_table()
    # The first row writes the last three registry permissions as suffixes (`.submit`, `.review`, `.activate`)
    for suffix in ("submit", "review", "activate"):
        documented[f"platform.registry.{suffix}"] = documented.pop(f".{suffix}")
    expected = {p: (s.plane, s.sensitive) for p, s in PLATFORM_PERMISSIONS.items()}
    assert documented == expected


def test_operator_permissions_are_the_operator_rows_and_machines_are_the_five_of_the_document() -> None:
    assert OPERATOR_PERMISSIONS == {
        "platform.registry.read",
        "platform.registry.submit",
        "platform.registry.review",
        "platform.registry.activate",
        "platform.killswitch",
        "platform.tenants.manage",
    }
    assert MACHINE_PERMISSIONS == {
        "platform.registry.submit",
        "platform.registry.read",
        "platform.knowledge.ingest",
        "platform.audit.read",
        "platform.subjects.lock",
    }
    assert MACHINE_PERMISSIONS <= set(PLATFORM_PERMISSIONS)


def test_insights_read_is_the_one_platform_permission_that_is_not_sensitive() -> None:
    assert [p for p, s in PLATFORM_PERMISSIONS.items() if not s.sensitive] == ["platform.insights.read"]


# --- operator permissions and wildcards ------------------------------------------------------------


@pytest.mark.parametrize(
    ("permission", "expected"),
    [
        ("platform.registry.submit", True),
        ("platform.killswitch", True),
        ("platform.tenants.manage", True),
        # a wildcard that could match one
        ("platform.*", True),
        ("platform.registry.*", True),
        # a wildcard that cannot: no operator permission starts `platform.tenant.` (`tenants` is another word)
        ("platform.tenant.*", False),
        ("platform.access.*", False),
        ("platform.registry.rev*", False),  # not a wildcard: the star is not after a dot
        ("platform.registry.", False),
        ("platform.registry", False),
        ("*", False),  # no prefix: not a wildcard at all, and no permission has that name
        (".*", False),
        ("platform.tenant.admin", False),
        ("platform.insights.read", False),
        ("collections.*", False),
        ("platformx.*", False),
    ],
)
def test_is_operator_permission(permission: str, expected: bool) -> None:
    assert is_operator_permission(permission) is expected


def test_wildcard_that_could_match_an_operator_permission_is_operator() -> None:
    for wildcard in ("platform.*", "platform.registry.*"):
        assert is_wildcard(wildcard) and is_operator_permission(wildcard)


@pytest.mark.parametrize(
    ("held", "wanted", "expected"),
    [
        (["collections.*"], "collections.metrics.read", True),
        (["collections.*"], "collections.a.b.c", True),
        (["collections.*"], "collections", False),  # the dot belongs to the prefix
        (["collections.*"], "collectionsx.read", False),
        (["collections.metrics.*"], "collections.pii.read", False),
        (["collections.metrics.read"], "collections.metrics.read", True),
        (["collections.metrics.read"], "collections.metrics.read_all", False),
        (["*"], "anything.at.all", False),  # a bare star grants nothing
        ([".*"], "x.y", False),
        ([], "collections.metrics.read", False),
        (["a.b", "collections.*"], "collections.x", True),
    ],
)
def test_has_permission(held: list[str], wanted: str, expected: bool) -> None:
    assert has_permission(held, wanted) is expected


def test_operator_permissions_survive_only_in_the_operator_tenant(settings: Settings) -> None:
    held = [
        "platform.killswitch",
        "platform.registry.*",
        "platform.*",
        "platform.tenant.admin",
        "weather.read",
    ]
    assert effective_permissions(held, "acme", settings) == frozenset(
        held
    )  # the operator tenant of dev and test
    assert effective_permissions(held, "globex", settings) == {"platform.tenant.admin", "weather.read"}
    assert is_operator("acme", settings) and not is_operator("globex", settings)
    other = settings.model_copy(update={"operator_tenant": "operations"})
    assert not is_operator("acme", other) and is_operator("operations", other)
    assert effective_permissions(held, "acme", other) == {"platform.tenant.admin", "weather.read"}


# --- is_sensitive: one case per clause, and the edge of each ---------------------------------------


def sensitive(permission: str, catalogue: Catalogue | None = None) -> bool:
    return is_sensitive(permission, catalogue or Catalogue(), "acme")


def test_is_sensitive_platform_permission() -> None:
    assert sensitive("platform.audit.read") and sensitive("platform.killswitch")
    assert sensitive("platform.approvals.decide")
    # In the table, and the table says no.
    assert not sensitive("platform.insights.read")
    # Not in the table: an invented platform permission is not sensitive by that clause.
    assert not sensitive("platform.not_a_permission")
    assert sensitive_reason("platform.audit.read", Catalogue(), "acme") == "platform"


def test_is_sensitive_clearance() -> None:
    assert sensitive("data.clearance.restricted")
    assert not sensitive("data.clearance.internal")  # the table lists the restricted one only
    assert not sensitive("data.clearance")


def test_is_sensitive_wildcard() -> None:
    assert sensitive("collections.*") and sensitive("platform.*") and sensitive("a.b.*")
    assert sensitive_reason("collections.*", Catalogue(), "acme") == "wildcard"
    assert not sensitive("collections.metrics.read")
    assert not sensitive("collections.metrics.rea*")  # not after a dot: not a wildcard
    assert not sensitive("*")  # no prefix; it is no wildcard, and the grammar has no such permission


def test_is_sensitive_declared_flag() -> None:
    catalogue = Catalogue(sensitive=["collections.pii.read"])
    assert sensitive("collections.pii.read", catalogue)
    assert sensitive_reason("collections.pii.read", catalogue, "acme") == "declared"
    assert not sensitive("collections.pii.read_all", catalogue)  # another permission
    assert not sensitive("collections.pii.read")  # a pack that did not flag it, and no capability makes it so


def test_is_sensitive_tier_r3_capability() -> None:
    gated = Catalogue(capabilities=[("collections.promises.write", cap("R3"))])
    assert sensitive("collections.promises.write", gated)
    assert sensitive_reason("collections.promises.write", gated, "acme") == "tier_r3"
    # The permission another capability gates is the one that counts.
    assert not sensitive("collections.case.read", gated)
    # R2 is the tier below, and R4 — "always denied" — is not R3: the clause is written for R3 and no other
    # tier, and nothing is added to it.
    assert not sensitive(
        "collections.promises.write", Catalogue(capabilities=[("collections.promises.write", cap("R2"))])
    )
    assert not sensitive(
        "collections.promises.write", Catalogue(capabilities=[("collections.promises.write", cap("R4"))])
    )
    # One R3 among several gated capabilities is enough.
    several = Catalogue(
        capabilities=[("x.y", cap("R0")), ("x.y", cap("R1")), ("x.y", cap("R3")), ("x.y", cap("R2"))]
    )
    assert sensitive("x.y", several)


def test_is_sensitive_restricted_classification() -> None:
    restricted = Catalogue(capabilities=[("hr.record.read", cap("R0", "restricted"))])
    assert sensitive("hr.record.read", restricted)
    assert sensitive_reason("hr.record.read", restricted, "acme") == "restricted"
    # `confidential` is the level below it.
    assert not sensitive(
        "hr.record.read", Catalogue(capabilities=[("hr.record.read", cap("R1", "confidential"))])
    )


def test_is_sensitive_plain_permission() -> None:
    plain = Catalogue(capabilities=[("weather.read", cap("R0", "public"))])
    assert not sensitive("weather.read", plain)
    assert sensitive_reason("weather.read", plain, "acme") is None
    assert not sensitive("weather.read")


def test_is_sensitive_over_a_real_snapshot_counts_only_active_capabilities_of_enabled_packs() -> None:
    enabled = registry_with("valid_action", enabled={"acme": ["valid_action"]})
    assert is_sensitive("collections.promises.write", enabled.catalogue, "acme")
    assert is_sensitive("collections.quality.review", enabled.catalogue, "acme")  # declared in the pack
    # Another tenant has not enabled the pack: for it the permission is a plain string.
    assert not is_sensitive("collections.promises.write", enabled.catalogue, "globex")
    assert not is_sensitive("collections.quality.review", enabled.catalogue, "globex")
    # A deprecated capability gates nothing new.
    deprecated = registry_with("valid_action", enabled={"acme": ["valid_action"]}, status="deprecated")
    assert not is_sensitive("collections.promises.write", deprecated.catalogue, "acme")


# --- sensitive_defaults: the same clauses over one pack's own release ------------------------------


def test_sensitive_defaults_includes_a_default_that_gates_an_r3_capability_of_the_same_pack() -> None:
    snapshot = registry_with("valid_action")  # no tenant has enabled it
    held = sensitive_defaults("valid_action", snapshot.catalogue)
    assert held == [DefaultBinding("role:collections_team_lead", "collections.promises.write")]
    # While `is_sensitive` for a tenant that has not enabled it cannot see that.
    assert not is_sensitive("collections.promises.write", snapshot.catalogue, "acme")


def test_sensitive_defaults_includes_a_default_that_carries_the_flag(tmp_path: Path) -> None:
    builder = pack_builder(tmp_path, "valid_semantic")
    builder.mutate(
        "pack.yaml",
        lambda doc: doc["spec"]["roleBindings"].append(
            {"principal": "role:collections_lead", "permissions": ["collections.pii.read_all"]}
        ),
    )
    snapshot = registry_with(builder.root)
    assert sensitive_defaults("valid_semantic", snapshot.catalogue) == [
        DefaultBinding("role:collections_lead", "collections.pii.read_all")
    ]


def test_sensitive_defaults_is_empty_for_plain_packs_and_for_an_unknown_pack() -> None:
    snapshot = registry_with("valid_minimal", "valid_knowledge")
    assert sensitive_defaults("valid_minimal", snapshot.catalogue) == []
    assert sensitive_defaults("valid_knowledge", snapshot.catalogue) == []
    assert sensitive_defaults("no_such_pack", snapshot.catalogue) == []


def test_sensitive_defaults_keeps_each_binding_that_is_sensitive_and_only_those() -> None:
    catalogue = Catalogue(
        sensitive=["a.flagged"],
        capabilities=[("a.r3", cap("R3")), ("a.restricted", cap("R0", "restricted")), ("a.plain", cap("R1"))],
        bindings=[
            DefaultBinding("role:x", "a.flagged"),
            DefaultBinding("role:y", "a.r3"),
            DefaultBinding("role:y", "a.restricted"),
            DefaultBinding("role:z", "a.plain"),
            DefaultBinding("role:z", "a.*"),
            DefaultBinding("role:z", "platform.audit.read"),
            DefaultBinding("role:z", "platform.insights.read"),
        ],
    )
    assert [(b.principal, b.permission) for b in sensitive_defaults("p", catalogue)] == [
        ("role:x", "a.flagged"),
        ("role:y", "a.r3"),
        ("role:y", "a.restricted"),
        ("role:z", "a.*"),
        ("role:z", "platform.audit.read"),
    ]


# --- newly_sensitive -------------------------------------------------------------------------------


def test_newly_sensitive_is_what_was_plain_before_and_is_sensitive_after() -> None:
    before = Catalogue(
        capabilities=[("a.write", cap("R2")), ("a.read", cap("R0")), ("a.hr", cap("R0", "internal"))]
    )
    after = Catalogue(
        capabilities=[("a.write", cap("R3")), ("a.read", cap("R0")), ("a.hr", cap("R0", "restricted"))]
    )
    bindings = [
        ActiveBinding("role:employee", "a.write", "pack", "p"),
        ActiveBinding("role:employee", "a.read", "pack", "p"),
        ActiveBinding("group:/hr", "a.hr", "tenant_admin"),
        ActiveBinding("role:admin", "platform.audit.read", "platform"),  # sensitive before and after
    ]
    found = newly_sensitive("acme", bindings, before, after)
    assert [(b.principal, b.permission) for b in found] == [
        ("role:employee", "a.write"),
        ("group:/hr", "a.hr"),
    ]


def test_newly_sensitive_ignores_what_was_already_sensitive_and_what_stays_plain() -> None:
    same = Catalogue(capabilities=[("a.write", cap("R3"))])
    assert newly_sensitive("acme", [ActiveBinding("role:x", "a.write", "pack", "p")], same, same) == []
    plain = Catalogue()
    assert newly_sensitive("acme", [ActiveBinding("role:x", "a.read", "pack", "p")], plain, plain) == []
    # A permission that stops being sensitive is not "newly sensitive".
    assert newly_sensitive("acme", [ActiveBinding("role:x", "a.write", "pack", "p")], same, plain) == []
    assert newly_sensitive("acme", [], plain, same) == []
