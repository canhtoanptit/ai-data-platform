"""`/v1/admin`: a tenant's administration and the operator's (02 §6, §21; 04 §4.7).

Every route here follows three rules before anything else (05 §2.1). A machine administers nothing — a
service subject is refused on every route but the lock, by the policy engine (`machine_refusal`,
`service.not_permitted`). A write by a person needs a recent sign-in (`require_recent_sign_in`, `401
auth.step_up_required`). And the tenant a call is about is the caller's own: another tenant's path is `404`,
indistinguishable from a tenant that does not exist — except for an operator on the routes 02 §6 marks
*operator*, who names any tenant in the path or with `?tenant_id=` (which anyone else's call ignores). An
operator reads administrative state — settings, bindings' versions, subjects and their locks, held changes,
service clients — never a tenant's content.

Whether the caller may is the policy engine's decision (WP-3.1), asked with the actions of 02 §12.3 on the
tenant acted on — never the caller's by default — after the tenant was resolved, so a `404` is never turned
into a `403`. The rules that must hold whatever decides the permission — a change is not decided by its
requester, nobody locks or unlocks themselves, the locker does not unlock — stay in the services
(`aep.policies.changes`, `aep.auth.locks`); the engine's `change.self`, `change.not_requester` and `lock.self`
are the second line.

What opens something waits for a second person (`202` with a `change_id`): a sensitive grant or restoration,
a loosening of a security setting, enabling a pack whose defaults grant a sensitive permission. What closes
something takes effect at once: a removal, a suppression, a tightening, a capability switched off, a lock.

`POST /v1/admin/tenants` is a development and test placeholder — it inserts an `active` tenant, skips the
residency check and the provisioning checklist, and is `404` in every other environment, before any
authentication. WP-7.7 replaces it with the full procedure.
"""

from collections.abc import Callable
from datetime import timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, Header, Path, Query, Request, Response
from pydantic import Field

from aep.api.body import StrictBody, StrictJsonRoute
from aep.api.deps import (
    ActedOnPath,
    ActedOnQuery,
    ContainerDep,
    CtxDep,
    is_operator_caller,
    machine_refusal,
    require_in_tenant,
    require_own_tenant,
    require_permission,
    require_recent_sign_in,
    tenant_action,
)
from aep.auth.locks import AdminActor
from aep.common.clock import format_timestamp
from aep.common.errors import PlatformError
from aep.common.types import (
    ContractModel,
    JsonValue,
    RequestContext,
    TrimmedComment,
    TrimmedPurpose,
    TrimmedReason,
)
from aep.observability.audit import AuditEvent
from aep.policies.bindings import BindingChange
from aep.policies.changes import Applied, ChangeView, DryRun, Held, OwnChangeView
from aep.policies.resources import owned_resource, platform_resource, tenant_resource
from aep.policies.scopes import has_permission, is_sensitive
from aep.policies.settings_rules import classify_patch, mask_settings, patched
from aep.storage.repositories.admin import LockRecord, ServiceClientRecord
from aep.storage.repositories.tenants import Tenant, TenantRepository
from aep.storage.session import control_session, is_tenant_id

router = APIRouter(prefix="/v1/admin", tags=["admin"], route_class=StrictJsonRoute)

# Who set a lock or lifted it, for the record (`by_tenant`): the engine has already decided the caller may.
ACCESS_ADMIN = "platform.access.admin"
SUBJECTS_LOCK = "platform.subjects.lock"

# A subject id is the identity provider's `sub`: Keycloak's are UUIDs; any reasonable id is accepted.
SUBJECT_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,199}$"
SubjectId = Annotated[str, Path(pattern=SUBJECT_ID_PATTERN)]
Recent = Depends(require_recent_sign_in)
# The public reason of the routes whose WP-1.5 check was one "is this an operator?" (aep.policies.service).
OPERATOR_ONLY = "scope.operator_only"
# What every tenant shares, for the operator's routes that name no tenant (02 §12.3 `tenants.manage`).
OperatorPlane = Depends(
    require_permission("tenants.manage", lambda _ctx, _request: platform_resource("tenant"))
)


def _machines_refused(action: str) -> Any:
    return Depends(machine_refusal(action))


