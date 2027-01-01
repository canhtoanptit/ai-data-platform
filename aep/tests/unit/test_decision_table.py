"""The execution-mode decision table (02 §8.4): one case per row, and the boundaries of each threshold.

The function is pure, so every case is a value in and a value out: no fixture, no event loop, no registry."""

import pytest

from aep.common.routing_types import (
    AskHints,
    CandidateCapability,
    EntityOption,
    EntityValue,
    IntentCandidate,
    IntentResult,
    RoutingSignals,
)
from aep.routing.decision_table import TABLE, select_execution_mode, select_structured
from aep.routing.thresholds import DECISION_TABLE_VERSION, MARGIN, T_HIGH, T_LOW

pytestmark = pytest.mark.unit


def cap(
    cap_id: str = "t.read",
    *,
    kind: str = "tool",
    authorized: bool = True,
    side_effect: bool = False,
    approval: bool = False,
    missing: tuple[str, ...] = (),
    score: float = 1.0,
) -> CandidateCapability:
    return CandidateCapability(
        capability_id=cap_id,
        version="1.0.0",
        execution_type=kind,  # type: ignore[arg-type]
        score=score,
        authorized=authorized,
        deny_reasons=[] if authorized else ["permission.missing"],
        side_effect=side_effect,
        risk_tier="R2" if side_effect else "R0",
        approval_required=approval,
        missing_inputs=list(missing),
    )


def signals(
    *confidences: float,
    candidates: list[CandidateCapability] | None = None,
    strategy: str = "single",
    planning: bool = True,
    flags: tuple[str, ...] = (),
    entities: dict[str, EntityValue] | None = None,
    unresolved: dict[str, str] | None = None,
    ambiguous: dict[str, list[EntityOption]] | None = None,
    required_missing: tuple[str, ...] = (),
    hints: AskHints | None = None,
) -> RoutingSignals:
    """`confidences` are the intents' confidences, best first; none at all is an unclassified message."""
    return RoutingSignals(
        intent=IntentResult(
            candidates=[
                IntentCandidate(intent_id=f"t.intent{i}", confidence=c) for i, c in enumerate(confidences)
            ],
            entities=entities or {},
            unresolved_mentions=unresolved or {},
            ambiguous_mentions=ambiguous or {},
            language="en",
            safety_flags=list(flags),
            classifier="rules",
            classifier_version="t",
        ),
        candidates=[cap()] if candidates is None else candidates,
        strategy=strategy,  # type: ignore[arg-type]
        planning_enabled=planning,
        required_entities_missing=list(required_missing),
        hints=hints
        or AskHints(intent_titles={"t.intent0": "First", "t.intent1": "Second", "t.intent2": "Third"}),
    )


# (case id, signals, mode, reason codes) — one per row of 02 §8.4.
ROWS = [
    ("row1-safety", signals(0.95, flags=("blocked",)), "refuse_or_escalate", ["safety_block"]),
    ("row2-no-intent", signals(), "refuse_or_escalate", ["unknown_intent"]),
    ("row2-below-t-low", signals(T_LOW - 0.01), "refuse_or_escalate", ["unknown_intent"]),
    ("row3-between", signals(0.65), "clarify", ["ambiguous_intent"]),
    ("row3-margin", signals(0.85, 0.75), "clarify", ["ambiguous_intent"]),
    ("row4-no-capability", signals(0.9, candidates=[]), "refuse_or_escalate", ["no_capability"]),
    (
        "row5-unauthorised",
        signals(0.9, candidates=[cap(authorized=False)]),
        "refuse_or_escalate",
        ["unauthorized"],
    ),
    ("row6-missing", signals(0.9, candidates=[cap(missing=("city",))]), "clarify", ["missing_input"]),
    (
        "row6-unresolved",
        signals(0.9, unresolved={"city": "Atlantis"}),
        "clarify",
        ["missing_input"],
    ),
    (
        "row6-ambiguous",
        signals(
            0.9, ambiguous={"city": [EntityOption(value="a", label="A"), EntityOption(value="b", label="B")]}
        ),
        "clarify",
        ["missing_input"],
    ),
    (
        "row6-plan",
        signals(
            0.9, strategy="plan", candidates=[cap(), cap("t.other", score=0.9)], required_missing=("periods",)
        ),
        "clarify",
        ["missing_input"],
    ),
    ("row7-direct-tool", signals(0.9), "direct_tool", ["single_capability", "read_only"]),
    (
        "row8-side-effect",
        signals(0.9, candidates=[cap(side_effect=True)]),
        "workflow",
        ["single_capability", "governed_action"],
    ),
    (
        "row8-approval",
        signals(0.9, candidates=[cap(approval=True)]),
        "workflow",
        ["single_capability", "governed_action"],
    ),
    (
        "row9-retrieval",
        signals(0.9, candidates=[cap(kind="retrieval")]),
        "retrieval",
        ["single_capability", "knowledge"],
    ),
    (
        "row10-agent",
        signals(0.9, candidates=[cap(kind="agent")]),
        "single_agent",
        ["single_capability", "agent"],
    ),
    (
        "row11-workflow",
        signals(0.9, candidates=[cap(kind="workflow")]),
        "workflow",
        ["single_capability", "workflow"],
    ),
    ("row12-plan", signals(0.9, strategy="plan"), "planned_multi_step", ["plan_intent"]),
    (
        "row13-planning-disabled",
        signals(0.9, strategy="plan", planning=False),
        "refuse_or_escalate",
        ["planning_disabled"],
    ),
]


