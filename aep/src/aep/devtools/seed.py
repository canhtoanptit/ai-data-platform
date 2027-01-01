"""The development seed (`aep dev seed`): the rows the local stack and the test suite start from.

Idempotent. Run again, it adds no row; it puts back a seed row that was changed — a tenant moved out of
`active`, a seeded binding suppressed — and leaves everything else alone. `dev` and `test` only.

What it writes (WP-0.3):

- the tenants `acme` and `globex` (and the operator tenant, if it is neither), status `active`;
- in each, the tenant-plane bindings of 04 §2.3 for the `platform.*` permissions, `source = 'platform'` — a
  pack's own permissions arrive when the pack is enabled (WP-1.3), not from here;
- in the operator tenant only, the operator roles' bindings;
- in `globex`, a `role:platform_admin` binding of `platform.killswitch` that must have no effect, because
  `globex` is not the operator tenant (scenario S66);
- the machine caller `kb-sync-acme`, registered to `acme` (04 §3.8);
- the packs named in `AEP_PACKS_AUTOLOAD`, installed from `AEP_PACKS_DIR` and walked to `active` as
  `system:autoload` (WP-1.3), then enabled for `acme` only — in that order, because `tenant_packs.pack_id`
  has a foreign key to `domain_packs`. Enabling gives every default of the pack to its roles (`source =
  'pack'`), which is right for a development stack and why this seed is refused elsewhere. A name with no
  directory stops the seed, before anything is written. Once a pack is enabled for `acme` the seed leaves it
  alone: a default a person suppressed stays suppressed, and a second run writes nothing.
"""

from pathlib import Path

from sqlalchemy import null, or_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.clock import SystemClock
from aep.common.settings import Settings
from aep.common.types import ContractModel
from aep.observability.audit import AuditEmitter
from aep.registry.installer import PackAutoloadError, autoload_problem, build_registry
from aep.storage.engine import Engines
from aep.storage.session import control_session
from aep.storage.tables import role_bindings, service_clients, tenant_packs, tenants

SEED_ACTOR = "system:seed"
DEV_TENANTS: tuple[tuple[str, str], ...] = (("acme", "Acme"), ("globex", "Globex"))

# 04 §2.3, the platform permissions of the tenant-plane roles. The local seed binds the whole column for the
# development tenants so that the scenarios run (04 §2.3, last paragraph).
TENANT_PLANE_BINDINGS: tuple[tuple[str, str], ...] = (
    ("role:approver", "platform.approvals.decide"),
    ("role:collections_manager", "platform.approvals.decide"),
    ("role:data_steward", "platform.approvals.decide"),
    ("role:data_steward", "platform.understanding.review"),
    ("role:data_steward", "platform.quality.review"),
    ("role:data_steward", "platform.knowledge.review"),
    ("role:tenant_admin", "platform.tenant.admin"),
    ("role:access_admin", "platform.access.admin"),
    ("role:access_admin", "platform.subjects.lock"),
    ("role:auditor", "platform.audit.read"),
    ("role:auditor", "platform.guards.review"),
    # Development only: in production the tenant decides who holds it, with a second person (04 §2.3).
    ("role:auditor", "platform.requests.inspect"),
    ("role:usecase_owner", "platform.insights.read"),
    ("role:knowledge_publisher", "platform.knowledge.ingest"),
)

# Bound, and effective, only in the operator tenant (04 §2.3).
OPERATOR_BINDINGS: tuple[tuple[str, str], ...] = (
    ("role:platform_admin", "platform.registry.*"),
    ("role:platform_admin", "platform.killswitch"),
    ("role:platform_admin", "platform.tenants.manage"),
    ("role:registry_approver", "platform.registry.read"),
    ("role:registry_approver", "platform.registry.review"),
)

# Written straight into a tenant that is not the operator's, so that S66 has something to defeat: the
# permission resolver must ignore an operator permission bound outside the operator tenant.
IGNORED_OPERATOR_BINDING: tuple[str, str, str] = ("globex", "role:platform_admin", "platform.killswitch")

# The one tenant the development packs are enabled for: `globex` stays without them, which is what the
# discovery tests of two tenants look at.
PACK_TENANT = "acme"
PACK_ACTOR = "system:seed"

SERVICE_CLIENT: tuple[str, str, str] = (
    "kb-sync-acme",
    "acme",
    "Development pipeline that pushes documents and their readers to acme's knowledge sources",
)


class SeedReport(ContractModel):
    """Rows added or put back. A second run on an unchanged database reports zeros."""

    tenants: int
    role_bindings: int
    service_clients: int
    packs: int = 0  # releases installed by this run
    pack_enablements: int = 0  # packs enabled for `acme` by this run


def _bindings_for(tenant_id: str, operator_tenant: str) -> list[tuple[str, str]]:
    bindings = list(TENANT_PLANE_BINDINGS)
    if tenant_id == operator_tenant:
        bindings += OPERATOR_BINDINGS
    if tenant_id == IGNORED_OPERATOR_BINDING[0]:
        bindings.append(IGNORED_OPERATOR_BINDING[1:])
    return bindings


