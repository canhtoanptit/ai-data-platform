"""The plan: one executable shape for every source (02 §9.2, §9.3, ADR-016).

Defined here, below both `aep.planning` and `aep.orchestration`: the planner proposes a `Plan`, the validator
reports on it and the orchestrator runs it, and proposing and executing are different authorities that must
not import each other (05 §1). `runtime` composes them.

`InputBinding` is the one `aep.common.capabilities` already defines for a `CapabilityCall` (WP-3.3): a plan's
binding and a call's binding are the same thing, so there is one type, re-exported here.

Where a plan came from is not a field of it — a model must not be able to claim it (02 §9.2). It is the
`source` the validator is given (`PlanSource`), and the plan's `execution_mode` must be the one that source
gives (`MODE_OF_SOURCE`, checked by the validator's check 1).
"""

from collections.abc import Mapping
from typing import Annotated, Final, Literal

from pydantic import AfterValidator, Field

from aep.common.capabilities import InputBinding
from aep.common.types import ContractModel, JsonValue

__all__ = [
    "CLASSIFICATION_ORDER",
    "MAX_CRITERIA",
    "MAX_CRITERION_CHARACTERS",
    "MAX_GOAL_CHARACTERS",
    "MODE_OF_SOURCE",
    "PLAN_SOURCES",
    "TASK_ID_PATTERN",
    "UNDO_PREFIX",
    "CompensationSpec",
    "Condition",
    "ConditionOp",
    "EvidenceRef",
    "InputBinding",
    "Plan",
    "PlanContent",
    "PlanExecutionMode",
    "PlanGrounding",
    "PlanIssue",
    "PlanSource",
    "PlanTask",
    "PlanValidationReport",
    "PollSpec",
    "part_task_id",
]

PlanSource = Literal["planner", "workflow_manifest", "direct", "compound"]
PLAN_SOURCES: Final[tuple[PlanSource, ...]] = ("planner", "workflow_manifest", "direct", "compound")

PlanExecutionMode = Literal["planned_multi_step", "workflow", "direct", "compound"]
# The execution mode each source gives its plan (02 §8.4): what policy sees as `context.execution_mode`, so a
# model cannot choose it.
MODE_OF_SOURCE: Final[Mapping[PlanSource, PlanExecutionMode]] = {
    "planner": "planned_multi_step",
    "workflow_manifest": "workflow",
    "direct": "direct",
    "compound": "compound",
}

# 02 §2: a task id inside a plan. `undo_` is reserved for the compensation tasks the core creates (05 §6.6).
TASK_ID_PATTERN: Final = r"^[a-z][a-z0-9_]{0,39}$"
UNDO_PREFIX: Final = "undo_"


def part_task_id(index: int) -> str:
    """The task that runs part `index` (1-based) of a compound request (02 §8.7 step 5): what the compiler
    names it, what the task runner reads the part's text for, and what its answer is found under."""
    return f"part_{index}"


# Bounds on the prose a model writes into a plan (02 §9.2).
MAX_GOAL_CHARACTERS: Final = 2000
MAX_CRITERIA: Final = 10
MAX_CRITERION_CHARACTERS: Final = 500


def _at_most(limit: int) -> AfterValidator:
    """A length bound checked after the string is parsed, so a value JSON cannot store (a lone surrogate) is
    still refused as such by check 1, not as an unreadable string."""

    def check(value: str) -> str:
        if len(value) > limit:
            raise ValueError(f"at most {limit} characters")
        return value

    return AfterValidator(check)


_Goal = Annotated[
    str, _at_most(MAX_GOAL_CHARACTERS), Field(json_schema_extra={"maxLength": MAX_GOAL_CHARACTERS})
]
_Criterion = Annotated[
    str, _at_most(MAX_CRITERION_CHARACTERS), Field(json_schema_extra={"maxLength": MAX_CRITERION_CHARACTERS})
]

# 04 §9.1, lowest first (02 §9.3 check 14).
CLASSIFICATION_ORDER: Final[tuple[str, ...]] = ("public", "internal", "confidential", "restricted")

ConditionOp = Literal["equals", "not_equals", "in", "exists", "gt", "lt"]


