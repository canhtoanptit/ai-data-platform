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
- the machine caller `kb-sync-acme`, registered to `acme` (04 §3.8).
"""

from sqlalchemy import null, or_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.settings import Settings
from aep.common.types import ContractModel
from aep.storage.engine import Engines
from aep.storage.session import control_session
from aep.storage.tables import role_bindings, service_clients, tenants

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


async def seed(engines: Engines, settings: Settings) -> SeedReport:
    if settings.env not in ("dev", "test"):
        raise ValueError(f"the development seed runs only when AEP_ENV is dev or test, not {settings.env}")
    operator = settings.operator_tenant or "acme"
    names = dict(DEV_TENANTS)
    names.setdefault(operator, operator)

    # The list of tenants and the machine callers are global: no tenant setting.
    async with control_session(engines) as conn:
        added_tenants = 0
        for tenant_id, display_name in names.items():
            added_tenants += await _seed_tenant(conn, tenant_id, display_name)
        added_clients = await _seed_service_client(conn)

    # Role bindings are tenant rows under row security: one session per tenant.
    added_bindings = 0
    for tenant_id in names:
        async with control_session(engines, tenant_id) as conn:
            added_bindings += await _seed_bindings(conn, tenant_id, _bindings_for(tenant_id, operator))

    return SeedReport(tenants=added_tenants, role_bindings=added_bindings, service_clients=added_clients)
