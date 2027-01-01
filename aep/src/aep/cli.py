"""The `aep` command. Subcommands are added by the work packages that own them."""

import asyncio
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, TypeVar

import typer

from aep import __version__
from aep.common.errors import PlatformError
from aep.common.settings import Settings, SettingsError, load_settings
from aep.devtools.seed import PACK_TENANT, SeedReport, seed
from aep.observability.audit import ChainAnchor, ChainVerification, verify_chain_report
from aep.storage.engine import Engines
from aep.storage.session import PLATFORM_TENANT, is_tenant_id, platform_session, tenant_session

if TYPE_CHECKING:
    from aep.runtime.container import Container

T = TypeVar("T")

app = typer.Typer(help="Agentic enterprise platform", no_args_is_help=True, add_completion=False)
db_app = typer.Typer(help="The platform database.", no_args_is_help=True)
audit_app = typer.Typer(help="The audit trail.", no_args_is_help=True)
dev_app = typer.Typer(help="Local development: dev and test only.", no_args_is_help=True)
app.add_typer(db_app, name="db")
app.add_typer(audit_app, name="audit")
app.add_typer(dev_app, name="dev")
registry_app = typer.Typer(help="Domain packs: validation and manifest schemas.", no_args_is_help=True)
pack_app = typer.Typer(help="Writing a domain pack.", no_args_is_help=True)
app.add_typer(registry_app, name="registry")
app.add_typer(pack_app, name="pack")
access_app = typer.Typer(help="Who may do what in a tenant.", no_args_is_help=True)
subjects_app = typer.Typer(help="Locks: the operator's break-glass (04 §5.3).", no_args_is_help=True)
tenants_app = typer.Typer(help="Tenants: their machine callers.", no_args_is_help=True)
service_client_app = typer.Typer(help="A tenant's machine callers (02 §21.5).", no_args_is_help=True)
app.add_typer(access_app, name="access")
app.add_typer(subjects_app, name="subjects")
app.add_typer(tenants_app, name="tenants")
tenants_app.add_typer(service_client_app, name="service-client")
policies_app = typer.Typer(help="The policy bundle OPA serves (04 §4.2).", no_args_is_help=True)
app.add_typer(policies_app, name="policies")
jobs_app = typer.Typer(help="The worker's periodic jobs (05 §14).", no_args_is_help=True)
app.add_typer(jobs_app, name="jobs")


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
    from aep.registry.installer import PackAutoloadError

    try:
        report = asyncio.run(_seed(settings))
    except PackAutoloadError as exc:
        typer.echo(f"refused: {exc}", err=True)
        raise typer.Exit(2) from None
    typer.echo(
        f"seed applied: {report.tenants} tenants, {report.role_bindings} role bindings, "
        f"{report.service_clients} service clients added or restored; "
        f"{report.packs} packs installed, {report.pack_enablements} enabled for {PACK_TENANT}"
    )


@registry_app.command("validate")
def registry_validate(
    directory: Annotated[Path, typer.Argument(help="The pack's directory.")],
    as_json: Annotated[bool, typer.Option("--json", help="Print the report as JSON.")] = False,
) -> None:
    """Validate a pack against every rule of 08 §12; exit 1 when there is an error. Warnings never fail it."""
    # Imported here: the registry is needed by this command only.
    from aep.planning.validator import ExampleChecker
    from aep.registry.loader import load_pack
    from aep.registry.validator import validate_pack

    settings = _settings()
    bundle = load_pack(directory)
    pack = bundle.of_kind("DomainPack")
    trusted = (
        bool(pack) and pack[0].model is not None and pack[0].model.spec.trust_tier == "trusted_in_process"
    )
    requested: Literal["trusted_in_process", "isolated_remote"] = (
        "trusted_in_process" if trusted else "isolated_remote"
    )
    report = validate_pack(
        bundle,
        platform_version=__version__,
        granted_tier=requested,
        existing={},
        internal_hosts=settings,
        plan_checker=ExampleChecker(),  # rule C10 in full: each plan example through the plan validator
    )
    if as_json:
        typer.echo(report.model_dump_json(indent=2))
    else:
        word = "valid" if report.valid else "invalid"
        typer.echo(f"{word}: {len(report.errors)} errors, {len(report.warnings)} warnings")
        for issue in report.issues:
            typer.echo(f"{issue.severity:7} {issue.rule:5} {issue.file} {issue.path}: {issue.message}")
        for line in report.info:
            typer.echo(f"info    {line}")
    if not report.valid:
        raise typer.Exit(1)


