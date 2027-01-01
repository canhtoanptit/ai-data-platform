"""`TenantRepository` against `aep_test` (WP-0.3). Writes go through the control session, as they must."""

from datetime import UTC, datetime, timedelta

import pytest

from aep.common.errors import PlatformError
from aep.storage.engine import Engines
from aep.storage.repositories.tenants import TenantRepository
from aep.storage.session import control_session, tenant_session
from tests.support.determinism import FixedClock

pytestmark = pytest.mark.integration


async def test_create_get_and_list(engines: Engines) -> None:
    clock = FixedClock()
    repo = TenantRepository(clock)
    async with control_session(engines, "new-tenant") as conn:  # a tenant is created in its own session
        created = await repo.create(conn, "new-tenant", "New tenant", data_residency="eu")
        assert created.status == "provisioning"  # a half-made tenant serves nobody
        assert created.created_at == clock.now() and created.settings == {} and created.system is False
        assert await repo.get(conn, "new-tenant") == created
        assert await repo.get(conn, "nobody") is None
        listed = [t.tenant_id for t in await repo.list(conn)]
        assert listed == ["acme", "globex", "new-tenant"]
        everything = [t.tenant_id for t in await repo.list(conn, include_system=True)]
        # Ordered by the database's collation, which places `_platform` by its letters.
        assert set(everything) == {"_platform", "acme", "globex", "new-tenant"} and len(everything) == 4
        assert await repo.exists_in_any_status(conn, "new-tenant")
        assert not await repo.exists_in_any_status(conn, "nobody")


async def test_create_refuses_a_used_or_malformed_id(engines: Engines) -> None:
    repo = TenantRepository(FixedClock())
    for tenant_id, code in (
        ("acme", "conflict.state"),
        ("_platform", "request.invalid"),
        ("Bad Id", "request.invalid"),
    ):
        with pytest.raises(PlatformError) as refused:
            async with control_session(engines, tenant_id if tenant_id != "Bad Id" else None) as conn:
                await repo.create(conn, tenant_id, "X")
        assert refused.value.code == code


async def test_create_system(engines: Engines) -> None:
    repo = TenantRepository(FixedClock())
    async with control_session(engines, "aep-canary-a") as conn:
        canary = await repo.create_system(conn, "aep-canary-a", "Canary A")
    assert canary.system and canary.status == "active"
    assert canary.settings == {"budget": {"daily_cost_usd": 0.0, "monthly_cost_usd": 0.0}}
    async with control_session(engines) as conn:
        assert "aep-canary-a" not in [t.tenant_id for t in await repo.list(conn)]


async def test_update_settings_checks_the_version(engines: Engines) -> None:
    clock = FixedClock()
    repo = TenantRepository(clock)
    async with control_session(engines, "new-tenant") as conn:
        await repo.create(conn, "new-tenant", "New tenant")
    clock.advance(minutes=5)
    async with control_session(engines, "new-tenant") as conn:
        updated = await repo.update_settings(conn, "new-tenant", {"default_locale": "en"}, expected_version=1)
    assert updated.settings_version == 2 and updated.settings == {"default_locale": "en"}
    assert updated.updated_at == clock.now()
    for tenant_id, code in (("new-tenant", "conflict.state"), ("nobody", "resource.not_found")):
        with pytest.raises(PlatformError) as refused:
            async with control_session(engines, tenant_id) as conn:
                await repo.update_settings(conn, tenant_id, {}, expected_version=1)
        assert refused.value.code == code


async def test_set_status(engines: Engines) -> None:
    clock = FixedClock()
    repo = TenantRepository(clock)
    due = datetime(2027, 1, 30, tzinfo=UTC)
    async with control_session(engines, "new-tenant") as conn:
        await repo.create(conn, "new-tenant", "New tenant", status="active")
        clock.advance(days=1)
        offboarding = await repo.set_status(
            conn,
            "new-tenant",
            "offboarding",
            reason="contract ended",
            changed_by="sub:operator-1",
            purge_after=due,
        )
    assert offboarding.status == "offboarding" and offboarding.purge_after == due
    assert offboarding.status_changed_by == "sub:operator-1" and offboarding.status_reason == "contract ended"
    assert offboarding.status_changed_at == clock.now() == offboarding.created_at + timedelta(days=1)
    with pytest.raises(PlatformError) as refused:
        async with control_session(engines, "nobody") as conn:
            await repo.set_status(conn, "nobody", "active", reason="x", changed_by="sub:operator-1")
    assert refused.value.code == "resource.not_found"