@pytest.mark.parametrize(("case", "given", "mode", "reasons"), ROWS, ids=[r[0] for r in ROWS])
def test_each_row_of_the_table(case: str, given: RoutingSignals, mode: str, reasons: list[str]) -> None:
    decision = select_execution_mode(given)
    assert (decision.execution_mode, decision.reason_codes) == (mode, reasons)
    assert decision.decision_table_version == DECISION_TABLE_VERSION


def test_the_table_has_the_thirteen_rows_in_order() -> None:
    assert [row.name.split()[0] for row in TABLE] == [str(n) for n in range(1, 14)]


def test_refusals_carry_the_code_of_the_row() -> None:
    codes = {
        "row1-safety": "guard.blocked",
        "row2-no-intent": "capability.not_found",
        "row4-no-capability": "capability.unavailable",
        "row5-unauthorised": "policy.denied",
        "row13-planning-disabled": "capability.unavailable",
    }
    by_case = {r[0]: r[1] for r in ROWS}
    for case, code in codes.items():
        refusal = select_execution_mode(by_case[case]).refusal
        assert refusal is not None and refusal.code == code, case


# --- boundaries ---------------------------------------------------------------------------------------------


def test_confidence_exactly_t_low_is_a_question_not_a_refusal() -> None:
    assert select_execution_mode(signals(T_LOW)).execution_mode == "clarify"
    assert select_execution_mode(signals(T_LOW - 1e-9)).execution_mode == "refuse_or_escalate"


def test_confidence_exactly_t_high_is_accepted() -> None:
    assert select_execution_mode(signals(T_HIGH)).execution_mode == "direct_tool"
    assert select_execution_mode(signals(T_HIGH - 1e-9)).execution_mode == "clarify"


def test_margin_exactly_margin_is_not_ambiguous() -> None:
    assert select_execution_mode(signals(0.90, round(0.90 - MARGIN, 2))).execution_mode == "direct_tool"
    assert select_execution_mode(signals(0.95, 0.80)).execution_mode == "direct_tool"  # 0.95 - 0.80 == MARGIN
    assert select_execution_mode(signals(0.90, round(0.90 - MARGIN + 0.01, 2))).execution_mode == "clarify"


def test_top_1_at_0_95_is_never_ambiguous_because_of_a_close_second() -> None:
    assert select_execution_mode(signals(0.95, 0.94)).execution_mode == "direct_tool"
    assert select_execution_mode(signals(0.949, 0.94)).execution_mode == "clarify"


def test_a_single_candidate_has_top_2_of_zero() -> None:
    assert select_execution_mode(signals(T_HIGH)).execution_mode == "direct_tool"


def test_planning_disabled_refuses_a_plan_intent_and_nothing_else() -> None:
    assert select_execution_mode(signals(0.9, planning=False)).execution_mode == "direct_tool"
    assert select_execution_mode(signals(0.9, strategy="plan", planning=False)).reason_codes == [
        "planning_disabled"
    ]


def test_all_candidates_unauthorised_is_refused_and_one_authorised_among_several_is_chosen() -> None:
    denied = [cap("t.a", authorized=False), cap("t.b", authorized=False, score=0.9)]
    assert select_execution_mode(signals(0.9, candidates=denied)).reason_codes == ["unauthorized"]
    mixed = [cap("t.a", authorized=False), cap("t.b", score=0.9), cap("t.c", kind="agent", score=0.8)]
    decision = select_execution_mode(signals(0.9, candidates=mixed))
    assert (decision.capability, decision.execution_mode) == ("t.b", "direct_tool")
    assert [c.capability_id for c in decision.candidates] == [
        "t.a",
        "t.b",
        "t.c",
    ]  # the record keeps them all


