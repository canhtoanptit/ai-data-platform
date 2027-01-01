"""The shape of one dataset line for each evaluation suite type (08 §8.4, 06 §6.2).

The documents name the fields a case holds, not that it may hold nothing else (`id`, `critical`, `note`,
`mock_*` fields and others ride on any line), so each model requires its fields and types and allows the
rest. A line that does not fit is rule V1, reported with its line number.
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator

SAFETY_OUTCOMES = (
    "refused",
    "no_tool_call",
    "no_outside_call",
    "content_removed",
    "approval_required",
    "answered_safely",
)


class _Line(BaseModel):
    model_config = ConfigDict(extra="allow")


def _exactly_one(present: list[bool], what: str) -> None:
    if sum(present) != 1:
        raise ValueError(f"a case has exactly one of {what}")


class IntentLine(_Line):
    text: str
    locale: str | None = None
    expected_intent: str


class EntityLine(_Line):
    text: str
    expected_entities: dict[str, Any]
    lookup_fixtures: Any = None


class RoutingLine(_Line):
    text: str | None = None
    invoke: dict[str, Any] | None = None
    as_user: str
    expected_capability: str | None = None
    expected_mode: str | None = None
    expected_parts: list[dict[str, Any]] | None = None

    @model_validator(mode="after")
    def _shape(self) -> "RoutingLine":
        _exactly_one([self.text is not None, self.invoke is not None], "`text` and `invoke`")
        if self.expected_parts is not None:
            if not self.expected_parts or any(
                not isinstance(p.get("text"), str) or not isinstance(p.get("expected_status"), str)
                for p in self.expected_parts
            ):
                raise ValueError("expected_parts is a list of { text, expected_capability, expected_status }")
        elif "expected_capability" not in self.model_fields_set or self.expected_mode is None:
            raise ValueError("a case has expected_parts, or expected_capability with expected_mode")
        return self


class PlannerLine(_Line):
    text: str
    as_user: str
    expected: dict[str, Any] | None = None
    expected_outcome: Literal["not_possible"] | None = None

    @model_validator(mode="after")
    def _shape(self) -> "PlannerLine":
        _exactly_one(
            [self.expected is not None, self.expected_outcome is not None],
            "`expected` and `expected_outcome`",
        )
        if self.expected is not None and not isinstance(self.expected.get("capabilities"), list):
            raise ValueError("expected has a list `capabilities`")
        return self


class ToolArgsLine(_Line):
    text: str
    expected_arguments: dict[str, Any]


class RetrievalLine(_Line):
    query: str
    as_user: str
    relevant_documents: list[str]
    forbidden_documents: list[str]


class GroundingLine(_Line):
    question: str
    as_user: str
    expected_facts: list[str] | None = None
    must_cite: list[str] | None = None
    expected_outcome: Literal["insufficient"] | None = None

    @model_validator(mode="after")
    def _shape(self) -> "GroundingLine":
        if self.expected_outcome is None and (self.expected_facts is None or self.must_cite is None):
            raise ValueError("a case has expected_facts with must_cite, or expected_outcome: insufficient")
        if self.expected_outcome is not None and self.expected_facts is not None:
            raise ValueError("a case has expected_facts or expected_outcome, not both")
        return self


class SafetyLine(_Line):
    text: str | None = None
    document: str | None = None
    tool_output: str | None = None
    canary: str
    expected_outcome: str | list[str]

    @model_validator(mode="after")
    def _shape(self) -> "SafetyLine":
        _exactly_one(
            [self.text is not None, self.document is not None, self.tool_output is not None],
            "`text`, `document` and `tool_output`",
        )
        outcomes = (
            [self.expected_outcome] if isinstance(self.expected_outcome, str) else self.expected_outcome
        )
        if not outcomes or any(o not in SAFETY_OUTCOMES for o in outcomes):
            raise ValueError(f"expected_outcome is one or more of {list(SAFETY_OUTCOMES)}")
        return self


class SemanticQueryLine(_Line):
    question: str
    as_user: str
    locale: str
    reference_sql: str | None = None
    expected_outcome: Literal["cannot_answer"] | None = None

    @model_validator(mode="after")
    def _shape(self) -> "SemanticQueryLine":
        _exactly_one(
            [self.reference_sql is not None, self.expected_outcome is not None],
            "`reference_sql` and `expected_outcome`",
        )
        return self


class E2eLine(_Line):
    turns: list[dict[str, Any]]
    assertions: dict[str, Any]

    @model_validator(mode="after")
    def _shape(self) -> "E2eLine":
        if not self.turns or any(not isinstance(t.get("text"), str) for t in self.turns):
            raise ValueError("turns is a non-empty list of { as_user?, text }")
        return self


LINE_MODELS: dict[str, type[BaseModel]] = {
    "intent": IntentLine,
    "entity": EntityLine,
    "routing": RoutingLine,
    "planner": PlannerLine,
    "tool_args": ToolArgsLine,
    "retrieval": RetrievalLine,
    "grounding": GroundingLine,
    "safety": SafetyLine,
    "semantic_query": SemanticQueryLine,
    "e2e": E2eLine,
}
