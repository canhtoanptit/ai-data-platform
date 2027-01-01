"""Tenant isolation in the database (WP-0.3; 03 §2.1, §12; 04 §5; S05).

Every isolation check here connects as the application roles — never as the owner or a superuser, whom forced
row security would hold too but whose bypass would make a failure invisible. The superuser connection
(`admin_conn`) only sets up rows and reads the catalogue.
"""

import re
from collections.abc import Awaitable, Callable

import psycopg
import pytest
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from typer.testing import CliRunner

from aep.cli import app as cli
from aep.common.errors import PlatformError
from aep.common.types import Actor
from aep.devtools.seed import SeedReport
from aep.observability.audit import AuditEmitter, AuditEvent
from aep.storage.engine import Engines
from aep.storage.session import (
    ALLOWED_OPS_JOBS,
    control_session,
    ops_session,
    platform_session,
    purge_session,
    tenant_session,
)
from aep.storage.tables import audit_events, role_bindings, subjects, tenants
from aep.storage.tenant_data import (
    POLICY_EXCEPTIONS,
    PURGED_BY_CONTROL_PLANE,
    RLS_EXEMPT,
    TENANT_DATA_MAP,
    policy_exception,
    purge_order,
    store,
)
from migrations._helpers import Catalogue, expected_privileges
from tests.support.db import (
    CHECK_VIOLATION,
    INSUFFICIENT_PRIVILEGE,
    QUERY_CANCELED,
    SCHEMAS,
    admin_conn,
    admin_conn_sync,
    admin_server,
    count,
    database_settings,
    insert_raw_audit_row,
    insert_subject,
    make_purgeable,
    sqlstate,
)
from tests.support.determinism import FixedClock, SequentialIds

pytestmark = pytest.mark.integration

Reseed = Callable[[], Awaitable[SeedReport]]
REQUEST_PATH_ROLES = ("aep_app", "aep_control", "aep_purge")
# TENANT_MATCH of tenant_data.py as pg_get_expr writes it back: the only tenant comparison accepted (03 §2.1).
TENANT_COMPARISON = "tenant_id = NULLIF(current_setting('app.tenant_id'::text, true), ''::text)"
# What a migration that forgot the nullif would leave: refused, because '' would then match tenant_id ''.
BARE_COMPARISON = "tenant_id = current_setting('app.tenant_id'::text, true)"
PURGE_CONDITION = "control.purge_allowed(tenant_id)"
_COMMANDS = {"*": "ALL", "r": "SELECT", "a": "INSERT", "w": "UPDATE", "d": "DELETE"}


def _denied(exc: pytest.ExceptionInfo[BaseException], *, by_policy: bool) -> None:
    """42501 either way; the message says whether a row policy or a missing privilege refused it."""
    assert sqlstate(exc.value) == INSUFFICIENT_PRIVILEGE, exc.value
    message = str(exc.value)
    if by_policy:
        assert "row-level security" in message, message
    else:
        assert "permission denied" in message, message


# --- the tenant setting -------------------------------------------------------------------------------------


async def test_no_tenant_setting_sees_nothing(engines: Engines) -> None:
    async with admin_conn() as admin:
        await insert_subject(admin, "acme", "sub-1")
        # Rows exist for the session to miss, so a zero below proves something.
        assert await count(admin, "select count(*) from control.role_bindings") > 0
    async with engines.runtime.begin() as conn:  # a raw runtime connection: no tenant set
        assert (await conn.execute(select(func.count()).select_from(role_bindings))).scalar_one() == 0
        assert (await conn.execute(select(func.count()).select_from(subjects))).scalar_one() == 0
        assert (await conn.execute(select(func.count()).select_from(tenants))).scalar_one() == 0
    with pytest.raises(DBAPIError) as refused:
        async with engines.runtime.begin() as conn:
            await conn.execute(
                insert(subjects).values(tenant_id="acme", subject_id="sub-2", subject_type="user")
            )
    _denied(refused, by_policy=True)
    with pytest.raises(DBAPIError) as refused:
        async with engines.runtime.begin() as conn:
            await conn.execute(
                insert(role_bindings).values(tenant_id="acme", principal="role:x", permission="a.b")
            )
    _denied(refused, by_policy=False)  # the request path cannot write control at all


async def test_tenant_setting_does_not_outlive_its_transaction(engines: Engines) -> None:
    # set_config(..., true) is transaction-local: on a pooled connection the next transaction has no tenant.
    async with admin_conn() as admin:
        await insert_subject(admin, "acme", "sub-1")
    async with engines.runtime.connect() as conn:
        async with conn.begin():
            await conn.execute(text("select set_config('app.tenant_id', 'acme', true)"))
            assert (await conn.execute(select(func.count()).select_from(subjects))).scalar_one() == 1
        async with conn.begin():
            # PostgreSQL now answers '' rather than NULL for the setting on this connection (03 §2.1); either
            # way it matches no tenant.
            assert (await conn.execute(text("select current_setting('app.tenant_id', true)"))).scalar() == ""
            assert (await conn.execute(select(func.count()).select_from(subjects))).scalar_one() == 0
        with pytest.raises(DBAPIError) as refused:
            async with conn.begin():
                await conn.execute(
                    insert(subjects).values(tenant_id="acme", subject_id="s-2", subject_type="user")
                )
        _denied(refused, by_policy=True)


