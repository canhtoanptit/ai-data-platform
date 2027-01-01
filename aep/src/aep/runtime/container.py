"""The composition root (05 §1 "Dependency injection"): every adapter, built once.

`build_container(settings)` makes no network call: the pools connect on first use and the key set is fetched
for the first token. The container owns what it built — the `Engines`, the HTTP client the key set is fetched
with, the writer of the folded `auth.denied` events — and `aclose()` disposes them; the application's lifespan
runs the writer and calls `aclose()` on shutdown. Tests build a container
with fakes, or pass `keys=StaticJwksProvider(...)` and a fixed clock.

The administration of WP-1.5 is wired here because it crosses layers by ports: `ChangeService` (`policies`)
owns the kinds `role_bindings` and `settings`, and this module registers `pack_enable`, whose `apply` is the
installer's `enable` — `policies` never imports `registry`. `LockService` (`auth`) cancels the subject's held
changes and counts who remains through two callables, and stops running work through the
`WorkflowCanceller` port, whose placeholder cancels nothing until WP-5.2 builds durable workflows.
"""

from dataclasses import dataclass

import httpx
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.auth.denials import AuditDenialSink, DenialAuditor
from aep.auth.jwks import HttpJwksProvider, KeySetProvider
from aep.auth.locks import (
    IDENTITY_PROVIDER_CLIENTS,
    DatabaseLockLoader,
    LockCheck,
    LockService,
    ServiceClientAdmin,
)
from aep.auth.principal import IdentityRules
from aep.auth.service_clients import DatabaseServiceClientLoader, ServiceClientRegistry
from aep.auth.subjects import DatabaseSubjectWriter, SubjectRegistry
from aep.auth.tenant import TenantResolver
from aep.auth.tenant_settings import SessionTenantReader, TenantSettingsCache
from aep.auth.verifier import TokenVerifier
from aep.common.clock import Clock, SystemClock
from aep.common.ports import NoDurableWorkflows, PermissionCatalogue, WorkflowCanceller
from aep.common.settings import Settings
from aep.common.types import JsonValue
from aep.observability.audit import AuditEmitter
from aep.policies.bindings import IMPACT_WINDOW, ApplyActor, Problem, count_admin_holders, subject_principals
from aep.policies.changes import ACCESS_ADMIN, TENANTS_MANAGE, ChangeKind, ChangeService, Check
from aep.policies.permissions import DatabaseBindingReader, PermissionResolver
from aep.policies.scopes import sensitive_defaults
from aep.registry.installer import Confirmation, RegistryServices, build_registry
from aep.storage.engine import Engines
from aep.storage.repositories.admin import AdminStore
from aep.storage.repositories.tenants import TenantRepository


@dataclass
class Container:
    settings: Settings
    clock: Clock
    engines: Engines
    http: httpx.AsyncClient
    verifier: TokenVerifier
    service_clients: ServiceClientRegistry
    tenants: TenantSettingsCache
    tenant_resolver: TenantResolver
    identity_rules: IdentityRules
    locks: LockCheck
    subjects: SubjectRegistry
    audit: AuditEmitter
    denials: DenialAuditor
    permissions: PermissionResolver
    registry: RegistryServices
    admin: AdminStore
    changes: ChangeService
    lock_service: LockService
    service_client_admin: ServiceClientAdmin
    canceller: WorkflowCanceller

    async def aclose(self) -> None:
        await self.http.aclose()
        await self.engines.dispose()


