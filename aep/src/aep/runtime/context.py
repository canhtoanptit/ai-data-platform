"""`build_request_context`: the `RequestContext` of one `POST /v1/requests` (02 §3.3, 05 §2.2 step 7).

The dependency of the HTTP layer builds a first context around the principal (`aep.auth.context`), which
every route has; this one adds what only a request body decides — channel, locale, timezone, `origin`,
`confirm_requested` — and what the platform fixes at this instant, the registry and policy revisions the
request will run against.
"""

from datetime import datetime
from typing import Literal

from aep.auth.context import actor_chain, effective_budget
from aep.common.i18n import resolve_locale, resolve_timezone
from aep.common.request_models import RequestBody
from aep.common.types import ExecutionBudget, Principal, RequestContext, Taint, TenantSettings


def request_origin(
    principal: Principal, body: RequestBody
) -> Literal["text", "invoke", "proposal", "service"]:
    """Who chose the values of the request (02 §3.3): `service` for a machine; else `proposal` for a body
    that names a `proposal_id`, `invoke` for one that carries `invoke`, `text` for `input.text`."""
    if principal.subject_type == "service":
        return "service"
    if body.invoke is not None:
        return "proposal" if body.invoke.proposal_id is not None else "invoke"
    return "text"


def build_request_context(
    principal: Principal,
    body: RequestBody,
    *,
    tenant_settings: TenantSettings,
    request_id: str,
    trace_id: str,
    received_at: datetime,
    registry_revision: int,
    policy_revision: str,
    accept_language: str | None = None,
    preferred_locale: str | None = None,
    preferred_timezone: str | None = None,
    idempotency_key: str | None = None,
    conversation_id: str | None = None,
    taint: Taint | None = None,
    platform_budget: ExecutionBudget | None = None,
) -> RequestContext:
    return RequestContext(
        request_id=request_id,
        trace_id=trace_id,
        tenant_id=principal.tenant_id,
        principal=principal,
        conversation_id=conversation_id,
        channel=body.channel,
        locale=resolve_locale(body.locale, accept_language, preferred_locale, tenant_settings.default_locale),
        timezone=resolve_timezone(body.timezone, preferred_timezone, tenant_settings.default_timezone),
        received_at=received_at,
        registry_revision=registry_revision,
        policy_revision=policy_revision,
        idempotency_key=idempotency_key,
        budget=effective_budget(platform_budget or ExecutionBudget(), tenant_settings),
        actor_chain=actor_chain(principal),
        taint=taint or Taint(),
        origin=request_origin(principal, body),
        confirm_requested=body.options.confirm,
        tenant_settings=tenant_settings,
    )
