"""The sample pack, through the registry the way the development stack installs it (WP-1.4).

`domain_packs/sample_pack` is installed from the real packs directory, validated by the installer against
the database, walked to `active` by the development autoload and discovered over HTTP.
"""

from pathlib import Path

import httpx
import pytest

from aep.common.settings import Settings
from aep.devtools.seed import seed
from aep.registry.loader import load_pack
from aep.runtime.container import Container
from aep.storage.engine import Engines
from tests.conftest import TokenHeaders
from tests.integration.test_discovery import listed, pack_bindings
from tests.support.db import admin_conn, count
from tests.support.registry import EnablePack

pytestmark = pytest.mark.integration

PACKS = Path(__file__).resolve().parents[3] / "domain_packs"


@pytest.fixture
async def sample(container: Container, enable_pack: EnablePack) -> None:
    """`sample_pack` installed and active from the real packs directory, enabled for acme and nobody else."""
    report = await container.registry.installer.autoload(PACKS, ["sample_pack"])
    assert [p.pack_id for p in report.packs] == ["sample_pack"]
    await enable_pack("acme", "sample_pack")


async def test_sample_pack_validates(container: Container) -> None:
    report = await container.registry.installer.validate(load_pack(PACKS / "sample_pack"))
    assert report.valid and report.issues == [], [(i.rule, i.path, i.message) for i in report.issues]


async def test_sample_pack_is_granted_the_tier_it_asks_for_in_development(
    container: Container, sample: None
) -> None:
    snapshot = await container.registry.cache.current()
    tool = snapshot.tool("weather_provider.current", 1)
    assert tool is not None
    assert (tool.implementation_type, tool.granted_tier, tool.python_package) == (
        "python",
        "trusted_in_process",
        "sample_pack",
    )
    assert tool.entrypoint == "sample_pack.tools.weather:current_weather"


async def test_weather_capability_discoverable_by_alice(
    client: httpx.AsyncClient, token_headers: TokenHeaders, sample: None
) -> None:
    alice = token_headers("alice")
    # The planner's two reads are routable too (usecases/01 §1.1), reached through the plan intent; since
    # WP-4.4 the briefing agent's capability.
    assert await listed(client, alice) == [
        "analytics.compare_periods",
        "sales.revenue.read",
        "sample.briefing.create",
        "weather.current.read",
    ]
    one = await client.get("/v1/capabilities/weather.current.read", headers=alice)
    assert one.status_code == 200, one.text
    assert one.json()["capability_id"] == "weather.current.read"


async def test_not_discoverable_by_dave(
    client: httpx.AsyncClient, token_headers: TokenHeaders, sample: None
) -> None:
    dave = token_headers("dave")  # globex has not enabled the pack
    assert await listed(client, dave) == []
    assert (await client.get("/v1/capabilities/weather.current.read", headers=dave)).status_code == 404


async def test_seed_leaves_sample_pack_active_and_enabled_for_acme(db: Settings, clean_db: Settings) -> None:
    """The seed of WP-1.3 with `AEP_PACKS_AUTOLOAD=sample_pack`: active, enabled for `acme` and not `globex`,
    and a second run writes nothing."""
    settings = clean_db.model_copy(update={"packs_dir": str(PACKS), "packs_autoload": ["sample_pack"]})
    engines = Engines(settings)
    try:
        first = await seed(engines, settings)
        assert (first.packs, first.pack_enablements) == (1, 1)
        async with admin_conn() as conn:
            cursor = await conn.execute(
                "select pack_id, version, status, trust_tier from control.domain_pack_releases"
            )
            # 1.5.0 since WP-4.5's second round: the mock model's compound fixture; the briefing's agent and
            # capability 2.1.0, the comparison's capability and tool 2.3.0. (1.4.0 since WP-4.4's second
            # round: the briefing answers as `answer`, its agent and capability 2.0.0; 1.3.0: the briefing
            # agent, its capability and intent; 1.2.1 since WP-4.3: the planner's capabilities, then the
            # comparison's arithmetic and bound inputs — the comparison's capability and tool 2.0.0, then
            # 2.2.0: its percentage became nullable, a changed type.) Every other item is 1.5.0: an item
            # version belongs to one release (00-plan rule 7a), and a release never changes.
            assert await cursor.fetchall() == [("sample_pack", "1.5.0", "active", "trusted_in_process")]
            cursor = await conn.execute(
                "select tenant_id, pack_id, enabled from control.tenant_packs order by 1"
            )
            assert await cursor.fetchall() == [("acme", "sample_pack", True)]
            events = await count(conn, "select count(*) from audit.audit_events")
        assert await pack_bindings("acme", "sample_pack") == [
            ("role:employee", "analytics.compare", "active"),
            ("role:employee", "sales.revenue.read", "active"),
            ("role:employee", "sample.briefing.read", "active"),
            ("role:employee", "weather.read", "active"),
        ]
        second = await seed(engines, settings)
        assert (second.packs, second.pack_enablements, second.role_bindings, second.tenants) == (0, 0, 0, 0)
        async with admin_conn() as conn:
            assert await count(conn, "select count(*) from audit.audit_events") == events
    finally:
        await engines.dispose()
