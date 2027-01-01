"""`PlatformToolContext`: the concrete `ToolContext` (02 §11.2) the gateway builds at step 9 for one call.

Each door is narrowed to what the tool's manifest declares:

- `http` — an egress client (`aep.tools.egress`) for the manifest's `egress.allowedHosts` and nothing else,
  given the deployment's host lists (a private address is the operator's to open, 05 §9) and the connector's
  credential header (dropped on a redirect to another origin); built on first use and closed by the gateway
  when the call ends. A side-effecting tool's client tells "nothing was sent" from "the outcome is unknown"
  (02 §11.7). An empty list reaches nothing.
- `secret(name)` — only a name the manifest declares under `secrets`, and only a reference in the pack's own
  scope (`secret://pack.<pack id>/…`, 04 §9.5: another scope is never passed to the resolver), resolved
  through the `SecretResolver`; anything else is refused. A name may be logged; a value never is.
- `transaction_token(audience)` — only an audience the manifest declares (`connector.auth.audiences`); another
  is `tool.egress_denied`. Minted by the `TransactionTokenIssuer`, which until WP-5.4 mints nothing.
- `config` — this tenant's configuration of this pack, a copy the tool cannot change for the next call.

Once the gateway closes the context at the end of the call, it stays closed: `http`, `secret()` and
`transaction_token()` raise `tool.upstream_error` (`context_closed`) and nothing is rebuilt — a task the tool
left running cannot send anything under an execution that is already recorded (02 §11.4).

The subject is the pseudonymous id and the facts the tenant granted; never the token, never the permissions.
`log()` has the tenant, the request, the tool and the execution bound — and no argument.
"""

import asyncio
import copy
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime
from types import MappingProxyType
from typing import Protocol, TypeVar

import httpx
import structlog
from pydantic import JsonValue, SecretStr

from aep.common.clock import Clock
from aep.common.errors import PlatformError
from aep.common.hosts import HostLists
from aep.common.ports import TransactionTokenIssuer
from aep.common.secrets import SecretMissing, SecretResolver, pack_scope, parse_secret_ref
from aep.common.types import Actor, RequestContext
from aep.registry.views import ToolView
from aep.sdk.tools import ActorRef, SubjectRef, ToolError, ToolLogger

__all__ = ["EgressFactory", "PlatformToolContext", "owned_by"]

T = TypeVar("T")
_log = structlog.get_logger(__name__)


class EgressFactory(Protocol):
    """`aep.tools.egress.build_egress_client`, or a test's stand-in with the same keywords (WP-7.2)."""

    def __call__(
        self,
        allowed_hosts: Sequence[str],
        *,
        hosts: HostLists,
        deadline: float,
        max_bytes: int,
        proxy: str | None,
        side_effect: bool = False,
        follow_redirects: bool = True,
        credential_headers: Iterable[str] = (),
    ) -> httpx.AsyncClient: ...