# --- answers ---------------------------------------------------------------------------------------------


class TenantItem(ContractModel):
    tenant_id: str
    display_name: str
    status: str
    status_reason: str
    status_changed_at: str
    purge_after: str | None
    data_residency: str
    provisioning: list[JsonValue]


class CreateTenant(StrictBody):
    tenant_id: str
    display_name: str = Field(min_length=1, max_length=200)


class PackSwitch(StrictBody):
    enabled: bool
    config: dict[str, JsonValue] | None = None


class PackState(ContractModel):
    tenant_id: str
    pack_id: str
    enabled: bool
    release_id: str | None = None
    version: str | None = None
    seeded: int = 0


class HeldAnswer(ContractModel):
    """`202`: the change waits for a second person (02 §21.3)."""

    change_id: str
    expires_at: str
    summary: dict[str, JsonValue]


class DryRunAnswer(ContractModel):
    """`?dry_run=true`: what the real call would do, having changed nothing (02 §21.3)."""

    would: Literal["apply", "hold"]
    summary: dict[str, JsonValue]


class BindingView(ContractModel):
    principal: str
    permission: str
    source: str
    pack_id: str | None
    status: str
    sensitive: bool
    changed_by: str
    changed_at: str


class BindingsAnswer(ContractModel):
    version: int
    bindings: list[BindingView]


class BindingsApplied(ContractModel):
    version: int


class SettingsAnswer(ContractModel):
    settings: dict[str, JsonValue]
    settings_version: int


class CapabilitySwitch(StrictBody):
    enabled: bool
    reason: TrimmedReason


class CapabilityState(ContractModel):
    tenant_id: str
    capability_id: str
    enabled: bool
    reason: str
    updated_by: str
    updated_at: str


class DecisionBody(StrictBody):
    decision: Literal["approve", "reject", "cancel"]
    comment: TrimmedComment = ""


class SubjectView(ContractModel):
    subject_id: str
    subject_type: str
    username: str | None
    roles: list[str]
    groups: list[str]
    first_seen_at: str
    last_seen_at: str
    locked: bool


class SubjectsAnswer(ContractModel):
    items: list[SubjectView]
    next_cursor: str | None


class LockBody(StrictBody):
    reason: TrimmedReason
    cancel_running: bool = False


class UnlockBody(StrictBody):
    reason: TrimmedReason


class LockView(ContractModel):
    lock_id: str
    tenant_id: str
    subject_id: str
    source: str
    reason: str
    locked_by: str
    locked_at: str
    lifted_by: str | None
    lifted_at: str | None
    lift_reason: str | None


class LockAnswer(LockView):
    created: bool
    leaves_no_administrator: bool
    changes_cancelled: int
    workflows_cancelled: int


class ServiceClientBody(StrictBody):
    purpose: TrimmedPurpose | None = None  # needed to register a new client
    status: Literal["active", "disabled"] = "active"


class ServiceClientView(ContractModel):
    client_id: str
    purpose: str
    status: str
    changed_by: str
    changed_at: str
    created_at: str


class ServiceClientAnswer(ServiceClientView):
    created: bool


def _tenant(row: Tenant) -> TenantItem:
    return TenantItem(
        tenant_id=row.tenant_id,
        display_name=row.display_name,
        status=row.status,
        status_reason=row.status_reason,
        status_changed_at=format_timestamp(row.status_changed_at),
        purge_after=None if row.purge_after is None else format_timestamp(row.purge_after),
        data_residency=row.data_residency,
        provisioning=row.provisioning,
    )


def _lock(row: LockRecord) -> dict[str, str | None]:
    return {
        "lock_id": row.lock_id,
        "tenant_id": row.tenant_id,
        "subject_id": row.subject_id,
        "source": row.source,
        "reason": row.reason,
        "locked_by": row.locked_by,
        "locked_at": format_timestamp(row.locked_at),
        "lifted_by": row.lifted_by,
        "lifted_at": None if row.lifted_at is None else format_timestamp(row.lifted_at),
        "lift_reason": row.lift_reason,
    }


def _client(row: ServiceClientRecord) -> dict[str, str]:
    return {
        "client_id": row.client_id,
        "purpose": row.purpose,
        "status": row.status,
        "changed_by": row.changed_by,
        "changed_at": format_timestamp(row.changed_at),
        "created_at": format_timestamp(row.created_at),
    }