class Condition(ContractModel):
    """A test on an earlier task's output (workflow manifests only)."""

    path: InputBinding
    op: ConditionOp
    value: JsonValue = None


class PollSpec(ContractModel):
    """Re-run a read-only task until its own output satisfies `until` — for waiting on an external job."""

    until: Condition  # evaluated against this task's output
    interval_seconds: int = Field(10, ge=5, le=600)
    timeout_seconds: int = Field(900, ge=10, le=86400)  # at most 500 polls (timeout ÷ interval): check 12


class CompensationSpec(ContractModel):
    """How to undo a side-effecting task if the workflow fails after it succeeded (05 §6.6)."""

    capability_id: str
    input: dict[str, JsonValue] = Field(default_factory=dict)
    input_bindings: dict[str, InputBinding] = Field(
        default_factory=dict
    )  # the compensated task's output only


class EvidenceRef(ContractModel):
    """A fact from an earlier task shown to whoever confirms or approves this one (02 §13.5)."""

    label: str = Field(max_length=60)
    binding: InputBinding  # must resolve to a scalar or an array of scalars


class PlanTask(ContractModel):
    task_id: str
    capability_id: str
    capability_version: str | None = None  # filled by the validator if the planner omitted it
    input: dict[str, JsonValue] = Field(default_factory=dict)  # literal arguments
    input_bindings: dict[str, InputBinding] = Field(default_factory=dict)  # argument -> an earlier output
    depends_on: list[str] = Field(default_factory=list)
    optional: bool = False  # a failed optional task does not fail the workflow
    when: Condition | None = None  # workflow-manifest plans only
    poll: PollSpec | None = None  # workflow-manifest plans only
    compensation: CompensationSpec | None = None  # workflow-manifest plans only
    approval_evidence: list[EvidenceRef] = Field(default_factory=list)  # workflow-manifest plans only


class PlanContent(ContractModel):
    """Everything a `Plan` is but its id: what a planner writes (`aep.planning.models.PlanDraft`) and what the
    validator reads. The platform assigns the id (05 §5.1)."""

    plan_version: Literal["1"] = "1"
    # Prose a model writes and the console displays, never an argument (check 13 does not read it): bounded.
    goal: _Goal
    execution_mode: PlanExecutionMode
    tasks: list[PlanTask]  # a planner may return none: it declines (02 §9.3)
    output_bindings: dict[str, InputBinding] = Field(default_factory=dict)  # workflow-manifest plans only
    completion_criteria: list[_Criterion] = Field(default_factory=list, max_length=MAX_CRITERIA)
    reasoning_summary: str = Field("", max_length=500)  # auditable; never chain-of-thought


class Plan(PlanContent):
    plan_id: str


# --- 02 §9.3 ------------------------------------------------------------------------------------------------


class PlanGrounding(ContractModel):
    """What a planner plan's literal arguments may come from (check 15), and what it was offered (check 3)."""

    offered: frozenset[str]  # capability ids given to the planner
    # The user's own words: the message and the user turns the classifier was shown — never
    # `PlannerInput.user_goal`, which a model may have reworded.
    user_text: str
    entities: dict[str, JsonValue]  # entity name -> normalised value (PlannerInput.entities)


class PlanIssue(ContractModel):
    """One thing wrong with a plan. Its message and details carry names, ids, paths and codes — never a value
    of the plan, which a model wrote from what the user typed."""

    code: str
    task_id: str | None = None
    message: str
    details: dict[str, JsonValue] = Field(default_factory=dict)


class PlanValidationReport(ContractModel):
    valid: bool
    issues: list[PlanIssue]
    resolved_versions: dict[str, str]  # task_id -> capability version
    approvals_required: list[str]  # task ids that will pause for approval
    confirmations_required: list[str]  # task ids that will pause for the requester's confirmation (02 §13.4)
    estimated: dict[str, int]  # {'tasks': n, 'depth': n, 'max_parallel': n}
    # The SHA-256 of the canonical JSON of the plan as check 1 parsed it (its `plan_id` included when it has
    # one); empty when it did not parse. `normalise` refuses a plan whose hash is not this: the report names
    # the plan it was made for. A report is made by the validator, never accepted from outside.
    plan_hash: str = ""
