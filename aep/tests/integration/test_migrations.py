"""Migrations (WP-0.3; 03 §2.2): from an empty database to head, and the Core tables against the result."""

import asyncio

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import MetaData, create_engine
from sqlalchemy.dialects import postgresql
from typer.testing import CliRunner

from aep.cli import app as cli
from aep.common.settings import Settings
from aep.storage import tables
from tests.support.db import (
    AEP_DIR,
    SCHEMAS,
    admin_conn_sync,
    alembic_config,
    drop_everything,
    reseed,
)

pytestmark = pytest.mark.integration


def _schemas_present() -> set[str]:
    with admin_conn_sync() as conn:
        rows = conn.execute("select nspname from pg_namespace where nspname = any(%s)", [list(SCHEMAS)])
        return {str(row[0]) for row in rows}


def _revision() -> str | None:
    with admin_conn_sync() as conn:
        if conn.execute("select to_regclass('public.alembic_version')").fetchone() == (None,):
            return None
        row = conn.execute("select version_num from public.alembic_version").fetchone()
        return None if row is None else str(row[0])


def test_upgrade_from_empty(db: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    config = alembic_config(db)
    head = ScriptDirectory.from_config(config).get_current_head()
    try:
        drop_everything()
        assert _schemas_present() == set() and _revision() is None

        # `aep db upgrade`, as a deployment runs it.
        monkeypatch.setenv("AEP_DB_MIGRATIONS_URL", db.db_migrations_url)
        result = CliRunner().invoke(cli, ["db", "upgrade", "--config", str(AEP_DIR / "alembic.ini")])
        assert result.exit_code == 0, result.output
        assert _revision() == head
        assert _schemas_present() == set(SCHEMAS)
        with admin_conn_sync() as conn:
            created = {
                f"{schema}.{name}"
                for schema, name in conn.execute(
                    "select table_schema, table_name from information_schema.tables"
                    " where table_schema = any(%s) and table_type = 'BASE TABLE'",
                    [list(SCHEMAS)],
                )
            }
            assert created == set(tables.metadata.tables)
            # The readable views of 03 §4.1 are views, not tables, and exist.
            views = {
                f"{schema}.{name}"
                for schema, name in conn.execute(
                    "select table_schema, table_name from information_schema.views"
                    " where table_schema = any(%s)",
                    [list(SCHEMAS)],
                )
            }
            assert views == {"control.capabilities", "control.tools", "control.agents"}
            assert conn.execute("select revision from control.registry_revision where id = 1").fetchone() == (
                0,
            )
            platform = conn.execute(
                "select status, system from control.tenants where tenant_id = '_platform'"
            ).fetchone()
            assert platform == ("active", True)

        command.upgrade(config, "head")  # nothing left to do: a second run changes nothing
        assert _revision() == head

        command.downgrade(config, "base")
        assert _schemas_present() == set() and _revision() is None
        command.upgrade(config, "head")
        assert _revision() == head
    finally:
        # Leave aep_test as the session found it: migrated and seeded.
        if _revision() != head:
            drop_everything()
            command.upgrade(config, "head")
        asyncio.run(reseed(db))


def test_upgrade_refuses_without_prerequisites(db: Settings) -> None:
    # The migrator cannot create an extension; the first statement of 0001 says what is missing instead.
    config = alembic_config(db)
    try:
        drop_everything()
        with admin_conn_sync() as conn:
            conn.execute("drop extension pg_trgm")
        with pytest.raises(RuntimeError, match="pg_trgm extension is missing"):
            command.upgrade(config, "head")
        assert _schemas_present() == set()  # one transaction: nothing was left half-made
    finally:
        with admin_conn_sync() as conn:
            conn.execute("create extension if not exists pg_trgm")
        drop_everything()
        command.upgrade(config, "head")
        asyncio.run(reseed(db))


def test_tables_match_definitions(db: Settings) -> None:
    engine = create_engine(db.db_migrations_url)
    reflected = MetaData()
    try:
        for schema in SCHEMAS:
            reflected.reflect(engine, schema=schema)
    finally:
        engine.dispose()
    assert set(reflected.tables) == set(tables.metadata.tables)
    dialect = postgresql.dialect()
    for name, defined in tables.metadata.tables.items():
        actual = reflected.tables[name]
        assert [c.name for c in defined.columns] == [c.name for c in actual.columns], name
        for column in defined.columns:
            other = actual.columns[column.name]
            where = f"{name}.{column.name}"
            assert column.nullable == other.nullable, where
            assert column.type.compile(dialect) == other.type.compile(dialect), where
        assert [c.name for c in defined.primary_key] == [c.name for c in actual.primary_key], name
