"""The tool SDK a pack author sees (08 §11, 02 §11.1-§11.2): the decorator, the context and the error.

This module is a security boundary as much as a convenience. A tool is given a `ToolContext` and nothing
else: the caller's tenant and a pseudonymous subject (never the token, never the permissions), the request's
deadline and the tenant's pack configuration, and four doors — `http`, `secret`, `transaction_token` and
`run_blocking` — each of which the platform's context narrows to what the tool's manifest declares. There is
no database, no settings object, no other tenant's anything. `aep.sdk` imports nothing from `aep` outside
itself (the import contract `sdk-is-self-contained`), so the platform's concrete context satisfies the
`ToolContext` protocol rather than being a subclass of anything here.
"""

import inspect
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol, TypeVar, runtime_checkable

import httpx
from pydantic import BaseModel, ConfigDict, Field, JsonValue, SecretStr

__all__ = [
    "TOOL_ERROR_CODES",
    "ActorRef",
    "SubjectRef",
    "ToolContext",
    "ToolDefinitionError",
    "ToolError",
    "ToolLogger",
    "ToolMeta",
    "tool",
]

T = TypeVar("T")

# The `tool.*` codes of the error catalogue (02 §4.2). The SDK may not import the catalogue, so the list is
# repeated here and a unit test compares the two: a code added to one and not the other fails it.
TOOL_ERROR_CODES: frozenset[str] = frozenset(
    {
        "tool.not_registered",
        "tool.input_invalid",
        "tool.output_invalid",
        "tool.entity_not_found",
        "tool.business_rule",
        "tool.timeout",
        "tool.upstream_unavailable",
        "tool.upstream_error",
        "tool.rate_limited",
        "tool.egress_denied",
        "tool.outcome_unknown",
    }
)

_TOOL_ID = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_-]*){1,4}$")  # 02 §2
_SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


class ToolDefinitionError(TypeError):
    """A function that `@tool` cannot register. Raised when the module is imported, so a pack with such a
    function never loads; the pack linter (rules C1 and C2) finds the same mistakes without importing."""


class ToolError(Exception):
    """An expected failure, with a `tool.*` code from the catalogue (08 §11.1 rule 5).

    `message` is shown to the caller, so it states the business fact ("No observation for location 'x'") and
    never carries a secret, a token or a stack trace; `details` is JSON. Any exception that is not a
    `ToolError` reaches the caller as `tool.upstream_error` with a fixed message (02 §11.1).
    """

    def __init__(self, code: str, message: str, details: Mapping[str, JsonValue] | None = None) -> None:
        if not code.startswith("tool."):
            raise ValueError(f"a tool error code starts with 'tool.', not {code!r}")
        if code not in TOOL_ERROR_CODES:
            raise ValueError(f"{code!r} is not a code of the error catalogue (02 §4.2)")
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.details: dict[str, JsonValue] = dict(details) if details else {}


class SubjectRef(BaseModel):
    """Who is calling, as far as a tool may know (02 §11.2): the Principal's pseudonymous id and the facts the
    tenant granted — and nothing that identifies the person (no name, no e-mail) or lets a tool act as them
    (no token, no permissions). A tool that needs the caller's rights asks for `transaction_token`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    type: Literal["user", "service"] = "user"
    roles: tuple[str, ...] = ()
    groups: tuple[str, ...] = ()
    attributes: Mapping[str, str] = Field(default_factory=dict)


class ActorRef(BaseModel):
    """One link of the actor chain (02 §3.6): which user, platform component, agent or tool is acting."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["user", "service", "platform", "agent", "tool", "approver"]
    id: str
    version: str | None = None


class ToolLogger(Protocol):
    """A structured logger with the tenant and request ids already bound; arguments are not (02 §11.2).
    A `structlog` bound logger satisfies it."""

    def debug(self, event: str, **fields: object) -> object: ...
    def info(self, event: str, **fields: object) -> object: ...
    def warning(self, event: str, **fields: object) -> object: ...
    def error(self, event: str, **fields: object) -> object: ...


