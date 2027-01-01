"""`GET /v1/me`: the caller as the platform sees them (02 §5.8).

A convenience for a channel — to show or hide features, and to ask for a fresh sign-in before a form instead
of after it. The server enforces regardless. A locked subject never reaches it: authentication refuses first
with the same `403` as on every other endpoint (02 §21.4).
"""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter

from aep.api.body import StrictJsonRoute
from aep.api.deps import ContainerDep, CtxDep
from aep.common.errors import PlatformError
from aep.common.types import ContractModel
from aep.policies.scopes import is_operator_permission

router = APIRouter(prefix="/v1", tags=["me"], route_class=StrictJsonRoute)


class MeTenant(ContractModel):
    tenant_id: str
    display_name: str


class RecentSignIn(ContractModel):
    admin_max_age_seconds: int
    approval_max_age_seconds: int


class MeFeatures(ContractModel):
    quality_review: bool
    guards_review: bool
    understanding_review: bool


class MeResponse(ContractModel):
    subject_id: str
    tenant_id: str
    username: str | None
    roles: list[str]
    permissions: list[str]
    tenant: MeTenant
    plane: Literal["operator", "tenant"]
    auth_time: int | None  # the token's, as seconds since the epoch; null when it has none
    recent_sign_in: RecentSignIn
    features: MeFeatures


def _epoch(value: datetime | None) -> int | None:
    return None if value is None else int(value.timestamp())


@router.get("/me")
async def me(ctx: CtxDep, container: ContainerDep) -> MeResponse:
    principal = ctx.principal
    tenant = await container.tenants.get_tenant(ctx.tenant_id)
    if tenant is None:  # resolved a moment ago; gone only if the cache was dropped and the row with it
        raise PlatformError("auth.tenant_unresolved")
    settings = ctx.tenant_settings
    # Operator permissions are effective only in the operator tenant; the resolver (WP-1.3) drops them
    # elsewhere, so a permission that reaches here is one the subject holds.
    operator = any(is_operator_permission(permission) for permission in principal.permissions)
    return MeResponse(
        subject_id=principal.subject_id,
        tenant_id=ctx.tenant_id,
        username=principal.username,
        roles=sorted(principal.roles),
        permissions=sorted(principal.permissions),
        tenant=MeTenant(tenant_id=tenant.tenant_id, display_name=tenant.display_name),
        plane="operator" if operator else "tenant",
        auth_time=_epoch(principal.auth_time),
        recent_sign_in=RecentSignIn(
            admin_max_age_seconds=container.settings.admin_max_auth_age_s,
            approval_max_age_seconds=settings.approvals.decision_max_auth_age_seconds,
        ),
        features=MeFeatures(
            quality_review=settings.quality.review_enabled,
            guards_review=settings.guards.review_enabled,
            understanding_review=settings.understanding.review_enabled,
        ),
    )
