"""`CapabilityInvoker`: the single path by which anything executes (05 §7).

The router's direct path, both engines, the agent runtime and the entity resolver reach a capability here and
nowhere else; only this module (and the composition root that builds it) imports the tool gateway.

`preflight` is the five steps of 05 §7, in order, and returns a result instead of raising for anything that is
the call's own: a capability that is stopped, arguments that do not fit, a policy that says no. Only a defect
(a database that cannot be read) leaves it as an exception. The steps, and where each is:

1. `_capability` — the pinned version, else the active one; a stopped one is `capability.revoked`.
2. `_arguments` — literals, bound outputs (read from `task_outputs`, carrying their taint), then the
   capability's `inputDefaults` for what is still absent. The clock is read once per task (`defaults_at`).
3. `_validate` — the arguments against the capability's input schema, before policy is asked.
4. `_decide` — the policy input for `capability.invoke`, stored and audited by `PolicyService.authorize`.
5. `_outcome` — a denial, an obligation (approval or confirmation) that is still owed, or `Passed`.

`invoke` resolves the same arguments again (steps 1-3: no second decision is asked of policy, the gateway asks
its own `tool.execute`), dispatches on the execution type, validates the result against the capability's
output schema and returns it. A tool result is stored by the gateway in the transaction that ends its row; a
result of any other executor is stored here through `OutputStore`, with its evidence. Nothing but the
request record reads the evidence: the result handed back has none.

What this module does not do yet, because the work that would is later: the `retrieval` and `agent` types
(WP-6.2, WP-4.4) are `capability.unavailable`; `risk.boundedOutput` does not clear taint and nothing marks an
output `contained` (WP-6.4, WP-6.9) — an output is as tainted as the gateway says.
"""

import copy
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Final, Protocol
from zoneinfo import ZoneInfo

import structlog

from aep.common.approvals import ApprovalSpec
from aep.common.budget import current_budget
from aep.common.capabilities import (
    CapabilityCall,
    CapabilityResult,
    InputBinding,
    PreflightFailed,
    PreflightNeedsApproval,
    PreflightPassed,
    PreflightResult,
)
from aep.common.clock import Clock, format_timestamp
from aep.common.errors import PlatformError
from aep.common.hashing import approval_payload_hash
from aep.common.hosts import is_external
from aep.common.ids import IdPrefix, new_id
from aep.common.ports import ApprovalVerifier
from aep.common.schemas import validate_instance
from aep.common.settings import Settings
from aep.common.tools import ToolCall
from aep.common.types import JsonValue, RequestContext, Taint, UsageSummary
from aep.policies.models import Confirmation, PolicyDecision
from aep.policies.resources import capability_resource, policy_arguments_summary
from aep.policies.service import PolicyService, denied
from aep.registry.snapshot import CurrentSnapshot, RegistrySnapshot
from aep.registry.views import CapabilityView, ToolView
from aep.storage.engine import Engines
from aep.storage.repositories.outputs import OutputStore
from aep.storage.session import tenant_session
from aep.tools.gateway import ToolGateway
from aep.tools.idempotency import derive_idempotency_key

__all__ = [
    "CapabilityCall",
    "CapabilityInvoker",
    "CapabilityResult",
    "Executed",
    "InputBinding",
    "PreflightFailed",
    "PreflightNeedsApproval",
    "PreflightPassed",
    "PreflightResult",
    "TypeExecutor",
]

_log = structlog.get_logger(__name__)

_MAX_VIOLATIONS: Final = 20
_TOOL_REF: Final = re.compile(r"^(?P<tool>[A-Za-z0-9_.\-]+)@(?P<major>[0-9]+)$")
_PATH_STEP: Final = re.compile(r"\.([A-Za-z_][A-Za-z0-9_]*)|\[([0-9]+)\]")


@dataclass(frozen=True)
class Executed:
    """What an executor of a type other than `tool` hands back beside its output: the evidence is stored with
    the output and goes no further (05 §7)."""

    output: dict[str, JsonValue]
    tainted: bool = False
    evidence: dict[str, JsonValue] | None = None
    usage: UsageSummary = field(default_factory=UsageSummary)


