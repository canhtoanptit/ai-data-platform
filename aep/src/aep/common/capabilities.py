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
    "AgentAnswer",
    "CapabilityCall",
    "CapabilityResult",
    "CitedResult",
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
    # A polling task's iteration (WP-4.2): the idempotency key's task component is `<task_id>#<n>`, so each
    # poll is a fresh read while a retry of one poll is deduplicated. Only the key: the execution, the stored
    # output and every binding to it name `task_id`.
    poll_iteration: int | None = None


class CitedResult(ContractModel):
    """A result an agent's answer rests on (05 §8 "Evidence"): one call of the run that succeeded and that the
    answer cites. `output` is the whole result as the invoker returned it — what the user is shown as an
    artifact, never re-typed by a model — and `title` the called capability's, for the artifact's heading."""

    call_id: str
    capability_id: str
    title: str
    output_ref: str
    output: dict[str, JsonValue]


class AgentAnswer(ContractModel):
    """What an agent-backed capability returns beside its output (WP-4.4): the run it came from, why the run
    stopped (`final_answer` or `forced_final`: a run that ends otherwise is an error, not a result) and the
    cited results. The response generator makes artifacts, `output.interpretation` and the `limit_exceeded`
    and `ungrounded_numbers` warnings from it; nothing of it is part of the output or reaches a later step."""

    agent_run_id: str
    stop_reason: Literal["final_answer", "forced_final"]
    evidence: list[CitedResult] = Field(default_factory=list)


class CapabilityResult(ContractModel):
    """A call that ended well: the output, validated against the capability's output schema. `evidence` is
    what an executor handed back beside the output (the knowledge answerer's trace): the invoker stores it and
    returns none. `agent` is set for an agent-backed capability (WP-4.4), for the answer's artifacts.

    `taint_sources` names, as 02 §20.7 does, what made a tainted result so: `tool:<tool_id>` for a tool's, an
    agent run's own sources for an agent's. Empty for an untainted result, and for one whose executor named
    none. A request that ends with this result carries them (04 §7.2 "History does not launder")."""

    output: dict[str, JsonValue]
    output_ref: str
    tainted: bool
    taint_sources: list[str] = Field(default_factory=list)
    usage: UsageSummary = Field(default_factory=UsageSummary)
    evidence: dict[str, JsonValue] | None = None
    agent: AgentAnswer | None = None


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
