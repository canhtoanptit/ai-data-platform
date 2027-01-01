"""`ToolGateway.execute(call, ctx)`: the one way a tool runs (02 §11.4, 05 §9).

Thirteen steps, in the order of 02 §11.4, one private method each (`_step01_resolve` … `_step13_emit`); a
failure at step *n* means no later step ran. The recording rules beneath that table, as built:

- **Steps 1-7 are before the call.** Every error they raise carries `details.stage = "pre_call"`: the tool was
  not entered, and nothing but a `PlatformError` leaves — a database that cannot be reached is
  `internal.error` (`storage_unavailable`), any other defect `internal.error` with its class name. A failure
  at step 1 or 2 is the caller's and leaves no row (logged and counted). A refusal at
  step 3 (the approval record does not verify), 4 (policy said no, or could not be asked — fail closed),
  5 (an approval or confirmation is still owed) or 7 (the execution budget, a rate limit) inserts a terminal
  row — `denied`, or `failed` for a limit — and audits `tool.executed` with outcome `denied`, in one
  transaction.
- **Step 8** inserts the `running` row — its attempt one more than the key's rows — and commits before the
  call: no transaction is held open across a tool. The partial unique index allows one `running` row per key:
  a second caller gets `conflict.state`, unless the other row is older than the tool's timeout plus 30
  seconds, when it is taken over — closed `timeout`, or `unknown` for a side-effecting tool whose process may
  have died after sending. A `succeeded` row that committed between step 6 and this insert is seen by a look
  made after the insert, in its transaction, and the call is answered as a duplicate instead of running again.
- **From step 8 on** the row ends `succeeded`, `failed`, `timeout`, `cancelled` or — for a side-effecting tool
  whose outcome cannot be established — `unknown`, and the audit event is written in the transaction that ends
  it: `tool.executed`, and `tool.outcome_unknown` too for an `unknown` ending. If that transaction fails, a
  side-effecting call fails (`tool.outcome_unknown`: the write happened and could not be recorded; the row is
  made `unknown` if that can still be written) and a read-only call logs the audit failure and returns.
- **A definite answer settles** the key's earlier `unknown` rows (`timeout`, `resolution = 'replayed'`,
  audited `tool.outcome_resolved`). Definite means the system of record answered: a success, or
  `tool.entity_not_found`, `tool.business_rule` or `tool.upstream_error`. A failure that never reached it — a
  timeout, "nothing was sent",
  a rate limit, an output that fails its schema — says nothing about an earlier attempt and settles nothing.
- **A key names one action of one run.** At step 6, before the `succeeded` look-up can answer, and again at
  step 8 in the transaction that inserts the `running` row, a key with a row for another tool, capability,
  arguments (`args_hash`) or run — `workflow_id` when the call has one, else the request — is
  `conflict.state` (`idempotency_key_reused`): a caller error, logged and counted, no row. A retry is the
  same run.
- **One `succeeded` row per key, whichever answer comes first.** A success that meets the unique index —
  another row of the key succeeded first (a late answer, or a settlement) — closes its own row `timeout` with
  `resolution = 'replayed'` and returns the winner's output as `deduplicated`; the violation never reaches the
  caller.

**Step 10** gives the adapter a deep copy of the arguments and runs it under
`asyncio.timeout(min(timeoutSeconds, what is left of the request))`, in a task the gateway also bounds from
outside: a tool that swallows the cancellation is abandoned after a second of grace, and its late answer is
discarded. Inside that task any `BaseException` but a cancellation — `SystemExit`, `KeyboardInterrupt`,
`GeneratorExit` included — becomes an ordinary failure of the tool (class name only), so nothing a tool raises
reaches the event loop or leaves the row open. The context is closed when the call ends and stays closed.
What the tool raised is classified by whether it writes (02 §11.7):

- a read: a `ToolError` keeps its code; a timeout, a raw `httpx.TransportError` and anything else are
  `tool.timeout`, `tool.upstream_unavailable` and `tool.upstream_error` (the class name, never the message);
- a write: only the closed list of 02 §11.7 ends `failed` (`entity_not_found`, `business_rule`,
  `upstream_error`, `rate_limited`, `upstream_unavailable`, `egress_denied`, `input_invalid`,
  `not_registered`); every other code, a timeout, a raw transport error, anything else, and an output that
  is not accepted at step 10 or 11 end `unknown` (`tool.outcome_unknown`, with `details.reason` — e.g.
  `output_invalid` and its `cause`, or `code_not_definite` and the `code`).

**Step 11** refuses an output that is not an object, not storable (no NUL, no lone surrogate, no number that
is not finite), larger than `max_output_bytes` of canonical JSON (4 MiB, measured without writing it), or
invalid against the schema.

**Endings are shielded.** The transaction that ends a row — a failure, a cancellation, the success once the
tool has returned — runs in a task the gateway holds, awaited under `asyncio.shield`: a caller cancelled a
second time gets the cancellation at once, and the row is ended all the same.

**What is stored.** `args_redacted` is `redact(arguments, field_paths=redaction.inputFields)`; `args_hash` the
SHA-256 of the unredacted canonical arguments. An error's message and details are redacted by the global
patterns and by the values of the declared input fields wherever the tool repeated them, before they are
stored, audited or raised. An output that fails its schema is discarded: not stored, not logged. Audit details
hold ids, codes, counts and statuses — never an argument, an output or an upstream's text.

**Whose words an error's message is.** A tool whose output is trusted keeps the message it raised. The message
of a tool whose output is untrusted is its output like any other (04 §7.2): the error carries the catalogue's
message for the code, and the tool's words — redacted, cut at 500 characters — are `details.tool_message`:
data for a person's screen. An error's `message` becomes the text of the assistant turn a failed request
leaves in its conversation, which a later prompt may show to a model; `details` never do.
"""

import asyncio
import copy
import math
import re
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final, Literal, Protocol, TypeVar, cast

import httpx
import structlog
from sqlalchemy import exc as sa_exc
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.approvals import ApprovalContext
from aep.common.budget import current_budget
from aep.common.clock import Clock
from aep.common.errors import ErrorInfo, PlatformError
from aep.common.hashing import canonical_json, sha256_hex
from aep.common.hosts import is_external
from aep.common.ids import IdPrefix, new_id
from aep.common.ports import ApprovalVerifier, TransactionTokenIssuer
from aep.common.redaction import GLOBAL_PATTERNS, Detector, KnownValues, redact, values_at
from aep.common.schemas import validate_instance
from aep.common.secrets import SecretMissing, SecretResolver, parse_secret_ref
from aep.common.settings import Settings
from aep.common.tools import ToolCall, ToolResult
from aep.common.types import Actor, JsonValue, RequestContext
from aep.observability import counters
from aep.observability.audit import AuditEmitter, AuditEvent, Outcome, normalise_details
from aep.policies.models import Confirmation, PolicyDecision, PolicyResource
from aep.policies.resources import policy_arguments_summary, tool_resource
from aep.policies.service import PolicyService, denied
from aep.registry.snapshot import RegistrySnapshot
from aep.registry.views import CapabilityView, ToolView
from aep.sdk.tools import ToolError
from aep.storage.engine import Engines
from aep.storage.repositories.outputs import OutputStore, StoredOutput
from aep.storage.repositories.tool_executions import (
    ExecutionRow,
    NewExecution,
    SuccessOutcome,
    ToolExecutionRepository,
)
from aep.storage.session import tenant_session
from aep.tools.adapters.base import ToolAdapter
from aep.tools.context import EgressFactory, PlatformToolContext, owned_by
from aep.tools.egress import DEFAULT_MAX_BYTES, build_egress_client
from aep.tools.ratelimit import ToolRateLimiter