def _answer[A: ContractModel](
    outcome: Applied | Held | DryRun, response: Response, applied: Callable[[dict[str, JsonValue]], A]
) -> A | HeldAnswer | DryRunAnswer:
    if isinstance(outcome, Held):
        response.status_code = 202
        return HeldAnswer(
            change_id=outcome.change_id,
            expires_at=format_timestamp(outcome.expires_at),
            summary=outcome.summary,
        )
    if isinstance(outcome, DryRun):
        return DryRunAnswer(would=outcome.would, summary=outcome.summary)
    return applied(outcome.result)


def _actor(ctx: RequestContext) -> AdminActor:
    return AdminActor(
        id=ctx.principal.subject_id, chain=tuple(ctx.actor_chain), subject_id=ctx.principal.subject_id
    )


async def dev_and_test_only(request: Request) -> None:
    """First in line on the placeholder: outside dev and test the route is not there, for anyone."""
    if request.app.state.settings.env not in ("dev", "test"):
        raise PlatformError("resource.not_found")


# --- tenants (WP-1.3) --------------------------------------------------------------------------------------


@router.get("/tenants", dependencies=[OperatorPlane])
async def list_tenants(container: ContainerDep) -> list[TenantItem]:
    async with control_session(container.engines) as conn:
        return [_tenant(row) for row in await TenantRepository(container.clock).list(conn)]


@router.post(
    "/tenants",
    status_code=201,
    dependencies=[Depends(dev_and_test_only), OperatorPlane, Recent],
)
async def create_tenant(body: CreateTenant, container: ContainerDep) -> TenantItem:
    if not is_tenant_id(body.tenant_id):
        raise PlatformError("request.invalid", "Not a tenant id.", details={"reason": "tenant_id"})
    # In the new tenant's own session: the control role writes only the tenant its session names (03 §3).
    async with control_session(container.engines, body.tenant_id) as conn:
        created = await TenantRepository(container.clock).create(
            conn, body.tenant_id, body.display_name, status="active"
        )
    return _tenant(created)


@router.put(
    "/tenants/{tenant_id}/packs/{pack_id}", dependencies=[_machines_refused("tenants.manage"), Recent]
)
async def switch_pack(
    tenant_id: str, pack_id: str, body: PackSwitch, ctx: CtxDep, container: ContainerDep, response: Response
) -> PackState | HeldAnswer:
    """Enabling is the operator's act, held for the tenant's access administrator or a second operator when a
    default grants a sensitive permission (kind `pack_enable`); disabling is the tenant's own, at once."""
    if not is_tenant_id(tenant_id):
        raise PlatformError("resource.not_found")
    principal = ctx.principal
    operator = is_operator_caller(principal, container.settings.operator_tenant)
    installer = container.registry.installer
    # A tenant that does not exist is `404` to an operator, enabling or disabling, before anything is asked:
    # nothing to decide, nothing recorded (02 §12.5). Anyone else meets the engine (enabling) or the `404` of
    # another tenant's path (disabling) below, whether the tenant exists or not.
    if (
        operator
        and tenant_id != principal.tenant_id
        and await container.tenants.get_tenant(tenant_id) is None
    ):
        raise PlatformError("resource.not_found")
    if body.enabled:
        # The operator's act on the tenant named (02 §12.3): from anyone else `scope.operator_only`.
        await container.policy.require(
            "tenants.manage", tenant_resource(tenant_id), ctx, refused_as=OPERATOR_ONLY
        )
        # The release active now is the one a second person is shown and the one that is enabled: it is
        # stored with the change and compared again when the change is confirmed.
        snapshot = await container.registry.cache.refresh()
        change: dict[str, JsonValue] = {
            "pack_id": pack_id,
            "release_id": snapshot.catalogue.active_release_id(pack_id),
            "config": body.config,
        }
        outcome = await container.changes.submit("pack_enable", change, ctx, tenant_id)

        def state(result: dict[str, JsonValue]) -> PackState:
            seeded = result.get("seeded")
            return PackState(
                tenant_id=tenant_id,
                pack_id=pack_id,
                enabled=True,
                release_id=str(result.get("release_id")),
                version=str(result.get("version")),
                seeded=seeded if isinstance(seeded, int) else 0,
            )

        answer = _answer(outcome, response, state)
        assert not isinstance(answer, DryRunAnswer)
        return answer
    if not operator and tenant_id != principal.tenant_id:
        raise PlatformError("resource.not_found")  # another tenant's path is not there for this caller
    # Disabling is the tenant's own (`tenant.admin`) or an operator's (`tenants.manage`).
    action = "tenants.manage" if operator else "tenant.admin"
    await container.policy.require(action, tenant_resource(tenant_id), ctx)
    await installer.disable(tenant_id, pack_id, principal.subject_id)
    return PackState(tenant_id=tenant_id, pack_id=pack_id, enabled=False)