async def test_empty_tenant_setting_sees_and_writes_nothing(engines: Engines) -> None:
    # The case the nullif closes (03 §2.1): on a connection where an earlier transaction set a tenant, the
    # setting reads '' afterwards, and a bare comparison would let a row with tenant_id '' through.
    async with admin_conn() as admin:
        await insert_subject(admin, "acme", "sub-1")
        await admin.execute(
            "insert into runtime.subjects (tenant_id, subject_id, subject_type) values ('', 'nobody', 'user')"
        )
        assert await count(admin, "select count(*) from control.role_bindings") > 0
    async with engines.runtime.connect() as conn:
        async with conn.begin():
            await conn.execute(text("select set_config('app.tenant_id', 'acme', true)"))
        async with conn.begin():
            assert (await conn.execute(text("select current_setting('app.tenant_id', true)"))).scalar() == ""
            assert (await conn.execute(select(func.count()).select_from(subjects))).scalar_one() == 0
            assert (await conn.execute(select(func.count()).select_from(role_bindings))).scalar_one() == 0
        with pytest.raises(DBAPIError) as refused:
            async with conn.begin():
                await conn.execute(
                    insert(subjects).values(tenant_id="", subject_id="s-2", subject_type="user")
                )
        _denied(refused, by_policy=True)


async def test_tenant_sees_only_its_rows(engines: Engines) -> None:
    async with admin_conn() as admin:
        for tenant_id, subject_id in (("acme", "a-1"), ("acme", "a-2"), ("globex", "g-1")):
            await insert_subject(admin, tenant_id, subject_id)
        bindings = {
            tenant: await count(
                admin, "select count(*) from control.role_bindings where tenant_id = %s", tenant
            )
            for tenant in ("acme", "globex")
        }
    for tenant_id, expected_subjects in (("acme", {"a-1", "a-2"}), ("globex", {"g-1"})):
        async with tenant_session(engines, tenant_id) as conn:
            seen = (await conn.execute(select(subjects.c.tenant_id, subjects.c.subject_id))).all()
            assert {row.subject_id for row in seen} == expected_subjects
            assert {row.tenant_id for row in seen} == {tenant_id}
            rows = (await conn.execute(select(role_bindings.c.tenant_id))).scalars().all()
            assert set(rows) == {tenant_id} and len(rows) == bindings[tenant_id]
            assert (await conn.execute(select(tenants.c.tenant_id))).scalars().all() == [tenant_id]


async def test_cannot_insert_for_another_tenant(engines: Engines) -> None:
    with pytest.raises(DBAPIError) as refused:
        async with tenant_session(engines, "acme") as conn:
            await conn.execute(
                insert(subjects).values(tenant_id="globex", subject_id="s", subject_type="user")
            )
    _denied(refused, by_policy=True)
    async with tenant_session(engines, "acme") as conn:
        await conn.execute(insert(subjects).values(tenant_id="acme", subject_id="s", subject_type="user"))
    with pytest.raises(DBAPIError) as refused:  # nor move one of its own rows to another tenant
        async with tenant_session(engines, "acme") as conn:
            await conn.execute(
                update(subjects).where(subjects.c.subject_id == "s").values(tenant_id="globex")
            )
    _denied(refused, by_policy=True)
    with pytest.raises(DBAPIError) as refused:  # the control plane is held the same way on its tenant tables
        async with control_session(engines, "acme") as conn:
            await conn.execute(
                insert(role_bindings).values(tenant_id="globex", principal="role:x", permission="a.b")
            )
    _denied(refused, by_policy=True)


async def test_runtime_role_cannot_write_control(engines: Engines) -> None:
    attempts = (
        insert(tenants).values(tenant_id="intruder", display_name="Intruder"),
        update(tenants).where(tenants.c.tenant_id == "acme").values(status="suspended"),
        insert(role_bindings).values(tenant_id="acme", principal="role:x", permission="platform.killswitch"),
        update(role_bindings).where(role_bindings.c.tenant_id == "acme").values(status="suspended"),
    )
    for statement in attempts:
        with pytest.raises(DBAPIError) as refused:
            async with tenant_session(engines, "acme") as conn:
                await conn.execute(statement)
        _denied(refused, by_policy=False)


async def test_platform_tenant_cannot_be_used(engines: Engines) -> None:
    for tenant_id in ("_platform", "ACME", "", "a", "acme; drop table x", "acme\n"):
        with pytest.raises(PlatformError) as refused:
            async with tenant_session(engines, tenant_id):
                pass
        assert refused.value.code == "auth.tenant_unresolved"
        with pytest.raises(PlatformError):
            async with purge_session(engines, tenant_id):
                pass


def _platform_event(event_type: str, tenant_id: str = "_platform") -> AuditEvent:
    return AuditEvent(
        tenant_id=tenant_id,
        event_type=event_type,
        outcome="denied" if event_type == "auth.denied" else "success",
        actor=[Actor(type="platform", id="aep-api")],
        details={"reason": "test"},
    )


