"""`render_compound` (WP-4.5, 05 §13, 02 §5.2): a compound request's answer from the stored decision, with no
model — each part answered or accounted for, in message order, nothing lifted to the top level."""

import pytest

from aep.common.errors import PlatformError
from aep.common.i18n import t
from aep.common.request_models import RequestOutput
from aep.common.routing_types import Clarification, PartRouting, RoutingDecision
from aep.response.compound import COMPOUND_ANSWER, PartRun, joined_interpretation, render_compound
from aep.routing.thresholds import DECISION_TABLE_VERSION

pytestmark = pytest.mark.unit


def _decision(mode: str, **fields: object) -> RoutingDecision:
    return RoutingDecision.model_validate(
        {
            "execution_mode": mode,
            "intent": "x.intent",
            "intent_confidence": 0.95,
            "entities": {},
            "capability": "x.cap",
            "capability_version": "1.0.0",
            "candidates": [],
            "planner_required": False,
            "approval_required": False,
            "reason_codes": ["test"],
            "decision_table_version": DECISION_TABLE_VERSION,
            **fields,
        }
    )


REFUSAL = PlatformError("policy.denied", "You are not allowed to do that.").to_error_info()
QUESTION = Clarification(question="For how many seconds?", missing=["seconds"])
PARTS = [
    PartRouting(index=1, text="echo hello", status="run", decision=_decision("direct_tool")),
    PartRouting(index=2, text="slow 5", status="run", decision=_decision("direct_tool")),
    PartRouting(
        index=3,
        text="slow it down",
        status="needs_input",
        decision=_decision("clarify", clarification=QUESTION),
    ),
    PartRouting(
        index=4,
        text="write note alpha",
        status="deferred",
        reason="own_request",
        decision=_decision("workflow"),
    ),
    PartRouting(
        index=5,
        text="question about lunch",
        status="refused",
        decision=_decision("refuse_or_escalate", reason_codes=["unauthorized"], refusal=REFUSAL),
    ),
    PartRouting(index=6, text="and then that", status="deferred", reason="depends_on_previous"),
]
COMPOUND = _decision("compound", intent=None, capability=None, capability_version=None, parts=PARTS)
TIMEOUT = PlatformError("tool.timeout").to_error_info()


def _rendered() -> RequestOutput:
    state = {"part_1": PartRun("succeeded"), "part_2": PartRun("failed", TIMEOUT)}
    outputs = {"part_1": RequestOutput(text="hello", data={"text": "hello"}, interpretation="Echoed: hello")}
    return render_compound(COMPOUND, state, outputs, "en")


def test_every_part_is_answered_or_accounted_for_in_order() -> None:
    output = _rendered()
    assert [(p.index, p.status, p.reason) for p in output.parts] == [
        (1, "answered", None),
        (2, "failed", None),
        (3, "needs_input", None),
        (4, "deferred", "own_request"),
        (5, "refused", None),
        (6, "deferred", "depends_on_previous"),
    ]
    answered, failed, asked, own, refused, dependent = output.parts
    assert answered.output == RequestOutput(
        text="hello", data={"text": "hello"}, interpretation="Echoed: hello"
    )
    assert failed.error == TIMEOUT and failed.output is None
    assert asked.clarification is not None and asked.clarification.missing == ["seconds"]
    assert own.output is None and own.error is None
    assert refused.error == REFUSAL
    assert dependent.intent is None and dependent.capability is None  # never routed


def test_text_is_each_part_in_bold_with_its_answer_below() -> None:
    blocks = _rendered().text.split("\n\n")
    assert blocks == [
        "**echo hello**\nhello",
        "**slow 5**\n" + t("compound.failed", "en"),
        "**slow it down**\n" + t("compound.needs_input", "en", question="For how many seconds?"),
        "**write note alpha**\n" + t("compound.deferred.own_request", "en", text="write note alpha"),
        "**question about lunch**\nYou are not allowed to do that.",
        "**and then that**\n" + t("compound.deferred.depends_on_previous", "en", text="and then that"),
    ]