# --- settings ----------------------------------------------------------------------------------------------


IF_MATCH_DIGITS = 18  # fits a signed 64-bit integer, whatever the digits (02 §5)


def _if_match(value: str | None) -> int:
    """`If-Match: <settings_version>` (an entity tag's quotes and `W/` are tolerated): 1 to 18 digits. Missing
    or anything else is `422`, reason `if_match`."""
    raw = (value or "").strip().removeprefix("W/").strip('"')
    if not raw.isascii() or not raw.isdigit() or len(raw) > IF_MATCH_DIGITS:
        raise PlatformError(
            "request.invalid",
            "A settings change needs If-Match: the settings_version it was made against.",
            details={"reason": "if_match"},
        )
    return int(raw)


@router.get("/tenants/{tenant_id}/settings", dependencies=[_machines_refused("tenant.admin")])
async def get_settings(acted: ActedOnPath, ctx: CtxDep, container: ContainerDep) -> SettingsAnswer:
    await require_in_tenant(container, ctx, acted, "tenant.admin")
    async with container.admin.session(acted.tenant_id) as conn:
        versions = await container.admin.repo.tenant_versions(conn, acted.tenant_id)
    if versions is None:
        raise PlatformError("resource.not_found")
    _, current, _ = patched(versions.settings, {})
    return SettingsAnswer(
        settings=mask_settings(current.model_dump(mode="json")), settings_version=versions.settings_version
    )


@router.patch("/tenants/{tenant_id}/settings", dependencies=[_machines_refused("tenant.admin"), Recent])
async def patch_settings(
    acted: ActedOnPath,
    ctx: CtxDep,
    container: ContainerDep,
    response: Response,
    patch: Annotated[dict[str, JsonValue], Body()],
    if_match: Annotated[str | None, Header()] = None,
    dry_run: bool = False,
) -> SettingsAnswer | HeldAnswer | DryRunAnswer:
    """A JSON merge patch of `TenantSettings` against `If-Match` (02 §21.3). The operator's keys are an
    operator's and apply at once; the tenant's ordinary keys and tightenings apply at once; any other change
    to a security key waits for a second person. A patch is applied or held whole, by its most demanding key;
    one that mixes the operator's keys and the tenant's is `422`."""
    expected = _if_match(if_match)
    # May this caller change this tenant's settings at all — before the version is compared, so that a caller
    # without the permission learns nothing about it.
    asked = tenant_action(acted, "tenant.admin")
    await require_in_tenant(container, ctx, acted, "tenant.admin")
    async with container.admin.session(acted.tenant_id) as conn:
        versions = await container.admin.repo.tenant_versions(conn, acted.tenant_id)
    if versions is None:
        raise PlatformError("resource.not_found")
    if versions.settings_version != expected:
        raise PlatformError(
            "conflict.state", "The settings were changed since they were read.", details={"reason": "stale"}
        )
    _, old, new = patched(versions.settings, patch)
    # The operator's keys are an operator's (`tenants.manage`); every other key is the tenant's own
    # (`tenant.admin`, which an operator holds in its own tenant only). Asked again only when it differs.
    operator_keys = classify_patch(old, new) == "operator"
    needed = "tenants.manage" if operator_keys else "tenant.admin"
    if needed != asked:
        refused_as = OPERATOR_ONLY if operator_keys else None
        await container.policy.require(needed, tenant_resource(acted.tenant_id), ctx, refused_as=refused_as)
    outcome = await container.changes.submit(
        "settings", {"patch": patch, "settings_version": expected}, ctx, acted.tenant_id, dry_run=dry_run
    )

    def applied(result: dict[str, JsonValue]) -> SettingsAnswer:
        settings, version = result["settings"], result["settings_version"]
        assert isinstance(settings, dict) and isinstance(version, int)
        return SettingsAnswer(settings=settings, settings_version=version)

    return _answer(outcome, response, applied)


