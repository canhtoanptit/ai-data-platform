"""What is said to the capability invoker and what it answers (05 §7, 02 §13.1).

They are defined here, not in `aep.orchestration.invoker`, because the `CapabilityCaller` port
(`aep.common.ports`) names them and the agent runtime, a layer below the invoker, builds a `CapabilityCall`
and reads a `CapabilityResult` through that port. `aep.orchestration.invoker` re-exports them.
"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field

from aep.common.approvals import ApprovalSpec
from aep.common.errors import ErrorInfo
from aep.common.types import ActingAgent, ContractModel, JsonValue, UsageSummary

__all__ = [
    "CapabilityCall",
    "CapabilityResult",
    "InputBinding",
    "PreflightFailed",
    "PreflightNeedsApproval",
    "PreflightPassed",
    "PreflightResult",
]


class InputBinding(ContractModel):
    """An argument that is the output of an earlier task (02 §9.2): `path` is `$`, `$.total` or
    `$.rows[0].team`."""

    task_id: str  # the producing task
    path: str = "$"


class CapabilityCall(ContractModel):
    """One call of a capability, built by whoever runs a request: the direct path, an engine, the agent
    runtime, the entity resolver.

    `arguments` are literals; `input_bindings` name the outputs of earlier tasks that fill the rest.
    `scope_id` is the workflow id, or the request id for a direct call, and with `task_id` it names the
    action an idempotency key stands for (02 §11.5). `message` is the request's cleaned text — for a task of
    a compound plan its part's — from which `$ctx.message` resolves; `None` for a request without text, and
    then the default is not applied.
    """

    capability_id: str
    capability_version: str | None = None
    arguments: dict[str, JsonValue] = Field(default_factory=dict)
    input_bindings: dict[str, InputBinding] = Field(default_factory=dict)
    scope_id: str
    task_id: str
    workflow_id: str | None = None
    agent_run_id: str | None = None
    acting_agent: ActingAgent | None = None
    message: str | None = None
    compensation: bool = False  # an `undo_` task created by the core (05 §6.6)


class CapabilityResult(ContractModel):
    """A call that ended well: the output, validated against the capability's output schema. `evidence` is
    what an executor handed back beside the output (05 §8): the invoker stores it and returns none."""

    output: dict[str, JsonValue]
    output_ref: str
    tainted: bool
    usage: UsageSummary = Field(default_factory=UsageSummary)
    evidence: dict[str, JsonValue] | None = None


class PreflightPassed(ContractModel):
    """The call may run, with these arguments and this key. `defaults_at` is the instant the context defaults
    were resolved at: the invoker is given it again at `invoke`, so `$ctx.today` means one day throughout."""

    kind: Literal["passed"] = "passed"
    capability_id: str
    capability_version: str
    arguments: dict[str, JsonValue]
    idempotency_key: str
    defaults_at: datetime
    decision_id: str | None = None
    tainted: bool = False


class PreflightNeedsApproval(ContractModel):
    kind: Literal["needs_approval"] = "needs_approval"
    spec: ApprovalSpec


class PreflightFailed(ContractModel):
    kind: Literal["failed"] = "failed"
    error: ErrorInfo


PreflightResult = Annotated[
    PreflightPassed | PreflightNeedsApproval | PreflightFailed, Field(discriminator="kind")
]
