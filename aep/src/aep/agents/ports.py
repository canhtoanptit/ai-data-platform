"""The agent runtime's port and what it answers (05 §8, WP-4.4).

`AgentRuntime.run(agent, agent_input, ctx, *, scope)` runs one bounded, read-only tool loop for the agent and
returns an `AgentRunResult`. The capability invoker is its one caller (05 §7: an agent is reached through the
capability that names it, with the agent pushed onto the actor chain), and the runtime reaches capabilities
only through the `CapabilityCaller` port — so `agents` imports neither the invoker nor the tool gateway.

**How a run ends** — the seven stop reasons of 05 §8 and the status each gives:

| Stop reason | Status | What the caller of the capability receives |
|---|---|---|
| `final_answer` | `completed` | The validated output |
| `forced_final` | `completed` | The validated output; the answer carries the warning `limit_exceeded` |
| `no_progress` | `limit_exceeded` | `budget.exhausted` (`details.reason = "agent_limit"`) |
| `max_runtime` | `limit_exceeded` | `budget.exhausted` (`details.reason = "agent_limit"`) |
| `output_invalid` | `failed` | `model.output_invalid` |
| `context_failed` | `failed` | The context call's own error |
| `cancelled` | `cancelled` | The `CancelledError`, re-raised once the row is written |

A run that ends for a reason the table has no row for — the model gateway failing (`model.unavailable`,
`model.policy_violation`), the request's own budget spent before a model call — is `failed` (the budget:
`limit_exceeded`) with **no** stop reason and that error; the caller receives the error as it is.

`AgentRunResult.output` is set only for a `completed` run: only `finalize` produces an output, and the one it
validates ends the run. A `limit_exceeded` run has none — nothing was validated before it stopped — and is
never reported as success (05 §8 "Limits").

**A defect** — an exception that is not a platform error, from a node or from a call — ends the run `failed`
with `internal.error` on its row and is then raised as it was, never wrapped in an exception group (05 §8).
Otherwise `run` raises only a cancellation, after writing the row.
"""

from collections.abc import Mapping
from typing import Final, Literal, Protocol

from pydantic import Field

from aep.common.capabilities import CitedResult
from aep.common.errors import ErrorInfo
from aep.common.types import Classification, ContractModel, JsonValue, RequestContext, UsageSummary
from aep.registry.views import AgentView

__all__ = [
    "STATUS_OF",
    "STOP_REASONS",
    "AgentRunResult",
    "AgentRunScope",
    "AgentRuntime",
    "RunStatus",
    "StopReason",
]

StopReason = Literal[
    "final_answer",
    "forced_final",
    "no_progress",
    "max_runtime",
    "output_invalid",
    "context_failed",
    "cancelled",
]
RunStatus = Literal["completed", "limit_exceeded", "failed", "cancelled"]

STOP_REASONS: Final[tuple[StopReason, ...]] = (
    "final_answer",
    "forced_final",
    "no_progress",
    "max_runtime",
    "output_invalid",
    "context_failed",
    "cancelled",
)
# 05 §8's table: a stop reason says the status; nothing else decides it.
STATUS_OF: Final[dict[StopReason, RunStatus]] = {
    "final_answer": "completed",
    "forced_final": "completed",
    "no_progress": "limit_exceeded",
    "max_runtime": "limit_exceeded",
    "output_invalid": "failed",
    "context_failed": "failed",
    "cancelled": "cancelled",
}


class AgentRunScope(ContractModel):
    """Where the run sits: the agent-backed capability's own call, as the invoker prepared it. `task_id` and
    `workflow_id` are that call's (`direct` on the direct path, the plan task's in a run), recorded on the
    `agent_runs` row and the model calls; `message` is the request's cleaned text, from which a called
    capability's `$ctx.message` default resolves; `classification` is the agent capability's, the least the
    run's model calls are declared as (04 §9.3)."""

    capability_id: str
    task_id: str
    workflow_id: str | None = None
    message: str | None = None
    classification: Classification = "internal"


class AgentRunResult(ContractModel):
    agent_run_id: str
    output: dict[str, JsonValue] | None = None
    # The cited calls, in the order the answer cites them: `{capability_id, output_ref}` and the call's id,
    # with the result itself for the answer's artifacts (05 §8 "Evidence").
    evidence: list[CitedResult] = Field(default_factory=list)
    status: RunStatus
    stop_reason: StopReason | None
    steps: int  # model calls made
    tool_calls: int  # calls counted against `maxToolCalls`: context calls, and every call the model asked for
    # The run's own calls (05 §8 "What a run costs"): each model call, and each capability call that reached
    # `invoke` and was not refused by the request's budget.
    usage: UsageSummary
    tainted: bool
    taint_sources: list[str] = Field(default_factory=list)
    # The capability's classification, raised by every result and context block the run read (05 §8 "What the
    # result is classified as"): what the stored output is classified as.
    classification: Classification = "internal"
    error: ErrorInfo | None = None


class AgentRuntime(Protocol):
    async def run(
        self,
        agent: AgentView,
        agent_input: Mapping[str, JsonValue],
        ctx: RequestContext,
        *,
        scope: AgentRunScope,
    ) -> AgentRunResult:
        """Run `agent` on `agent_input` (already validated against the capability's input schema) as the
        subject of `ctx`, whose actor chain already ends with the agent. Writes the `agent_runs` row whatever
        the ending. Raises, after writing it, a `CancelledError`, or a defect as it was raised (never an
        exception group); every other ending is the result."""
        ...