# --- the tenant's capability switch ------------------------------------------------------------------------


@router.put(
    "/tenants/{tenant_id}/capabilities/{capability_id}",
    dependencies=[_machines_refused("tenant.admin"), Recent],
)
async def switch_capability(
    tenant_id: Annotated[str, Depends(require_own_tenant)],
    capability_id: str,
    body: CapabilitySwitch,
    ctx: CtxDep,
    container: ContainerDep,
) -> CapabilityState:
    """The tenant's own stop for one capability of a pack it has enabled (04 §6.3). `enabled: true` only
    undoes an earlier `false`: a tenant switches back on only what it switched off itself."""
    await container.policy.require("tenant.admin", tenant_resource(tenant_id), ctx)
    snapshot = await container.registry.cache.refresh()
    capability = snapshot.capability(capability_id)
    if capability is None or capability.pack_id not in snapshot.enabled_packs(tenant_id):
        raise PlatformError("resource.not_found")
    repo = container.admin.repo
    now = container.clock.now()
    async with container.admin.session(tenant_id) as conn:
        existing = await repo.override(conn, tenant_id, capability_id)
        if body.enabled and (existing is None or existing.enabled):
            raise PlatformError(
                "conflict.state",
                "Only a capability the tenant switched off can be switched on.",
                details={"reason": "not_switched_off"},
            )
        row = await repo.set_override(
            conn,
            tenant_id=tenant_id,
            capability_id=capability_id,
            enabled=body.enabled,
            reason=body.reason.strip(),
            actor=ctx.principal.subject_id,
            now=now,
        )
        revision = await repo.bump_registry_revision(conn, now)
        await container.audit.emit(
            conn,
            AuditEvent(
                tenant_id=tenant_id,
                event_type="tenant.capability_switched",
                outcome="success",
                actor=list(ctx.actor_chain),
                subject_id=ctx.principal.subject_id,
                capability_id=capability_id,
                target={"type": "capability", "id": capability_id},
                details={
                    "capability_id": capability_id,
                    "pack_id": capability.pack_id,
                    "enabled": body.enabled,
                    "reason": row.reason,
                    "registry_revision": revision,
                },
            ),
        )
    container.registry.cache.invalidate()
    return CapabilityState(
        tenant_id=tenant_id,
        capability_id=capability_id,
        enabled=row.enabled,
        reason=row.reason,
        updated_by=row.updated_by,
        updated_at=format_timestamp(row.updated_at),
    )


# --- role bindings -----------------------------------------------------------------------------------------


@router.get("/tenants/{tenant_id}/role-bindings", dependencies=[_machines_refused("access.admin")])
async def get_role_bindings(
    tenant_id: Annotated[str, Depends(require_own_tenant)], ctx: CtxDep, container: ContainerDep
) -> BindingsAnswer:
    await container.policy.require("access.admin", tenant_resource(tenant_id), ctx)
    catalogue = (await container.registry.cache.refresh()).catalogue
    async with container.admin.session(tenant_id) as conn:
        versions = await container.admin.repo.tenant_versions(conn, tenant_id)
        rows = await container.admin.repo.bindings(conn, tenant_id)
    if versions is None:
        raise PlatformError("resource.not_found")
    return BindingsAnswer(
        version=versions.bindings_version,
        bindings=[
            BindingView(
                principal=row.principal,
                permission=row.permission,
                source=row.source,
                pack_id=row.pack_id,
                status=row.status,
                sensitive=is_sensitive(row.permission, catalogue, tenant_id),
                changed_by=row.changed_by,
                changed_at=format_timestamp(row.changed_at),
            )
            for row in rows
        ],
    )


