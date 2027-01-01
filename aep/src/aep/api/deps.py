"""Who is calling: the dependencies that turn a bearer token into a `Principal` and a `RequestContext`.

`get_principal` is step 3 of 05 §2.1, each part failing closed before the next (04 §3.1, §3.2, §3.7, §3.8):

1. verify the token — the six checks (`TokenVerifier`);
2. classify it by the list its `azp` is on (`ServiceClientRegistry.classify`);
3. resolve the tenant — from the organization claim for a person, from the registration for a machine — and
   check that it exists, is `active` and is one this cell can hold (`TenantResolver`);
4. build the principal — a person's roles, groups and attributes from that tenant's entry of the claim only;
5. refuse a locked subject or a disabled service client (`LockCheck`; `503 policy.unavailable` when this
   process has never been able to load the tenant's locks);
6. resolve the permissions (`aep.policies.permissions`): the tenant's active role bindings for the caller's
roles,
   groups and service id, less every operator permission outside the operator tenant — a resolver that cannot
   answer is `503 policy.unavailable`, never an empty list taken for an answer;
7. record the subject (`SubjectRegistry.seen`) after the response is decided, never failing the request.

What the caller may do is the policy engine's to say (WP-3.1, 02 §12): `require_permission(action, resource)`
asks `PolicyService.require` for one action of 02 §12.3 on one resource, and `machine_refusal(action)` is how
a machine is refused an administrative route before anything about the request is looked up — by the engine,
whose `service.not_permitted` depends on nothing but the subject's type and the action. The tenant checks of
the administrative routes (`acted_on_tenant`, `require_own_tenant`) stay here and run first, so another
tenant's path is a `404` and never a `403` that would say it exists.

Every refusal is counted (`aep_auth_denied_total`, 02 §17.3), logged with its request id and audited
(`auth.denied`, 02 §16.2) with a reason code — never the token, never a claim's value. The audit event is
written after the response, and repeats are folded (`aep.auth.denials`), so a refusal costs no database write
in the request. An authentication failure answers `401` with one body whatever the cause; the audit event,
not the response, says which check failed. A dependency authentication cannot reach — the key set, the
service-client registry, the tenant lookup, the lock set — is `503 auth.unavailable`: not a refusal, so it is
counted apart and not audited (`aep.api.errors`). Nothing a caller sends besides the token — a header, a query
parameter, a body field, a path segment — selects the tenant.
"""

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import Annotated, Final

import structlog
from fastapi import BackgroundTasks, Depends, Path, Query, Request
from pydantic import SecretStr
from structlog.contextvars import bind_contextvars

from aep.api.middleware import NO_TRACE_ID
from aep.auth.context import PLATFORM_ACTOR, actor_chain, build_request_context, set_current_token
from aep.auth.denials import Denial
from aep.auth.principal import build_principal
from aep.auth.service_clients import CallerKind
from aep.auth.verifier import VerifiedClaims
from aep.common.errors import PlatformError
from aep.common.ids import IdPrefix, new_id
from aep.common.types import Actor, ContractModel, Principal, RequestContext
from aep.observability import counters
from aep.policies.models import PolicyDecision, PolicyResource
from aep.policies.resources import owned_resource, tenant_resource
from aep.policies.scopes import has_permission
from aep.runtime.container import Container
from aep.storage.session import PLATFORM_TENANT, is_tenant_id

_log = structlog.get_logger(__name__)

DENIED_COUNTER: Final = "aep_auth_denied_total"
# The metric's coarser vocabulary (02 §17.3): every token-verification cause, and a missing token, count as
# `invalid_token`; these count as themselves.
_METRIC_REASONS: Final = frozenset(
    {"client_not_allowed", "tenant_unresolved", "tenant_suspended", "subject_locked", "step_up_required"}
)

_BEARER_CHALLENGE: Final = "Bearer"
_INVALID_TOKEN_CHALLENGE: Final = 'Bearer error="invalid_token"'


class AuthChallenge(PlatformError):
    """A `401` that carries its `WWW-Authenticate` challenge (RFC 6750 §3, RFC 9470 §3)."""

    def __init__(self, code: str, challenge: str) -> None:
        super().__init__(code)
        self.response_headers: Mapping[str, str] = {"WWW-Authenticate": challenge}


def get_container(request: Request) -> Container:
    container: Container = request.app.state.container
    return container


ContainerDep = Annotated[Container, Depends(get_container)]


def metric_reason(reason: str) -> str:
    return reason if reason in _METRIC_REASONS else "invalid_token"