def build_container(
    settings: Settings,
    *,
    clock: Clock | None = None,
    keys: KeySetProvider | None = None,
    engines: Engines | None = None,
) -> Container:
    clock = clock or SystemClock()
    engines = engines or Engines(settings)
    # No redirects: the key set comes from the configured URL or not at all (04 §3.1).
    http = httpx.AsyncClient(follow_redirects=False)
    algorithms = frozenset(settings.auth_algorithms)
    keys = keys or HttpJwksProvider(settings.auth_jwks_url, http, clock, allowed_algorithms=algorithms)
    verifier = TokenVerifier(
        keys,
        issuer=settings.auth_issuer,
        audience=settings.auth_audience,
        algorithms=algorithms,
        leeway_seconds=settings.auth_leeway_seconds,
        clock=clock,
    )
    service_clients = ServiceClientRegistry(
        DatabaseServiceClientLoader(engines),
        clock,
        allowed_clients=settings.auth_allowed_clients,
        cache_seconds=settings.subject_lock_cache_s,
    )
    tenants = TenantSettingsCache(SessionTenantReader(engines, TenantRepository(clock)), clock)
    audit = AuditEmitter(engines, clock=clock)
    # A binding change bumps the registry revision, and the resolver drops what it cached under the old one;
    # a change made in this process drops it at once.
    permissions = PermissionResolver(
        DatabaseBindingReader(engines), clock, settings, revision=lambda: registry.cache.revision
    )
    registry = build_registry(engines, settings, clock, audit, on_change=permissions.invalidate)
    locks = LockCheck(DatabaseLockLoader(engines), clock, cache_seconds=settings.subject_lock_cache_s)
    admin = AdminStore(engines)
    administration = build_administration(
        admin,
        settings,
        clock,
        audit,
        registry,
        permissions=permissions,
        tenants=tenants,
        locks=locks,
        service_clients=service_clients,
    )
    return Container(
        settings=settings,
        clock=clock,
        engines=engines,
        http=http,
        verifier=verifier,
        service_clients=service_clients,
        tenants=tenants,
        tenant_resolver=TenantResolver(
            tenants,
            service_clients,
            tenant_claim=settings.auth_tenant_claim,
            cell_region=settings.cell_region,
        ),
        identity_rules=IdentityRules.from_settings(settings),
        locks=locks,
        subjects=SubjectRegistry(
            DatabaseSubjectWriter(engines), clock, interval_seconds=settings.subject_seen_interval_s
        ),
        audit=audit,
        denials=DenialAuditor(AuditDenialSink(audit, engines), clock),
        permissions=permissions,
        registry=registry,
        admin=admin,
        changes=administration.changes,
        lock_service=administration.lock_service,
        service_client_admin=administration.service_client_admin,
        canceller=administration.canceller,
    )


@dataclass(frozen=True)
class Administration:
    changes: ChangeService
    lock_service: LockService
    service_client_admin: ServiceClientAdmin
    canceller: WorkflowCanceller


def build_administration(
    admin: AdminStore,
    settings: Settings,
    clock: Clock,
    audit: AuditEmitter,
    registry: RegistryServices,
    *,
    permissions: PermissionResolver,
    tenants: TenantSettingsCache,
    locks: LockCheck,
    service_clients: ServiceClientRegistry,
    canceller: WorkflowCanceller | None = None,
) -> Administration:
    """The services of WP-1.5 and the ports between them (05 §1)."""

    async def catalogue() -> PermissionCatalogue:
        # The registry as it is now: a binding is checked against the packs enabled this instant, not five
        # seconds ago.
        return (await registry.cache.refresh()).catalogue

    def bindings_changed(tenant_id: str) -> None:
        permissions.invalidate(tenant_id)
        registry.cache.invalidate()

    changes = ChangeService(
        admin,
        settings,
        clock,
        audit,
        catalogue=catalogue,
        on_bindings_changed=bindings_changed,
        on_settings_changed=tenants.invalidate,
    )
    changes.register("pack_enable", pack_enable_kind(admin, registry, clock))

    async def admins(conn: AsyncConnection, tenant_id: str) -> int:
        return await count_admin_holders(
            conn, tenant_id, settings=settings, now=clock.now(), repository=admin.repo
        )

    canceller = canceller or NoDurableWorkflows()
    lock_service = LockService(
        admin, clock, audit, locks, changes=changes, admins=admins, canceller=canceller
    )
    service_client_admin = ServiceClientAdmin(
        admin,
        clock,
        audit,
        service_clients,
        allowed_clients=settings.auth_allowed_clients,
        # The API's own audience and the identity provider's clients are never a tenant's machine (02 §21.5).
        reserved_clients={settings.auth_audience, *IDENTITY_PROVIDER_CLIENTS},
    )
    return Administration(changes, lock_service, service_client_admin, canceller)