@router.post("/tenants/{tenant_id}/role-bindings", dependencies=[_machines_refused("access.admin"), Recent])
async def change_role_bindings(
    tenant_id: Annotated[str, Depends(require_own_tenant)],
    body: BindingChange,
    ctx: CtxDep,
    container: ContainerDep,
    response: Response,
    dry_run: bool = False,
) -> BindingsApplied | HeldAnswer | DryRunAnswer:
    """A set of additions, removals, suppressions and restorations against `base_version` (02 §21.2): `200`
    applied, `202` held for a second person, or the refusal of the first rule that fails."""
    await container.policy.require("access.admin", tenant_resource(tenant_id), ctx)
    outcome = await container.changes.submit(
        "role_bindings", body.model_dump(mode="json"), ctx, tenant_id, dry_run=dry_run
    )

    def applied(result: dict[str, JsonValue]) -> BindingsApplied:
        version = result["version"]
        assert isinstance(version, int)
        return BindingsApplied(version=version)

    return _answer(outcome, response, applied)


# --- held changes ------------------------------------------------------------------------------------------


# Reading held changes is `admin_change.read` (02 §12.3): open to any person of the tenant — the service shows
# each change to its requester and to people who could decide it — and refused to a machine.
@router.get("/changes", dependencies=[_machines_refused("admin_change.read")])
async def list_changes(
    acted: ActedOnQuery,
    ctx: CtxDep,
    container: ContainerDep,
    scope: Literal["operator"] | None = None,
    status: Literal["pending", "applied", "rejected", "cancelled", "expired", "superseded"] | None = None,
) -> list[OwnChangeView | ChangeView]:
    """The tenant's held changes that the caller asked for or could decide; `?scope=operator`, for an
    operator, the pending changes of every tenant that wait for an operator."""
    if scope == "operator":
        # "An operator's read of … held changes" (02 §12.3), of every tenant at once: no tenant acted on.
        await container.policy.require(
            "tenants.manage", platform_resource("tenant"), ctx, refused_as=OPERATOR_ONLY
        )
        return list(await container.changes.operator_queue(ctx))
    return list(await container.changes.list_changes(ctx, acted.tenant_id, status=status))


@router.get("/changes/{change_id}", dependencies=[_machines_refused("admin_change.read")])
async def get_change(
    change_id: str, acted: ActedOnQuery, ctx: CtxDep, container: ContainerDep
) -> OwnChangeView | ChangeView:
    return await container.changes.get(ctx, acted.tenant_id, change_id)


@router.post("/changes/{change_id}/decision", dependencies=[_machines_refused("admin_change.decide"), Recent])
async def decide_change(
    change_id: str, body: DecisionBody, acted: ActedOnQuery, ctx: CtxDep, container: ContainerDep
) -> OwnChangeView | ChangeView:
    """`approve` or `reject` by someone other than the requester who could have made the change, or an
    operator; `cancel` by the requester alone (02 §21.3). The engine is asked inside the service, once the
    change is read: its requester is the resource's owner, and the permission its kind needs its
    permission."""
    return await container.changes.decide(change_id, body.decision, body.comment, ctx, acted.tenant_id)


# --- subjects and locks ------------------------------------------------------------------------------------


