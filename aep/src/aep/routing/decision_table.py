"""The execution-mode decision table (02 §8.4), as data and one pure function.

`TABLE` is an ordered list of `Row(name, matches, build)`; `select_execution_mode` walks it and the first row
whose predicate holds builds the decision. No I/O, no model call, no clock: the policy checks that feed
`authorized` and `approval_required` were made by discovery, before this runs (05 §4.2). How sure the
classifier is (rows 2-3) and how many steps a request needs (rows 7-13) are separate things: the number of
steps comes from what the intent declares, never from a confidence score.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from aep.common.errors import PlatformError
from aep.common.routing_types import (
    CandidateCapability,
    Clarification,
    ExecutionMode,
    RoutingDecision,
    RoutingSignals,
)
from aep.routing import clarification as ask
from aep.routing.thresholds import (
    BLOCKING_SAFETY_FLAGS,
    DECISION_TABLE_VERSION,
    MARGIN,
    MAX_INTENT_OPTIONS,
    SURE,
    T_HIGH,
    T_LOW,
)


def has_blocking_flag(signals: RoutingSignals) -> bool:
    return any(flag in BLOCKING_SAFETY_FLAGS for flag in signals.intent.safety_flags)


def _top(signals: RoutingSignals) -> float:
    candidates = signals.intent.candidates
    return candidates[0].confidence if candidates else 0.0


def _second(signals: RoutingSignals) -> float:
    candidates = signals.intent.candidates
    return candidates[1].confidence if len(candidates) > 1 else 0.0  # one candidate: top2 = 0


def is_unknown(signals: RoutingSignals) -> bool:
    """Row 2's condition: nothing to route on."""
    return not signals.intent.candidates or _top(signals) < T_LOW


def is_in_doubt(signals: RoutingSignals) -> bool:
    """Row 3's condition: the intent is not sure enough, or two intents are too close to tell apart."""
    top = _top(signals)
    if T_LOW <= top < T_HIGH:
        return True
    # Rounded so that a gap of exactly MARGIN (0.95 - 0.80 in floating point is 0.1499...) is not "smaller".
    return round(top - _second(signals), 9) < MARGIN and top < SURE


def is_accepted(signals: RoutingSignals) -> bool:
    """An intent that is sure enough for discovery, entity resolution and the rest of the table."""
    return not has_blocking_flag(signals) and not is_unknown(signals) and not is_in_doubt(signals)


def chosen(signals: RoutingSignals) -> CandidateCapability | None:
    """The highest-scoring authorised candidate: the order discovery scored them in."""
    return next((c for c in signals.candidates if c.authorized), None)


# --- what row 6 asks, in order -----------------------------------------------------------------------------


def next_question(signals: RoutingSignals, capability: CandidateCapability | None) -> Clarification | None:
    """One question per turn: a missing input first, then a mention nobody could settle, then an ambiguous
    one (05 §4.5). `None` when nothing is missing."""
    intent = signals.intent
    hints = signals.hints
    missing: list[str] = (
        list(signals.required_entities_missing)
        if signals.strategy == "plan"
        else ([] if capability is None else list(capability.missing_inputs))
    )
    for asked in missing:
        name = hints.entity_for_input.get(asked, asked) if signals.strategy == "single" else asked
        if name in intent.ambiguous_mentions:
            return ask.ask_ambiguous(name, intent.ambiguous_mentions[name], hints)
        if name in intent.unresolved_mentions and name in hints.mentions:
            return ask.ask_unresolved(name, hints)
        return ask.ask_missing(name, hints)
    if signals.strategy == "plan":
        return None
    for name in intent.unresolved_mentions:
        # A mention with no words to quote — a lookup the request's three did not reach — was not searched,
        # so it is asked for as a missing input, not reported as not found (05 §4.3, §4.5).
        if name not in hints.mentions:
            return ask.ask_missing(name, hints)
        return ask.ask_unresolved(name, hints)
    for name, options in intent.ambiguous_mentions.items():
        return ask.ask_ambiguous(name, options, hints)
    return None


# --- building decisions ------------------------------------------------------------------------------------


def _decision(
    signals: RoutingSignals,
    mode: ExecutionMode,
    reasons: list[str],
    *,
    capability: CandidateCapability | None = None,
    accepted: bool = True,
    planner: bool = False,
    approval: bool = False,
    clarification: Clarification | None = None,
    refusal: PlatformError | None = None,
) -> RoutingDecision:
    top = signals.intent.candidates[0] if signals.intent.candidates else None
    return RoutingDecision(
        execution_mode=mode,
        intent=None if top is None or not accepted else top.intent_id,
        intent_confidence=0.0 if top is None else top.confidence,
        entities=dict(signals.intent.entities) if accepted else {},
        capability=None if capability is None else capability.capability_id,
        capability_version=None if capability is None else capability.version,
        candidates=list(signals.candidates),
        planner_required=planner,
        approval_required=approval,
        reason_codes=reasons,
        clarification=clarification,
        refusal=None if refusal is None else refusal.to_error_info(),
        decision_table_version=DECISION_TABLE_VERSION,
        intent_title=None if top is None or not accepted else signals.hints.intent_titles.get(top.intent_id),
    )