def pack_enable_kind(admin: AdminStore, registry: RegistryServices, clock: Clock) -> ChangeKind:
    """Enabling a pack for a tenant (02 §21.3, kind `pack_enable`): asked for by an operator, held when the
    pack's defaults grant a sensitive permission, confirmed by the tenant's access administrator or a second
    operator, applied by `installer.enable`.

    The stored change names the release that was active when it was asked for; it is re-checked against the
    release active now, so a confirmation never enables a release nobody was shown.
    """

    async def recheck(conn: AsyncConnection, tenant_id: str, change: dict[str, JsonValue]) -> Check:
        snapshot = await registry.cache.refresh()
        pack_id = str(change.get("pack_id"))
        versions = await admin.repo.tenant_versions(conn, tenant_id)
        if versions is None:
            missing = Problem(
                rule=0, reason="not_found", message="No such tenant.", code="resource.not_found"
            )
            return Check([missing], False, 0)
        if snapshot.catalogue.active_release_id(pack_id) != change.get("release_id"):
            return Check([_moved()], False, versions.bindings_version)
        return Check([], bool(sensitive_defaults(pack_id, snapshot.catalogue)), versions.bindings_version)

    async def summarise(
        conn: AsyncConnection, tenant_id: str, change: dict[str, JsonValue]
    ) -> dict[str, JsonValue]:
        snapshot = await registry.cache.refresh()
        pack_id = str(change.get("pack_id"))
        facts = snapshot.pack(pack_id)
        sensitive = set(sensitive_defaults(pack_id, snapshot.catalogue))
        seen = await admin.repo.subjects_seen_since(conn, tenant_id, seen_since=clock.now() - IMPACT_WINDOW)
        holding = [subject_principals(subject) for subject in seen]

        def counted(principal: str) -> int:
            return sum(1 for principals in holding if principal in principals)

        defaults = list(snapshot.catalogue.default_bindings(pack_id))
        return {
            "pack_id": pack_id,
            "release_id": None if facts is None else facts.release_id,
            "version": None if facts is None else facts.version,
            "sensitive_defaults": [
                {"principal": d.principal, "permission": d.permission, "subjects": counted(d.principal)}
                for d in defaults
                if d in sensitive
            ],
            "defaults": [
                {"principal": d.principal, "permission": d.permission, "sensitive": d in sensitive}
                for d in defaults
            ],
        }

    async def apply(
        conn: AsyncConnection, tenant_id: str, change: dict[str, JsonValue], actor: ApplyActor
    ) -> dict[str, JsonValue]:
        # In the decision's own transaction (02 §21.3): the row, the defaults, the revision, the audit events
        # and the change's `applied` commit together or not at all. The caches drop after it commits.
        config = change.get("config")
        confirmed = (
            Confirmation(actor.subject_id, tuple(actor.chain), actor.change_id)
            if actor.change_id is not None
            else None
        )
        result = await registry.installer.enable(
            tenant_id,
            str(change.get("pack_id")),
            actor.requested_by,
            config=config if isinstance(config, dict) else None,
            conn=conn,
            confirmed=confirmed,
        )
        return {
            "pack_id": result.pack_id,
            "release_id": result.release_id,
            "version": result.version,
            "seeded": result.seeded,
        }

    return ChangeKind(
        permission=ACCESS_ADMIN,
        requester_permission=TENANTS_MANAGE,
        summarise=summarise,
        recheck=recheck,
        apply=apply,
        after_commit=lambda _tenant_id: registry.installer.changed(),
    )


def _moved() -> Problem:
    return Problem(
        rule=0,
        reason="release_moved",
        code="conflict.state",
        message="The pack's active release is not the one this change was asked for.",
    )