def _ids(request: Request) -> tuple[str, str]:
    state = request.scope.get("state", {})
    return state.get("request_id") or new_id(IdPrefix.REQUEST), state.get("trace_id", NO_TRACE_ID)


def _bearer_token(request: Request) -> str | None:
    """The bearer token, None when there is none. Two `Authorization` headers are a malformed request."""
    values = request.headers.getlist("authorization")
    if len(values) > 1:
        return ""  # present but unusable: refused by the verifier as malformed, never picked between
    if not values:
        return None
    scheme, _, credentials = values[0].strip().partition(" ")
    if scheme.lower() != "bearer" or not credentials.strip():
        return None
    return credentials.strip()


async def _deny(
    request: Request,
    container: Container,
    reason: str,
    *,
    tenant_id: str | None = None,
    subject: tuple[Actor, str] | None = None,
) -> None:
    """Count, log and audit one refusal. The audit event is written after the response, folded (02 §16.2)."""
    request_id, trace_id = _ids(request)
    counters.inc(DENIED_COUNTER, reason=metric_reason(reason))
    _log.info("auth.denied", reason=reason, request_id=request_id)
    container.denials.record(
        Denial(
            trail=tenant_id or PLATFORM_TENANT,
            reason=reason,
            # Before a token is verified nothing in it is anyone's: the platform is the only actor on record.
            actor=(PLATFORM_ACTOR,) if subject is None else (subject[0], PLATFORM_ACTOR),
            subject_id=None if subject is None else subject[1],
            request_id=request_id,
            trace_id=trace_id,
        )
    )


def _subject(kind: CallerKind, claims: VerifiedClaims) -> tuple[Actor, str]:
    """The verified caller as the audit records it: the actor (a machine by its client id), the subject id."""
    actor_id = claims.authorized_party if kind == "service" and claims.authorized_party else claims.subject
    return Actor(type=kind, id=actor_id), claims.subject


def _reason(exc: PlatformError, default: str) -> str:
    reason = exc.details.get("reason")
    return reason if isinstance(reason, str) else default


async def _verify(request: Request, container: Container, token: str) -> tuple[VerifiedClaims, CallerKind]:
    try:
        claims = await container.verifier.verify(token)
        kind = await container.service_clients.classify(claims)
    except PlatformError as exc:
        if exc.code != "auth.invalid_token":
            raise
        await _deny(request, container, _reason(exc, "invalid_token"))
        raise AuthChallenge("auth.invalid_token", _INVALID_TOKEN_CHALLENGE) from None
    return claims, kind


async def _resolve(request: Request, container: Container, claims: VerifiedClaims, kind: CallerKind) -> str:
    try:
        return await container.tenant_resolver.resolve(claims, kind)
    except PlatformError as exc:
        if exc.code == "auth.tenant_unresolved":
            await _deny(request, container, "tenant_unresolved", subject=_subject(kind, claims))
            raise PlatformError("auth.tenant_unresolved") from None
        if exc.code == "auth.tenant_suspended":
            # Under `_platform`: a tenant that is offboarding or purged gets no new rows in its own trail.
            await _deny(request, container, "tenant_suspended", subject=_subject(kind, claims))
            raise PlatformError("auth.tenant_suspended") from None
        raise


async def _refuse_if_locked(request: Request, container: Container, principal: Principal) -> None:
    locked = False
    if principal.subject_type == "service":
        client = None
        if principal.authorized_party is not None:
            client = await container.service_clients.lookup(principal.authorized_party)
        locked = client is None or client.status != "active"
    if not locked:
        locked = await container.locks.is_locked(principal.tenant_id, principal.subject_id)
    if locked:
        await _deny(
            request,
            container,
            "subject_locked",
            tenant_id=principal.tenant_id,
            subject=(actor_chain(principal)[0], principal.subject_id),
        )
        raise PlatformError("auth.subject_locked")


async def authenticate(request: Request, container: Container, token: str | None) -> Principal:
    """Steps 1-5 of 05 §2.1 for one request. Raises the refusal; returns a principal of an accepted tenant."""
    if token is None:
        await _deny(request, container, "missing_token")
        raise AuthChallenge("auth.missing_token", _BEARER_CHALLENGE)
    claims, kind = await _verify(request, container, token)
    tenant_id = await _resolve(request, container, claims, kind)
    principal = build_principal(claims, tenant_id, kind, container.identity_rules)
    await _refuse_if_locked(request, container, principal)
    return principal


