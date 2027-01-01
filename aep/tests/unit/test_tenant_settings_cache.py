"""`TenantSettingsCache` (02 §3.3, §21.3): one read per tenant per 60 seconds, by the injected clock."""

import pytest
from structlog.testing import capture_logs

from aep.auth.tenant_settings import TenantSettingsCache
from aep.common.errors import PlatformError
from aep.common.types import TenantSettings
from tests.support.determinism import FixedClock
from tests.support.fakes import FakeTenantReader, tenant_row

pytestmark = pytest.mark.unit


def _cache(*rows: object) -> tuple[TenantSettingsCache, FakeTenantReader, FixedClock]:
    clock = FixedClock()
    reader = FakeTenantReader(*(rows or (tenant_row("acme"), tenant_row("globex"))))  # type: ignore[arg-type]
    return TenantSettingsCache(reader, clock), reader, clock


async def test_second_get_within_60_seconds_does_not_read() -> None:
    cache, reader, clock = _cache()
    await cache.get("acme")
    clock.advance(seconds=59.9)
    await cache.get("acme")
    await cache.get_tenant("acme")
    assert reader.reads == ["acme"]


async def test_get_after_60_seconds_reads_again() -> None:
    cache, reader, clock = _cache(tenant_row("acme", settings={"planning": {"enabled": True}}))
    assert (await cache.get("acme")).planning.enabled is True
    reader.rows["acme"] = tenant_row("acme", settings={"planning": {"enabled": False}})
    clock.advance(seconds=60)
    assert (await cache.get("acme")).planning.enabled is False
    assert reader.reads == ["acme", "acme"]


async def test_invalidate_drops_one_tenant_only() -> None:
    cache, reader, _ = _cache()
    await cache.get("acme")
    await cache.get("globex")
    cache.invalidate("acme")
    await cache.get("acme")
    await cache.get("globex")
    assert reader.reads == ["acme", "globex", "acme"]


async def test_get_returns_defaults_for_a_tenant_with_empty_settings() -> None:
    cache, _, _ = _cache(tenant_row("acme", settings={}))
    assert await cache.get("acme") == TenantSettings()


# --- further ----------------------------------------------------------------------------------------------


async def test_an_absent_tenant_is_remembered_and_refused() -> None:
    cache, reader, clock = _cache()
    assert await cache.get_tenant("initech") is None
    assert await cache.get_tenant("initech") is None
    assert reader.reads == ["initech"]
    with pytest.raises(PlatformError) as refused:
        await cache.get("initech")
    assert refused.value.code == "auth.tenant_unresolved"
    reader.rows["initech"] = tenant_row("initech", status="provisioning")
    clock.advance(seconds=60)
    tenant = await cache.get_tenant("initech")
    assert tenant is not None and tenant.status == "provisioning"


async def test_settings_that_do_not_validate_are_not_served_or_cached() -> None:
    bad = tenant_row(
        "acme", settings={"quality": {"review_target_per_week": 9999}, "webhook_secret": "s3cret"}
    )
    cache, reader, _ = _cache(bad)
    with capture_logs() as logs:
        with pytest.raises(PlatformError) as refused:
            await cache.get("acme")
    assert refused.value.code == "internal.error"
    line = next(log for log in logs if log["event"] == "tenant.settings_invalid")
    assert line["fields"] == ["quality.review_target_per_week", "webhook_secret"]
    assert "s3cret" not in str(logs) and "9999" not in str(logs)
    with pytest.raises(PlatformError):
        await cache.get("acme")
    assert reader.reads == ["acme", "acme"]


async def test_cached_tenant_carries_what_the_resolver_and_me_need() -> None:
    cache, _, _ = _cache(tenant_row("acme", data_residency="eu", display_name="Acme Finance"))
    tenant = await cache.get_tenant("acme")
    assert tenant is not None
    assert (tenant.status, tenant.data_residency, tenant.display_name) == ("active", "eu", "Acme Finance")


async def test_many_tenants_stay_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    from aep.auth import tenant_settings

    monkeypatch.setattr(tenant_settings, "MAX_CACHED_TENANTS", 2)
    cache, reader, _ = _cache(tenant_row("aa"), tenant_row("bb"), tenant_row("cc"))
    for tenant_id in ("aa", "bb", "cc", "aa"):
        await cache.get(tenant_id)
    assert reader.reads == ["aa", "bb", "cc", "aa"]  # the oldest entry was dropped
