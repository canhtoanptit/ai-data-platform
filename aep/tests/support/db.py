"""The test database `aep_test` (WP-0.3, 00-plan §4): migrated from empty once per session, seeded, and
emptied between tests of everything but the seed rows.

Every tenant table is under *forced* row security, which holds its owner too, and no role but the purge role
may delete an audit row. So cleanup, and every test step that inserts a row directly or tampers with one,
goes through `admin_conn()`: a superuser connection to `aep_test` built from `AEP_TEST_ADMIN_DB_URL` — a
variable the test suite reads and no process does (02 §19). Isolation tests themselves connect as the
application roles, never as the owner or a superuser.

A database test never skips. A test that was asked for and could not run is a failure, on a laptop as in CI:
a run in which every database test skipped looks green and proves nothing. Without the variable the helper
uses the platform's own stack's superuser (the same default `make aep-test-int` supplies), so a bare
`pytest tests/integration/…` runs against the local stack; in CI (`CI` set) the variable must be set
explicitly (07 §6.2). An unreachable server fails the test and says what to start.
"""

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import NamedTuple, NoReturn
from urllib.parse import unquote, urlsplit

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg.conninfo import make_conninfo

from aep.common.settings import Settings
from aep.devtools.seed import DEV_TENANTS, MODEL_PROFILES, SERVICE_CLIENT, SeedReport, seed
from aep.storage.engine import Engines
from aep.storage.session import PLATFORM_TENANT

ADMIN_URL_VAR = "AEP_TEST_ADMIN_DB_URL"
TEST_DATABASE = "aep_test"  # never `aep` (00-plan rule 20)
SCHEMAS = ("control", "runtime", "knowledge", "audit", "evals")
AEP_DIR = Path(__file__).resolve().parents[2]
UP = "run `make aep-up`, then `make aep-test-int`"

# Rows the cleanup keeps; `reseed()` puts them back when a test changed one.
SEED_TENANTS: tuple[str, ...] = (PLATFORM_TENANT, *(tenant for tenant, _ in DEV_TENANTS))
SEED_SERVICE_CLIENT = SERVICE_CLIENT[0]
SEED_MODEL_PROFILES: tuple[str, ...] = tuple(name for name, _purpose, _pin in MODEL_PROFILES)
_KEPT_TABLES = frozenset(
    {
        "control.tenants",
        "control.role_bindings",
        "control.service_clients",
        "control.registry_revision",
        "control.model_profiles",
    }
)


class Server(NamedTuple):
    host: str
    port: int
    user: str
    password: str


def unavailable(reason: str) -> NoReturn:
    """Fail, never skip: a database test that cannot run has not passed."""
    pytest.fail(reason, pytrace=False)


def local_admin_url() -> str:
    """The platform's own Postgres superuser (deploy/compose/aep.yml, port 5440), as `make aep-test-int`
    builds it (development values). The variables are the platform's own: the root `.env` also holds the
    demonstration application's `POSTGRES_*`, which this never reads (07 §2.2)."""
    user = os.environ.get("AEP_PG_SUPERUSER") or "aep_admin"
    password = os.environ.get("AEP_PG_PASSWORD") or "aep_admin"
    port = os.environ.get("AEP_PG_PORT") or "5440"
    return f"postgresql://{user}:{password}@localhost:{port}/{TEST_DATABASE}"


def admin_server() -> Server:
    raw = os.environ.get(ADMIN_URL_VAR, "").strip()
    if not raw:
        if os.environ.get("CI"):
            unavailable(
                f"{ADMIN_URL_VAR} is not set: in CI the job names the Postgres service's superuser "
                "explicitly (07 §6.2)"
            )
        raw = local_admin_url()
    url = urlsplit(raw)
    return Server(
        host=url.hostname or "localhost",
        port=url.port or 5440,
        user=unquote(url.username or ""),
        password=unquote(url.password or ""),
    )


def admin_conninfo() -> str:
    # Always the test database, whatever database the variable names: cleanup must never reach another.
    server = admin_server()
    return make_conninfo(
        host=server.host,
        port=server.port,
        user=server.user,
        password=server.password,
        dbname=TEST_DATABASE,
        connect_timeout=3,
    )


@asynccontextmanager
async def admin_conn() -> AsyncIterator[psycopg.AsyncConnection[tuple[object, ...]]]:
    """A superuser connection to `aep_test`, autocommit. Bypasses row security: for setup and tampering."""
    conn = await psycopg.AsyncConnection.connect(admin_conninfo(), autocommit=True)
    try:
        yield conn
    finally:
        await conn.close()


@contextmanager
def admin_conn_sync() -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    with psycopg.connect(admin_conninfo(), autocommit=True) as conn:
        yield conn


NO_MODEL_GATEWAY = "http://127.0.0.1:9/v1"  # the discard port: nothing answers there


def database_settings() -> Settings:
    """`Settings` whose pools reach `aep_test` as the platform's own roles (development passwords)."""
    server = admin_server()

    def url(driver: str, role: str) -> str:
        return f"postgresql+{driver}://{role}:{role}@{server.host}:{server.port}/{TEST_DATABASE}"

    return Settings(
        env="test",
        db_runtime_url=url("asyncpg", "aep_app"),
        db_control_url=url("asyncpg", "aep_control"),
        db_ops_url=url("asyncpg", "aep_ops"),
        db_migrations_url=url("psycopg", "aep_migrator"),
        db_purge_url=url("asyncpg", "aep_purge"),
        # No integration or security test reaches a model gateway (plan rule 22): the container built from
        # these settings has the scripted `FakeModelGateway`, and the address is one where nothing listens, so
        # a test that builds the real client by mistake fails instead of quietly using the local stack's mock.
        model_gateway="fake",
        model_gateway_url=NO_MODEL_GATEWAY,
    )