class TypeExecutor(Protocol):
    """The knowledge answerer or the agent runtime, behind the invoker (05 §7). None is built yet; the
    invoker takes them as parts so that storing an output with its evidence is testable before they exist."""

    async def run(
        self, capability: CapabilityView, arguments: Mapping[str, JsonValue], ctx: RequestContext
    ) -> Executed: ...


@dataclass(frozen=True)
class _Prepared:
    """Steps 1-3 done: the capability, its tool, the arguments, and the context with the taint the call's
    bound outputs add."""

    snapshot: RegistrySnapshot
    capability: CapabilityView
    tool: ToolView | None
    arguments: dict[str, JsonValue]
    ctx: RequestContext
    defaults_at: datetime


class CapabilityInvoker:
    def __init__(
        self,
        *,
        engines: Engines,
        registry: CurrentSnapshot,
        policy: PolicyService,
        gateway: ToolGateway,
        approvals: ApprovalVerifier,
        outputs: OutputStore,
        clock: Clock,
        settings: Settings,
        executors: Mapping[str, TypeExecutor] | None = None,
        session: Callable[..., Any] = tenant_session,
    ) -> None:
        self._engines = engines
        self._registry = registry
        self._policy = policy
        self._gateway = gateway
        self._approvals = approvals
        self._outputs = outputs
        self._clock = clock
        self._settings = settings
        self._executors = dict(executors or {})
        self._session = session

    # ============================================================================================ preflight

    async def preflight(
        self, call: CapabilityCall, ctx: RequestContext, *, defaults_at: datetime | None = None
    ) -> PreflightResult:
        try:
            prepared = await self._prepare(call, ctx, defaults_at)
            decision = await self._decide(call, prepared)
            return await self._outcome(call, prepared, decision)
        except PlatformError as exc:
            return PreflightFailed(error=exc.to_error_info())

    async def _prepare(
        self, call: CapabilityCall, ctx: RequestContext, defaults_at: datetime | None
    ) -> _Prepared:
        """Steps 1, 2 and 3 of 05 §7."""
        snapshot = await self._registry.current()
        capability = self._capability(snapshot, call)  # step 1
        instant = defaults_at or self._clock.now()
        arguments, ctx = await self._arguments(call, capability, ctx, instant)  # step 2
        self._validate(capability, arguments)  # step 3
        tool = self._tool(snapshot, capability)
        ctx = self._contained_is_external(ctx, capability, tool)
        return _Prepared(snapshot, capability, tool, arguments, ctx, instant)

    # ---- step 1

    def _capability(self, snapshot: RegistrySnapshot, call: CapabilityCall) -> CapabilityView:
        capability = snapshot.capability(call.capability_id, call.capability_version)  # a revoked pin raises
        if capability is None:
            if call.capability_version is None and snapshot.was_revoked("capability", call.capability_id):
                raise PlatformError(
                    "capability.revoked", details={"kind": "capability", "id": call.capability_id}
                )
            raise PlatformError("capability.not_found")
        if capability.status not in ("active", "deprecated"):
            raise PlatformError(
                "capability.revoked", details={"kind": "capability", "id": call.capability_id}
            )
        return capability

    # ---- step 2

    async def _arguments(
        self, call: CapabilityCall, capability: CapabilityView, ctx: RequestContext, instant: datetime
    ) -> tuple[dict[str, JsonValue], RequestContext]:
        arguments: dict[str, JsonValue] = copy.deepcopy(call.arguments)
        duplicate = sorted(set(arguments) & set(call.input_bindings))
        if duplicate:
            raise PlatformError(
                "tool.input_invalid", details={"reason": "binding_and_literal", "fields": list(duplicate)}
            )
        taint = ctx.taint
        for name, binding in call.input_bindings.items():
            value, taint = await self._bound(call, ctx, binding, taint)
            arguments[name] = value
        for name, default in capability.input_defaults.items():
            if name in arguments:
                continue
            applies, resolved = self._default(default, call, ctx, instant)
            if applies:
                arguments[name] = resolved
        if (
            capability.execution_type == "retrieval"
            and "question" not in arguments
            and call.message is not None
        ):
            # The user's own words fill a retrieval capability's `question` (05 §4.1 step 3, 08 §4.1).
            arguments["question"] = call.message
        if taint != ctx.taint:
            ctx = ctx.model_copy(update={"taint": taint})
        return arguments, ctx

    async def _bound(
        self, call: CapabilityCall, ctx: RequestContext, binding: InputBinding, taint: Taint
    ) -> tuple[JsonValue, Taint]:
        """The value an earlier task's output holds at `binding.path`, and the taint it carries into this
        call: tainted content sets it, a contained output is listed (02 §20.7)."""
        stored = await self._outputs.for_task(
            ctx.tenant_id,
            task_id=binding.task_id,
            request_id=None if call.workflow_id else call.scope_id,
            workflow_id=call.workflow_id,
        )
        if stored is None:
            raise PlatformError("tool.input_invalid", details={"reason": "binding_unresolved"})
        value = _at_path(stored.content, binding.path)
        if stored.tainted:
            sources = [*taint.sources, f"output:{binding.task_id}"]
            taint = taint.model_copy(
                update={"untrusted_content": True, "sources": list(dict.fromkeys(sources))}
            )
        if stored.contained and binding.task_id not in taint.contained:
            taint = taint.model_copy(update={"contained": [*taint.contained, binding.task_id]})
        return value, taint

    def _default(
        self, default: JsonValue, call: CapabilityCall, ctx: RequestContext, instant: datetime
    ) -> tuple[bool, JsonValue]:
        """A manifest default: a literal, or `$ctx.<name>` — fixed for the life of the task (05 §7 step 2).
        The flag says whether there is a value: `$ctx.message` of a request without text has none."""
        if not (isinstance(default, str) and default.startswith("$ctx.")):
            return True, copy.deepcopy(default)
        name = default[len("$ctx.") :]
        if name == "locale":
            return True, ctx.locale
        if name == "timezone":
            return True, ctx.timezone
        if name == "today":
            return True, instant.astimezone(ZoneInfo(ctx.timezone)).date().isoformat()
        if name == "now":
            return True, format_timestamp(instant)
        if name == "message":
            return call.message is not None, call.message
        raise PlatformError("tool.input_invalid", details={"reason": "unknown_context_default"})

    # ---- step 3

    def _validate(self, capability: CapabilityView, arguments: Mapping[str, JsonValue]) -> None:
        schema = capability.input_schema
        if schema is None:
            raise PlatformError("tool.not_registered", details={"reason": "no_input_schema"})
        violations = validate_instance(schema, dict(arguments))
        if violations:
            shown: list[JsonValue] = [
                {"path": v.path, "message": v.message} for v in violations[:_MAX_VIOLATIONS]
            ]
            raise PlatformError("tool.input_invalid", details={"violations": shown})

    def _tool(self, snapshot: RegistrySnapshot, capability: CapabilityView) -> ToolView | None:
        if capability.execution_type != "tool":
            return None
        match = _TOOL_REF.match(capability.tool_ref or "")
        if match is None:
            raise PlatformError("tool.not_registered", details={"reason": "bad_tool_ref"})
        tool = snapshot.tool(match["tool"], match["major"])
        if tool is None:
            raise PlatformError("tool.not_registered", details={"reason": "not_in_registry"})
        return tool

    def _reaches_outside(self, tool: ToolView | None) -> bool:
        return tool is not None and is_external(tool.allowed_hosts, self._settings)

    def _contained_is_external(
        self, ctx: RequestContext, capability: CapabilityView, tool: ToolView | None
    ) -> RequestContext:
        """A bounded value is not sent outside unseen, directly or by way of another step (02 §20.7)."""
        if not ctx.taint.contained:
            return ctx
        if not (capability.external_communication or self._reaches_outside(tool)):
            return ctx
        sources = [*ctx.taint.sources, *(f"contained:{task}" for task in ctx.taint.contained)]
        return ctx.model_copy(
            update={
                "taint": ctx.taint.model_copy(
                    update={"untrusted_content": True, "sources": list(dict.fromkeys(sources))}
                )
            }
        )

    # ---- step 4

    async def _decide(self, call: CapabilityCall, prepared: _Prepared) -> PolicyDecision:
        capability, ctx = prepared.capability, prepared.ctx
        tenant = prepared.snapshot.tenant(ctx.tenant_id)
        enabled = capability.pack_id in tenant.enabled_packs and tenant.overrides.get(
            capability.capability_id, True
        )
        confirmation: Confirmation = await self._approvals.confirmation_state(
            call.workflow_id, call.task_id, ctx
        )
        return await self._policy.authorize(
            "capability.invoke",
            capability_resource(
                capability, enabled=enabled, reaches_outside=self._reaches_outside(prepared.tool)
            ),
            ctx,
            acting_agent=call.acting_agent,
            arguments_summary=policy_arguments_summary(prepared.arguments, capability.policy_arguments),
            confirmation=confirmation,
            compensation=call.compensation,
        )

    # ---- step 5

    async def _outcome(
        self, call: CapabilityCall, prepared: _Prepared, decision: PolicyDecision
    ) -> PreflightResult:
        if not decision.allow:
            return PreflightFailed(error=denied(decision).to_error_info())
        capability, ctx = prepared.capability, prepared.ctx
        approval = decision.obligations.require_approval
        confirmation = decision.obligations.require_confirmation
        if approval.required or confirmation.required:
            principals = capability.approver_principals or approval.approver_principals
            rule = approval.rule if approval.required else confirmation.rule
            spec = ApprovalSpec(
                capability_id=capability.capability_id,
                capability_version=capability.version,
                arguments=prepared.arguments,
                payload_hash=approval_payload_hash(
                    tenant_id=ctx.tenant_id,
                    capability_id=capability.capability_id,
                    capability_version=capability.version,
                    arguments=prepared.arguments,
                    requested_by=ctx.principal.subject_id,
                ),
                approver_principals=list(principals),
                min_approvals=approval.min_approvals if approval.required else 0,
                expires_in_seconds=capability.approval_expiry_seconds or approval.expires_in_seconds,
                confirmation_required=confirmation.required,
                policy_rule=rule,
                taint_sources=list(ctx.taint.sources),
            )
            return PreflightNeedsApproval(spec=spec)
        key = derive_idempotency_key(
            tenant_id=ctx.tenant_id,
            scope_id=call.scope_id,
            task_id=call.task_id,
            capability_id=capability.capability_id,
            capability_version=capability.version,
            arguments=prepared.arguments,
        )
        return PreflightPassed(
            capability_id=capability.capability_id,
            capability_version=capability.version,
            arguments=prepared.arguments,
            idempotency_key=key,
            defaults_at=prepared.defaults_at,
            decision_id=decision.decision_id,
            tainted=ctx.taint.untrusted_content,
        )

    # =============================================================================================== invoke

    async def invoke(
        self,
        call: CapabilityCall,
        ctx: RequestContext,
        *,
        idempotency_key: str,
        approval_id: str | None = None,
        defaults_at: datetime | None = None,
    ) -> CapabilityResult:
        """Run the call. `defaults_at` is the instant `preflight` returned (`PreflightPassed.defaults_at`):
        without it the arguments are resolved at this instant, and a key derived earlier may not match."""
        prepared = await self._prepare(call, ctx, defaults_at)
        capability = prepared.capability
        if capability.execution_type == "tool":
            result = await self._run_tool(call, prepared, idempotency_key, approval_id)
        elif capability.execution_type in self._executors:
            result = await self._run_executor(call, prepared)
        else:
            # `retrieval` (WP-6.2), `agent` (WP-4.4); a `workflow` capability is started from a request and
            # never dispatched here (05 §7).
            raise PlatformError(
                "capability.unavailable", details={"reason": f"{capability.execution_type}_not_available"}
            )
        self._validate_output(capability, result.output)
        return result

    async def _run_tool(
        self, call: CapabilityCall, prepared: _Prepared, key: str, approval_id: str | None
    ) -> CapabilityResult:
        capability, tool = prepared.capability, prepared.tool
        assert tool is not None  # `_prepare` found it for a `tool` capability
        tool_call = ToolCall(
            tool_id=tool.tool_id,
            tool_major=int(tool.version.split(".")[0]),
            capability_id=capability.capability_id,
            capability_version=capability.version,
            arguments=prepared.arguments,  # the capability's resolved arguments, unchanged (rule C4)
            idempotency_key=key,
            approval_id=approval_id,
            workflow_id=call.workflow_id,
            task_id=call.task_id,
            agent_run_id=call.agent_run_id,
            compensation=call.compensation,
        )
        result = await self._gateway.execute(tool_call, prepared.ctx)
        return CapabilityResult(
            output=result.output,
            output_ref=result.output_ref,
            tainted=result.tainted,
            usage=UsageSummary(tool_calls=1),
        )

    async def _run_executor(self, call: CapabilityCall, prepared: _Prepared) -> CapabilityResult:
        capability, ctx = prepared.capability, prepared.ctx
        current_budget()  # called inside a request's budget scope, as the gateway's callers are
        executed = await self._executors[capability.execution_type].run(capability, prepared.arguments, ctx)
        ref = new_id(IdPrefix.OUTPUT)
        now = self._clock.now()
        async with self._session(self._engines, ctx.tenant_id) as conn:
            await self._outputs.put(
                conn,
                output_ref=ref,
                tenant_id=ctx.tenant_id,
                content=executed.output,
                classification=capability.classification,
                tainted=executed.tainted or ctx.taint.untrusted_content,
                expires_at=now + timedelta(days=ctx.tenant_settings.retention.task_output_days),
                request_id=ctx.request_id,
                workflow_id=call.workflow_id,
                task_id=call.task_id,
                evidence=executed.evidence,
            )
        # The evidence stays on the stored row: the caller is given the output and nothing beside it.
        return CapabilityResult(
            output=executed.output,
            output_ref=ref,
            tainted=executed.tainted or ctx.taint.untrusted_content,
            usage=executed.usage,
            evidence=None,
        )

    def _validate_output(self, capability: CapabilityView, output: dict[str, JsonValue]) -> None:
        """The result against the capability's output schema. What failed is never said: the paths stay in
        no log and no error — the output may hold what a tool read."""
        schema = capability.output_schema
        if schema is None:
            return
        if validate_instance(schema, output):
            _log.error("invoke.output_invalid", capability=capability.capability_id)
            raise PlatformError("tool.output_invalid", details={"reason": "capability_schema"})


def _at_path(value: JsonValue, path: str) -> JsonValue:
    """`$`, `$.total`, `$.rows[0].team`: a dotted path into an output (02 §9.2)."""
    if not path.startswith("$"):
        raise PlatformError("tool.input_invalid", details={"reason": "binding_path"})
    rest = path[1:]
    position = 0
    current: JsonValue = value
    while position < len(rest):
        match = _PATH_STEP.match(rest, position)
        if match is None:
            raise PlatformError("tool.input_invalid", details={"reason": "binding_path"})
        position = match.end()
        if match.group(1) is not None:
            if not isinstance(current, dict) or match.group(1) not in current:
                raise PlatformError("tool.input_invalid", details={"reason": "binding_unresolved"})
            current = current[match.group(1)]
        else:
            index = int(match.group(2))
            if not isinstance(current, list) or index >= len(current):
                raise PlatformError("tool.input_invalid", details={"reason": "binding_unresolved"})
            current = current[index]
    return copy.deepcopy(current)