@dataclass(frozen=True)
class Row:
    name: str
    matches: Callable[[RoutingSignals], bool]
    build: Callable[[RoutingSignals], RoutingDecision]


def _single(signals: RoutingSignals) -> bool:
    return signals.strategy == "single"


def _type(signals: RoutingSignals, execution_type: str) -> bool:
    c = chosen(signals)
    return _single(signals) and c is not None and c.execution_type == execution_type


def _governed(signals: RoutingSignals) -> bool:
    c = chosen(signals)
    return _type(signals, "tool") and c is not None and (c.side_effect or c.approval_required)


def _read_only_tool(signals: RoutingSignals) -> bool:
    c = chosen(signals)
    return _type(signals, "tool") and c is not None and not c.side_effect and not c.approval_required


def _asks(signals: RoutingSignals) -> bool:
    return next_question(signals, chosen(signals)) is not None


def _mode(mode: ExecutionMode, *reasons: str) -> Callable[[RoutingSignals], RoutingDecision]:
    def build(signals: RoutingSignals) -> RoutingDecision:
        c = chosen(signals)
        assert c is not None  # the row's predicate said so
        return _decision(
            signals, mode, ["single_capability", *reasons], capability=c, approval=c.approval_required
        )

    return build


def _row1(s: RoutingSignals) -> RoutingDecision:
    return _decision(
        s, "refuse_or_escalate", ["safety_block"], accepted=False, refusal=ask.blocked(s.hints.locale)
    )


def _row2(s: RoutingSignals) -> RoutingDecision:
    return _decision(
        s, "refuse_or_escalate", ["unknown_intent"], accepted=False, refusal=ask.unsupported(s.hints)
    )


def _row3(s: RoutingSignals) -> RoutingDecision:
    question = ask.ask_which_intent(s.intent, s.hints, limit=MAX_INTENT_OPTIONS)
    return _decision(s, "clarify", ["ambiguous_intent"], accepted=False, clarification=question)


def _row4(s: RoutingSignals) -> RoutingDecision:
    return _decision(
        s,
        "refuse_or_escalate",
        ["no_capability"],
        refusal=ask.unavailable(s.hints.locale, "refuse.no_capability"),
    )


def _row5(s: RoutingSignals) -> RoutingDecision:
    return _decision(s, "refuse_or_escalate", ["unauthorized"], refusal=ask.unauthorized(s.hints.locale))


def _row6(s: RoutingSignals) -> RoutingDecision:
    c = chosen(s)
    question = next_question(s, c)
    assert question is not None
    return _decision(s, "clarify", ["missing_input"], capability=c, clarification=question)


def _row12(s: RoutingSignals) -> RoutingDecision:
    return _decision(s, "planned_multi_step", ["plan_intent"], planner=True)


def _row13(s: RoutingSignals) -> RoutingDecision:
    return _decision(
        s,
        "refuse_or_escalate",
        ["planning_disabled"],
        refusal=ask.unavailable(s.hints.locale, "refuse.planning_disabled"),
    )


TABLE: Final[tuple[Row, ...]] = (
    Row("1 safety", has_blocking_flag, _row1),
    Row("2 unknown intent", is_unknown, _row2),
    Row("3 ambiguous intent", is_in_doubt, _row3),
    Row("4 no capability", lambda s: not s.candidates, _row4),
    Row("5 unauthorised", lambda s: chosen(s) is None, _row5),
    Row("6 missing input", _asks, _row6),
    Row("7 direct tool", _read_only_tool, _mode("direct_tool", "read_only")),
    Row("8 governed action", _governed, _mode("workflow", "governed_action")),
    Row("9 retrieval", lambda s: _type(s, "retrieval"), _mode("retrieval", "knowledge")),
    Row("10 agent", lambda s: _type(s, "agent"), _mode("single_agent", "agent")),
    Row("11 workflow", lambda s: _type(s, "workflow"), _mode("workflow", "workflow")),
    Row("12 plan", lambda s: s.strategy == "plan" and s.planning_enabled, _row12),
    Row("13 planning disabled", lambda s: s.strategy == "plan" and not s.planning_enabled, _row13),
)


def select_execution_mode(signals: RoutingSignals) -> RoutingDecision:
    """The first row whose condition holds decides. Pure: the same signals always give the same decision."""
    for row in TABLE:
        if row.matches(signals):
            return row.build(signals)
    raise AssertionError("the decision table has no row for these signals")  # rows 7-13 cover every type


def select_structured(signals: RoutingSignals) -> RoutingDecision:
    """A structured call (`invoke`) skips understanding, so the table applies from row 5 (02 §5.1): the
    capability was named, it exists, and its arguments were checked against its schema."""
    for row in TABLE[4:]:
        if row.matches(signals):
            return row.build(signals)
    raise AssertionError("the decision table has no row for these signals")