def alembic_config(settings: Settings) -> Config:
    config = Config(str(AEP_DIR / "alembic.ini"))
    config.attributes["url"] = settings.db_migrations_url
    config.attributes["configure_logging"] = False
    return config


def drop_everything() -> None:
    """Back to the state `init-aep.sh` leaves: no schema of ours, no revision table; extensions kept."""
    with admin_conn_sync() as conn:
        conn.execute(f"drop schema if exists {', '.join(SCHEMAS)} cascade")
        conn.execute("drop table if exists public.alembic_version")


async def reseed(settings: Settings) -> SeedReport:
    """Re-run the idempotent development seed: puts back a seed row a test changed or removed."""
    engines = Engines(settings)
    try:
        return await seed(engines, settings)
    finally:
        await engines.dispose()


def prepare_database() -> Settings:
    settings = database_settings()
    try:
        with admin_conn_sync() as conn:
            conn.execute("select 1")
    except psycopg.OperationalError as exc:
        server = admin_server()
        unavailable(
            f"postgres database {TEST_DATABASE} unreachable at {server.host}:{server.port} — {UP} ({exc})"
        )
    # From empty every session, so that the migration under test is the one applied.
    drop_everything()
    command.upgrade(alembic_config(settings), "head")
    asyncio.run(reseed(settings))
    return settings


def clean() -> None:
    """Empty every table of the platform's schemas except the seed rows."""
    with admin_conn_sync() as conn:
        tables = [
            str(row[0])
            for row in conn.execute(
                "select quote_ident(n.nspname) || '.' || quote_ident(c.relname)"
                " from pg_class c join pg_namespace n on n.oid = c.relnamespace"
                " where c.relkind in ('r', 'p') and n.nspname = any(%s) order by 1",
                [list(SCHEMAS)],
            )
        ]
        with conn.transaction():
            others = [table for table in tables if table not in _KEPT_TABLES]
            if others:
                conn.execute(f"truncate {', '.join(others)}")
            # One row, created by the migration: a test starts from revision 0, never from none.
            conn.execute("update control.registry_revision set revision = 0, updated_at = now()")
            seed_tenants = [list(SEED_TENANTS)]
            # Children first: the foreign keys to control.tenants restrict (03 §3).
            conn.execute(
                "delete from control.role_bindings where source <> 'platform' or tenant_id <> all(%s)",
                seed_tenants,
            )
            conn.execute(
                "delete from control.service_clients where client_id <> %s or tenant_id <> all(%s)",
                [SEED_SERVICE_CLIENT, list(SEED_TENANTS)],
            )
            # The operator tenant of the test settings is `acme`, one of the development tenants.
            conn.execute("delete from control.tenants where tenant_id <> all(%s)", seed_tenants)
            # The seven profiles of the seed stay; one a test added goes (WP-2.2).
            conn.execute(
                "delete from control.model_profiles where name <> all(%s)", [list(SEED_MODEL_PROFILES)]
            )


def sqlstate(exc: BaseException) -> str | None:
    """The SQLSTATE of a database error raised through SQLAlchemy (asyncpg) or psycopg."""
    orig = getattr(exc, "orig", exc)
    return getattr(orig, "sqlstate", None)


# The SQLSTATEs the isolation tests expect. 42501 covers both a missing privilege and a row a policy refused;
# the message tells them apart.
INSUFFICIENT_PRIVILEGE = "42501"
CHECK_VIOLATION = "23514"
QUERY_CANCELED = "57014"


async def make_purgeable(
    conn: psycopg.AsyncConnection[tuple[object, ...]],
    tenant_id: str,
    *,
    status: str = "offboarding",
    purge_after: str = "-1 day",
    authorised_ago: str | None = "0 seconds",
) -> None:
    """Put a tenant row in the state `control.purge_allowed` reads, through the superuser connection.

    Intervals are relative to the database's `now()`; `authorised_ago=None` leaves no authorisation.
    """
    await conn.execute(
        "update control.tenants set status = %s, purge_after = now() + %s::interval,"
        " purge_authorised = case when %s::text is null then null else jsonb_build_object("
        "'change_id', 'chg_test', 'requested_by', 'sub:requester', 'confirmed_by', 'sub:confirmer',"
        " 'at', now() - %s::interval) end"
        " where tenant_id = %s",
        [status, purge_after, authorised_ago, authorised_ago, tenant_id],
    )


async def insert_subject(
    conn: psycopg.AsyncConnection[tuple[object, ...]], tenant_id: str, subject_id: str
) -> None:
    await conn.execute(
        "insert into runtime.subjects (tenant_id, subject_id, subject_type) values (%s, %s, 'user')",
        [tenant_id, subject_id],
    )


async def insert_raw_audit_row(
    conn: psycopg.AsyncConnection[tuple[object, ...]], tenant_id: str, seq: int
) -> None:
    """An audit row written past the emitter (its hashes are placeholders): for privilege tests only."""
    await conn.execute(
        "insert into audit.audit_events (event_id, tenant_id, seq, event_type, outcome, actor, prev_hash,"
        " event_hash) values (%s, %s, %s, 'auth.denied', 'denied', '[]', %s, %s)",
        [f"aud_test_{tenant_id}_{seq}", tenant_id, seq, "0" * 64, "f" * 64],
    )


async def count(conn: psycopg.AsyncConnection[tuple[object, ...]], sql: str, *params: object) -> int:
    cursor = await conn.execute(sql, list(params))
    row = await cursor.fetchone()
    assert row is not None
    return int(str(row[0]))