class PlatformToolContext:
    def __init__(
        self,
        *,
        tool: ToolView,
        ctx: RequestContext,
        actor_chain: Sequence[Actor],
        capability_id: str,
        tool_execution_id: str,
        idempotency_key: str,
        config: Mapping[str, JsonValue],
        deadline: datetime,
        seconds: float,
        clock: Clock,
        secrets: SecretResolver,
        tokens: TransactionTokenIssuer,
        egress: EgressFactory,
        hosts: HostLists,
        proxy: str | None,
        max_bytes: int,
        connector_headers: Mapping[str, str],
    ) -> None:
        self._tool = tool
        self._ctx = ctx
        self._actors = list(actor_chain)
        self._capability_id = capability_id
        self._tool_execution_id = tool_execution_id
        self._idempotency_key = idempotency_key
        self._config: Mapping[str, JsonValue] = MappingProxyType(copy.deepcopy(dict(config)))
        self._deadline = deadline
        self._seconds = seconds
        self._clock = clock
        self._secrets = secrets
        self._tokens = tokens
        self._egress = egress
        self._hosts = hosts
        self._proxy = proxy
        self._max_bytes = max_bytes
        self._connector_headers = MappingProxyType(dict(connector_headers))
        self._http: httpx.AsyncClient | None = None
        self._closed = False
        principal = ctx.principal
        self._subject = SubjectRef(
            id=principal.subject_id,
            type=principal.subject_type,
            roles=tuple(sorted(principal.roles)),
            groups=tuple(sorted(principal.groups)),
            attributes=dict(principal.attributes),
        )

    # ------------------------------------------------------------------------------------------ facts

    @property
    def tenant_id(self) -> str:
        return self._ctx.tenant_id

    @property
    def request_id(self) -> str:
        return self._ctx.request_id

    @property
    def subject(self) -> SubjectRef:
        return self._subject

    @property
    def actor_chain(self) -> Sequence[ActorRef]:
        return tuple(ActorRef(type=a.type, id=a.id, version=a.version) for a in self._actors)

    @property
    def idempotency_key(self) -> str:
        return self._idempotency_key

    @property
    def deadline(self) -> datetime:
        return self._deadline

    @property
    def locale(self) -> str:
        return self._ctx.locale

    @property
    def timezone(self) -> str:
        return self._ctx.timezone

    @property
    def config(self) -> Mapping[str, JsonValue]:
        return self._config

    @property
    def connector_headers(self) -> Mapping[str, str]:
        """The credential headers step 9 resolved (`api_key`): for the HTTP adapter, not part of the SDK."""
        return self._connector_headers

    # ------------------------------------------------------------------------------------------ doors

    def _open(self) -> None:
        if self._closed:
            raise ToolError(
                "tool.upstream_error",
                "The tool used its context after its call had ended.",
                details={"reason": "context_closed"},
            )

    @property
    def http(self) -> httpx.AsyncClient:
        self._open()
        if self._http is None:
            self._http = self._egress(
                list(self._tool.allowed_hosts),
                hosts=self._hosts,
                deadline=self._seconds,
                max_bytes=self._max_bytes,
                proxy=self._proxy,
                side_effect=self._tool.side_effect,
                follow_redirects=True,
                # The connector's own credential header does not follow a redirect to another origin.
                credential_headers=[self._tool.auth_header] if self._tool.auth_header else [],
            )
        return self._http

    async def secret(self, name: str) -> SecretStr:
        self._open()
        ref = self._tool.secrets.get(name)
        if ref is None:
            _log.warning("tool.secret_not_declared", tool=self._tool.tool_id, secret=name)
            raise ToolError(
                "tool.upstream_error",
                "The tool asked for a credential its manifest does not declare.",
                details={"reason": "secret_not_declared"},
            )
        if not owned_by(ref, self._tool.pack_id):
            _log.warning("tool.secret_scope_refused", tool=self._tool.tool_id, secret=name)
            raise ToolError(
                "tool.upstream_unavailable",
                "A credential the tool names belongs to someone else.",
                details={"reason": "secret_scope"},
            )
        try:
            return await self._secrets.resolve(ref)
        except (SecretMissing, ValueError):
            _log.warning("tool.secret_missing", tool=self._tool.tool_id, secret=name)
            raise ToolError(
                "tool.upstream_unavailable",
                "A credential the tool needs is not configured.",
                details={"reason": "secret_missing"},
            ) from None

    async def transaction_token(self, audience: str) -> str:
        self._open()
        if audience not in self._tool.auth_audiences:
            raise ToolError(
                "tool.egress_denied",
                "The tool asked for a token for an audience its manifest does not declare.",
                details={"reason": "audience_not_declared"},
            )
        try:
            return self._tokens.mint(
                audience=audience,
                subject=self._ctx.principal,
                actor_chain=self._actors,
                purpose=self._capability_id,
                request_id=self._ctx.request_id,
                azd={"capability_id": self._capability_id, "tool_execution_id": self._tool_execution_id},
            )
        except PlatformError as exc:
            raise ToolError(
                "tool.upstream_unavailable",
                "The caller's identity cannot be passed to the system this tool calls right now.",
                details={"reason": str(exc.details.get("reason", "transaction_token"))},
            ) from None

    async def run_blocking(self, fn: Callable[..., T], *args: object) -> T:
        return await asyncio.to_thread(fn, *args)

    def now(self) -> datetime:
        return self._clock.now()

    def log(self) -> ToolLogger:
        logger: ToolLogger = _log.bind(
            tenant_id=self._ctx.tenant_id,
            request_id=self._ctx.request_id,
            tool=self._tool.tool_id,
            tool_execution_id=self._tool_execution_id,
        )
        return logger

    async def aclose(self) -> None:
        self._closed = True  # first: whatever happens below, nothing is built or resolved through it again
        if self._http is not None:
            http, self._http = self._http, None
            await http.aclose()


def owned_by(ref: str, pack_id: str) -> bool:
    """Whether a secret reference is in the pack's own scope (04 §9.5); a malformed one is nobody's."""
    try:
        return parse_secret_ref(ref).scope == pack_scope(pack_id)
    except ValueError:
        return False