async def test_platform_session_writes_platform_rows(engines: Engines) -> None:
    emitter = AuditEmitter(engines, clock=FixedClock(), id_factory=SequentialIds())
    async with platform_session(engines) as conn:
        runtime_event = await emitter.emit(conn, _platform_event("auth.denied"))
    async with platform_session(engines) as conn:
        ids = (await conn.execute(select(audit_events.c.event_id))).scalars().all()
        assert runtime_event.event_id in ids
    async with control_session(engines, "_platform") as conn:
        control_event = await emitter.emit(conn, _platform_event("registry.transition"))
    async with control_session(engines, "_platform") as conn:
        ids = (await conn.execute(select(audit_events.c.event_id))).scalars().all()
        assert {runtime_event.event_id, control_event.event_id} <= set(ids)

    # The platform's copy of a tenant's event, in a transaction of its own.
    copy = await emitter.emit_platform(_platform_event("service_client.changed", tenant_id="acme"))
    assert copy is not None and copy.tenant_id == "_platform" and copy.seq == 3

    async with tenant_session(engines, "acme") as conn:
        assert (await conn.execute(select(func.count()).select_from(audit_events))).scalar_one() == 0
        visible = select(audit_events.c.event_id).where(audit_events.c.tenant_id == "_platform")
        assert (await conn.execute(visible)).all() == []
    async with admin_conn() as admin:
        assert (
            await count(admin, "select count(*) from audit.audit_events where tenant_id = '_platform'") == 3
        )


