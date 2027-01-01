"""The raw bearer token of the request being served, and the `RequestContext` built around a principal.

The token is never a field of `Principal` (02 §3.1): it lives here, as a `SecretStr` in a context variable of
the request's own task, so that `repr`, a log line or a serialised model cannot carry it by accident. Only
the code that must forward it (Keycloak token exchange, WP-10.4) reads it, through `current_token()`.
"""

from contextvars import ContextVar
from datetime import datetime
from typing import Literal

from pydantic import SecretStr

from aep.common.types import Actor, ExecutionBudget, Principal, RequestContext, TenantSettings

PLATFORM_ACTOR = Actor(type="platform", id="aep-api")

# Until WP-1.3 and WP-3.1 supply real ones (M1 WP-1.1).
BOOTSTRAP_REGISTRY_REVISION = 0
BOOTSTRAP_POLICY_REVISION = "bootstrap"

_token: ContextVar[SecretStr | None] = ContextVar("aep_bearer_token", default=None)


def set_current_token(token: SecretStr | None) -> None:
    _token.set(token)


def current_token() -> SecretStr | None:
    """The bearer token of the request this task serves, or None outside a request."""
    return _token.get()


def effective_budget(platform: ExecutionBudget, tenant: TenantSettings) -> ExecutionBudget:
    """The element-wise minimum of the platform's defaults and the tenant's per-request budget (02 §3.5).

    A manifest can lower it further when a capability runs; nothing raises it.
    """
    per_request = tenant.budget.per_request
    values = {
        name: min(getattr(platform, name), getattr(per_request, name))
        for name in ExecutionBudget.model_fields
    }
    return ExecutionBudget.model_validate(values)


def actor_chain(principal: Principal) -> list[Actor]:
    """`[user or service, platform]`: where the chain of 02 §3.6 starts."""
    if principal.subject_type == "service":
        # The calling application is the actor: its registered client id (04 §3.3, §3.8).
        first = Actor(type="service", id=principal.authorized_party or principal.subject_id)
    else:
        first = Actor(type="user", id=principal.subject_id)
    return [first, PLATFORM_ACTOR]


def build_request_context(
    principal: Principal,
    tenant_settings: TenantSettings,
    *,
    request_id: str,
    trace_id: str,
    received_at: datetime,
    origin: Literal["text", "invoke", "proposal", "service"] | None = None,
) -> RequestContext:
    """The context of 02 §3.3 for a principal whose tenant has these settings.

    A service subject's origin is always `service` (it is never asked to confirm, 04 §3.3); for a person the
    request handler sets it from the body, and until then it is the document's default.
    """
    if principal.subject_type == "service":
        origin = "service"
    return RequestContext(
        request_id=request_id,
        trace_id=trace_id,
        tenant_id=principal.tenant_id,
        principal=principal,
        locale=tenant_settings.default_locale,
        timezone=tenant_settings.default_timezone,
        received_at=received_at,
        registry_revision=BOOTSTRAP_REGISTRY_REVISION,
        policy_revision=BOOTSTRAP_POLICY_REVISION,
        budget=effective_budget(ExecutionBudget(), tenant_settings),
        actor_chain=actor_chain(principal),
        origin=origin or "text",
        tenant_settings=tenant_settings,
    )
