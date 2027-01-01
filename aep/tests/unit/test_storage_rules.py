"""The storage layer's rules that hold without a database: tenant ids, the session guards, the store map, the
purge role's grants, and the statements no source file may contain (WP-0.3; 03 §2.1, §12; 04 §5)."""

import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from aep.common.errors import PlatformError
from aep.common.settings import Settings
from aep.storage.engine import Engines
from aep.storage.repositories.tenants import TenantRepository
from aep.storage.session import (
    ALLOWED_OPS_JOBS,
    PLATFORM_TENANT,
    control_session,
    is_tenant_id,
    ops_session,
    purge_session,
    tenant_session,
)
from aep.storage.tenant_data import (
    POLICY_EXCEPTIONS,
    PURGED_BY_CONTROL_PLANE,
    PURGED_BY_CONTROL_PLANE_REASONS,
    RLS_EXEMPT,
    RLS_EXEMPT_REASONS,
    TENANT_DATA_MAP,
    Store,
    policy_exception,
    purge_grants,
    purge_order,
    store,
)
from tests.support.determinism import FixedClock

pytestmark = pytest.mark.unit

AEP_DIR = Path(__file__).resolve().parents[2]
NOWHERE = "postgresql+asyncpg://nobody:nothing@127.0.0.1:1/none"


@pytest.fixture
def engines_nowhere(settings: Settings) -> Engines:
    """Pools that could not connect if asked: a guard that fires first is a guard that fired before I/O."""
    return Engines(
        settings.model_copy(
            update={
                "db_runtime_url": NOWHERE,
                "db_control_url": NOWHERE,
                "db_ops_url": NOWHERE,
                "db_purge_url": NOWHERE,
            }
        )
    )


@pytest.mark.parametrize("value", ["acme", "globex", "aep-canary-a", "t_1", "a1", "0abc"])
def test_tenant_ids(value: str) -> None:
    assert is_tenant_id(value)


@pytest.mark.parametrize(
    "value", ["_platform", "", "a", "Acme", "-acme", "acme\n", "acme;", "a" * 64, "ac me"]
)
def test_not_tenant_ids(value: str) -> None:
    assert not is_tenant_id(value)


async def test_tenant_and_purge_sessions_refuse_platform_and_malformed_ids(engines_nowhere: Engines) -> None:
    for tenant_id in (PLATFORM_TENANT, "Acme", "acme\n", ""):
        for open_session in (tenant_session, purge_session):
            with pytest.raises(PlatformError) as refused:
                async with open_session(engines_nowhere, tenant_id):
                    pass
            assert refused.value.code == "auth.tenant_unresolved"
    assert engines_nowhere.runtime.pool.checkedout() == 0


async def test_control_session_refuses_a_malformed_tenant(engines_nowhere: Engines) -> None:
    for tenant_id in ("Not A Tenant", "", "acme\n"):
        with pytest.raises(PlatformError) as refused:
            async with control_session(engines_nowhere, tenant_id):
                pass
        assert refused.value.code == "auth.tenant_unresolved"


async def test_ops_session_only_for_listed_jobs(engines_nowhere: Engines) -> None:
    with pytest.raises(PlatformError) as refused:
        async with ops_session(engines_nowhere, "export_everything"):
            pass
    assert refused.value.code == "internal.error" and "ALLOWED_OPS_JOBS" in refused.value.message
    # 04 §5 rule 2: a new user of the bypass role is a deliberate change to this list, and to this test.
    assert {"retention_sweep", "usage_rollup", "audit_export", "janitor", "outbox_relay"} == ALLOWED_OPS_JOBS


async def test_purge_engine_is_made_on_first_use_only(settings: Settings) -> None:
    engines = Engines(settings)
    assert engines._purge is None
    purge = engines.purge
    assert purge is engines.purge and purge.url.username == "aep_purge"
    await engines.dispose()


async def test_purge_needs_its_url(settings: Settings) -> None:
    engines = Engines(settings.model_copy(update={"db_purge_url": None}))
    with pytest.raises(PlatformError, match="AEP_DB_PURGE_URL"):
        _ = engines.purge
    await engines.dispose()


async def test_repository_refuses_a_malformed_id_before_sql() -> None:
    repo = TenantRepository(FixedClock())
    for tenant_id in ("_platform", "Bad Id"):
        with pytest.raises(PlatformError) as refused:
            await repo.create(None, tenant_id, "X")  # type: ignore[arg-type]
        assert refused.value.code == "request.invalid"


# --- the store map ------------------------------------------------------------------------------------------


def test_store_keep_needs_a_reason() -> None:
    with pytest.raises(ValidationError, match="must say why"):
        Store(table="runtime.usage_daily", on_purge="keep")
    assert Store(table="runtime.usage_daily", on_purge="keep", reason="billing").reason == "billing"