@registry_app.command("export-schemas")
def registry_export_schemas() -> None:
    """Write aep/schemas/manifests/<Kind>.json from the manifest models. Deterministic."""
    from aep.registry.schema_export import ReadOnlyPackageError, export_schemas

    try:
        written = export_schemas()
    except ReadOnlyPackageError as exc:
        typer.echo(f"refused: {exc}", err=True)
        raise typer.Exit(2) from None
    typer.echo(f"wrote {len(written)} schemas")


@pack_app.command("new")
def pack_new(
    pack_id: Annotated[str, typer.Argument(help="The pack id, e.g. collections_pack.")],
    directory: Annotated[Path, typer.Option(help="Where packs live.")] = Path("../domain_packs"),
) -> None:
    """Scaffold the directory of 08 §2 with a pack.yaml and nothing that would pass for finished work."""
    from aep.registry.scaffold import scaffold_pack

    try:
        target = scaffold_pack(directory, pack_id)
    except ValueError as exc:
        typer.echo(f"refused: {exc}", err=True)
        raise typer.Exit(2) from None
    typer.echo(f"created {target}")


# --- administration: the operator's command line (WP-1.5) ------------------------------------------------
# Run with the deployment's credentials, for when the API itself cannot be used (04 §5.3). The command line
# records `--actor` as `cli:<name>` and `--reason` in the same audit events the API writes; a lock it sets is
# an operator's (`source = operator`), and the one who set a lock — by this name — does not lift it.

_ACTOR = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]{0,99}")


def _tenant_option(tenant: str) -> str:
    if not is_tenant_id(tenant):
        typer.echo(f"refused: {tenant!r} is not a tenant id", err=True)
        raise typer.Exit(2)
    return tenant


def _actor_option(actor: str) -> str:
    if _ACTOR.fullmatch(actor) is None:
        typer.echo("refused: --actor is a name of letters, digits, '.', '_', '@' or '-'", err=True)
        raise typer.Exit(2)
    return actor


async def _in_container(settings: Settings, work: "Callable[[Container], Awaitable[T]]") -> T:
    from aep.runtime.container import build_container

    container = build_container(settings)
    try:
        return await work(container)
    finally:
        await container.aclose()


def _run(settings: Settings, work: "Callable[[Container], Awaitable[T]]") -> T:
    try:
        return asyncio.run(_in_container(settings, work))
    except PlatformError as exc:
        reason = exc.details.get("reason")
        typer.echo(f"refused: {exc.message}" + (f" ({reason})" if isinstance(reason, str) else ""), err=True)
        raise typer.Exit(2) from None


@access_app.command("bindings")
def access_bindings(tenant: Annotated[str, typer.Option(help="The tenant.")]) -> None:
    """List a tenant's role bindings: principal, permission, source, pack, status, and whether sensitive."""
    from aep.policies.scopes import is_sensitive

    tenant_id = _tenant_option(tenant)

    async def work(container: "Container") -> list[str]:
        catalogue = (await container.registry.cache.refresh()).catalogue
        async with container.admin.session(tenant_id) as conn:
            versions = await container.admin.repo.tenant_versions(conn, tenant_id)
            rows = await container.admin.repo.bindings(conn, tenant_id)
        if versions is None:
            raise PlatformError("resource.not_found", f"No tenant {tenant_id!r}.")
        lines = [f"bindings of {tenant_id}: version {versions.bindings_version}, {len(rows)} rows"]
        for row in rows:
            flag = "sensitive" if is_sensitive(row.permission, catalogue, tenant_id) else "-"
            lines.append(
                f"{row.principal:40} {row.permission:36} {row.source:12} {row.pack_id or '-':20} "
                f"{row.status:10} {flag}"
            )
        return lines

    for line in _run(_settings(), work):
        typer.echo(line)


