"""The `aep` command. Subcommands are added by the work packages that own them."""

import asyncio
from pathlib import Path
from typing import Annotated

import typer

from aep import __version__
from aep.common.errors import PlatformError
from aep.common.settings import Settings, SettingsError, load_settings
from aep.devtools.seed import SeedReport, seed
from aep.observability.audit import ChainAnchor, ChainVerification, verify_chain_report
from aep.storage.engine import Engines
from aep.storage.session import PLATFORM_TENANT, is_tenant_id, platform_session, tenant_session

app = typer.Typer(help="Agentic enterprise platform", no_args_is_help=True, add_completion=False)
db_app = typer.Typer(help="The platform database.", no_args_is_help=True)
audit_app = typer.Typer(help="The audit trail.", no_args_is_help=True)
dev_app = typer.Typer(help="Local development: dev and test only.", no_args_is_help=True)
app.add_typer(db_app, name="db")
app.add_typer(audit_app, name="audit")
app.add_typer(dev_app, name="dev")


@app.callback()
def main() -> None:
    """Keeps `version` a named subcommand even while it is the only one."""


@app.command()
def version() -> None:
    """Print the platform version."""
    typer.echo(__version__)


def _settings() -> Settings:
    """The settings of a command that touches the platform; a refusal is one line and exit status 2."""
    try:
        return load_settings()
    except SettingsError as exc:
        typer.echo(f"refused: {exc}", err=True)
        raise typer.Exit(2) from None


@db_app.command("upgrade")
def db_upgrade(
    revision: Annotated[str, typer.Option(help="Target revision.")] = "head",
    config: Annotated[Path, typer.Option(help="The Alembic configuration.")] = Path("alembic.ini"),
) -> None:
    """Migrate the database at AEP_DB_MIGRATIONS_URL (runs as aep_migrator)."""
    # Imported here: the migration machinery is needed by this command only.
    from alembic import command
    from alembic.config import Config

    if not config.is_file():
        typer.echo(f"no Alembic configuration at {config}; run from aep/ or pass --config", err=True)
        raise typer.Exit(2)
    alembic_config = Config(str(config))
    alembic_config.attributes["url"] = _settings().db_migrations_url
    command.upgrade(alembic_config, revision)


async def _verify(settings: Settings, tenant_id: str, anchor: ChainAnchor | None) -> ChainVerification:
    engines = Engines(settings)
    try:
        # The tenant's own session, on the request-path role: reading a trail needs nothing more.
        if tenant_id == PLATFORM_TENANT:
            async with platform_session(engines) as conn:
                return await verify_chain_report(conn, tenant_id, anchor=anchor)
        async with tenant_session(engines, tenant_id) as conn:
            return await verify_chain_report(conn, tenant_id, anchor=anchor)
    finally:
        await engines.dispose()


@audit_app.command("verify")
def audit_verify(
    tenant: Annotated[str, typer.Option(help="The tenant whose trail to check.")],
    anchor_seq: Annotated[int | None, typer.Option(help="seq of an anchor kept outside the DB.")] = None,
    anchor_hash: Annotated[str | None, typer.Option(help="event_hash of that anchor.")] = None,
) -> None:
    """Recompute a tenant's hash chain; exit 1 at the first row that does not verify (03 §9.1).

    With an anchor — the last (seq, event_hash) of an export — it also fails if that row is missing or
    different: the only way to find the newest rows removed, or the whole chain rewritten.
    """
    if tenant != PLATFORM_TENANT and not is_tenant_id(tenant):
        typer.echo(f"refused: {tenant!r} is not a tenant id", err=True)
        raise typer.Exit(2)
    if (anchor_seq is None) != (anchor_hash is None):
        typer.echo("refused: --anchor-seq and --anchor-hash go together", err=True)
        raise typer.Exit(2)
    anchor = None
    if anchor_seq is not None and anchor_hash is not None:
        try:
            anchor = ChainAnchor(seq=anchor_seq, event_hash=anchor_hash)
        except ValueError:
            typer.echo("refused: an anchor is a seq of 1 or more and a 64-character hex hash", err=True)
            raise typer.Exit(2) from None
    settings = _settings()
    try:
        result = asyncio.run(_verify(settings, tenant, anchor))
    except PlatformError as exc:
        typer.echo(f"refused: {exc.message}", err=True)
        raise typer.Exit(2) from exc
    if result.first_mismatch is not None:
        typer.echo(f"chain broken at seq {result.first_mismatch} (tenant {tenant})", err=True)
        raise typer.Exit(1)
    anchored = f", anchored at seq {anchor.seq}" if anchor is not None else ""
    typer.echo(f"chain ok: {result.events} events{anchored}")


async def _seed(settings: Settings) -> SeedReport:
    engines = Engines(settings)
    try:
        return await seed(engines, settings)
    finally:
        await engines.dispose()


@dev_app.command("seed")
def dev_seed() -> None:
    """Write the development tenants, bindings and service client. Idempotent."""
    settings = _settings()
    if settings.env not in ("dev", "test"):
        typer.echo(f"refused: the development seed runs only in dev and test, not {settings.env}", err=True)
        raise typer.Exit(2)
    report = asyncio.run(_seed(settings))
    typer.echo(
        f"seed applied: {report.tenants} tenants, {report.role_bindings} role bindings, "
        f"{report.service_clients} service clients added or restored"
    )