@runtime_checkable
class ToolContext(Protocol):
    """Everything a tool can ask the platform for (02 §11.2). Attributes are read-only."""

    @property
    def tenant_id(self) -> str: ...
    @property
    def request_id(self) -> str: ...
    @property
    def subject(self) -> SubjectRef: ...
    @property
    def actor_chain(self) -> Sequence[ActorRef]: ...
    @property
    def idempotency_key(self) -> str: ...
    @property
    def deadline(self) -> datetime: ...
    @property
    def locale(self) -> str: ...
    @property
    def timezone(self) -> str:
        """IANA name from the request context; "today" for a tool is in this zone."""
        ...

    @property
    def config(self) -> Mapping[str, JsonValue]:
        """The tenant's configuration of this pack (`control.tenant_packs.config`) — this tenant's only."""
        ...

    @property
    def http(self) -> httpx.AsyncClient:
        """A client that reaches only the manifest's `egress.allowedHosts`."""
        ...

    async def secret(self, name: str) -> SecretStr:
        """A secret the manifest declares under `secrets`; any other name is refused."""
        ...

    async def transaction_token(self, audience: str) -> str:
        """A short-lived token for the caller, for an audience the manifest declares (02 §18)."""
        ...

    async def run_blocking(self, fn: Callable[..., T], *args: object) -> T:
        """Run a blocking function off the event loop (ADR-015)."""
        ...

    def now(self) -> datetime:
        """The platform clock, UTC. Tools never call `datetime.now()`."""
        ...

    def log(self) -> ToolLogger: ...


@dataclass(frozen=True)
class ToolMeta:
    """What `@tool` records on a function as `__aep_tool__`."""

    id: str
    version: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]


F = TypeVar("F", bound=Callable[..., Awaitable[Any]])


def _model_of(fn: Callable[..., Any], hints: Mapping[str, Any], key: str, what: str) -> type[BaseModel]:
    hint = hints.get(key)
    if not (isinstance(hint, type) and issubclass(hint, BaseModel)):
        raise ToolDefinitionError(f"{fn.__qualname__}: {what} must be annotated with a Pydantic model class")
    return hint


def tool(*, id: str, version: str) -> Callable[[F], F]:
    """Register a coroutine `async def f(args: In, ctx: ToolContext) -> Out` as the implementation of the tool
    `id` at `version`. The function is returned unchanged, so a test calls it directly."""
    if not _TOOL_ID.match(id):
        raise ToolDefinitionError(f"{id!r} is not a tool id (02 §2)")
    if not _SEMVER.match(version):
        raise ToolDefinitionError(f"{version!r} is not a version of the form 1.2.3")

    def register(fn: F) -> F:
        is_coroutine = inspect.iscoroutinefunction(fn)  # a variable: the check must not narrow `fn`
        if not is_coroutine:
            raise ToolDefinitionError(f"{fn.__qualname__} must be a coroutine function (`async def`)")
        parameters = list(inspect.signature(fn).parameters.values())
        plain = all(
            p.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD and p.default is inspect.Parameter.empty
            for p in parameters
        )
        if not plain or [p.name for p in parameters] != ["args", "ctx"]:
            raise ToolDefinitionError(f"{fn.__qualname__} must take exactly the parameters (args, ctx)")
        try:
            hints = inspect.get_annotations(fn, eval_str=True)
        except Exception as exc:  # a forward reference that does not resolve
            raise ToolDefinitionError(f"{fn.__qualname__}: its annotations cannot be resolved") from exc
        meta = ToolMeta(
            id=id,
            version=version,
            input_model=_model_of(fn, hints, "args", "`args`"),
            output_model=_model_of(fn, hints, "return", "the return value"),
        )
        fn.__aep_tool__ = meta  # type: ignore[attr-defined]
        return fn

    return register