def test_seed_binds_review_and_inspect_permissions(clean_db: object, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = database_settings()
    monkeypatch.setenv("AEP_ENV", "test")
    monkeypatch.setenv("AEP_DB_CONTROL_URL", settings.db_control_url)
    monkeypatch.setenv("AEP_DB_OPS_URL", settings.db_ops_url)
    monkeypatch.delenv("AEP_OPERATOR_TENANT", raising=False)

    def platform_bindings() -> set[tuple[str, str, str]]:
        with admin_conn_sync() as admin:
            rows = admin.execute(
                "select tenant_id, principal, permission from control.role_bindings"
                " where source = 'platform' and status = 'active'"
            ).fetchall()
        return {(str(t), str(p), str(m)) for t, p, m in rows}

    result = CliRunner().invoke(cli, ["dev", "seed"])
    assert result.exit_code == 0, result.output
    first = platform_bindings()
    for tenant_id in ("acme", "globex"):
        assert (tenant_id, "role:data_steward", "platform.quality.review") in first
        assert (tenant_id, "role:auditor", "platform.requests.inspect") in first
    # The operator's bindings only in the operator tenant (acme in test); globex's decoy stays (S66).
    assert ("acme", "role:platform_admin", "platform.tenants.manage") in first
    assert ("globex", "role:platform_admin", "platform.tenants.manage") not in first
    assert ("globex", "role:platform_admin", "platform.killswitch") in first
    assert not any(permission.startswith(("weather.", "collections.")) for _, _, permission in first)

    with admin_conn_sync() as admin:
        totals_before = admin.execute(
            "select (select count(*) from control.role_bindings), (select count(*) from control.tenants),"
            " (select count(*) from control.service_clients)"
        ).fetchone()
        client = admin.execute(
            "select tenant_id, status from control.service_clients where client_id = 'kb-sync-acme'"
        ).fetchone()
        statuses = dict(
            admin.execute(
                "select tenant_id, status from control.tenants where tenant_id in ('acme', 'globex')"
            )
        )
    assert client == ("acme", "active")
    assert statuses == {"acme": "active", "globex": "active"}

    again = CliRunner().invoke(cli, ["dev", "seed"])
    assert again.exit_code == 0, again.output
    assert "0 tenants, 0 role bindings, 0 service clients" in again.output
    with admin_conn_sync() as admin:
        totals_after = admin.execute(
            "select (select count(*) from control.role_bindings), (select count(*) from control.tenants),"
            " (select count(*) from control.service_clients)"
        ).fetchone()
    assert totals_after == totals_before
    assert platform_bindings() == first


async def test_ops_session_requires_allowed_job(db: object) -> None:
    # Pools that cannot connect: a query attempted before the check would fail with a connection error, not
    # with PlatformError.
    settings = database_settings().model_copy(
        update={"db_ops_url": "postgresql+asyncpg://aep_ops:aep_ops@127.0.0.1:1/aep_test"}
    )
    engines = Engines(settings)
    try:
        for job in ("drop_everything", "", "Retention_Sweep", "retention_sweep "):
            with pytest.raises(PlatformError) as refused:
                async with ops_session(engines, job):
                    pass
            assert refused.value.code == "internal.error"
        assert engines.ops.pool.checkedout() == 0
    finally:
        await engines.dispose()
    assert {"retention_sweep", "usage_rollup", "audit_export", "janitor", "outbox_relay"} == ALLOWED_OPS_JOBS


# --- the catalogue ------------------------------------------------------------------------------------------


def _strip_parens(expr: str) -> str:
    expr = expr.strip()
    while expr.startswith("(") and expr.endswith(")"):
        depth = 0
        for index, char in enumerate(expr):
            depth += {"(": 1, ")": -1}.get(char, 0)
            if depth == 0 and index < len(expr) - 1:
                return expr  # the opening parenthesis closes before the end: not one group
        expr = expr[1:-1].strip()
    return expr


def _conjuncts(expr: str) -> list[str]:
    parts, depth, start, body = [], 0, 0, _strip_parens(expr)
    for index, char in enumerate(body):
        depth += {"(": 1, ")": -1}.get(char, 0)
        if depth == 0 and body.startswith(" AND ", index):
            parts.append(body[start:index])
            start = index + len(" AND ")
    parts.append(body[start:])
    return [_strip_parens(part) for part in parts]


def is_tenant_expression(expr: str | None) -> bool:
    """The comparison of tenant_id with the tenant setting through `nullif`, alone or AND-ed with more — never
    with an OR, and never the bare `current_setting` comparison."""
    if expr is None or re.search(r"\bOR\b", expr, re.IGNORECASE):
        return False
    return TENANT_COMPARISON in _conjuncts(expr)


def test_tenant_expression_reader() -> None:
    # The checker below is only as good as this reader of pg_get_expr's output.
    assert is_tenant_expression(f"({TENANT_COMPARISON})")
    assert is_tenant_expression(f"(({TENANT_COMPARISON}) AND {PURGE_CONDITION})")
    assert not is_tenant_expression("true")
    assert not is_tenant_expression(None)
    assert not is_tenant_expression(f"(({TENANT_COMPARISON}) OR true)")
    assert not is_tenant_expression(f"((tenant_id = 'acme') AND ({TENANT_COMPARISON} IS NULL))")
    assert not is_tenant_expression("(tenant_id = current_setting('app.other'::text, true))")
    assert not is_tenant_expression(f"({BARE_COMPARISON})")
    assert not is_tenant_expression(f"(({BARE_COMPARISON}) AND {PURGE_CONDITION})")


async def test_every_tenant_table_is_isolated(db: object) -> None:
    async with admin_conn() as admin:
        cursor = await admin.execute(
            "select n.nspname || '.' || c.relname, c.oid, c.relrowsecurity, c.relforcerowsecurity"
            " from pg_class c join pg_namespace n on n.oid = c.relnamespace"
            " join pg_attribute a on a.attrelid = c.oid and a.attname = 'tenant_id' and not a.attisdropped"
            " where c.relkind in ('r', 'p') and n.nspname = any(%s) order by 1",
            [list(SCHEMAS)],
        )
        tenant_tables = await cursor.fetchall()
        assert tenant_tables, "no tenant table found: is aep_test migrated?"
        mapped = {s.table for s in TENANT_DATA_MAP}
        assert {str(name) for name, *_ in tenant_tables} == mapped, "TENANT_DATA_MAP and the catalogue differ"

        for name, oid, enabled, forced in tenant_tables:
            name = str(name)
            entry = store(name)
            assert entry is not None
            leading = await count(
                admin,
                "select count(*) from pg_index i join pg_attribute a"
                " on a.attrelid = i.indrelid and a.attnum = i.indkey[0]"
                " where i.indrelid = %s and a.attname = 'tenant_id'",
                oid,
            )
            assert leading > 0, f"{name}: no index starts with tenant_id"
            if name in RLS_EXEMPT:
                continue
            assert enabled and forced, f"{name}: row security must be enabled and forced"

            cursor = await admin.execute(
                "select p.polname, p.polcmd::text,"
                " array(select coalesce((select rolname from pg_roles where oid = r), 'public')"
                "       from unnest(p.polroles) r)::text[],"
                " pg_get_expr(p.polqual, p.polrelid), pg_get_expr(p.polwithcheck, p.polrelid)"
                " from pg_policy p where p.polrelid = %s order by 1",
                [oid],
            )
            policies = await cursor.fetchall()
            names = set()
            for policy, command, roles, using, check in policies:
                policy, command, roles = str(policy), _COMMANDS[str(command)], set(roles)
                names.add(policy)
                exception = policy_exception(name, policy)
                if exception is not None:
                    assert command == exception.command and roles == exception.roles, f"{name}.{policy}"
                    continue
                where = f"{name}.{policy}"
                if command == "INSERT":
                    assert is_tenant_expression(check), f"{where}: with check is not a tenant comparison"
                else:
                    assert is_tenant_expression(using), f"{where}: using is not a tenant comparison"
                    if check is not None:
                        assert is_tenant_expression(check), f"{where}: with check is not a tenant comparison"
                if entry.on_purge != "keep" and roles & {"aep_purge", "public"}:
                    # Whatever reaches the purge role must also ask whether the tenant may be purged.
                    assert roles == {"aep_purge"}, f"{where}: a purge policy is for aep_purge alone"
                    assert PURGE_CONDITION in _conjuncts(using or ""), f"{where}: purge_allowed missing"
            if entry.on_purge != "keep" and name not in PURGED_BY_CONTROL_PLANE:
                assert "tenant_purge" in names or {"tenant_purge_select", "tenant_purge_delete"} <= names, (
                    f"{name}: no tenant_purge policy"
                )


async def test_policy_exceptions_are_the_listed_ones(db: object) -> None:
    # The only policies not compared above are those 03 §2.1 lists, on the tables it names.
    tables = {e.table for e in POLICY_EXCEPTIONS}
    assert {"control.tenants", "audit.audit_events"} <= tables
    async with admin_conn() as admin:
        cursor = await admin.execute(
            "select n.nspname || '.' || c.relname, p.polname, pg_get_expr(p.polqual, p.polrelid)"
            " from pg_policy p join pg_class c on c.oid = p.polrelid"
            " join pg_namespace n on n.oid = c.relnamespace"
            " where pg_get_expr(p.polqual, p.polrelid) = 'true'"
        )
        always_true = {(str(t), str(p)) for t, p, _ in await cursor.fetchall()}
    assert always_true == {
        ("control.tenants", "tenant_control_read"),
        ("control.service_clients", "service_client_lookup"),
        ("audit.audit_events", "auditor_read"),
        # WP-3.1: 03 §12 grants the export role the policy decisions (migration 0004).
        ("runtime.policy_decisions", "auditor_read"),
    }


async def test_request_path_roles_cannot_bypass(db: object) -> None:
    async with admin_conn() as admin:
        for role in REQUEST_PATH_ROLES:
            cursor = await admin.execute(
                "select rolsuper, rolbypassrls from pg_roles where rolname = %s", [role]
            )
            assert await cursor.fetchone() == (False, False), role
            # Through any chain of memberships, none of them reaches a role that is superuser or BYPASSRLS.
            reachable = await count(
                admin,
                "select count(*) from pg_roles r where (r.rolsuper or r.rolbypassrls) and r.rolname <> %s"
                " and pg_has_role(%s, r.oid, 'MEMBER')",
                role,
                role,
            )
            assert reachable == 0, f"{role} is a member of a role that bypasses row security"
            # 03 §2.1 rule 1: nothing to switch to at all.
            memberships = await count(
                admin,
                "select count(*) from pg_auth_members m join pg_roles r on r.oid = m.member"
                " where r.rolname = %s",
                role,
            )
            assert memberships == 0, f"{role} is a member of another role"


async def test_purge_role_matches_the_map(db: object) -> None:
    async with admin_conn() as admin:
        cursor = await admin.execute(
            "select n.nspname || '.' || c.relname,"
            " c.relrowsecurity and exists (select 1 from pg_policy p where p.polrelid = c.oid),"
            " array(select privilege from unnest(array['SELECT','INSERT','UPDATE','DELETE','TRUNCATE',"
            "   'REFERENCES','TRIGGER']) privilege"
            "   where has_table_privilege('aep_purge', c.oid, privilege))::text[]"
            " from pg_class c join pg_namespace n on n.oid = c.relnamespace"
            " where c.relkind in ('r', 'p', 'v', 'm', 'f')"
            " and n.nspname not in ('pg_catalog', 'information_schema') and n.nspname not like 'pg_toast%'"
        )
        grants = {
            str(name): (bool(secured), set(privileges))
            for name, secured, privileges in await cursor.fetchall()
        }
    deletable = {name for name, (_, privileges) in grants.items() if "DELETE" in privileges}
    expected = {
        s.table
        for s in TENANT_DATA_MAP
        if s.on_purge != "keep" and s.table not in RLS_EXEMPT | PURGED_BY_CONTROL_PLANE
    }
    assert deletable == expected == set(purge_order())
    for name, (secured, privileges) in grants.items():
        assert not privileges & {"INSERT", "UPDATE", "TRUNCATE", "REFERENCES", "TRIGGER"}, name
        if not secured:
            assert privileges == set(), f"aep_purge holds {privileges} on {name}, which has no row policy"
    assert grants["control.service_clients"][1] == set()
    # On the list of tenants it holds column privileges only: test_purge_role_reads_only_the_purge_columns…
    assert grants["control.tenants"][1] == set()


async def test_purge_order_respects_foreign_keys(db: object) -> None:
    order = purge_order()
    async with admin_conn() as admin:
        cursor = await admin.execute(
            "select c.conrelid::regclass::text, c.confrelid::regclass::text"
            " from pg_constraint c where c.contype = 'f'"
        )
        references = await cursor.fetchall()
    for referencing, referenced in references:
        if referencing in order and referenced in order:
            assert order.index(referencing) < order.index(referenced), (referencing, referenced)


async def test_purge_session_is_confined_to_its_tenant(engines: Engines, reseed: Reseed) -> None:
    async with admin_conn() as admin:
        await make_purgeable(admin, "acme")
        for tenant_id, subject_id in (("acme", "a-1"), ("acme", "a-2"), ("globex", "g-1")):
            await insert_subject(admin, tenant_id, subject_id)
    try:
        async with purge_session(engines, "acme") as conn:
            seen = (await conn.execute(select(subjects.c.tenant_id))).scalars().all()
            assert sorted(seen) == ["acme", "acme"]  # no globex row
            assert (await conn.execute(delete(subjects))).rowcount == 2
        async with admin_conn() as admin:
            cursor = await admin.execute("select tenant_id, subject_id from runtime.subjects")
            assert await cursor.fetchall() == [("globex", "g-1")]
        async with engines.purge.begin() as conn:  # no tenant set
            assert (await conn.execute(delete(subjects))).rowcount == 0
            assert (await conn.execute(select(func.count()).select_from(subjects))).scalar_one() == 0
        async with admin_conn() as admin:
            assert await count(admin, "select count(*) from runtime.subjects") == 1
    finally:
        await reseed()


@pytest.mark.parametrize(
    ("status", "purge_after", "authorised_ago"),
    [
        pytest.param("active", "-1 day", "0 seconds", id="tenant-active"),
        pytest.param("offboarding", "1 day", "0 seconds", id="grace-not-over"),
        pytest.param("offboarding", "-1 day", None, id="not-authorised"),
        pytest.param("offboarding", "-1 day", "8 days", id="authorisation-eight-days-old"),
    ],
)
async def test_purge_role_can_touch_nothing_of_a_tenant_that_may_not_be_purged(
    engines: Engines, reseed: Reseed, status: str, purge_after: str, authorised_ago: str | None
) -> None:
    async with admin_conn() as admin:
        await make_purgeable(
            admin, "acme", status=status, purge_after=purge_after, authorised_ago=authorised_ago
        )
        await insert_subject(admin, "acme", "a-1")
        await insert_raw_audit_row(admin, "acme", 1)
        before = {
            table: await count(admin, f"select count(*) from {table} where tenant_id = 'acme'")
            for table in purge_order()
        }
    assert before["runtime.subjects"] == 1 and before["audit.audit_events"] == 1
    assert before["control.role_bindings"] > 0
    try:
        # Every tenant table of migration 0001 the purge role is granted, the two named ones first.
        for table in ("runtime.subjects", "audit.audit_events", *purge_order()):
            async with purge_session(engines, "acme") as conn:
                assert (await conn.execute(text(f"select count(*) from {table}"))).scalar_one() == 0, table
                assert (await conn.execute(text(f"delete from {table}"))).rowcount == 0, table
        async with admin_conn() as admin:
            for table, rows in before.items():
                assert await count(admin, f"select count(*) from {table} where tenant_id = 'acme'") == rows
        with pytest.raises(DBAPIError) as refused:
            async with purge_session(engines, "acme") as conn:
                await conn.execute(
                    update(tenants)
                    .where(tenants.c.tenant_id == "acme")
                    .values(status="offboarding", purge_authorised={"at": "2026-12-31T00:00:00Z"})
                )
        _denied(refused, by_policy=False)
    finally:
        await reseed()


async def test_only_the_purge_role_can_delete_audit_rows(engines: Engines, reseed: Reseed) -> None:
    async with admin_conn() as admin:
        await insert_raw_audit_row(admin, "acme", 1)

    def statements() -> tuple[object, object]:
        return (
            delete(audit_events),
            update(audit_events).values(details={"rewritten": True}),
        )

    sessions = {
        "aep_app": lambda: tenant_session(engines, "acme"),
        "aep_control": lambda: control_session(engines, "acme"),
        "aep_ops": lambda: ops_session(engines, "janitor"),
        "aep_purge": lambda: purge_session(engines, "acme"),
    }
    for role, open_session in sessions.items():
        remove, rewrite = statements()
        if role != "aep_purge":
            with pytest.raises(DBAPIError) as refused:
                async with open_session() as conn:
                    await conn.execute(remove)  # type: ignore[arg-type]
            _denied(refused, by_policy=False)
        with pytest.raises(DBAPIError) as refused:
            async with open_session() as conn:
                await conn.execute(rewrite)  # type: ignore[arg-type]
        _denied(refused, by_policy=False)

    try:  # and the purge role can, for a tenant it may purge
        async with admin_conn() as admin:
            await make_purgeable(admin, "acme")
        async with purge_session(engines, "acme") as conn:
            assert (await conn.execute(delete(audit_events))).rowcount == 1
    finally:
        await reseed()


async def test_no_definer_functions_and_views_run_as_caller(db: object) -> None:
    async with admin_conn() as admin:
        cursor = await admin.execute(
            "select p.oid::regprocedure::text, p.prosecdef from pg_proc p"
            " join pg_namespace n on n.oid = p.pronamespace where n.nspname = any(%s)",
            [list(SCHEMAS)],
        )
        functions = dict(await cursor.fetchall())
        assert "control.purge_allowed(text)" in functions  # the one function there is, so this is not vacuous
        assert [name for name, definer in functions.items() if definer] == []

        cursor = await admin.execute(
            "select v.oid, n.nspname || '.' || v.relname, v.relkind::text, coalesce(v.reloptions, '{}')"
            " from pg_class v join pg_namespace n on n.oid = v.relnamespace"
            " where v.relkind in ('v', 'm') and n.nspname = any(%s)",
            [list(SCHEMAS)],
        )
        for oid, name, kind, options in await cursor.fetchall():
            over_tenant_table = await count(
                admin,
                "select count(*) from pg_rewrite r join pg_depend d on d.objid = r.oid"
                " join pg_attribute a on a.attrelid = d.refobjid and a.attname = 'tenant_id'"
                " where r.ev_class = %s and d.refobjid <> %s and d.refclassid = 'pg_class'::regclass",
                oid,
                oid,
            )
            if over_tenant_table:
                assert kind == "v", f"{name}: a materialized view cannot apply its reader's row policies"
                assert "security_invoker=true" in options, f"{name}: must be created with security_invoker"


async def test_decider_constraints(db: object, reseed: Reseed) -> None:
    # Through the superuser, so that it is the constraint and not a row policy that answers.
    async with admin_conn() as admin:
        with pytest.raises(psycopg.errors.CheckViolation) as refused:
            await admin.execute(
                "insert into control.subject_locks (lock_id, tenant_id, subject_id, reason, source,"
                " locked_by, lifted_by, lifted_at)"
                " values ('slk_1', 'acme', 's', 'r', 'admin', 'sub:a', 'sub:a', now())"
            )
        assert sqlstate(refused.value) == CHECK_VIOLATION
        with pytest.raises(psycopg.errors.CheckViolation) as refused:
            await admin.execute(
                "insert into control.admin_changes (change_id, tenant_id, kind, change, summary,"
                " payload_hash, base_version, status, requested_by, expires_at, decided_by, decided_at)"
                " values ('chg_1',"
                " 'acme', 'settings', '{}', '{}', 'h', 1, 'applied', 'sub:a', now() + interval '1 day',"
                " 'sub:a', now())"
            )
        assert sqlstate(refused.value) == CHECK_VIOLATION
        with pytest.raises(psycopg.errors.CheckViolation) as refused:
            await admin.execute(
                "update control.tenants set purge_authorised = jsonb_build_object('change_id', 'chg_1',"
                " 'requested_by', 'sub:a', 'confirmed_by', 'sub:a', 'at', now()) where tenant_id = 'acme'"
            )
        assert sqlstate(refused.value) == CHECK_VIOLATION
        # The same rows with two people are accepted; a requester may still cancel their own change.
        await admin.execute(
            "insert into control.subject_locks (lock_id, tenant_id, subject_id, reason, source, locked_by,"
            " lifted_by, lifted_at) values ('slk_2', 'acme', 's', 'r', 'admin', 'sub:a', 'sub:b', now())"
        )
        await admin.execute(
            "insert into control.admin_changes (change_id, tenant_id, kind, change, summary, payload_hash,"
            " base_version, status, requested_by, expires_at, decided_by, decided_at) values ('chg_2',"
            " 'acme', 'settings', '{}', '{}', 'h', 1, 'cancelled', 'sub:a', now() + interval '1 day',"
            " 'sub:a', now())"
        )
    await reseed()


async def test_statement_timeout_on_runtime_pool(db: object) -> None:
    engines = Engines(database_settings().model_copy(update={"db_statement_timeout_ms": 200}))
    try:
        async with engines.runtime.connect() as conn:
            assert (await conn.execute(text("show statement_timeout"))).scalar_one() == "200ms"
            with pytest.raises(DBAPIError) as cancelled:
                await conn.execute(text("select pg_sleep(1)"))
            assert sqlstate(cancelled.value) == QUERY_CANCELED
        async with engines.ops.connect() as conn:
            assert (await conn.execute(text("show statement_timeout"))).scalar_one() == "0"
            await conn.execute(text("select pg_sleep(0.5)"))
        async with engines.control.connect() as conn:
            assert (await conn.execute(text("show statement_timeout"))).scalar_one() == "0"
    finally:
        await engines.dispose()


async def test_auditor_reads_only_what_it_is_granted(db: object) -> None:
    async with admin_conn() as admin:
        await insert_raw_audit_row(admin, "acme", 1)
        await insert_raw_audit_row(admin, "globex", 1)
    server = admin_server()
    auditor = create_async_engine(
        f"postgresql+asyncpg://aep_auditor:aep_auditor@{server.host}:{server.port}/aep_test"
    )
    try:
        async with auditor.begin() as conn:  # every tenant's trail, with no tenant set (03 §1.2)
            assert (await conn.execute(select(func.count()).select_from(audit_events))).scalar_one() == 2
        with pytest.raises(DBAPIError) as refused:
            async with auditor.begin() as conn:
                await conn.execute(select(func.count()).select_from(subjects))
        _denied(refused, by_policy=False)
    finally:
        await auditor.dispose()


# --- every privilege, against 03 §12 ------------------------------------------------------------------------

_OWNER = "aep_migrator"
_OURS = "(n.nspname = any(%s) or (n.nspname = 'public' and c.relname = 'alembic_version'))"


async def _rows(
    admin: psycopg.AsyncConnection[tuple[object, ...]], sql: str, *params: object
) -> list[tuple[str, ...]]:
    cursor = await admin.execute(sql, list(params))
    return [tuple(str(v) for v in row) for row in await cursor.fetchall()]


async def test_privileges_match_the_document(db: object) -> None:
    """Every privilege on the platform's objects is one 03 §12 grants, and every one it grants is there.

    Read from the catalogue of the migrated head — schemas, tables and views, sequences, columns, functions,
    default privileges, grants to PUBLIC — and compared, as an exact set, with `expected_privileges()`, which
    reads the same list `apply_grants()` executes. Owners' own privileges aside: every object is the
    migrator's.
    """
    schemas = list(SCHEMAS)
    async with admin_conn() as admin:
        existing = {
            r[0]
            for r in await _rows(admin, "select nspname from pg_namespace where nspname = any(%s)", schemas)
        }
        relations = dict(
            await _rows(
                admin,
                "select n.nspname || '.' || c.relname, c.relkind::text from pg_class c"
                " join pg_namespace n on n.oid = c.relnamespace"
                f" where c.relkind in ('r','p','v','m','f','S') and {_OURS}",
                schemas,
            )
        )
        functions = {
            r[0]
            for r in await _rows(
                admin,
                "select p.oid::regprocedure::text from pg_proc p"
                " join pg_namespace n on n.oid = p.pronamespace"
                " where n.nspname = any(%s)",
                schemas,
            )
        }
        owners = await _rows(
            admin,
            "select n.nspname, pg_get_userbyid(n.nspowner) from pg_namespace n where n.nspname = any(%s)"
            " union all select n.nspname || '.' || c.relname, pg_get_userbyid(c.relowner) from pg_class c"
            " join pg_namespace n on n.oid = c.relnamespace"
            f" where c.relkind in ('r','p','v','m','f','S') and {_OURS}"
            " union all select p.oid::regprocedure::text, pg_get_userbyid(p.proowner) from pg_proc p"
            " join pg_namespace n on n.oid = p.pronamespace where n.nspname = any(%s)",
            schemas,
            schemas,
            schemas,
        )
        assert {owner for _, owner in owners} == {_OWNER}, owners

        grantee = "coalesce((select rolname from pg_roles where oid = a.grantee), 'public')"
        acl_rows = await _rows(
            admin,
            f"select {grantee}, 'schema', n.nspname, a.privilege_type, a.is_grantable::text"
            " from pg_namespace n"
            " cross join lateral aclexplode(coalesce(n.nspacl, acldefault('n', n.nspowner))) a"
            " where n.nspname = any(%s) and a.grantee <> n.nspowner"
            f" union all select {grantee}, 'table', n.nspname || '.' || c.relname, a.privilege_type,"
            " a.is_grantable::text from pg_class c join pg_namespace n on n.oid = c.relnamespace"
            " cross join lateral aclexplode(coalesce(c.relacl,"
            "   acldefault((case c.relkind when 'S' then 's' else 'r' end)::\"char\", c.relowner))) a"
            f" where c.relkind in ('r','p','v','m','f','S') and {_OURS} and a.grantee <> c.relowner"
            f" union all select {grantee}, 'column', n.nspname || '.' || c.relname || '.' || att.attname,"
            " a.privilege_type, a.is_grantable::text from pg_attribute att"
            " join pg_class c on c.oid = att.attrelid join pg_namespace n on n.oid = c.relnamespace"
            " cross join lateral aclexplode(att.attacl) a"
            f" where att.attnum > 0 and not att.attisdropped and {_OURS} and a.grantee <> c.relowner"
            f" union all select {grantee}, 'function', p.oid::regprocedure::text, a.privilege_type,"
            " a.is_grantable::text from pg_proc p join pg_namespace n on n.oid = p.pronamespace"
            " cross join lateral aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a"
            " where n.nspname = any(%s) and a.grantee <> p.proowner",
            schemas,
            schemas,
            schemas,
            schemas,
        )
        # ALTER DEFAULT PRIVILEGES would grant on tables nobody has created yet: there must be none.
        default_acls = await _rows(
            admin, "select defaclrole::regrole::text, defaclobjtype::text from pg_default_acl"
        )

    assert default_acls == []
    assert [row for row in acl_rows if row[4] == "true"] == [], "nothing is granted WITH GRANT OPTION"
    actual = {(role, kind, obj, privilege) for role, kind, obj, privilege, _ in acl_rows}
    catalogue = Catalogue(
        schemas=frozenset(existing), relations=relations, columns={}, functions=frozenset(functions)
    )
    expected = expected_privileges(catalogue)
    assert sorted(actual - expected) == [], "granted, but not by 03 §12"
    assert sorted(expected - actual) == [], "03 §12 grants it, but the database does not have it"
    # Not vacuous: the head has what WP-0.3 knows to be there.
    assert ("aep_purge", "column", "control.tenants.purge_authorised", "SELECT") in actual
    assert ("aep_purge", "function", "control.purge_allowed(text)", "EXECUTE") in actual


async def test_no_role_can_delete_a_tenant_row(engines: Engines) -> None:
    server = admin_server()
    auditor = create_async_engine(
        f"postgresql+asyncpg://aep_auditor:aep_auditor@{server.host}:{server.port}/aep_test"
    )
    sessions = {
        "aep_app": lambda: tenant_session(engines, "acme"),
        "aep_control": lambda: control_session(engines),
        "aep_ops": lambda: ops_session(engines, "janitor"),
        "aep_purge": lambda: purge_session(engines, "acme"),
        "aep_auditor": lambda: auditor.begin(),
    }
    try:
        for role, open_session in sessions.items():
            for tenant_id in ("acme", "globex", "_platform"):
                with pytest.raises(DBAPIError) as refused:
                    async with open_session() as conn:
                        await conn.execute(delete(tenants).where(tenants.c.tenant_id == tenant_id))
                assert sqlstate(refused.value) == INSUFFICIENT_PRIVILEGE, role
                assert "permission denied" in str(refused.value), role
    finally:
        await auditor.dispose()
    async with admin_conn() as admin:
        # And whoever could bypass the grants still cannot take a tenant's rows with it: the keys restrict.
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            await admin.execute("delete from control.tenants where tenant_id = 'globex'")
        assert (
            await count(
                admin,
                "select count(*) from control.tenants where tenant_id in ('acme', 'globex', '_platform')",
            )
            == 3
        )


async def test_purge_role_reads_only_the_purge_columns_of_a_tenant(engines: Engines, reseed: Reseed) -> None:
    for columns in ("settings", "*", "display_name"):
        with pytest.raises(DBAPIError) as refused:
            async with purge_session(engines, "acme") as conn:
                await conn.execute(text(f"select {columns} from control.tenants"))
        _denied(refused, by_policy=False)
    async with purge_session(engines, "acme") as conn:  # its own session's row, those columns only
        rows = (
            await conn.execute(
                text("select tenant_id, status, purge_after, purge_authorised from control.tenants")
            )
        ).all()
        assert [row.tenant_id for row in rows] == ["acme"]
        assert (await conn.execute(text("select control.purge_allowed('acme')"))).scalar_one() is False
    # Nobody but the purge role may call purge_allowed (03 §12).
    with pytest.raises(DBAPIError) as refused:
        async with tenant_session(engines, "acme") as conn:
            await conn.execute(text("select control.purge_allowed('acme')"))
    _denied(refused, by_policy=False)
    try:
        async with admin_conn() as admin:
            await make_purgeable(admin, "acme")
        async with purge_session(engines, "acme") as conn:
            assert (await conn.execute(text("select control.purge_allowed('acme')"))).scalar_one() is True
    finally:
        await reseed()