@subjects_app.command("lock")
def subjects_lock(
    tenant: Annotated[str, typer.Option(help="The subject's tenant.")],
    subject: Annotated[str, typer.Option(help="The subject id (the token's `sub`).")],
    actor: Annotated[str, typer.Option(help="Who runs this; recorded as cli:<actor>.")],
    reason: Annotated[str, typer.Option(help="Why (10 to 500 characters); audited.")],
    cancel_running: Annotated[
        bool, typer.Option(help="Also cancel the subject's running workflows.")
    ] = False,
) -> None:
    """Lock a subject of any tenant (break-glass). Never refused because of who would remain."""
    from aep.auth.locks import AdminActor, LockResult

    tenant_id, name = _tenant_option(tenant), _actor_option(actor)

    async def work(container: "Container") -> LockResult:
        return await container.lock_service.lock(
            tenant_id, subject, reason, "operator", AdminActor.command_line(name), cancel_running
        )

    result = _run(_settings(), work)
    if not result.created:
        typer.echo(f"already locked: {subject} in {tenant_id} (lock {result.lock.lock_id})")
        return
    typer.echo(f"locked: {subject} in {tenant_id} (lock {result.lock.lock_id})")
    if result.leaves_no_administrator:
        typer.echo(
            f"warning: {tenant_id} has no administrator on record now; an operator can unlock", err=True
        )


@subjects_app.command("unlock")
def subjects_unlock(
    tenant: Annotated[str, typer.Option(help="The subject's tenant.")],
    subject: Annotated[str, typer.Option(help="The subject id (the token's `sub`).")],
    actor: Annotated[str, typer.Option(help="Who runs this; recorded as cli:<actor>.")],
    reason: Annotated[str, typer.Option(help="Why (10 to 500 characters); audited.")],
) -> None:
    """Lift a subject's lock (break-glass). Refused to whoever set it."""
    from aep.auth.locks import AdminActor
    from aep.storage.repositories.admin import LockRecord

    tenant_id, name = _tenant_option(tenant), _actor_option(actor)

    async def work(container: "Container") -> LockRecord:
        return await container.lock_service.unlock(
            tenant_id, subject, reason, AdminActor.command_line(name), operator=True
        )

    lifted = _run(_settings(), work)
    typer.echo(f"unlocked: {subject} in {tenant_id} (lock {lifted.lock_id})")


def _put_client(
    tenant: str,
    client: str,
    purpose: str | None,
    status: Literal["active", "disabled"],
    actor: str,
    reason: str,
) -> None:
    from aep.auth.locks import AdminActor
    from aep.storage.repositories.admin import ServiceClientRecord

    tenant_id, name = _tenant_option(tenant), _actor_option(actor)

    async def work(container: "Container") -> tuple[ServiceClientRecord, bool]:
        return await container.service_client_admin.put(
            tenant_id,
            client,
            purpose=purpose,
            status=status,
            actor=AdminActor.command_line(name),
            reason=reason,
        )

    row, created = _run(_settings(), work)
    word = "registered" if created else "changed"
    typer.echo(f"{word}: {row.client_id} of {row.tenant_id}, {row.status}")


@service_client_app.command("add")
def service_client_add(
    tenant: Annotated[str, typer.Option(help="The one tenant the client belongs to.")],
    client: Annotated[str, typer.Option(help="The identity provider's client id.")],
    purpose: Annotated[str, typer.Option(help="What it is for (10 to 200 characters).")],
    actor: Annotated[str, typer.Option(help="Who runs this; recorded as cli:<actor>.")],
    reason: Annotated[str, typer.Option(help="Why (10 to 500 characters); recorded in the audit event.")],
) -> None:
    """Register a machine caller to its tenant, or make an existing one of that tenant active again."""
    _put_client(tenant, client, purpose, "active", actor, reason)


@service_client_app.command("disable")
def service_client_disable(
    tenant: Annotated[str, typer.Option(help="The tenant the client belongs to.")],
    client: Annotated[str, typer.Option(help="The identity provider's client id.")],
    actor: Annotated[str, typer.Option(help="Who runs this; recorded as cli:<actor>.")],
    reason: Annotated[str, typer.Option(help="Why (10 to 500 characters); recorded in the audit event.")],
    purpose: Annotated[str | None, typer.Option(help="A new purpose, if it changed.")] = None,
) -> None:
    """Disable a machine caller: its tokens are refused as a locked subject within the cache time."""
    _put_client(tenant, client, purpose, "disabled", actor, reason)