async def _seed_tenant(conn: AsyncConnection, tenant_id: str, display_name: str) -> int:
    # Puts back what the seed asserts — active, nothing pending — only where it differs, so that a second
    # run changes nothing.
    statement = (
        insert(tenants)
        .values(tenant_id=tenant_id, display_name=display_name, status="active", status_changed_by=SEED_ACTOR)
        .on_conflict_do_update(
            index_elements=[tenants.c.tenant_id],
            set_={
                "status": "active",
                "status_reason": "",
                "status_changed_by": SEED_ACTOR,
                "purge_after": null(),
                "purge_authorised": null(),
                "system": False,
            },
            where=or_(
                tenants.c.status != "active",
                tenants.c.purge_after.is_not(None),
                tenants.c.purge_authorised.is_not(None),
                tenants.c.system.is_(True),
            ),
        )
        .returning(tenants.c.tenant_id)
    )
    return len((await conn.execute(statement)).all())


async def _seed_bindings(conn: AsyncConnection, tenant_id: str, bindings: list[tuple[str, str]]) -> int:
    added = 0
    for principal, permission in bindings:
        statement = (
            insert(role_bindings)
            .values(
                tenant_id=tenant_id,
                principal=principal,
                permission=permission,
                source="platform",
                status="active",
                changed_by=SEED_ACTOR,
            )
            .on_conflict_do_update(
                index_elements=[
                    role_bindings.c.tenant_id,
                    role_bindings.c.principal,
                    role_bindings.c.permission,
                ],
                set_={"source": "platform", "status": "active", "changed_by": SEED_ACTOR},
                where=or_(role_bindings.c.source != "platform", role_bindings.c.status != "active"),
            )
            .returning(role_bindings.c.permission)
        )
        added += len((await conn.execute(statement)).all())
    return added


async def _seed_service_client(conn: AsyncConnection) -> int:
    client_id, tenant_id, purpose = SERVICE_CLIENT
    statement = (
        insert(service_clients)
        .values(client_id=client_id, tenant_id=tenant_id, purpose=purpose, changed_by=SEED_ACTOR)
        .on_conflict_do_update(
            index_elements=[service_clients.c.client_id],
            set_={"tenant_id": tenant_id, "status": "active", "changed_by": SEED_ACTOR},
            where=or_(service_clients.c.tenant_id != tenant_id, service_clients.c.status != "active"),
        )
        .returning(service_clients.c.client_id)
    )
    return len((await conn.execute(statement)).all())


async def _seed_packs(engines: Engines, settings: Settings) -> tuple[int, int]:
    """Install and enable the autoloaded packs. Returns (releases installed, packs enabled)."""
    if not settings.packs_autoload:
        return 0, 0
    clock = SystemClock()
    services = build_registry(engines, settings, clock, AuditEmitter(engines, clock=clock))
    report = await services.installer.autoload(settings.packs_dir, settings.packs_autoload)
    enabled = 0
    for pack in report.packs:
        if pack.outcome.startswith("skipped"):
            continue
        async with control_session(engines, PACK_TENANT) as conn:
            already = (
                await conn.execute(
                    tenant_packs.select().where(
                        tenant_packs.c.tenant_id == PACK_TENANT,
                        tenant_packs.c.pack_id == pack.pack_id,
                        tenant_packs.c.enabled.is_(True),
                    )
                )
            ).first()
        if already is None:
            await services.installer.enable(PACK_TENANT, pack.pack_id, PACK_ACTOR)
            enabled += 1
    installed = sum(1 for pack in report.packs if pack.outcome == "installed")
    return installed, enabled


async def seed(engines: Engines, settings: Settings) -> SeedReport:
    if settings.env not in ("dev", "test"):
        raise ValueError(f"the development seed runs only when AEP_ENV is dev or test, not {settings.env}")
    # Before any write: a typo in the list must leave the database as it was.
    problem = autoload_problem(Path(settings.packs_dir), settings.packs_autoload)
    if problem is not None:
        raise PackAutoloadError(problem)
    operator = settings.operator_tenant or "acme"
    names = dict(DEV_TENANTS)
    names.setdefault(operator, operator)

    # A tenant's row, its bindings and its machine callers are written in that tenant's own session: the
    # control role writes only the tenant its session names (03 §2.1, §3).
    added_tenants = added_bindings = added_clients = 0
    for tenant_id, display_name in names.items():
        async with control_session(engines, tenant_id) as conn:
            added_tenants += await _seed_tenant(conn, tenant_id, display_name)
            added_bindings += await _seed_bindings(conn, tenant_id, _bindings_for(tenant_id, operator))
            if tenant_id == SERVICE_CLIENT[1]:
                added_clients += await _seed_service_client(conn)

    packs, pack_enablements = await _seed_packs(engines, settings)
    return SeedReport(
        tenants=added_tenants,
        role_bindings=added_bindings,
        service_clients=added_clients,
        packs=packs,
        pack_enablements=pack_enablements,
    )