async def get_principal(
    request: Request, container: ContainerDep, background: BackgroundTasks
) -> AsyncIterator[Principal]:
    token = _bearer_token(request)
    # The raw token lives only in the request's context variable, as a secret, and only while it is served.
    set_current_token(None if token is None else SecretStr(token))
    try:
        principal = await authenticate(request, container, token)
        # The registry's revision first: it moves with every binding change, and what the resolver cached
        # under an older one is dropped — within the poll interval in a process that did not make the change.
        await container.registry.cache.current()
        principal = principal.model_copy(
            update={
                "permissions": await container.permissions.resolve(
                    principal.tenant_id, principal.principals(), subject_type=principal.subject_type
                )
            }
        )
        bind_contextvars(tenant_id=principal.tenant_id)
        request.state.tenant_id = principal.tenant_id  # for the access line (aep.api.middleware)
        background.add_task(container.subjects.seen, principal)
        yield principal
    finally:
        set_current_token(None)


PrincipalDep = Annotated[Principal, Depends(get_principal)]


async def get_ctx(request: Request, principal: PrincipalDep, container: ContainerDep) -> RequestContext:
    """The request's context, stamped with the registry revision and the policy revision it is served under
    (04 §4.5). A process that has never read a policy revision serves nothing authenticated:
    `503 policy.unavailable` (the watcher's `revision()`)."""
    request_id, trace_id = _ids(request)
    ctx = build_request_context(
        principal,
        await container.tenants.get(principal.tenant_id),
        request_id=request_id,
        trace_id=trace_id,
        received_at=container.clock.now(),
    )
    return ctx.model_copy(
        update={
            "registry_revision": container.registry.cache.revision,
            "policy_revision": await container.policy_revision.revision(),
        }
    )


CtxDep = Annotated[RequestContext, Depends(get_ctx)]


async def require_recent_sign_in(principal: PrincipalDep, container: ContainerDep) -> None:
    """A person's sign-in no older than `AEP_ADMIN_MAX_AUTH_AGE_S`, else `401 auth.step_up_required`.

    A missing `auth_time` is a sign-in of unknown age: too old. A service subject passes — what a machine may
    do is decided by policy (04 §3.8).
    """
    if principal.subject_type == "service":
        return
    max_age = container.settings.admin_max_auth_age_s
    auth_time = principal.auth_time
    age = None if auth_time is None else (container.clock.now() - auth_time).total_seconds()
    # A sign-in "in the future" beyond the clock-skew tolerance is no evidence of a recent one either.
    if age is None or age > max_age or age < -container.settings.auth_leeway_seconds:
        counters.inc(DENIED_COUNTER, reason="step_up_required")
        raise AuthChallenge(
            "auth.step_up_required", f'Bearer error="insufficient_user_authentication", max_age="{max_age}"'
        )


async def require_own_tenant(tenant_id: Annotated[str, Path()], ctx: CtxDep) -> str:
    """The tenant named in the path, when it is the caller's own; otherwise `404`, as for an unknown id."""
    if tenant_id != ctx.tenant_id:
        raise PlatformError("resource.not_found")
    return tenant_id


ResourceFor = Callable[[RequestContext, Request], PolicyResource]


def require_permission(action: str, resource: ResourceFor) -> Callable[..., Awaitable[PolicyDecision]]:
    """A dependency: the policy engine allows `action` (02 §12.3) on `resource(ctx, request)`. Anything else
    is `403 policy.denied`, whose only public part is the reason WP-1.5 gave the same refusal (02 §4.1); the
    engine's own reasons are stored with the decision. The engine unreachable is `503 policy.unavailable`."""

    async def dependency(request: Request, ctx: CtxDep, container: ContainerDep) -> PolicyDecision:
        return await container.policy.require(action, resource(ctx, request), ctx)

    return dependency


async def require_owned(
    action: str, kind: str, resource_id: str, owner_id: str, ctx: RequestContext, container: Container
) -> None:
    """The one check of a route on a person's own resource — a request and its event stream, a workflow run
    and its cancel (02 §12.3): the policy engine decides `action` on the resource with its owner, and a
    refusal is `404 resource.not_found`, what an id nobody has gets, so it never says the resource exists
    (02 §12.5: the refusal is recorded like any other). Who besides the owner may pass is the policy's:
    nobody for `request.read`, a tenant administrator or an auditor for `workflow.read`."""
    decision = await container.policy.authorize(
        action, owned_resource(kind, resource_id, ctx.tenant_id, owner_id), ctx
    )
    if not decision.allow:
        raise PlatformError("resource.not_found")