__all__ = ["EXECUTIONS_COUNTER", "MAX_OUTPUT_BYTES", "UNKNOWN_COUNTER", "RegistrySource", "ToolGateway"]

T = TypeVar("T")

_log = structlog.get_logger(__name__)

EXECUTIONS_COUNTER: Final = "aep_tool_executions_total"
UNKNOWN_COUNTER: Final = "aep_tool_unknown_outcomes_total"
PRE_CALL: Final = "pre_call"
CALL: Final = "call"
_STALE_AFTER: Final = timedelta(seconds=30)  # a running row older than timeout + this is taken over
_GRACE_SECONDS: Final = 1.0  # how long a tool that ignores its cancellation is waited for
_MAX_VIOLATIONS: Final = 20
_WORD: Final = re.compile(r"[A-Za-z][A-Za-z0-9_.]{0,63}")
MAX_OUTPUT_BYTES: Final = (
    4 * 1024 * 1024
)  # 04 §8: an output's canonical JSON, whatever the tool is written in
# The failures a system of record gave as its answer (see the module docstring).
_TOOL_MESSAGE_CHARS: Final = 500  # of an untrusted tool's own message, kept as `details.tool_message`
_DEFINITE_FAILURES: Final = frozenset({"tool.entity_not_found", "tool.business_rule", "tool.upstream_error"})
# 02 §11.7: the only codes that end a side-effecting tool's row `failed`, because each says the action did not
# happen. Every other code a write raises is recorded `unknown`.
_WRITE_FAILED: Final = frozenset(
    {
        "tool.entity_not_found",
        "tool.business_rule",
        "tool.upstream_error",
        "tool.rate_limited",
        "tool.upstream_unavailable",
        "tool.egress_denied",
        "tool.input_invalid",
        "tool.not_registered",
    }
)
_SURROGATE: Final = re.compile(r"[\ud800-\udfff]")
_ESCAPED: Final = re.compile(r'[\x00-\x1f"\\]')  # what canonical JSON escapes
_SHORT_ESCAPES: Final = frozenset('"\\\b\f\n\r\t')
_MAX_INT_BITS: Final = 14_000  # about 4,200 digits: past Python's int-to-text limit, so not canonical JSON
_OUTCOMES: Final[Mapping[str, Outcome]] = {
    "succeeded": "success",
    "deduplicated": "success",
    "denied": "denied",
    "failed": "failure",
    "timeout": "failure",
    "cancelled": "failure",
    "unknown": "failure",
}

RowStatus = Literal["failed", "timeout", "unknown", "cancelled"]


# `aep.storage.session.tenant_session`, or a unit test's stand-in: each transaction of the gateway opens here.
Session = Callable[[Engines, str], AbstractAsyncContextManager[AsyncConnection]]


class RegistrySource(Protocol):
    """`aep.registry.snapshot.RegistryCache`, as the gateway needs it."""

    async def current(self) -> RegistrySnapshot: ...


@dataclass(frozen=True)
class _Resolved:
    snapshot: RegistrySnapshot
    tool: ToolView
    capability: CapabilityView
    adapter: ToolAdapter


@dataclass(frozen=True)
class _Base:
    """What every row of one call shares, fixed after step 2."""

    resolved: _Resolved
    call: ToolCall
    ctx: RequestContext  # the caller's, with this tool at the end of the actor chain (02 §3.6)
    args_hash: str
    args_redacted: dict[str, JsonValue]
    detectors: tuple[Detector, ...]  # what an error is redacted with

    @property
    def tool(self) -> ToolView:
        return self.resolved.tool

    @property
    def tenant_id(self) -> str:
        return self.ctx.tenant_id


@dataclass(frozen=True)
class _Facts:
    resource: PolicyResource
    approval: ApprovalContext | None
    confirmation: Confirmation
    arguments_summary: dict[str, JsonValue]


@dataclass(frozen=True)
class _Running:
    tool_execution_id: str
    attempt: int
    started_at: datetime
    started: float  # monotonic


class _Failure(Exception):
    """An attempt that ended without success: the row's status and the error the caller gets."""

    def __init__(self, status: RowStatus, error: PlatformError, *, definite: bool = False) -> None:
        super().__init__(error.code)
        self.status = status
        self.error = error
        self.definite = definite


class _AlreadySucceeded(Exception):
    """Another attempt of the key succeeded between step 6 and step 8."""


