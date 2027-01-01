"""Alembic environment: synchronous, psycopg, the whole upgrade in one transaction (03 §2.2).

The URL is `AEP_DB_MIGRATIONS_URL` (02 §19) unless the caller put one in `config.attributes["url"]` — which
`aep db upgrade` and the test suite do, from their own settings.
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from aep.common.settings import SettingsError, load_settings

config = context.config

# A programmatic caller (the CLI, the tests) keeps its own logging configuration.
if config.config_file_name is not None and config.attributes.get("configure_logging", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def _url() -> str:
    url = config.attributes.get("url")
    if url:
        return str(url)
    try:
        return load_settings().db_migrations_url
    except SettingsError as exc:
        raise SystemExit(f"aep: refusing to migrate: {exc}") from None


def run_migrations() -> None:
    if context.is_offline_mode():
        # apply_grants() asks the database which tables exist, so there is no SQL to print without one.
        raise SystemExit("offline mode (--sql) is not supported: apply_grants() reads the catalogue")
    engine = create_engine(_url(), poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=None, transactional_ddl=True)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


run_migrations()