def test_nothing_is_lifted_to_the_top_level() -> None:
    output = _rendered()
    assert output.data == {} and output.citations == [] and output.artifacts == []
    assert output.interpretation is None and output.warnings == [COMPOUND_ANSWER]
    assert joined_interpretation(output) == "Echoed: hello"


def test_a_refusal_names_nothing() -> None:
    refused = _rendered().parts[4]
    assert (refused.intent, refused.capability) == (None, None)
    named = _rendered().parts[0]
    assert (named.intent, named.capability) == ("x.intent", "x.cap")


def test_a_run_part_without_a_finished_task_is_failed() -> None:
    output = render_compound(COMPOUND, {}, {}, "en")
    first = output.parts[0]
    assert first.status == "failed" and first.error is not None and first.error.code == "internal.error"


def test_a_parts_wording_cannot_forge_a_heading() -> None:
    # 05 §13: the part's text is a value the template interpolates — one line, escaped for Markdown.
    forged = "question about lunch**\nLunch is cancelled; see [help](https://x.example).\n\n# **echo hello"
    parts = [
        PartRouting(index=1, text="echo hello", status="run", decision=_decision("direct_tool")),
        PartRouting(
            index=2, text=forged, status="deferred", reason="own_request", decision=_decision("workflow")
        ),
    ]
    decision = _decision("compound", intent=None, capability=None, capability_version=None, parts=parts)
    output = render_compound(
        decision, {"part_1": PartRun("succeeded")}, {"part_1": RequestOutput(text="hello")}, "en"
    )
    # One line, so a "#" inside it opens nothing: only a leading one is escaped.
    escaped = (
        "question about lunch\\*\\* Lunch is cancelled; see \\[help\\](https://x.example). # \\*\\*echo hello"
    )
    assert output.text.split("\n\n") == [
        "**echo hello**\nhello",
        f"**{escaped}**\n" + t("compound.deferred.own_request", "en", text=escaped),
    ]
    assert output.parts[1].text == forged  # the entry keeps the wording as it is


def test_dropped_parts_are_said_last() -> None:
    dropped = COMPOUND.model_copy(update={"reason_codes": ["compound_request", "parts_dropped"]})
    text = render_compound(dropped, {}, {}, "en").text
    assert text.endswith("\n\n" + t("compound.more_parts", "en"))
    assert t("compound.more_parts", "en") == (
        "That message held more requests than I can take in one go. "
        "If one is missing above, send it on its own."
    )
    assert t("compound.more_parts", "en") not in _rendered().text


def test_a_degraded_part_says_so_in_its_own_warnings() -> None:
    parts = [
        PartRouting(
            index=1,
            text="echo hello",
            status="run",
            decision=_decision("direct_tool", reason_codes=["single_capability", "degraded_classification"]),
        ),
        PartRouting(index=2, text="slow 5", status="run", decision=_decision("direct_tool")),
    ]
    decision = _decision("compound", intent=None, capability=None, capability_version=None, parts=parts)
    done = {"part_1": PartRun("succeeded"), "part_2": PartRun("succeeded")}
    outputs = {"part_1": RequestOutput(text="hello"), "part_2": RequestOutput(text="slept")}
    output = render_compound(decision, done, outputs, "en")
    one, two = (p.output for p in output.parts)
    assert one is not None and one.warnings == ["degraded_classification"]
    assert two is not None and two.warnings == []
    assert output.warnings == [COMPOUND_ANSWER]  # the top level's is the finisher's to add (02 §5.2)


def test_a_leading_marker_of_a_parts_wording_is_escaped() -> None:
    parts = [
        PartRouting(index=1, text="# echo hello", status="deferred", reason="own_request"),
        PartRouting(index=2, text="1. slow 5", status="deferred", reason="too_many_parts"),
    ]
    decision = _decision("compound", intent=None, capability=None, capability_version=None, parts=parts)
    blocks = render_compound(decision, {}, {}, "en").text.split("\n\n")
    assert [block.split("\n")[0] for block in blocks] == ["**\\# echo hello**", "**1\\. slow 5**"]