class _Escaped(Exception):
    """A `BaseException` a tool raised that is not a cancellation — `SystemExit`, `KeyboardInterrupt`,
    `GeneratorExit`, a class of its own — turned into an ordinary failure inside the task that ran it, so it
    never reaches the event loop. Its class name only."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


def _stage(error: PlatformError, stage: str) -> PlatformError:
    error.details.setdefault("stage", stage)
    return error


class ToolGateway:
    def __init__(
        self,
        *,
        engines: Engines,
        registry: RegistrySource,
        policy: PolicyService,
        approvals: ApprovalVerifier,
        rate_limiter: ToolRateLimiter,
        outputs: OutputStore,
        audit: AuditEmitter,
        adapters: Mapping[str, ToolAdapter],
        secrets: SecretResolver,
        tokens: TransactionTokenIssuer,
        settings: Settings,
        clock: Clock,
        executions: ToolExecutionRepository | None = None,
        egress: EgressFactory = build_egress_client,
        max_response_bytes: int = DEFAULT_MAX_BYTES,
        max_output_bytes: int = MAX_OUTPUT_BYTES,
        id_factory: Callable[[str], str] = new_id,
        monotonic: Callable[[], float] = time.perf_counter,
        session: Session = tenant_session,
    ) -> None:
        self._engines = engines
        self._session = session
        self._registry = registry
        self._policy = policy
        self._approvals = approvals
        self._limiter = rate_limiter
        self._outputs = outputs
        self._audit = audit
        self._adapters = dict(adapters)
        self._secrets = secrets
        self._tokens = tokens
        self._settings = settings
        self._clock = clock
        self._repo = executions or ToolExecutionRepository()
        self._egress = egress
        self._max_bytes = max_response_bytes
        self._max_output_bytes = max_output_bytes
        self._new_id = id_factory
        self._monotonic = monotonic
        # Tasks of tools that ignored their cancellation: held so they are not collected mid-flight, dropped
        # when they end. Their answers are discarded (see `_bounded`).
        self._abandoned: set[asyncio.Task[dict[str, JsonValue]]] = set()
        # Endings of rows that run on after their caller was cancelled (see `_shielded`): held until done.
        self._endings: set[asyncio.Task[Any]] = set()

    # =========================================================================================== execute

    async def execute(self, call: ToolCall, ctx: RequestContext) -> ToolResult:
        try:
            before = await self._before_call(call, ctx)
        except PlatformError:
            raise
        except Exception as exc:
            # Nothing but a `PlatformError` leaves the gateway before the tool is entered (02 §11.4): a store
            # that cannot be reached, a defect. No row is open yet, so there is nothing to end.
            reason = _pre_call_reason(exc)
            _log.error("tool.pre_call_error", tool=call.tool_id, reason=reason, error=type(exc).__name__)
            raise PlatformError("internal.error", details={"reason": reason, "stage": PRE_CALL}) from None
        if isinstance(before, ToolResult):
            return before
        base, decision, running = before
        return await self._run(base, decision, running)

    async def _before_call(
        self, call: ToolCall, ctx: RequestContext
    ) -> ToolResult | tuple["_Base", PolicyDecision, "_Running"]:
        """Steps 1-8: a refusal, a duplicate's answer, or the open `running` row."""
        try:
            resolved = await self._step01_resolve(call, ctx)
            args_hash = self._step02_validate_arguments(resolved, call)
        except PlatformError as exc:
            _stage(exc, PRE_CALL)
            counters.inc(EXECUTIONS_COUNTER, tool=call.tool_id, status="caller_error")
            _log.info("tool.caller_error", tool=call.tool_id, code=exc.code, request_id=ctx.request_id)
            raise
        base = self._base(resolved, call, ctx, args_hash)
        facts = await self._step03_policy_input(base)
        decision = await self._step04_authorize(base, facts)
        await self._step05_obligations(base, decision)
        deduplicated = await self._step06_deduplicate(base, decision)
        if deduplicated is not None:
            return deduplicated
        await self._step07_limit(base, decision)
        try:
            running = await self._step08_start(base, decision)
        except _AlreadySucceeded:
            answered = await self._step06_deduplicate(base, decision)
            if answered is None:  # the winner's row changed again between the two looks
                raise _stage(
                    PlatformError("conflict.state", details={"reason": "attempt_raced"}), PRE_CALL
                ) from None
            return answered
        return base, decision, running

    async def _run(self, base: _Base, decision: PolicyDecision, running: _Running) -> ToolResult:
        executed = False
        try:
            tool_ctx = await self._step09_context(base, running)
            try:
                output = await self._step10_execute(base, tool_ctx)
                executed = True
            finally:
                await self._close(base, tool_ctx)
            output = self._step11_validate_output(base, output)
        except _Failure as failure:
            await self._shielded(self._end(base, decision, running, failure))
            raise failure.error from None
        except asyncio.CancelledError:
            await self._shielded(self._end_cancelled(base, decision, running))
            raise
        except Exception as exc:
            # A defect of the platform's own, not the tool's. After a write ran, its outcome is unknown.
            _log.error("tool.gateway_error", tool=base.tool.tool_id, error=type(exc).__name__)
            defect = (
                self._unknown("gateway_error")
                if executed and base.tool.side_effect
                else _Failure("failed", _stage(PlatformError("internal.error"), CALL))
            )
            await self._shielded(self._end(base, decision, running, defect))
            raise defect.error from None
        # The tool has returned: recording its answer — or, if that fails, the ending that replaces it — runs
        # to its end even if the caller is cancelled meanwhile; the cancellation still reaches the caller.
        return await self._shielded(self._step12_store(base, decision, running, output))

    # ========================================================================== steps 1-7: before the call

    async def _step01_resolve(self, call: ToolCall, ctx: RequestContext) -> _Resolved:
        """The tool and the capability that calls it, from the registry; `active` or pinned `deprecated`."""
        snapshot = await self._registry.current()
        try:
            tool = snapshot.tool(call.tool_id, call.tool_major)
        except PlatformError:  # every version of that major suspended or retired: stopped on purpose
            raise PlatformError(
                "capability.unavailable", "This tool is stopped.", details={"reason": "tool_not_active"}
            ) from None
        if tool is None:
            raise PlatformError("tool.not_registered", details={"reason": "not_in_registry"})
        if tool.status not in ("active", "deprecated"):
            raise PlatformError("capability.unavailable", details={"reason": "tool_not_active"})
        try:
            capability = snapshot.capability(call.capability_id, call.capability_version)
        except PlatformError:
            raise PlatformError(
                "capability.unavailable", details={"reason": "capability_not_active"}
            ) from None
        if capability is None:
            raise PlatformError("capability.not_found")
        # The capability's modes decide confirmation and approval for the tool (02 §12.1): they are taken only
        # from the capability that really calls this tool.
        if capability.tool_ref != f"{call.tool_id}@{call.tool_major}":
            raise PlatformError("tool.not_registered", details={"reason": "not_the_capabilitys_tool"})
        adapter = self._adapters.get(tool.implementation_type)
        if adapter is None:
            raise PlatformError("capability.unavailable", details={"reason": "adapter_not_available"})
        return _Resolved(snapshot, tool, capability, adapter)

    def _step02_validate_arguments(self, resolved: _Resolved, call: ToolCall) -> str:
        """The arguments against the tool's input schema (its patterns run on RE2); and their hash."""
        schema = resolved.tool.input_schema
        if schema is None:
            raise PlatformError("tool.not_registered", details={"reason": "no_input_schema"})
        violations = validate_instance(schema, call.arguments)
        if violations:
            shown: list[JsonValue] = [
                {"path": v.path, "message": v.message} for v in violations[:_MAX_VIOLATIONS]
            ]
            raise PlatformError("tool.input_invalid", details={"violations": shown})
        try:
            digest = sha256_hex(canonical_json(call.arguments))
        except (TypeError, ValueError, UnicodeError):
            raise PlatformError("tool.input_invalid", details={"reason": "not_canonical_json"}) from None
        # What cannot be stored is refused now, not by the database halfway through the call (jsonb holds
        # no NUL character).
        if not _storable(call.arguments):
            raise PlatformError("tool.input_invalid", details={"reason": "not_storable"})
        return digest

    async def _step03_policy_input(self, base: _Base) -> _Facts:
        """The resource, and what stored records say about approval and confirmation — never the caller."""
        tool, capability, snapshot = base.tool, base.resolved.capability, base.resolved.snapshot
        tenant = snapshot.tenant(base.tenant_id)
        enabled = (
            tool.pack_id in tenant.enabled_packs
            and capability.pack_id in tenant.enabled_packs
            and tenant.overrides.get(capability.capability_id, True)
        )
        resource = tool_resource(
            tool, capability, enabled=enabled, reaches_outside=is_external(tool.allowed_hosts, self._settings)
        )
        call = base.call
        try:
            approval: ApprovalContext | None = None
            confirmation: Confirmation
            if call.approval_id is not None:
                record = await self._approvals.verify(call.approval_id, call, base.ctx)
                approval = record.approval
                if record.confirmation == "given":
                    confirmation = "given"
                else:
                    confirmation = await self._approvals.confirmation_state(
                        call.workflow_id, call.task_id, base.ctx
                    )
            else:
                confirmation = await self._approvals.confirmation_state(
                    call.workflow_id, call.task_id, base.ctx
                )
        except PlatformError as exc:
            await self._refuse(base, exc, "denied", None)
            raise
        summary = policy_arguments_summary(call.arguments, capability.policy_arguments)
        return _Facts(resource, approval, confirmation, summary)

    async def _step04_authorize(self, base: _Base, facts: _Facts) -> PolicyDecision:
        """`tool.execute`, decided and recorded by the policy service. No engine, no execution."""
        try:
            decision = await self._policy.authorize(
                "tool.execute",
                facts.resource,
                base.ctx,
                approval=facts.approval,
                arguments_summary=facts.arguments_summary,
                confirmation=facts.confirmation,
                compensation=base.call.compensation,
            )
        except PlatformError as exc:
            await self._refuse(base, exc, "denied", None)
            raise
        if not decision.allow:
            error = denied(decision)
            await self._refuse(base, error, "denied", decision.decision_id)
            raise error
        return decision

    async def _step05_obligations(self, base: _Base, decision: PolicyDecision) -> None:
        """Allowed once approved, or once confirmed, is not allowed now: no record was supplied, or policy did
        not accept the one that was."""
        approval = decision.obligations.require_approval.required
        confirmation = decision.obligations.require_confirmation.required
        if approval or confirmation:
            error = PlatformError(
                "approval.required",
                details={
                    "decision_id": decision.decision_id,
                    "approval_required": approval,
                    "confirmation_required": confirmation,
                },
            )
            await self._refuse(base, error, "denied", decision.decision_id)
            raise error

    async def _step06_deduplicate(self, base: _Base, decision: PolicyDecision) -> ToolResult | None:
        """A `succeeded` row for the key answers again, as `deduplicated`, with its stored output."""
        now = self._clock.now()
        async with self._session(self._engines, base.tenant_id) as conn:
            # A key names one action (02 §11.4): never answered with, or run beside, another one's row.
            await self._same_action(conn, base)
            winner = await self._repo.find_succeeded(conn, base.tenant_id, base.call.idempotency_key)
            if winner is None:
                return None
            stored = (
                None
                if winner.result_ref is None
                else await self._outputs.get(winner.result_ref, base.tenant_id, conn=conn)
            )
            if stored is None or winner.result_ref is None:
                # Done, and its output is gone (a settlement by a person keeps none): running it again could
                # do it twice.
                raise _stage(
                    PlatformError("conflict.state", details={"reason": "succeeded_output_unavailable"}),
                    PRE_CALL,
                )
            new = self._new_execution(base, decision.decision_id, now)
            attempt = await self._repo.insert_terminal(
                conn, new, status="deduplicated", error=None, result_ref=winner.result_ref, finished_at=now
            )
            await self._step13_emit(
                conn,
                base,
                new.tool_execution_id,
                attempt=attempt,
                status="deduplicated",
                decision_id=decision.decision_id,
                extra={"deduplicated_from": winner.tool_execution_id},
            )
        self._step13_count(base, "deduplicated")
        return ToolResult(
            tool_execution_id=new.tool_execution_id,
            status="deduplicated",
            output=stored.content,
            output_ref=winner.result_ref,
            tainted=stored.tainted,
            duration_ms=0,
            attempt=attempt,
        )

    async def _step07_limit(self, base: _Base, decision: PolicyDecision) -> None:
        """The request's tool-call budget, then the tool's rate limits."""
        budget = current_budget()
        try:
            budget.before_tool_call()
        except PlatformError as exc:
            await self._refuse(base, exc, "failed", decision.decision_id)
            raise
        budget.record_tool_call()
        tool = base.tool
        refusal = await self._limiter.check(
            base.tenant_id,
            tool.tool_id,
            base.ctx.principal.subject_id,
            per_tenant_per_minute=tool.rate_per_tenant_per_minute,
            per_subject_per_hour=tool.rate_per_subject_per_hour,
        )
        if refusal is not None:
            error = PlatformError(
                "tool.rate_limited",
                details={"scope": refusal.scope, "retry_after_seconds": refusal.retry_after_seconds},
            )
            await self._refuse(base, error, "failed", decision.decision_id)
            raise error

    # =============================================================================== steps 8-13: the call

    async def _step08_start(self, base: _Base, decision: PolicyDecision) -> _Running:
        """The `running` row, committed before the call; a stale one of the key taken over."""
        now = self._clock.now()
        tool = base.tool
        new = self._new_execution(base, decision.decision_id, now)
        stale_before = now - timedelta(seconds=tool.timeout_seconds) - _STALE_AFTER
        async with self._session(self._engines, base.tenant_id) as conn:
            try:
                inserted = await self._repo.insert_running(
                    conn,
                    new,
                    stale_before=stale_before,
                    stale_status="unknown" if tool.side_effect else "timeout",
                    now=now,
                )
            except PlatformError as exc:
                # Another attempt of the key is running: if it is another action, that is the answer.
                if exc.code == "conflict.state":
                    await self._same_action(conn, base)
                raise
            # Checked again in this transaction, after the insert: two first calls with one key and other
            # arguments cannot both pass step 6 and run — the second to insert sees the first's row, and its
            # own insert (and any take-over) goes with the rollback.
            await self._same_action(conn, base)
            for stale in inserted.taken_over:
                await self._step13_emit(
                    conn,
                    base,
                    stale.tool_execution_id,
                    attempt=stale.attempt,
                    status=stale.status,
                    decision_id=stale.policy_decision_id,
                    error=stale.error,
                    extra={"taken_over_by": new.tool_execution_id},
                )
            if await self._repo.find_succeeded(conn, base.tenant_id, base.call.idempotency_key) is not None:
                raise _AlreadySucceeded
        for stale in inserted.taken_over:
            self._step13_count(base, stale.status)
        return _Running(new.tool_execution_id, inserted.attempt, now, self._monotonic())

    async def _same_action(self, conn: AsyncConnection, base: _Base) -> None:
        """`conflict.state` (`idempotency_key_reused`) when the key has a row for another tool, capability,
        arguments or run (`workflow_id`, or outside a run the request): a key names one action of one run. A
        caller error, like a failure at step 1 or 2: logged and counted, no row."""
        call = base.call
        if not await self._repo.other_action(
            conn,
            base.tenant_id,
            call.idempotency_key,
            tool_id=base.tool.tool_id,
            capability_id=call.capability_id,
            args_hash=base.args_hash,
            workflow_id=call.workflow_id,
            request_id=base.ctx.request_id,
        ):
            return
        counters.inc(EXECUTIONS_COUNTER, tool=call.tool_id, status="caller_error")
        _log.info(
            "tool.caller_error",
            tool=call.tool_id,
            code="conflict.state",
            reason="idempotency_key_reused",
            request_id=base.ctx.request_id,
        )
        raise PlatformError(
            "conflict.state",
            "This idempotency key already names another action.",
            details={"reason": "idempotency_key_reused", "stage": PRE_CALL},
        )

    async def _step09_context(self, base: _Base, running: _Running) -> PlatformToolContext:
        """The connector's credentials, and the context with the egress allow-list."""
        tool, ctx = base.tool, base.ctx
        headers: dict[str, str] = {}
        if tool.auth_mode == "api_key":
            ref = tool.secrets.get(tool.auth_secret or "")
            if not tool.auth_header or ref is None:
                raise self._failure("tool.upstream_unavailable", "api_key_not_declared")
            if not owned_by(ref, tool.pack_id):
                # Another pack's, a tenant's or the platform's credential is never resolved for this tool (04
                # §9.5), whatever the manifest says: SF32 refuses it at validation, this refuses it here.
                _log.warning(
                    "tool.secret_scope_refused", tool=tool.tool_id, secret=tool.auth_secret, scope=_scope(ref)
                )
                raise self._failure("tool.upstream_unavailable", "secret_scope")
            try:
                headers[tool.auth_header] = (await self._secrets.resolve(ref)).get_secret_value()
            except (SecretMissing, ValueError):
                _log.warning("tool.secret_missing", tool=tool.tool_id, secret=tool.auth_secret)
                raise self._failure("tool.upstream_unavailable", "secret_missing") from None
        elif tool.auth_mode == "transaction_token":
            if tool.implementation_type == "http":
                if not tool.auth_audiences:
                    raise self._failure("tool.upstream_unavailable", "audience_not_declared")
                try:
                    token = self._tokens.mint(
                        audience=tool.auth_audiences[0],
                        subject=ctx.principal,
                        actor_chain=ctx.actor_chain,
                        purpose=base.call.capability_id,
                        request_id=ctx.request_id,
                        azd={
                            "capability_id": base.call.capability_id,
                            "tool_execution_id": running.tool_execution_id,
                        },
                    )
                except PlatformError:
                    raise self._failure(
                        "tool.upstream_unavailable", "transaction_tokens_unavailable"
                    ) from None
                headers["Authorization"] = f"Bearer {token}"
        elif tool.auth_mode != "none":
            # `oauth_client_credentials` (WP-5.4), `token_exchange` (later): never another mode's credential.
            raise self._failure("tool.upstream_unavailable", "auth_mode_not_available")
        seconds = self._seconds_left(base)
        return PlatformToolContext(
            tool=tool,
            ctx=ctx,
            actor_chain=ctx.actor_chain,
            capability_id=base.call.capability_id,
            tool_execution_id=running.tool_execution_id,
            idempotency_key=base.call.idempotency_key,
            config=base.resolved.snapshot.tenant(base.tenant_id).configs.get(tool.pack_id, {}),
            deadline=self._clock.now() + timedelta(seconds=max(seconds, 0.0)),
            seconds=seconds,
            clock=self._clock,
            secrets=self._secrets,
            tokens=self._tokens,
            egress=self._egress,
            hosts=self._settings,
            proxy=self._settings.egress_proxy_url or None,
            max_bytes=self._max_bytes,
            connector_headers=headers,
        )

    async def _step10_execute(self, base: _Base, tool_ctx: PlatformToolContext) -> dict[str, JsonValue]:
        """The tool, bounded by its timeout and the request's deadline; what it raised, classified."""
        tool, adapter = base.tool, base.resolved.adapter
        # A copy: what the tool does to its arguments is not the caller's call, nor what the row recorded.
        arguments = copy.deepcopy(base.call.arguments)
        seconds = self._seconds_left(base)
        if seconds <= 0:
            # Nothing was entered, so even a write's outcome is known: it did not happen.
            raise _Failure(
                "timeout", _stage(PlatformError("tool.timeout", details={"reason": "deadline_passed"}), CALL)
            )
        try:
            return await self._bounded(lambda: adapter.run(tool, arguments, tool_ctx), seconds, tool.tool_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise self._classify(base, exc) from None

    def _step11_validate_output(self, base: _Base, output: object) -> dict[str, JsonValue]:
        """The output: an object, storable, at most `max_output_bytes` of canonical JSON, valid against the
        output schema. A refused output is discarded — not stored, not logged — and for a side-effecting tool
        the ending is `unknown`: the action ran, and a malformed answer does not say what it did
        (02 §11.7)."""
        schema = base.tool.output_schema
        if not isinstance(output, dict):
            raise self._output_refused(base, "not_an_object")
        if schema is None:
            raise self._output_refused(base, "no_output_schema")
        if not _storable(output):
            raise self._output_refused(base, "not_storable")
        if _larger_than(output, self._max_output_bytes):
            raise self._output_refused(base, "too_large")
        violations = validate_instance(schema, output)
        if violations:
            raise self._output_refused(base, "schema", violations=len(violations))
        return cast(dict[str, JsonValue], output)

    async def _step12_store(
        self, base: _Base, decision: PolicyDecision, running: _Running, output: dict[str, JsonValue]
    ) -> ToolResult:
        """The output stored, the row `succeeded` — and, in that transaction, step 13's audit event."""
        try:
            committed = await self._commit_success(base, decision, running, output, audited=True)
        except Exception as exc:
            if base.tool.side_effect:
                # The write happened and cannot be recorded as done: never reported as a plain failure.
                _log.error("tool.success_not_recorded", tool=base.tool.tool_id, error=type(exc).__name__)
                failure = self._unknown("record_failed")
                await self._end(base, decision, running, failure)
                raise failure.error from None
            # A read-only answer is still given: recorded again without its audit event (02 §11.4).
            _log.error("tool.recorded_without_audit", tool=base.tool.tool_id, error=type(exc).__name__)
            try:
                committed = await self._commit_success(base, decision, running, output, audited=False)
            except Exception as again:
                _log.error("tool.success_not_recorded", tool=base.tool.tool_id, error=type(again).__name__)
                lost = _Failure(
                    "failed",
                    _stage(PlatformError("internal.error", details={"reason": "record_failed"}), CALL),
                )
                await self._end(base, decision, running, lost)
                raise lost.error from None
        outcome, result = committed
        if outcome == "gone":
            # The row was closed by someone else while this attempt ran (a take-over of a stale row).
            raise _stage(PlatformError("tool.timeout", details={"reason": "row_closed_elsewhere"}), CALL)
        if result is None:
            # Another attempt succeeded first and its output is gone: this one's is not offered in its place.
            raise _stage(
                PlatformError("conflict.state", details={"reason": "succeeded_output_unavailable"}), CALL
            )
        return result

    async def _step13_emit(
        self,
        conn: AsyncConnection,
        base: _Base,
        tool_execution_id: str,
        *,
        attempt: int,
        status: str,
        decision_id: str | None,
        error: ErrorInfo | None = None,
        duration_ms: int | None = None,
        settled: Sequence[str] = (),
        extra: Mapping[str, JsonValue] | None = None,
        outcome: Outcome | None = None,
    ) -> None:
        """`tool.executed` — with `tool.outcome_unknown` as well for an `unknown` ending — and
        `tool.outcome_resolved` for each `unknown` row the answer settled, in the caller's transaction. Ids
        and codes only. `outcome` overrides the one the status implies: a refusal is `denied` whatever its row
        says."""
        details: dict[str, JsonValue] = {
            "tool_execution_id": tool_execution_id,
            "tool_version": base.tool.version,
            "capability_version": base.call.capability_version,
            "attempt": attempt,
            "status": status,
        }
        if duration_ms is not None:
            details["duration_ms"] = duration_ms
        if error is not None:
            details["error_code"] = error.code
            for key in ("stage", "reason"):
                value = error.details.get(key)
                # A word, or nothing: a tool chooses its error's details, and free text there could be
                # anything it was given.
                if isinstance(value, str) and _WORD.fullmatch(value):
                    details[key] = value
        details.update(extra or {})
        if settled:
            details["settled"] = list(settled)
        # Every ending is `tool.executed` (02 §16.2: "any tool execution finishes, including denials"); an
        # unknown one is also `tool.outcome_unknown`, the event a person settling it starts from.
        events = [
            self._event(
                base,
                "tool.executed",
                outcome or _OUTCOMES.get(status, "failure"),
                tool_execution_id,
                decision_id,
                details,
            )
        ]
        if status == "unknown":
            events.append(
                self._event(
                    base, "tool.outcome_unknown", "failure", tool_execution_id, decision_id, dict(details)
                )
            )
        events += [
            self._event(
                base,
                "tool.outcome_resolved",
                "success",
                settled_id,
                None,
                {"tool_execution_id": settled_id, "resolution": "replayed", "answered_by": tool_execution_id},
            )
            for settled_id in settled
        ]
        for event in events:
            await self._audit.emit(conn, event)

    def _step13_count(self, base: _Base, status: str, *, settled: int = 0) -> None:
        """Step 13's telemetry, once the transaction committed. Spans and histograms are WP-7.1's; the
        duration of an ending is known at its two callers, where the duration histogram's comment is."""
        tool = base.tool.tool_id
        counters.inc(EXECUTIONS_COUNTER, tool=tool, status=status)
        if status == "unknown":
            counters.inc(UNKNOWN_COUNTER, tool=tool, resolution="open")
        for _ in range(settled):
            counters.inc(UNKNOWN_COUNTER, tool=tool, resolution="replayed")

    # ===================================================================================== the endings

    async def _refuse(
        self,
        base: _Base,
        error: PlatformError,
        status: Literal["denied", "failed"],
        decision_id: str | None,
    ) -> None:
        """A refusal before the call: its terminal row and its event, in one transaction. A refusal that
        cannot be recorded is still a refusal: the caller gets it whatever happens here."""
        _stage(error, PRE_CALL)
        now = self._clock.now()
        new = self._new_execution(base, decision_id, now)
        info = error.to_error_info()
        try:
            async with self._session(self._engines, base.tenant_id) as conn:
                attempt = await self._repo.insert_terminal(
                    conn, new, status=status, error=info, result_ref=None, finished_at=now
                )
                await self._step13_emit(
                    conn,
                    base,
                    new.tool_execution_id,
                    attempt=attempt,
                    status=status,
                    decision_id=decision_id,
                    error=info,
                    extra={"refused": True},
                    outcome="denied",
                )
        except Exception as exc:
            _log.error(
                "tool.refusal_not_recorded", tool=base.tool.tool_id, code=error.code, error=type(exc).__name__
            )
            return
        _log.info(
            "tool.refused", tool=base.tool.tool_id, code=error.code, tool_execution_id=new.tool_execution_id
        )
        self._step13_count(base, status)

    async def _end(self, base: _Base, decision: PolicyDecision, running: _Running, failure: _Failure) -> None:
        """An attempt that ended without success: the row and its event in one transaction; a definite answer
        settles the key's earlier `unknown` rows."""
        now = self._clock.now()
        duration = self._elapsed_ms(running)
        info = failure.error.to_error_info()
        settled: list[str] = []
        try:
            async with self._session(self._engines, base.tenant_id) as conn:
                ended = await self._repo.finish(
                    conn,
                    base.tenant_id,
                    running.tool_execution_id,
                    status=failure.status,
                    error=info,
                    duration_ms=duration,
                    finished_at=now,
                )
                if not ended:
                    _log.warning("tool.row_closed_elsewhere", tool_execution_id=running.tool_execution_id)
                    return
                if failure.definite:
                    settled = await self._repo.settle_unknown(
                        conn,
                        base.tenant_id,
                        base.call.idempotency_key,
                        answered_by=running.tool_execution_id,
                        now=now,
                    )
                await self._step13_emit(
                    conn,
                    base,
                    running.tool_execution_id,
                    attempt=running.attempt,
                    status=failure.status,
                    decision_id=decision.decision_id,
                    error=info,
                    duration_ms=duration,
                    settled=settled,
                )
        except Exception as exc:
            # The row stays `running` until the stale take-over or the worker closes it (02 §11.4).
            _log.error(
                "tool.end_not_recorded",
                tool=base.tool.tool_id,
                tool_execution_id=running.tool_execution_id,
                error=type(exc).__name__,
            )
            return
        _log.info(
            "tool.executed",
            tool=base.tool.tool_id,
            tool_execution_id=running.tool_execution_id,
            status=failure.status,
            code=failure.error.code,
        )
        # metric: aep_tool_duration_seconds{tool} — `duration` / 1000, the attempt's own time (WP-7.1)
        self._step13_count(base, failure.status, settled=len(settled))

    async def _end_cancelled(self, base: _Base, decision: PolicyDecision, running: _Running) -> None:
        """The caller stopped waiting: a write's outcome is unknown, a read was cancelled. Never `running`."""
        if base.tool.side_effect:
            failure = self._unknown("caller_cancelled")
        else:
            failure = _Failure(
                "cancelled",
                _stage(PlatformError("workflow.cancelled", details={"reason": "caller_cancelled"}), CALL),
            )
        await self._end(base, decision, running, failure)

    async def _commit_success(
        self,
        base: _Base,
        decision: PolicyDecision,
        running: _Running,
        output: dict[str, JsonValue],
        *,
        audited: bool,
    ) -> tuple[SuccessOutcome, ToolResult | None]:
        tool, call = base.tool, base.call
        now = self._clock.now()
        duration = self._elapsed_ms(running)
        output_ref = self._new_id(IdPrefix.OUTPUT)
        tainted = tool.output_trust == "untrusted"
        settled: list[str] = []
        result: ToolResult | None = None
        async with self._session(self._engines, base.tenant_id) as conn:
            outcome = await self._repo.finish_success(
                conn,
                base.tenant_id,
                running.tool_execution_id,
                result_ref=output_ref,
                duration_ms=duration,
                finished_at=now,
            )
            if outcome == "succeeded":
                await self._outputs.put(
                    conn,
                    output_ref=output_ref,
                    tenant_id=base.tenant_id,
                    content=output,
                    classification=tool.classification,
                    tainted=tainted,
                    expires_at=now + timedelta(days=base.ctx.tenant_settings.retention.task_output_days),
                    request_id=base.ctx.request_id,
                    workflow_id=call.workflow_id,
                    task_id=call.task_id,
                )
                settled = await self._repo.settle_unknown(
                    conn, base.tenant_id, call.idempotency_key, answered_by=running.tool_execution_id, now=now
                )
                if audited:
                    await self._step13_emit(
                        conn,
                        base,
                        running.tool_execution_id,
                        attempt=running.attempt,
                        status="succeeded",
                        decision_id=decision.decision_id,
                        duration_ms=duration,
                        settled=settled,
                    )
                result = ToolResult(
                    tool_execution_id=running.tool_execution_id,
                    status="succeeded",
                    output=output,
                    output_ref=output_ref,
                    tainted=tainted,
                    duration_ms=duration,
                    attempt=running.attempt,
                )
            elif outcome == "replayed":
                # The late answer, or a settlement, got there first: one `succeeded` row per key (03 §6).
                winner = await self._repo.find_succeeded(conn, base.tenant_id, call.idempotency_key)
                stored = (
                    None
                    if winner is None or winner.result_ref is None
                    else await self._outputs.get(winner.result_ref, base.tenant_id, conn=conn)
                )
                if audited:
                    await self._step13_emit(
                        conn,
                        base,
                        running.tool_execution_id,
                        attempt=running.attempt,
                        status="timeout",
                        decision_id=decision.decision_id,
                        duration_ms=duration,
                        extra={
                            "resolution": "replayed",
                            "deduplicated_from": None if winner is None else winner.tool_execution_id,
                        },
                    )
                result = self._winners(running, duration, winner, stored)
            else:
                # Not open any more. If a definite answer to another attempt already settled this row
                # (`timeout`, `replayed`, audited then), this late answer is that attempt's duplicate: the
                # winner's output is returned and nothing is written. A row closed as stale is not: "gone".
                own = await self._repo.get(conn, base.tenant_id, running.tool_execution_id)
                if own is not None and own.status == "timeout" and own.resolution == "replayed":
                    winner = await self._repo.find_succeeded(conn, base.tenant_id, call.idempotency_key)
                    stored = (
                        None
                        if winner is None or winner.result_ref is None
                        else await self._outputs.get(winner.result_ref, base.tenant_id, conn=conn)
                    )
                    result = self._winners(running, duration, winner, stored)
                    outcome = "replayed"
                    _log.info(
                        "tool.late_answer_settled", tool=tool.tool_id, tool_execution_id=own.tool_execution_id
                    )
                    return outcome, result
        if outcome != "gone":
            status = "succeeded" if outcome == "succeeded" else "timeout"
            _log.info(
                "tool.executed", tool=tool.tool_id, tool_execution_id=running.tool_execution_id, status=status
            )
            # metric: aep_tool_duration_seconds{tool} — `duration` / 1000, the attempt's own time (WP-7.1)
            self._step13_count(base, status, settled=len(settled))
        return outcome, result

    @staticmethod
    def _winners(
        running: _Running, duration: int, winner: ExecutionRow | None, stored: StoredOutput | None
    ) -> ToolResult | None:
        if winner is None or winner.result_ref is None or stored is None:
            return None
        return ToolResult(
            tool_execution_id=running.tool_execution_id,
            status="deduplicated",
            output=stored.content,
            output_ref=winner.result_ref,
            tainted=stored.tainted,
            duration_ms=duration,
            attempt=running.attempt,
        )

    # ======================================================================================== helpers

    def _base(self, resolved: _Resolved, call: ToolCall, ctx: RequestContext, args_hash: str) -> _Base:
        tool = resolved.tool
        chain = [*ctx.actor_chain, Actor(type="tool", id=tool.tool_id, version=tool.version)]
        redacted = redact(call.arguments, field_paths=tool.redact_input_fields).value
        assert isinstance(redacted, dict)
        known = KnownValues.of(values_at(call.arguments, tool.redact_input_fields))
        return _Base(
            resolved=resolved,
            call=call,
            ctx=ctx.model_copy(update={"actor_chain": chain}),
            args_hash=args_hash,
            args_redacted=redacted,
            detectors=(*GLOBAL_PATTERNS, known),
        )

    def _new_execution(self, base: _Base, decision_id: str | None, now: datetime) -> NewExecution:
        call, tool = base.call, base.tool
        return NewExecution(
            tool_execution_id=self._new_id(IdPrefix.TOOL_EXECUTION),
            tenant_id=base.tenant_id,
            request_id=base.ctx.request_id,
            workflow_id=call.workflow_id,
            task_id=call.task_id,
            agent_run_id=call.agent_run_id,
            tool_id=tool.tool_id,
            tool_version=tool.version,
            capability_id=call.capability_id,
            capability_version=call.capability_version,
            idempotency_key=call.idempotency_key,
            args_hash=base.args_hash,
            args_redacted=base.args_redacted,
            policy_decision_id=decision_id,
            approval_id=call.approval_id,
            started_at=now,
        )

    def _event(
        self,
        base: _Base,
        event_type: str,
        outcome: Outcome,
        tool_execution_id: str,
        decision_id: str | None,
        details: dict[str, JsonValue],
    ) -> AuditEvent:
        ctx = base.ctx
        return AuditEvent(
            tenant_id=ctx.tenant_id,
            occurred_at=self._clock.now(),
            event_type=event_type,
            outcome=outcome,
            actor=list(ctx.actor_chain),
            subject_id=ctx.principal.subject_id,
            tool_id=base.tool.tool_id,
            capability_id=base.call.capability_id,
            target={"type": "tool_execution", "id": tool_execution_id},
            request_id=ctx.request_id,
            workflow_id=base.call.workflow_id,
            trace_id=ctx.trace_id,
            policy_decision_id=decision_id,
            approval_id=base.call.approval_id,
            details=details,
        )

    def _seconds_left(self, base: _Base) -> float:
        """`min(timeoutSeconds, what is left of the request's max_runtime_seconds)`."""
        ctx = base.ctx
        deadline = ctx.received_at + timedelta(seconds=ctx.budget.max_runtime_seconds)
        left = (deadline - self._clock.now()).total_seconds()
        return min(float(base.tool.timeout_seconds), left)

    def _elapsed_ms(self, running: _Running) -> int:
        return max(0, round((self._monotonic() - running.started) * 1000))

    def _failure(self, code: str, reason: str) -> _Failure:
        status: RowStatus = "timeout" if code == "tool.timeout" else "failed"
        return _Failure(status, _stage(PlatformError(code, details={"reason": reason}), CALL))

    def _unknown(self, reason: str, **details: JsonValue) -> _Failure:
        return _Failure(
            "unknown",
            _stage(PlatformError("tool.outcome_unknown", details={"reason": reason, **details}), CALL),
        )

    def _output_refused(self, base: _Base, cause: str, *, violations: int | None = None) -> _Failure:
        """An output that is not accepted (steps 10 and 11): `tool.output_invalid` for a read; for a write
        `unknown`, reason `output_invalid`, with what was wrong as `cause`."""
        extra: dict[str, JsonValue] = {} if violations is None else {"violations": violations}
        if base.tool.side_effect:
            return self._unknown("output_invalid", cause=cause, **extra)
        return _Failure(
            "failed", _stage(PlatformError("tool.output_invalid", details={"reason": cause, **extra}), CALL)
        )

    def _classify(self, base: _Base, exc: Exception) -> _Failure:
        """What a failure at step 10 means for the row (02 §11.4, §11.7)."""
        side_effect = base.tool.side_effect
        name = exc.name if isinstance(exc, _Escaped) else type(exc).__name__
        if isinstance(exc, TimeoutError):
            return self._unknown("timeout") if side_effect else self._failure("tool.timeout", "timeout")
        if isinstance(exc, ToolError | PlatformError):
            code, message, details = exc.code, exc.message, dict(exc.details)
        elif isinstance(exc, httpx.TransportError):
            if side_effect:
                return self._unknown(name)
            return _Failure(
                "failed",
                _stage(PlatformError("tool.upstream_unavailable", details={"exception": name}), CALL),
            )
        else:
            _log.warning("tool.unexpected_exception", tool=base.tool.tool_id, error_type=name)
            if side_effect:
                return self._unknown(name)
            return _Failure(
                "failed",
                _stage(
                    PlatformError("tool.upstream_error", details={"exception": name, "unexpected": True}),
                    CALL,
                ),
            )
        if code == "tool.output_invalid":
            # Which fields broke the schema is left out: their names can be the upstream's own text.
            violations = details.get("violations")
            cause = details.get("reason")
            count = len(violations) if isinstance(violations, list) else None
            return self._output_refused(
                base,
                cause if isinstance(cause, str) and _WORD.fullmatch(cause) else "schema",
                violations=count,
            )
        if side_effect and code not in _WRITE_FAILED and code not in ("tool.timeout", "tool.outcome_unknown"):
            # The list of 02 §11.7 is closed: any other code a write raises does not say the action did not
            # happen. Which code it was goes with the ending, if it is a word.
            return self._unknown("code_not_definite", code=code if _WORD.fullmatch(code) else "tool.unknown")
        if code in ("tool.timeout", "tool.outcome_unknown"):
            if side_effect:
                return self._unknown(str(details.get("reason", code)))
            if code == "tool.timeout":
                return _Failure("timeout", self._error(base, code, message, details))
            # A read has no unknown outcome: no answer is an unavailable upstream.
            return _Failure("failed", self._error(base, "tool.upstream_unavailable", None, details))
        return _Failure(
            "failed", self._error(base, code, message, details), definite=code in _DEFINITE_FAILURES
        )

    def _error(
        self, base: _Base, code: str, message: str | None, details: Mapping[str, JsonValue]
    ) -> PlatformError:
        """An error a tool raised, as it is stored, audited and raised: its text redacted (see the module)."""
        clean_message = None
        if message is not None:
            redacted_message = redact(message, patterns=base.detectors).value
            # As jsonb will hold it: a NUL in a tool's message must not make the row impossible to close.
            clean_message = normalise_details({"m": redacted_message}).get("m") if redacted_message else None
        clean_details = redact(dict(details), patterns=base.detectors).value
        assert isinstance(clean_details, dict)
        try:
            stored = normalise_details(clean_details)
        except ValueError:  # a number jsonb and the audit hash cannot both hold: the details are dropped
            stored = {"reason": "details_not_storable"}
        text = clean_message if isinstance(clean_message, str) else None
        if text is not None and base.tool.output_trust == "untrusted":
            # Its words are its output (see the module): data beside the error, never the error's message.
            stored = {**stored, "tool_message": text[:_TOOL_MESSAGE_CHARS]}
            text = None
        return _stage(PlatformError(code, text, details=stored), CALL)

    async def _close(self, base: _Base, tool_ctx: PlatformToolContext) -> None:
        """Close the context's client. A failure here must not replace the call's own outcome — a write
        that ended `unknown` reported as a plain failure — so it is logged, by class name, and dropped."""
        try:
            await tool_ctx.aclose()
        except Exception as exc:
            _log.warning("tool.context_close_failed", tool=base.tool.tool_id, error=type(exc).__name__)

    async def _bounded(
        self, start: Callable[[], Awaitable[dict[str, JsonValue]]], seconds: float, tool_id: str
    ) -> dict[str, JsonValue]:
        """Run the adapter under `asyncio.timeout`, in a task bounded from outside as well: a tool that
        catches its cancellation and carries on is left behind after the grace, and what it returns later is
        never read. The task is held in `_abandoned` until it ends, so it is never a task nobody owns."""

        async def bounded() -> dict[str, JsonValue]:
            try:
                async with asyncio.timeout(seconds):
                    return await start()
            except asyncio.CancelledError:
                raise
            except Exception:
                raise
            except BaseException as exc:
                # Raised out of a task, `SystemExit` and `KeyboardInterrupt` would stop the event loop and
                # anything else would leave the row open: here each is a failure of the tool (02 §11.4).
                raise _Escaped(type(exc).__name__) from None

        task = asyncio.get_running_loop().create_task(bounded(), name=f"aep-tool-{tool_id}")
        try:
            done, _ = await asyncio.wait({task}, timeout=seconds + _GRACE_SECONDS)
        except asyncio.CancelledError:
            self._abandon(task)
            raise
        if task not in done:
            _log.warning("tool.abandoned", tool=tool_id)
            self._abandon(task)
            raise TimeoutError
        return task.result()

    async def _shielded(self, ending: Coroutine[Any, Any, T]) -> T:
        """Run the transaction that ends a row in a task the gateway holds, awaited under `asyncio.shield`: a
        caller cancelled again while it runs gets its cancellation at once, and the ending completes on its
        own — a row is never left `running` because its caller was cancelled twice (02 §11.4)."""
        task = asyncio.get_running_loop().create_task(ending)
        self._endings.add(task)
        task.add_done_callback(self._ended)
        return await asyncio.shield(task)

    def _ended(self, task: asyncio.Task[Any]) -> None:
        self._endings.discard(task)
        if not task.cancelled() and task.exception() is not None:
            _log.error("tool.ending_failed", error=type(task.exception()).__name__)

    def _abandon(self, task: asyncio.Task[dict[str, JsonValue]]) -> None:
        task.cancel()
        self._abandoned.add(task)
        task.add_done_callback(self._forget)

    def _forget(self, task: asyncio.Task[dict[str, JsonValue]]) -> None:
        self._abandoned.discard(task)
        if not task.cancelled():
            task.exception()  # retrieved, so it is not reported as unhandled; the answer itself is discarded


def _scope(ref: str) -> str:
    try:
        return parse_secret_ref(ref).scope
    except ValueError:
        return "malformed"


def _pre_call_reason(exc: Exception) -> str:
    """`storage_unavailable` for a database (or store) that cannot be reached; otherwise the class name."""
    if isinstance(exc, OSError | sa_exc.OperationalError | sa_exc.InterfaceError | sa_exc.TimeoutError):
        return "storage_unavailable"
    if isinstance(exc, sa_exc.DBAPIError) and exc.connection_invalidated:
        return "storage_unavailable"
    name = type(exc).__name__
    return name if _WORD.fullmatch(name) else "internal_error"


def _storable(value: object) -> bool:
    """What jsonb and canonical JSON can both hold: string keys; no NUL and no lone surrogate in a key or a
    string; no number that is not finite, and no integer too long to write as text. Walked without recursion,
    so a deeply nested value is answered, not a `RecursionError`."""
    stack = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            if "\x00" in node or _SURROGATE.search(node):
                return False
        elif isinstance(node, bool) or node is None:
            continue
        elif isinstance(node, float):
            if not math.isfinite(node):
                return False
        elif isinstance(node, int):
            if node.bit_length() > _MAX_INT_BITS:
                return False
        elif isinstance(node, dict):
            for key, item in node.items():
                if not isinstance(key, str):
                    return False
                stack += (key, item)
        elif isinstance(node, list):
            stack.extend(node)
        else:
            return False
    return True


def _string_size(text: str) -> int:
    """Bytes of `text` as canonical JSON writes it (quoted, escaped, UTF-8), without copying an ASCII one."""
    size = 2 + (len(text) if text.isascii() else len(text.encode("utf-8")))
    for match in _ESCAPED.finditer(text):
        size += 1 if match.group() in _SHORT_ESCAPES else 5
    return size


def _larger_than(value: object, limit: int) -> bool:
    """Whether the canonical JSON of a storable value is longer than `limit` bytes — measured, not written:
    no second copy of the output is built, and the walk stops as soon as the limit is passed."""
    size = 0
    stack = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            size += _string_size(node)
        elif node is None or node is True:
            size += 4
        elif node is False:
            size += 5
        elif isinstance(node, float):
            size += len(float.__repr__(node))
        elif isinstance(node, int):
            size += len(str(node))
        elif isinstance(node, dict):
            size += 1 + max(len(node), 1) + len(node)  # braces, commas, colons
            for key, item in node.items():
                stack += (key, item)
        elif isinstance(node, list):
            size += 1 + max(len(node), 1)  # brackets, commas
            stack.extend(node)
        if size > limit:
            return True
    return False