def test_a_plan_intent_with_and_without_required_entities_missing() -> None:
    both = [cap("t.a"), cap("t.b", score=0.9)]
    asked = select_execution_mode(
        signals(0.9, strategy="plan", candidates=both, required_missing=("periods",))
    )
    assert (asked.execution_mode, asked.planner_required) == ("clarify", False)
    assert asked.clarification is not None and asked.clarification.missing == ["periods"]
    planned = select_execution_mode(signals(0.9, strategy="plan", candidates=both))
    assert (planned.execution_mode, planned.planner_required, planned.capability) == (
        "planned_multi_step",
        True,
        None,
    )
    assert [c.capability_id for c in planned.candidates] == ["t.a", "t.b"]  # the planner's catalogue


def test_a_plan_intent_is_not_asked_about_a_mention_that_is_not_required() -> None:
    # Row 6 for a plan intent looks at `required_entities_missing` only.
    assert select_execution_mode(signals(0.9, strategy="plan", unresolved={"x": "y"})).execution_mode == (
        "planned_multi_step"
    )


# --- row 6: one question per turn ---------------------------------------------------------------------------


def test_a_missing_input_is_asked_before_an_ambiguous_one_and_only_one_is_asked() -> None:
    hints = AskHints(
        entity_for_input={"customer_id": "customer"},
        prompts={"customer": "Which customer?"},
        labels={"customer": "customer", "city": "city"},
    )
    given = signals(
        0.9,
        candidates=[cap(missing=("customer_id",))],
        ambiguous={
            "city": [EntityOption(value="a", label="Hanoi"), EntityOption(value="b", label="Da Nang")]
        },
        hints=hints,
    )
    question = select_execution_mode(given).clarification
    assert question is not None
    assert (question.question, question.missing, question.options) == ("Which customer?", ["customer"], [])
    without_missing = given.model_copy(update={"candidates": [cap()]})
    asked = select_execution_mode(without_missing).clarification
    assert asked is not None and asked.missing == ["city"] and asked.options == ["Hanoi", "Da Nang"]
    assert "Several cities match" in asked.question


def test_an_unresolved_mention_is_quoted_and_offers_the_choices_the_type_has() -> None:
    hints = AskHints(
        labels={"location": "location"},
        choices={
            "location": [
                EntityOption(value="hanoi", label="Hanoi"),
                EntityOption(value="danang", label="Da Nang"),
            ]
        },
        mentions={"location": "Atlantis"},
    )
    given = signals(
        0.9,
        candidates=[cap(missing=("location",))],
        unresolved={"location": "Atlantis"},
        hints=hints,
    )
    question = select_execution_mode(given).clarification
    assert question is not None
    assert question.question == "I couldn't find «Atlantis». Which location do you mean?"
    assert question.options == ["Hanoi", "Da Nang"] and question.missing == ["location"]


def test_the_intent_question_lists_the_closest_titles() -> None:
    question = select_execution_mode(signals(0.55, 0.50)).clarification
    assert question is not None and question.options == ["First", "Second"] and question.missing == []


def test_the_unsupported_text_lists_only_what_the_caller_was_given() -> None:
    hints = AskHints(catalogue=["Current weather", "Company documents"])
    refusal = select_execution_mode(signals(hints=hints)).refusal
    assert refusal is not None and "Current weather; Company documents" in refusal.message
    bare = select_execution_mode(signals()).refusal
    assert bare is not None and ";" not in bare.message


def test_a_structured_call_is_decided_from_row_5() -> None:
    # No intent at all — rows 1 to 4 would refuse — and the table still routes the capability that was named.
    assert select_structured(signals(candidates=[cap()])).execution_mode == "direct_tool"
    assert select_structured(signals(candidates=[cap(authorized=False)])).reason_codes == ["unauthorized"]
    assert select_structured(signals(candidates=[cap(kind="workflow")])).execution_mode == "workflow"


def test_selection_is_pure() -> None:
    """Plain data in, a decision out: no event loop, no fixture, no registry, and the input is not touched."""
    given = signals(0.9, candidates=[cap(missing=("x",))])
    before = given.model_dump()
    first, second = select_execution_mode(given), select_execution_mode(given)
    assert first == second
    assert given.model_dump() == before