@router.get("/subjects", dependencies=[_machines_refused("subjects.read")])
async def list_subjects(
    acted: ActedOnQuery,
    ctx: CtxDep,
    container: ContainerDep,
    role: str | None = None,
    group: str | None = None,
    dormant_days: Annotated[int | None, Query(ge=1, le=3650)] = None,
    locked: bool | None = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> SubjectsAnswer:
    """The subjects the platform has seen (02 §21.4): ids, usernames, roles, groups, lock state — what
    administering needs, and nothing of what they did."""
    # `subjects.read` is open to `platform.access.admin`, `platform.audit.read` and an operator (02 §12.3).
    await container.policy.require("subjects.read", tenant_resource(acted.tenant_id), ctx)
    seen_before = None if dormant_days is None else container.clock.now() - timedelta(days=dormant_days)
    async with container.admin.session(acted.tenant_id) as conn:
        rows = await container.admin.repo.list_subjects(
            conn,
            acted.tenant_id,
            role=role,
            group=group,
            seen_before=seen_before,
            locked=locked,
            cursor=cursor,
            limit=limit + 1,
        )
    page, more = rows[:limit], len(rows) > limit
    return SubjectsAnswer(
        items=[
            SubjectView(
                subject_id=row.subject_id,
                subject_type=row.subject_type,
                username=row.username,
                roles=row.roles,
                groups=row.groups,
                first_seen_at=format_timestamp(row.first_seen_at),
                last_seen_at=format_timestamp(row.last_seen_at),
                locked=row.locked,
            )
            for row in page
        ],
        next_cursor=page[-1].subject_id if more else None,
    )


@router.post("/subjects/{subject_id}/lock", dependencies=[Recent])
async def lock_subject(
    subject_id: SubjectId, body: LockBody, acted: ActedOnQuery, ctx: CtxDep, container: ContainerDep
) -> LockAnswer:
    """Lock an account (04 §3.7). The one administrative act a machine may be given (`platform.subjects.lock`
    — the leaver process); never refused because of who would remain."""
    principal = ctx.principal
    await container.policy.require(
        "subjects.lock", owned_resource("subject", subject_id, acted.tenant_id, None), ctx
    )
    # Who set it, for the record: the tenant's own holder of the permission, or an operator from outside.
    by_tenant = acted.own and has_permission(principal.permissions, SUBJECTS_LOCK)
    result = await container.lock_service.lock(
        acted.tenant_id,
        subject_id,
        body.reason,
        "admin" if by_tenant else "operator",
        _actor(ctx),
        body.cancel_running,
    )
    return LockAnswer(
        **_lock(result.lock),
        created=result.created,
        leaves_no_administrator=result.leaves_no_administrator,
        changes_cancelled=result.changes_cancelled,
        workflows_cancelled=result.workflows_cancelled,
    )


@router.post("/subjects/{subject_id}/unlock", dependencies=[_machines_refused("subjects.unlock"), Recent])
async def unlock_subject(
    subject_id: SubjectId, body: UnlockBody, acted: ActedOnQuery, ctx: CtxDep, container: ContainerDep
) -> LockView:
    principal = ctx.principal
    # The resource's owner is whoever set the lock (02 §12.3): the engine's `lock.self` second-lines the
    # service's own rule that the locker does not unlock.
    async with container.admin.session(acted.tenant_id) as conn:
        existing = await container.admin.repo.active_lock(conn, acted.tenant_id, subject_id)
    locker = None if existing is None else existing.locked_by
    await container.policy.require(
        "subjects.unlock", owned_resource("subject", subject_id, acted.tenant_id, locker), ctx
    )
    by_tenant = acted.own and has_permission(principal.permissions, ACCESS_ADMIN)
    lifted = await container.lock_service.unlock(
        acted.tenant_id, subject_id, body.reason, _actor(ctx), operator=not by_tenant
    )
    return LockView(**_lock(lifted))


# --- service clients ---------------------------------------------------------------------------------------


@router.get("/tenants/{tenant_id}/service-clients", dependencies=[_machines_refused("access.admin")])
async def list_service_clients(
    acted: ActedOnPath, ctx: CtxDep, container: ContainerDep
) -> list[ServiceClientView]:
    await require_in_tenant(container, ctx, acted, "access.admin")
    async with container.admin.session(acted.tenant_id) as conn:
        rows = await container.admin.repo.service_clients_of(conn, acted.tenant_id)
    return [ServiceClientView(**_client(row)) for row in rows]


@router.put(
    "/tenants/{tenant_id}/service-clients/{client_id}",
    dependencies=[_machines_refused("tenants.manage"), Recent],
)
async def put_service_client(
    client_id: str, body: ServiceClientBody, acted: ActedOnPath, ctx: CtxDep, container: ContainerDep
) -> ServiceClientAnswer:
    """Register a machine caller to its one tenant, or change or disable it: an operator's act (02 §21.5)."""
    await container.policy.require(
        "tenants.manage", tenant_resource(acted.tenant_id), ctx, refused_as=OPERATOR_ONLY
    )
    row, created = await container.service_client_admin.put(
        acted.tenant_id, client_id, purpose=body.purpose, status=body.status, actor=_actor(ctx)
    )
    return ServiceClientAnswer(**_client(row), created=created)
