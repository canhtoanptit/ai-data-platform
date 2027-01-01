"""`TenantResolver` (04 §3.2, §3.8; scenario S02): exactly one organization for a person, the registration for
a machine; then the tenant must exist, be active, and be one this cell can hold."""

from typing import Any

import pytest
from structlog.testing import capture_logs

from aep.auth.service_clients import ServiceClient, ServiceClientRegistry
from aep.auth.tenant import TenantResolver, organization_aliases
from aep.auth.tenant_settings import TenantSettingsCache
from aep.auth.verifier import VerifiedClaims, claims_from_payload
from aep.common.errors import PlatformError
from aep.storage.repositories.tenants import TenantStatus
from tests.support.determinism import FixedClock
from tests.support.fakes import FakeServiceClientLoader, FakeTenantReader, tenant_row
from tests.support.tokens import TokenFactory

pytestmark = pytest.mark.unit

ALLOWED = ("aep-portal", "aep-console", "aep-dev-cli")


def _resolver(
    *,
    tenants: tuple[Any, ...] = (),
    clients: tuple[ServiceClient, ...] = (),
    cell_region: str = "any",
) -> tuple[TenantResolver, FakeTenantReader]:
    clock = FixedClock()
    reader = FakeTenantReader(*(tenants or (tenant_row("acme"), tenant_row("globex"))))
    registry = ServiceClientRegistry(
        FakeServiceClientLoader(*clients), clock, allowed_clients=ALLOWED, cache_seconds=30
    )
    resolver = TenantResolver(
        TenantSettingsCache(reader, clock), registry, tenant_claim="organization", cell_region=cell_region
    )
    return resolver, reader


def _person(user: str = "alice", org: Any = None, **overrides: Any) -> VerifiedClaims:
    return claims_from_payload(TokenFactory().claims(user, org, **overrides))


def _machine(**overrides: Any) -> VerifiedClaims:
    return claims_from_payload(TokenFactory().service_claims(**overrides))


async def _refused(resolver: TenantResolver, claims: VerifiedClaims, kind: Any = "user") -> str:
    with pytest.raises(PlatformError) as refused:
        await resolver.resolve(claims, kind)
    return refused.value.code


KB_SYNC = ServiceClient(client_id="kb-sync-acme", tenant_id="acme", status="active")


async def test_object_claim() -> None:
    resolver, _ = _resolver()
    assert await resolver.resolve(_person("alice"), "user") == "acme"
    assert await resolver.resolve(_person("dave"), "user") == "globex"


async def test_array_claim() -> None:
    resolver, _ = _resolver()
    assert await resolver.resolve(_person(organization=["acme"]), "user") == "acme"
    assert await _refused(resolver, _person(organization=["acme", "globex"])) == "auth.tenant_unresolved"
    assert await _refused(resolver, _person(organization=["acme", 1])) == "auth.tenant_unresolved"
    assert await _refused(resolver, _person(organization=["acme", "acme"])) == "auth.tenant_unresolved"


async def test_string_claim() -> None:
    resolver, _ = _resolver()
    assert await resolver.resolve(_person(organization="globex"), "user") == "globex"


async def test_no_organization() -> None:
    resolver, reader = _resolver()
    for value in (None, {}, [], "", 7, True):  # None: the claim is left out
        assert await _refused(resolver, _person(organization=value)) == "auth.tenant_unresolved"
    assert reader.reads == []  # refused before the database was asked


async def test_two_organizations() -> None:
    resolver, reader = _resolver()
    # A member of two organizations who names both is refused — never given the union of the two.
    assert await _refused(resolver, _person("heidi", ["acme", "globex"])) == "auth.tenant_unresolved"
    assert reader.reads == []


async def test_platform_alias_rejected() -> None:
    resolver, reader = _resolver(tenants=(tenant_row("acme"),))
    reader.rows["_platform"] = tenant_row("acme").model_copy(update={"tenant_id": "_platform"})
    assert await _refused(resolver, _person(organization={"_platform": {}})) == "auth.tenant_unresolved"
    assert await _refused(resolver, _person(organization="_platform")) == "auth.tenant_unresolved"
    assert reader.reads == []


