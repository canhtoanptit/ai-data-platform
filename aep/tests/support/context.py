"""`make_ctx`: a `RequestContext` built without HTTP (00-plan §4).

It goes through the same code as a request — `TokenFactory` claims, `claims_from_payload`, the organization
claim's aliases, `build_principal`, `build_request_context` — so the principal it gives has exactly the roles
the real claim shape could carry. Only the signature, the database and the HTTP layer are left out.

A context built here stands for a structured call (`origin="invoke"`), so a write under test is not asked for
a confirmation it cannot give; tests of the confirmation rule pass `origin="text"`.
"""

from collections.abc import Sequence
from typing import Any, Literal

from aep.auth.context import build_request_context
from aep.auth.principal import IdentityRules, build_principal
from aep.auth.tenant import organization_aliases
from aep.auth.verifier import claims_from_payload
from aep.common.types import RequestContext, TenantSettings
from tests.support.determinism import FixedClock, SequentialIds
from tests.support.tokens import TokenFactory

_TRACE_ID = "0" * 32


def make_ctx(
    user: str = "alice",
    origin: Literal["text", "invoke", "proposal", "service"] = "invoke",
    tenant_settings: TenantSettings | None = None,
    *,
    org: str | Sequence[str] | None = None,
    factory: TokenFactory | None = None,
    **overrides: Any,
) -> RequestContext:
    factory = factory or TokenFactory(FixedClock())
    claims = claims_from_payload(factory.claims(user, org, **overrides))
    aliases = organization_aliases(claims.claims.get("organization"))
    if len(aliases) != 1:
        raise ValueError("make_ctx needs a token for exactly one organization")
    principal = build_principal(claims, aliases[0], "user", IdentityRules())
    return build_request_context(
        principal,
        tenant_settings or TenantSettings(),
        request_id=SequentialIds()("req"),
        trace_id=_TRACE_ID,
        received_at=factory.clock.now(),
        origin=origin,
    )
