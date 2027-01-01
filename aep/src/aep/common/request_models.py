"""`POST /v1/requests` and what it answers (02 §5.1, §5.2).

These are the contract's models. They are defined here and re-exported by `aep.api.schemas`, because the
request pipeline (`aep.runtime`) takes the body and returns the result and sits below the API in the layering
of 05 §1; the HTTP layer only decides how they travel.
"""

from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import Field, StringConstraints, model_validator

from aep.common.errors import ErrorInfo
from aep.common.hashing import canonical_json
from aep.common.routing_types import EntityValue
from aep.common.text import MAX_INPUT_CHARACTERS
from aep.common.types import Channel, ContractModel, JsonValue, StrictBody, UsageSummary

MAX_CLIENT_CONTEXT_BYTES = 4096

# 02 §5.1: 1-4000 characters after trimming. The cleaning of 05 §2.2 step 3 (NFKC, control and zero-width
# characters) runs afterwards and measures again, because it can change the length.
InputText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_INPUT_CHARACTERS)
]

RequestStatus = Literal[
    "received",
    "running",
    "waiting_input",
    "waiting_confirmation",
    "waiting_approval",
    "completed",
    "failed",
    "refused",
    "cancelled",
    "expired",
]


class InputBody(StrictBody):
    text: InputText


class InvokeBody(StrictBody):
    """A structured call: `capability_id` with `arguments` (a capability that takes none may leave them out),
    or `proposal_id` alone (then the stored capability and arguments are used, 02 §13.7)."""

    capability_id: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    arguments: dict[str, JsonValue] | None = None
    proposal_id: Annotated[str, Field(min_length=1, max_length=64)] | None = None

    @model_validator(mode="after")
    def _one_form(self) -> Self:
        if self.proposal_id is not None:
            if self.capability_id is not None or self.arguments is not None:
                raise ValueError("invoke names a proposal_id, or a capability_id with arguments, not both")
        elif self.capability_id is None:
            raise ValueError("invoke needs a capability_id or a proposal_id")
        return self


class RequestOptions(StrictBody):
    route_only: bool = False
    plan_only: bool = False
    confirm: bool = False


def _strings(value: object) -> list[str]:
    """Every string in a JSON-shaped value, object keys included."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in (*_strings(k), *_strings(v))]
    if isinstance(value, list):
        return [s for item in value for s in _strings(item)]
    return []


class RequestBody(StrictBody):
    conversation_id: Annotated[str, Field(max_length=64)] | None = None
    input: InputBody | None = None
    invoke: InvokeBody | None = None
    mode: Literal["auto", "async"] = "auto"
    options: RequestOptions = Field(default_factory=RequestOptions)
    locale: Annotated[str, Field(max_length=35)] | None = None
    timezone: Annotated[str, Field(max_length=64)] | None = None
    channel: Channel = "api"
    client_context: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _well_formed(self) -> Self:
        if (self.input is None) == (self.invoke is None):
            raise ValueError("exactly one of input.text and invoke is required")
        if len(canonical_json(self.client_context)) > MAX_CLIENT_CONTEXT_BYTES:
            raise ValueError("client_context is larger than 4 KiB")
        # PostgreSQL's `text` and `jsonb` cannot store NUL: refused here, where it is a 422, and not by the
        # insert, where it would be a 500 (the audit emitter's normalisation is the last line, 03 §9.1).
        if any("\x00" in s for s in _strings(self.model_dump())):
            raise ValueError("a string of the request holds a NUL character")
        return self


# --- 02 §5.2 ------------------------------------------------------------------------------------------------


class RoutingSummary(ContractModel):
    """The `routing` object of a result: the decision without the candidate list (02 §5.2)."""

    intent: str | None = None
    intent_title: str | None = None
    intent_confidence: float = 0.0
    entities: dict[str, EntityValue] = Field(default_factory=dict)
    capability: str | None = None
    capability_version: str | None = None
    execution_mode: str
    planner_required: bool = False
    approval_required: bool = False
    reason_codes: list[str] = Field(default_factory=list)


class Citation(ContractModel):
    source_id: str
    document_id: str
    title: str
    uri: str | None = None
    version: str | None = None
    chunk_id: str
    snippet: str


class Artifact(ContractModel):
    kind: Literal["table", "json"]
    title: str
    capability_id: str
    output_ref: str | None = None
    data: JsonValue = None


class ProposedAction(ContractModel):
    proposal_id: str
    capability_id: str
    title: str
    summary: str
    arguments: dict[str, JsonValue] = Field(default_factory=dict)
    tainted: bool = False
    expires_at: datetime


class RequestOutput(ContractModel):
    text: str
    data: dict[str, JsonValue] = Field(default_factory=dict)
    interpretation: str | None = None
    citations: list[Citation] = Field(default_factory=list)
    artifacts: list[Artifact] = Field(default_factory=list)
    proposed_actions: list[ProposedAction] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ClarificationView(ContractModel):
    question: str
    missing: list[str] = Field(default_factory=list)
    options: list[str] = Field(default_factory=list)


class ConfirmationView(ContractModel):
    approval_id: str
    prompt: str
    summary: str
    consequences: list[str] = Field(default_factory=list)
    payload: dict[str, JsonValue] = Field(default_factory=dict)
    payload_hash: str
    reversible: bool
    undo: str | None = None
    later_steps: list[str] = Field(default_factory=list)
    approval_follows: bool
    expires_at: datetime


class ApprovalView(ContractModel):
    approval_id: str
    status: str
    expires_at: datetime
    summary: str


class WorkflowTaskView(ContractModel):
    task_id: str
    capability_id: str
    title: str
    status: str


class WorkflowView(ContractModel):
    workflow_id: str
    status: str
    tasks: list[WorkflowTaskView] = Field(default_factory=list)


class PlanTaskView(ContractModel):
    task_id: str
    capability_id: str
    title: str
    depends_on: list[str] = Field(default_factory=list)
    input: dict[str, JsonValue] = Field(default_factory=dict)
    input_bindings: dict[str, JsonValue] = Field(default_factory=dict)


class PlanValidationView(ContractModel):
    valid: bool
    issues: list[str] = Field(default_factory=list)
    approvals_required: list[str] = Field(default_factory=list)
    estimated: dict[str, JsonValue] = Field(default_factory=dict)


class PlanView(ContractModel):
    plan_id: str
    source: str
    tasks: list[PlanTaskView] = Field(default_factory=list)
    validation: PlanValidationView


class RequestResult(ContractModel):
    request_id: str
    conversation_id: str | None
    status: RequestStatus
    routing: RoutingSummary | None = None
    output: RequestOutput | None = None
    clarification: ClarificationView | None = None
    confirmation: ConfirmationView | None = None
    approval: ApprovalView | None = None
    workflow: WorkflowView | None = None
    plan: PlanView | None = None
    error: ErrorInfo | None = None
    usage: UsageSummary = Field(default_factory=UsageSummary)
    trace_id: str
    created_at: datetime
    completed_at: datetime | None = None


class AcceptedResponse(ContractModel):
    """`202 Accepted` (02 §5.1): the request is running or waiting, and where to follow it."""

    request_id: str
    status: RequestStatus
    status_url: str
    events_url: str