async def test_request_path_reads_only_its_own_tenant_row(engines: Engines) -> None:
    repo = TenantRepository(FixedClock())
    async with tenant_session(engines, "acme") as conn:
        acme = await repo.get(conn, "acme")
        assert acme is not None and acme.status == "active"
        assert await repo.get(conn, "globex") is None  # row security, not the WHERE clause
        assert [t.tenant_id for t in await repo.list(conn, include_system=True)] == ["acme"]


async def test_the_control_role_writes_only_the_tenant_its_session_names(engines: Engines) -> None:
    """03 §2.1, §3 (D10): with `app.tenant_id = 'globex'` the control role neither updates acme's row nor
    creates another tenant's; without a tenant it writes no tenant row at all. It still reads them all."""
    from sqlalchemy import text

    async with control_session(engines, "globex") as conn:
        moved = await conn.execute(
            text("update control.tenants set display_name = 'x' where tenant_id = 'acme'")
        )
        assert moved.rowcount == 0
        everyone = await conn.execute(text("select count(*) from control.tenants"))
        assert everyone.scalar_one() >= 3  # _platform, acme, globex
    with pytest.raises(Exception, match="row-level security"):
        async with control_session(engines, "globex") as conn:
            await conn.execute(
                text(
                    "insert into control.tenants (tenant_id, display_name, status)"
                    " values ('initech', 'x', 'active')"
                )
            )
    with pytest.raises(Exception, match="row-level security"):
        async with control_session(engines) as conn:
            await conn.execute(
                text(
                    "insert into control.tenants (tenant_id, display_name, status)"
                    " values ('initech', 'x', 'active')"
                )
            )
    async with control_session(engines) as conn:
        untouched = await conn.execute(
            text("update control.tenants set display_name = 'x' where tenant_id = 'acme'")
        )
        assert untouched.rowcount == 0
        acme = await conn.execute(text("select display_name from control.tenants where tenant_id = 'acme'"))
        assert acme.scalar_one() != "x"


async def test_the_control_role_writes_only_its_sessions_service_clients(engines: Engines) -> None:
    """A client of acme is neither changed nor taken over from a globex session, and none is registered for
    another tenant; the request path and the control plane still read every client."""
    from sqlalchemy import text

    async with control_session(engines, "globex") as conn:
        moved = await conn.execute(
            text(
                "update control.service_clients set tenant_id = 'globex', status = 'disabled'"
                " where client_id = 'kb-sync-acme'"
            )
        )
        assert moved.rowcount == 0
        gone = await conn.execute(
            text("delete from control.service_clients where client_id = 'kb-sync-acme'")
        )
        assert gone.rowcount == 0
        assert (await conn.execute(text("select count(*) from control.service_clients"))).scalar_one() >= 1
    with pytest.raises(Exception, match="row-level security"):
        async with control_session(engines, "globex") as conn:
            await conn.execute(
                text(
                    "insert into control.service_clients (client_id, tenant_id, purpose, changed_by)"
                    " values ('acme-planted', 'acme', 'planted from globex', 'x')"
                )
            )
    with pytest.raises(Exception, match="row-level security"):
        async with control_session(engines, "acme") as conn:  # its own client, moved out
            await conn.execute(
                text(
                    "update control.service_clients set tenant_id = 'globex' where client_id = 'kb-sync-acme'"
                )
            )
    async with tenant_session(engines, "globex") as conn:  # the request path looks any client up
        found = await conn.execute(
            text("select tenant_id from control.service_clients where client_id = 'kb-sync-acme'")
        )
        assert found.scalar_one() == "acme"