async def test_invalid_alias_pattern() -> None:
    resolver, reader = _resolver()
    for alias in ("ACME", "a", "-acme", "acme corp", "acme'--", "x" * 64, "ac/me"):
        assert await _refused(resolver, _person(organization={alias: {}})) == "auth.tenant_unresolved"
    assert reader.reads == []


async def test_unknown_tenant() -> None:
    resolver, reader = _resolver()
    assert await _refused(resolver, _person(organization={"initech": {}})) == "auth.tenant_unresolved"
    assert reader.reads == ["initech"]


async def test_suspended_tenant() -> None:
    resolver, _ = _resolver(tenants=(tenant_row("acme", status="suspended"),))
    assert await _refused(resolver, _person("alice")) == "auth.tenant_suspended"


@pytest.mark.parametrize("status", ["provisioning", "offboarding", "purged"])
async def test_provisioning_offboarding_and_purged_serve_nobody(status: TenantStatus) -> None:
    resolver, _ = _resolver(tenants=(tenant_row("acme", status=status),), clients=(KB_SYNC,))
    assert await _refused(resolver, _person("alice")) == "auth.tenant_suspended"
    assert await _refused(resolver, _machine(), "service") == "auth.tenant_suspended"


async def test_residency_the_cell_cannot_hold() -> None:
    resolver, _ = _resolver(tenants=(tenant_row("acme", data_residency="eu"),), cell_region="us")
    with capture_logs() as logs:
        assert await _refused(resolver, _person("alice")) == "auth.tenant_unresolved"
    assert [log["log_level"] for log in logs if log["event"] == "auth.tenant_outside_cell"] == ["error"]
    # `any` is held anywhere; the cell's own region is held; a cell of region `any` holds only `any`.
    held, _ = _resolver(tenants=(tenant_row("acme", data_residency="us"),), cell_region="us")
    assert await held.resolve(_person("alice"), "user") == "acme"
    anywhere, _ = _resolver(tenants=(tenant_row("acme", data_residency="any"),), cell_region="eu")
    assert await anywhere.resolve(_person("alice"), "user") == "acme"
    dev, _ = _resolver(tenants=(tenant_row("acme", data_residency="eu"),), cell_region="any")
    assert await _refused(dev, _person("alice")) == "auth.tenant_unresolved"


async def test_service_tenant_comes_from_registry() -> None:
    resolver, _ = _resolver(clients=(KB_SYNC,))
    assert await resolver.resolve(_machine(), "service") == "acme"
    # A registration to another tenant is what counts, whatever the client is called.
    moved = ServiceClient(client_id="kb-sync-acme", tenant_id="globex", status="active")
    elsewhere, _ = _resolver(clients=(moved,))
    assert await elsewhere.resolve(_machine(), "service") == "globex"
    unregistered, _ = _resolver()
    assert await _refused(unregistered, _machine(), "service") == "auth.tenant_unresolved"
    assert await _refused(resolver, _machine(azp=None), "service") == "auth.tenant_unresolved"


async def test_service_organization_claim_must_match_registry() -> None:
    resolver, _ = _resolver(clients=(KB_SYNC,))
    assert await resolver.resolve(_machine(organization={"acme": {}}), "service") == "acme"
    assert await resolver.resolve(_machine(organization="acme"), "service") == "acme"
    for claim in ({"globex": {}}, {"acme": {}, "globex": {}}, ["globex"], {}, [], "", 5):
        assert await _refused(resolver, _machine(organization=claim), "service") == "auth.tenant_unresolved"


def test_organization_aliases() -> None:
    assert organization_aliases({"acme": {}, "globex": {}}) == ["acme", "globex"]
    assert organization_aliases(["acme"]) == ["acme"]
    assert organization_aliases(["acme", None]) == []
    assert organization_aliases("acme") == ["acme"]
    assert organization_aliases(None) == [] and organization_aliases(3) == []