def test_map_is_well_formed() -> None:
    tables = [s.table for s in TENANT_DATA_MAP]
    assert len(tables) == len(set(tables))
    assert all(re.fullmatch(r"(control|runtime|knowledge|audit|evals)\.[a-z_]+", t) for t in tables)
    assert RLS_EXEMPT <= set(tables) and RLS_EXEMPT == set(RLS_EXEMPT_REASONS)
    assert all(RLS_EXEMPT_REASONS.values())
    # 02 §21.6: the tombstone is kept, the audit trail exported before it is deleted.
    tombstone, trail = store("control.tenants"), store("audit.audit_events")
    assert tombstone is not None and tombstone.on_purge == "keep"
    assert trail is not None and trail.on_purge == "export_then_delete"
    assert store("runtime.nothing") is None
    # The one table with a tenant_id and no tenant policy, as the pitfalls of WP-0.3 say.
    assert RLS_EXEMPT == frozenset()
    assert PURGED_BY_CONTROL_PLANE == {"control.service_clients"} == set(PURGED_BY_CONTROL_PLANE_REASONS)
    assert all(PURGED_BY_CONTROL_PLANE_REASONS.values())
    assert "control.service_clients" not in purge_order()


def test_purge_order_and_grants_follow_the_map() -> None:
    order = purge_order()
    assert order == [
        "audit.audit_events",
        # WP-4.2: a task row references its run, a run its plan.
        "runtime.outbox",
        "runtime.agent_runs",
        "runtime.task_runs",
        "runtime.workflow_runs",
        "runtime.plans",
        # WP-3.2: an attempt references the decision that allowed it, so attempts and their outputs go first.
        "runtime.task_outputs",
        "runtime.tool_executions",
        # WP-3.1: exported with the trail, as decision records (04 §5.2).
        "runtime.policy_decisions",
        # WP-2.1: referencing tables before the conversations they point at.
        "runtime.model_calls",
        "runtime.requests",
        "runtime.messages",
        "runtime.conversations",
        "runtime.subjects",
        "control.admin_changes",
        "control.subject_locks",
        "control.tenant_capability_overrides",
        "control.tenant_packs",
        "control.role_bindings",
    ]
    assert "control.tenants" not in order and "control.service_clients" not in order
    assert purge_grants() == [f"grant select, delete on {t} to aep_purge" for t in reversed(order)]
    assert not any("all tables" in g for g in purge_grants())


def test_policy_exceptions_are_exactly_the_listed_ones() -> None:
    # Reading is the exception; writing either table is held to the session's tenant (D10).
    assert policy_exception("control.tenants", "tenant_admin") is None
    read = policy_exception("control.tenants", "tenant_control_read")
    assert read is not None and read.roles == {"aep_control"} and read.command == "SELECT"
    lookup = policy_exception("control.service_clients", "service_client_lookup")
    assert lookup is not None and lookup.roles == {"aep_app", "aep_control"} and lookup.command == "SELECT"
    auditor = policy_exception("audit.audit_events", "auditor_read")
    assert auditor is not None and auditor.roles == {"aep_auditor"} and auditor.command == "SELECT"
    assert policy_exception("runtime.subjects", "auditor_read") is None
    assert {e.policy for e in POLICY_EXCEPTIONS} == {
        "tenant_control_read",
        "service_client_lookup",
        "auditor_read",
    }
    assert all(e.reason for e in POLICY_EXCEPTIONS)
    # 03 §12's auditor tables, each with the export role's read policy and nothing else.
    assert {e.table for e in POLICY_EXCEPTIONS if e.policy == "auditor_read"} == {
        "audit.audit_events",
        "runtime.policy_decisions",
        "runtime.approval_requests",
        "runtime.approval_decisions",
        "runtime.approval_views",
        "runtime.proposed_actions",
        "runtime.guard_findings",
    }


# --- what no source file may contain ------------------------------------------------------------------------

_SOURCES = [*sorted((AEP_DIR / "src").rglob("*.py")), *sorted((AEP_DIR / "migrations").rglob("*.py"))]


def test_no_role_switching_and_no_owner_rights_anywhere() -> None:
    # 03 §2.1 rules 1 and 2: the application never switches role and creates nothing that runs as its owner.
    forbidden = re.compile(r"\bset\s+(session\s+authorization|role)\b|\bsecurity\s+definer\b", re.IGNORECASE)
    assert _SOURCES
    offenders = [f"{p.relative_to(AEP_DIR)}" for p in _SOURCES if forbidden.search(p.read_text())]
    assert offenders == []


def test_set_config_is_always_transaction_local() -> None:
    calls = [m for p in _SOURCES for m in re.findall(r"set_config\([^)]*\)", p.read_text())]
    assert calls, "the tenant setting is written somewhere"
    assert all(call.rstrip(")").rstrip().endswith("true") for call in calls), calls


def test_no_source_reads_the_test_admin_url() -> None:
    offenders = [p for p in (AEP_DIR / "src").rglob("*.py") if "AEP_TEST_ADMIN_DB_URL" in p.read_text()]
    assert offenders == []
