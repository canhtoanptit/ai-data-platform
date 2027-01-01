"""The shapes of understanding and routing that the request pipeline passes between its stages (02 §8.1,
§8.3, §8.5), copied from the contract.

They live here, below `runtime`, because the pipeline's ports (`aep.runtime.ports`) and the stored
`requests.routing` column speak in them while the classifier (`aep.intent`, WP-2.3) and the router
(`aep.routing`, WP-2.4) are built later, as siblings that the pipeline may not import from each other.
`aep.intent.ports` and `aep.routing` re-export what they own.
"""

from datetime import datetime
from typing import Literal

from pydantic import Field

from aep.common.errors import ErrorInfo
from aep.common.types import ContractModel, JsonValue, Taint

Origin = Literal["text", "invoke", "proposal", "service"]

# --- 02 §8.1 ------------------------------------------------------------------------------------------------


class EntityValue(ContractModel):
    type: str  # entity type id, e.g. 'sample.location'
    value: JsonValue  # normalised value, e.g. 'hanoi'
    raw: str  # the text span it came from
    label: str | None = None  # human-readable name, set for lookup entities
    confidence: float = 1.0


class EntityOption(ContractModel):
    value: JsonValue
    label: str


class IntentCandidate(ContractModel):
    intent_id: str
    confidence: float  # 0.0 - 1.0


class RequestPart(ContractModel):
    text: str  # one request from the message, worded to stand alone; at most 300 characters
    depends_on_previous: bool = False  # it cannot be answered without the result of the part before it


class IntentResult(ContractModel):
    candidates: list[IntentCandidate]  # sorted by confidence descending; may be empty
    entities: dict[str, EntityValue]
    unresolved_mentions: dict[str, str] = Field(default_factory=dict)
    ambiguous_mentions: dict[str, list[EntityOption]] = Field(default_factory=dict)
    language: str  # BCP 47 primary subtag, e.g. 'en'
    standalone_text: str | None = None  # the message reworded to stand without the conversation
    parts: list[RequestPart] = Field(
        default_factory=list
    )  # two or more when the message makes several requests
    safety_flags: list[str] = Field(default_factory=list)  # 'suspected_injection' (02 §20.3)
    classifier: str  # 'rules' | 'example' | 'llm' | 'rules+llm'
    classifier_version: str
    degraded: bool = False  # the LLM classifier was unavailable
    fallback: bool = False  # the tenant's fallback intent was used


# --- 02 §8.3 ------------------------------------------------------------------------------------------------

ExecutionMode = Literal[
    "direct_tool",
    "retrieval",
    "single_agent",
    "workflow",
    "planned_multi_step",
    "compound",
    "clarify",
    "refuse_or_escalate",
]


class CandidateCapability(ContractModel):
    capability_id: str
    version: str
    execution_type: Literal["tool", "retrieval", "agent", "workflow"]
    score: float
    authorized: bool
    deny_reasons: list[str] = Field(default_factory=list)
    side_effect: bool
    risk_tier: Literal["R0", "R1", "R2", "R3", "R4"]
    approval_required: bool  # from the policy pre-evaluation
    missing_inputs: list[str] = Field(default_factory=list)  # required inputs with no entity and no default


class Clarification(ContractModel):
    question: str
    missing: list[str] = Field(default_factory=list)
    options: list[str] = Field(default_factory=list)


class RoutingDecision(ContractModel):
    execution_mode: ExecutionMode
    intent: str | None
    intent_confidence: float
    entities: dict[str, EntityValue]
    capability: str | None
    capability_version: str | None
    candidates: list[CandidateCapability]
    planner_required: bool
    approval_required: bool
    reason_codes: list[str]
    clarification: Clarification | None = None
    refusal: ErrorInfo | None = None
    parts: list["PartRouting"] = Field(default_factory=list)  # compound, and one-at-a-time clarification
    decision_table_version: str
    # The title of the matched intent's manifest, in the release the request was routed under, kept with the
    # decision so that a result read back later shows what was shown then (02 §5.2).
    intent_title: str | None = None


class PartRouting(ContractModel):
    """One part of a compound request (02 §8.7)."""

    index: int  # 1-based position in the message
    text: str
    status: Literal["run", "needs_input", "deferred", "refused"]
    reason: Literal["own_request", "depends_on_previous", "too_many_parts"] | None = None  # deferred only
    decision: RoutingDecision | None = None  # the part's own decision; None when it was not routed


RoutingDecision.model_rebuild()


class AskHints(ContractModel):
    """What the wording of a question needs that the decision table does not decide: plain data the routing
    service reads from the registry before the table runs, so that the table stays a pure function (05 §4.2).

    `entity_for_input` names the intent entity that fills a capability input (the manifest's `mapsTo`);
    `prompts` are the manifest's own questions by entity name; `labels` the entity type's label;
    `choices` the values of an enum or short gazetteer the user can pick from; `mentions` the text the user
    wrote for an entity that could not be settled; `intent_titles` what an ambiguous intent offers;
    `catalogue` up to five titles of what the caller may use (the "unsupported" text). Nothing in it names a
    capability the caller cannot use: `catalogue` is built from checked candidates only.
    """

    locale: str = "en"
    entity_for_input: dict[str, str] = Field(
        default_factory=dict
    )  # a capability input -> the intent entity that fills it
    prompts: dict[str, str] = Field(default_factory=dict)
    labels: dict[str, str] = Field(default_factory=dict)
    choices: dict[str, list[EntityOption]] = Field(default_factory=dict)
    mentions: dict[str, str] = Field(default_factory=dict)
    intent_titles: dict[str, str] = Field(default_factory=dict)
    catalogue: list[str] = Field(default_factory=list)


class RoutingSignals(ContractModel):
    """What the decision table reads (02 §8.3). `hints` is this platform's addition: the data the wording of
    a question or a refusal needs."""

    intent: IntentResult
    candidates: list[CandidateCapability]
    strategy: Literal["single", "plan"]  # from the intent manifest; 'plan' sends the request to the planner
    planning_enabled: bool
    # Plan intents: required entities with no value (missing, unresolved or ambiguous).
    required_entities_missing: list[str] = Field(default_factory=list)
    hints: AskHints = Field(default_factory=AskHints)


class Routed(ContractModel):
    """What `Router.route` returns: the decision, and what routing decided about the request that is not the
    decision — its origin and taint (05 §2.3, stored before anything runs), the clarification to keep for the
    conversation's next message (02 §8.5) or the instruction to drop the one that was just used, and the
    wording the answer offered (`content_meta.offered`, folded)."""

    decision: RoutingDecision
    origin: Origin
    taint: Taint = Field(default_factory=Taint)
    pending: "PendingClarification | None" = None
    clear_pending: bool = False
    offered: list[str] = Field(default_factory=list)


# --- 02 §8.5 ------------------------------------------------------------------------------------------------


class PendingClarification(ContractModel):
    """Stored in `conversations.pending_clarification` when a request ends in `waiting_input`. It expires
    after ten minutes."""

    request_id: str
    intent: str | None
    capability: str | None
    entities: dict[str, EntityValue] = Field(default_factory=dict)
    missing: list[str] = Field(default_factory=list)
    options: dict[str, list[EntityOption]] = Field(default_factory=dict)
    asked_at: datetime
    expires_at: datetime


Routed.model_rebuild()