def machine_refusal(action: str) -> Callable[..., Awaitable[None]]:
    """A machine administers nothing (04 §3.8): on every administrative route but the lock, a service subject
    is refused before anything about the request is read — exactly where WP-1.5 refused it. The engine says
    so: it is asked for the route's `action` on the tenant the machine acts in (a machine is never an
    operator, so that is its own), and answers `service.not_permitted` for every administrative action outside
    the five a machine may take. A person passes; the route asks the engine about them with what it then
    knows."""

    async def dependency(principal: PrincipalDep, ctx: CtxDep, container: ContainerDep) -> None:
        if principal.subject_type == "service":
            await container.policy.require(action, tenant_resource(ctx.tenant_id), ctx)

    return dependency


# --- administration (WP-1.5; 05 §2.1, 02 §6) --------------------------------------------------------------

TENANTS_MANAGE: Final = "platform.tenants.manage"


def is_operator_caller(principal: Principal, operator_tenant: str | None) -> bool:
    """A person of the operator tenant holding `platform.tenants.manage`. Never a machine: a service subject
    is never an operator acting on another tenant (04 §3.8)."""
    return (
        principal.subject_type == "user"
        and operator_tenant is not None
        and principal.tenant_id == operator_tenant
        and has_permission(principal.permissions, TENANTS_MANAGE)
    )


def acted_on_tenant(
    ctx: RequestContext, named: str | None, *, operator_tenant: str | None, in_path: bool = False
) -> str:
    """The tenant an administrative call is about (05 §2.1): the caller's own — or, for an operator on the
    routes 02 §6 marks, the one named in the path or in `?tenant_id=`. From anyone else a `?tenant_id=` is
    ignored, and a path naming a tenant that is not theirs is `404`, exactly as a tenant that does not exist.
    """
    if named is None or named == ctx.tenant_id:
        return ctx.tenant_id
    if is_operator_caller(ctx.principal, operator_tenant):
        if not is_tenant_id(named):
            raise PlatformError("resource.not_found")
        return named
    if in_path:
        raise PlatformError("resource.not_found")
    return ctx.tenant_id


class ActedOn(ContractModel):
    tenant_id: str
    own: bool  # the caller's own tenant
    operator: bool  # the caller is an operator, who may administer any tenant on an operator route


async def _acted_on(
    ctx: RequestContext, container: Container, named: str | None, *, in_path: bool
) -> ActedOn:
    operator_tenant = container.settings.operator_tenant
    tenant_id = acted_on_tenant(ctx, named, operator_tenant=operator_tenant, in_path=in_path)
    if tenant_id != ctx.tenant_id and await container.tenants.get_tenant(tenant_id) is None:
        raise PlatformError("resource.not_found")
    return ActedOn(
        tenant_id=tenant_id,
        own=tenant_id == ctx.tenant_id,
        operator=is_operator_caller(ctx.principal, operator_tenant),
    )


async def operator_path_tenant(
    tenant_id: Annotated[str, Path()], ctx: CtxDep, container: ContainerDep
) -> ActedOn:
    """The tenant of a path on a row 02 §6 marks *operator*: any tenant for an operator, one's own for
    anyone else."""
    return await _acted_on(ctx, container, tenant_id, in_path=True)


async def query_tenant(
    ctx: CtxDep, container: ContainerDep, tenant_id: Annotated[str | None, Query()] = None
) -> ActedOn:
    """The tenant of a route marked *`?tenant_id=`*: an operator names it; anyone else's parameter is
    ignored."""
    return await _acted_on(ctx, container, tenant_id, in_path=False)


ActedOnPath = Annotated[ActedOn, Depends(operator_path_tenant)]
ActedOnQuery = Annotated[ActedOn, Depends(query_tenant)]


def tenant_action(acted: ActedOn, action: str) -> str:
    """The action a call on a route marked "permission in the tenant, or *operator*" (02 §6) asks for: an
    operator's is `tenants.manage` — "an operator's read of another tenant's settings, enabled packs, service
    clients and held changes" (02 §12.3) — and anyone else's the tenant's own `action`."""
    return "tenants.manage" if acted.operator else action


async def require_in_tenant(
    container: Container, ctx: RequestContext, acted: ActedOn, action: str
) -> PolicyDecision:
    """The caller may take `action` on the tenant acted on (`tenant_action`). Called after the tenant was
    resolved, so another tenant's path is a `404` and never a `403` that would say it exists."""
    return await container.policy.require(tenant_action(acted, action), tenant_resource(acted.tenant_id), ctx)
