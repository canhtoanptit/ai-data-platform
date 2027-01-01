"""What the planner is given and what it returns (02 §9.1), and the plan types it shares with the
orchestrator, re-exported from `aep.common.plan` (02 §9.2, §9.3).

The planner receives no conversation, no identity beyond the tenant and no data: the goal, the values found in
the user's own words, and the catalogue of candidates (context minimisation, 02 §9.1). It returns a
`PlanDraft` — a `Plan` without `plan_id`, which the platform assigns (05 §5.1).
"""

from pydantic import Field

from aep.common.plan import (
    CompensationSpec,
    Condition,
    EvidenceRef,
    InputBinding,
    Plan,
    PlanContent,
    PlanGrounding,
    PlanIssue,
    PlanSource,
    PlanTask,
    PlanValidationReport,
    PollSpec,
)
from aep.common.routing_types import EntityValue
from aep.common.types import ContractModel, JsonValue

__all__ = [
    "CompensationSpec",
    "Condition",
    "EvidenceRef",
    "InputBinding",
    "Plan",
    "PlanDraft",
    "PlanExample",
    "PlanGrounding",
    "PlanIssue",
    "PlanSource",
    "PlanTask",
    "PlanValidationReport",
    "PlannerCapability",
    "PlannerConstraints",
    "PlannerInput",
    "PollSpec",
]


class PlannerCapability(ContractModel):
    capability_id: str
    version: str
    title: str
    description: str
    input_schema: dict[str, JsonValue]  # resolved JSON Schema
    output_schema: dict[str, JsonValue]
    # Inputs the planner may write itself: `planning.freeTextInputs` (08 §4), plus `question` for every
    # retrieval capability — `aep.planning.grounding.free_text_inputs`.
    free_text_inputs: list[str] = Field(default_factory=list)
    # Inputs a plan fills only through a binding: `planning.boundInputs` (08 §4.2) —
    # `aep.planning.grounding.bound_inputs`, the function check 15 reads too.
    bound_inputs: list[str] = Field(default_factory=list)


class PlannerConstraints(ContractModel):
    max_tasks: int
    max_parallel_tasks: int
    max_agent_hops: int
    max_runtime_seconds: int


class PlanExample(ContractModel):
    """From the intent manifest (08 §8.1): a request, the values found in it, the plan an expert expects."""

    request: str
    entities: dict[str, JsonValue]  # entity name -> normalised value
    tasks: list[PlanTask]


class PlannerInput(ContractModel):
    request_id: str
    tenant_id: str
    user_goal: str  # IntentResult.standalone_text when set, else the message — never a source of a value
    locale: str
    entities: dict[str, EntityValue]  # the intent's entities found in the user's own words (02 §9.1)
    # The intent's capabilities: enabled, authorised, read-only.
    candidate_capabilities: list[PlannerCapability]
    examples: list[PlanExample] = Field(default_factory=list, max_length=3)
    constraints: PlannerConstraints
    previous_errors: list[PlanIssue] = Field(default_factory=list)  # set on a revision attempt


class PlanDraft(PlanContent):
    """A `Plan` without `plan_id`: the planner's structured output (05 §5.1)."""