# --- the policy bundle (WP-3.1) ----------------------------------------------------------------------------
# Build time only: the platform's rules and each pack's policy file, checked, then put where OPA reads them.
# Neither command needs the platform's settings: they read files and run the OPA command line.

_PLATFORM_POLICIES = Path("policies/platform")
_BUILT_POLICIES = Path("policies/build")
_PACKS = Path("../domain_packs")


def _policy_packs(packs_dir: Path) -> list[Path]:
    from aep.policies.bundle import packs_with_policies

    if not packs_dir.is_dir():
        typer.echo(f"refused: no packs directory at {packs_dir}", err=True)
        raise typer.Exit(2)
    return packs_with_policies(packs_dir)


@policies_app.command("build")
def policies_build(
    packs_dir: Annotated[Path, typer.Option(help="Where packs live.")] = _PACKS,
    out: Annotated[Path, typer.Option(help="The directory OPA serves.")] = _BUILT_POLICIES,
    platform_dir: Annotated[Path, typer.Option(help="The platform's rules.")] = _PLATFORM_POLICIES,
) -> None:
    """Build the bundle: the platform's rules, each pack's validated policy file and meta.rego; then
    `opa check --strict` and `opa test`. On any failure the previous bundle stays as it was."""
    from aep.policies.bundle import BundleError, OpaUnavailableError, build_bundle

    try:
        info = build_bundle(platform_dir, _policy_packs(packs_dir), out)
    except OpaUnavailableError as exc:
        typer.echo(f"refused: {exc}", err=True)
        raise typer.Exit(2) from None
    except BundleError as exc:
        typer.echo(f"not built, the previous bundle is unchanged: {exc}", err=True)
        raise typer.Exit(1) from None
    packs = ", ".join(f"{pack} {digest}" for pack, digest in sorted(info.pack_policies.items())) or "none"
    typer.echo(f"built {info.revision} in {out}: pack policies: {packs}")


@policies_app.command("test")
def policies_test(
    packs_dir: Annotated[Path, typer.Option(help="Where packs live.")] = _PACKS,
    platform_dir: Annotated[Path, typer.Option(help="The platform's rules.")] = _PLATFORM_POLICIES,
) -> None:
    """Build the bundle in a temporary directory — which holds each pack's policy and tests to rule SF9
    (its `opa check` and `opa test` with the allow-list's capabilities) and runs `opa check --strict` and
    `opa test` over the whole — and say what it found; nothing OPA serves is touched. Exit 1 on a failure."""
    import tempfile

    from aep.policies.bundle import BundleError, OpaUnavailableError, stage_bundle

    packs = _policy_packs(packs_dir)
    try:
        with tempfile.TemporaryDirectory(prefix="aep-policies-") as tmp:
            info = stage_bundle(platform_dir, packs, Path(tmp) / "bundle")
    except OpaUnavailableError as exc:
        typer.echo(f"refused: {exc}", err=True)
        raise typer.Exit(2) from None
    except BundleError as exc:
        typer.echo(f"failed: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"passed: the bundle ({info.revision}) and the policy tests of {len(packs)} packs")


@jobs_app.command("list")
def jobs_list() -> None:
    """List the jobs: name, interval, and the ops session each opens. Reads nothing but the code."""
    from aep.worker.jobs import JOBS

    for name, spec in sorted(JOBS.items()):
        typer.echo(f"{name:16} every {spec.interval_seconds:>4}s  ops session: {spec.ops_session or '-'}")


@jobs_app.command("run")
def jobs_run(
    name: Annotated[str, typer.Argument(help="The job's name, as `aep jobs list` shows it.")],
) -> None:
    """Run one job once against the configured database and print its counts."""
    from aep.worker.jobs import JOBS, JobContext

    spec = JOBS.get(name)
    if spec is None:
        typer.echo(f"no job {name!r}; `aep jobs list` shows them", err=True)
        raise typer.Exit(2)

    async def work(container: "Container") -> dict[str, int]:
        return await spec.fn(JobContext.of(container))

    counts = _run(_settings(), work)
    typer.echo(f"{name}: ok " + " ".join(f"{key}={value}" for key, value in sorted(counts.items())))
