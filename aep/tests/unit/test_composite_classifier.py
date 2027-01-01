"""The cascade (05 §3.5): rules, similarity, model — each only when the one before could not settle it."""

from typing import Any

import pytest

from aep.common.errors import PlatformError
from aep.models.fake import NO_INTENT_REPLY, FakeModelGateway, is_intent_prompt
from tests.support.intents import (
    Harness,
    capability,
    entity,
    entity_type,
    expense_intent,
    intent,
    location_type,
    weather_intent,
)

pytestmark = pytest.mark.unit

WEATHER = "weather.current_conditions"
TYPES = {"sample.location": location_type()}
TICKETS = intent(
    "support.open_tickets",
    title="Open tickets",
    description="The user asks for their open support tickets.",
    examples=[
        "please show me all of my open support tickets for this week",
        "please show me all of my open support tickets for this month",
        "please list all of my open support tickets for this week",
    ],
)
ASKED = "please show me all of my open support tickets for this week now"  # near the first example, not equal


def reply(**fields: Any) -> dict[str, Any]:
    return {**NO_INTENT_REPLY, **fields}


def choose(intent_id: str, confidence: float = 0.9) -> dict[str, Any]:
    return {"intent_id": intent_id, "confidence": confidence}


def harness(response: Any = None, **kwargs: Any) -> Harness:
    gateway = FakeModelGateway([(is_intent_prompt, response if response is not None else reply())])
    return Harness(gateway, **kwargs)


async def classify(
    h: Harness, text: str, intents: Any = None, *, types: Any = None, ctx: Any = None, **kwargs: Any
):  # type: ignore[no-untyped-def]
    return await h.classifier.classify(
        text,
        ctx or h.context(),
        intents or [weather_intent(), expense_intent()],
        entity_types=TYPES if types is None else types,
        **kwargs,
    )


def with_routing(**routing: Any):  # type: ignore[no-untyped-def]
    return {"routing": routing}


# ------------------------------------------------------------------------------------------ rules settle it


async def test_no_model_call_when_rules_conclusive() -> None:
    h = harness()
    result = await classify(h, "What is the weather in Hanoi today?")
    assert (h.chats, h.embedded) == (0, 0)  # T01: no model call, no embedding call
    assert result.classifier == "rules" and not result.degraded and not result.fallback
    assert [(c.intent_id, c.confidence) for c in result.candidates] == [(WEATHER, 0.95)]
    assert result.entities["location"].value == "hanoi" and result.entities["location"].raw == "Hanoi"
    assert result.entities["date_expression"].value == "2026-12-06"
    assert result.language == "en" and result.classifier_version == "intent-cascade/1"
    assert result.standalone_text is None and result.parts == []


async def test_no_model_call_when_required_entity_not_mentioned() -> None:
    h = harness()
    result = await classify(h, "what is the weather like")  # the type has mentionPatterns; none matched
    assert (h.chats, h.embedded) == (0, 0)
    assert result.candidates[0].intent_id == WEATHER and "location" not in result.entities


async def test_a_captured_mention_settles_it_too() -> None:
    h = harness()
    result = await classify(h, "weather in Atlantis")
    assert (h.chats, h.embedded) == (0, 0)
    assert result.unresolved_mentions == {"location": "Atlantis"}


async def test_model_called_when_required_entity_type_has_no_mention_patterns() -> None:
    types = {"sample.location": location_type(mentions=())}
    # With a value there is nothing to look for ...
    h = harness()
    await classify(h, "what is the weather like in Hanoi", types=types)
    assert h.chats == 0
    # ... but with none, and no mention pattern to say it was not mentioned, the model is asked for the span.
    h = harness(reply(intents=[choose(WEATHER)], entities={"location": "Atlantis"}))
    result = await classify(h, "what is the weather like at Atlantis", types=types)
    assert h.chats == 1 and result.unresolved_mentions == {"location": "Atlantis"}
    assert result.classifier == "rules+llm"


async def test_model_called_when_rules_ambiguous() -> None:
    travel = intent("travel.forecast", patterns=[r"\bforecast\b"], description="A travel forecast.")
    h = harness(reply(intents=[choose(WEATHER, 0.9), choose("travel.forecast", 0.3)]))
    result = await classify(h, "give me the forecast", [weather_intent(), travel])
    assert h.chats == 1
    assert [c.intent_id for c in result.candidates] == [WEATHER, "travel.forecast"]
    assert result.classifier == "rules+llm"


async def test_the_model_alone_is_llm() -> None:
    h = harness(reply(intents=[choose("expense.deadline")]))
    result = await classify(h, "when do I have to hand in my claims")
    assert result.classifier == "llm" and result.candidates[0].intent_id == "expense.deadline"


# ---------------------------------------------------------------------------------- similarity settles it


async def test_fast_accept_off_by_default() -> None:
    h = harness(reply(intents=[choose(TICKETS.intent_id, 0.9)]))
    result = await classify(h, ASKED, [TICKETS, weather_intent()])
    assert h.chats == 1 and result.classifier == "llm"  # near-duplicates, and still the model decides


async def test_fast_accept_when_enabled_and_unanimous() -> None:
    h = harness()
    ctx = h.context(**with_routing(similarity_fast_accept=True))
    result = await classify(h, ASKED, [TICKETS, weather_intent()], ctx=ctx)
    assert h.chats == 0  # one embedding call for the message (and the index's own build), no model
    assert result.classifier == "example"
    assert [(c.intent_id, c.confidence) for c in result.candidates] == [("support.open_tickets", 0.90)]
    assert [k for _, _, k in h.gateway.embeddings].count("query") == 1


async def test_fast_accept_blocked_by_negative_neighbour() -> None:
    tickets = intent(
        TICKETS.intent_id,
        description=TICKETS.description,
        examples=TICKETS.examples,
        negative=["please show me all of my open support tickets for this quarter now"],
    )
    h = harness(reply(intents=[choose("none")]))
    ctx = h.context(**with_routing(similarity_fast_accept=True))
    result = await classify(h, ASKED, [tickets, weather_intent()], ctx=ctx)
    assert h.chats == 1 and result.classifier == "llm"


async def test_fast_accept_needs_the_required_entities_settled() -> None:
    needy = intent(
        TICKETS.intent_id,
        description=TICKETS.description,
        examples=TICKETS.examples,
        entities=[entity("team", "t.team", required=True)],
    )
    h = harness(reply(intents=[choose("none")]))
    ctx = h.context(**with_routing(similarity_fast_accept=True))
    team = entity_type("t.team", "gazetteer", values={"north": ["North"]})  # no mention patterns
    await classify(h, ASKED, [needy, weather_intent()], ctx=ctx, types={"t.team": team})
    assert h.chats == 1


# ------------------------------------------------------------------------------- the model is unavailable


def unavailable() -> Harness:
    return harness(PlatformError("model.unavailable"))


async def test_degraded_uses_rules_then_unanimous_neighbours() -> None:
    # The rules' candidates, when there are any (two intents matched: not fast).
    travel = intent("travel.forecast", patterns=[r"\bforecast\b"])
    h = unavailable()
    result = await classify(h, "give me the forecast", [weather_intent(), travel])
    assert {c.intent_id for c in result.candidates} == {WEATHER, "travel.forecast"}
    assert result.classifier == "rules" and result.degraded
    # Otherwise the examples, if three agree: that intent at exactly T_HIGH.
    h = unavailable()
    result = await classify(h, ASKED, [TICKETS, weather_intent()])
    assert [(c.intent_id, c.confidence) for c in result.candidates] == [("support.open_tickets", 0.80)]
    assert result.classifier == "example" and result.degraded


async def test_degraded_flag_set() -> None:
    h = unavailable()
    result = await classify(h, "something nobody has examples for at all")
    assert result.degraded and result.candidates == []


@pytest.mark.parametrize("code", ["model.rate_limited", "model.policy_violation", "model.output_invalid"])
async def test_every_way_the_model_can_be_unavailable_degrades(code: str) -> None:
    h = harness(PlatformError(code))
    result = await classify(h, "something nobody has examples for at all")
    assert result.degraded


async def test_a_requests_own_budget_is_not_degraded_away() -> None:
    h = harness(PlatformError("budget.exhausted"))
    with pytest.raises(PlatformError):
        await classify(h, "something nobody has examples for at all")


async def test_rule_entities_win_over_model_entities() -> None:
    travel = intent("travel.forecast", patterns=[r"\bforecast\b"])
    h = harness(
        reply(
            intents=[choose(WEATHER)], entities={"location": "forecast for hanoi", "date_expression": "xyz"}
        )
    )
    result = await classify(h, "forecast for hanoi", [weather_intent(), travel])
    assert result.entities["location"].value == "hanoi"
    assert "location" not in result.unresolved_mentions


async def test_model_spans_fill_names_the_extractors_could_not() -> None:
    types = {"sample.location": location_type(mentions=())}
    travel = intent("travel.forecast", patterns=[r"\bforecast\b"])
    h = harness(reply(intents=[choose(WEATHER)], entities={"location": "Atlantis"}))
    result = await classify(h, "forecast at Atlantis", [weather_intent(), travel], types=types)
    assert result.unresolved_mentions == {"location": "Atlantis"}


async def test_an_ambiguous_extraction_is_not_resolved_by_the_model() -> None:
    travel = intent("travel.forecast", patterns=[r"\bforecast\b"])
    h = harness(reply(intents=[choose(WEATHER)], entities={"location": "Da Nang"}))
    result = await classify(h, "forecast for Hanoi and Da Nang", [weather_intent(), travel])
    assert "location" not in result.entities
    assert [o.label for o in result.ambiguous_mentions["location"]] == ["Hanoi", "Da Nang"]


# ---------------------------------------------------------------------------------------- fallback intent


KB = intent(
    "kb.answer", title="Knowledge answer", description="Answers from documents.", capabilities=["kb.ask"]
)
CAPS = {"kb.ask": capability("kb.ask", execution_type="retrieval")}


async def test_fallback_intent_used_when_nothing_matched() -> None:
    h = harness()
    ctx = h.context(**with_routing(fallback_intent="kb.answer"))
    result = await classify(
        h, "tell me about the office plants", [weather_intent(), KB], ctx=ctx, capabilities=CAPS
    )
    assert result.fallback and [(c.intent_id, c.confidence) for c in result.candidates] == [
        ("kb.answer", 0.80)
    ]


async def test_fallback_is_not_used_when_the_model_found_an_intent() -> None:
    h = harness(reply(intents=[choose("kb.answer", 0.2), choose(WEATHER, 0.7)]))
    ctx = h.context(**with_routing(fallback_intent="kb.answer"))
    result = await classify(
        h, "tell me about the office plants", [weather_intent(), KB], ctx=ctx, capabilities=CAPS
    )
    assert not result.fallback and result.candidates[0].intent_id == WEATHER


@pytest.mark.parametrize(
    "caps",
    [
        {},  # the capability is not enabled
        {"kb.ask": capability("kb.ask", execution_type="tool")},  # not a retrieval or an agent
        {"kb.ask": capability("kb.ask", execution_type="agent", side_effect=True)},  # writes
        {"kb.ask": capability("kb.ask", execution_type="workflow")},
    ],
)
async def test_fallback_ignored_when_unusable(caps: Any) -> None:
    h = harness()
    ctx = h.context(**with_routing(fallback_intent="kb.answer"))
    result = await classify(
        h, "tell me about the office plants", [weather_intent(), KB], ctx=ctx, capabilities=caps
    )
    assert not result.fallback and result.candidates == []


async def test_fallback_ignored_for_a_plan_intent_or_an_unknown_one() -> None:
    planned = intent("kb.answer", strategy="plan", capabilities=["kb.ask"])
    h = harness()
    ctx = h.context(**with_routing(fallback_intent="kb.answer"))
    assert not (
        await classify(h, "office plants", [weather_intent(), planned], ctx=ctx, capabilities=CAPS)
    ).fallback
    ctx = h.context(**with_routing(fallback_intent="no.such_intent"))
    assert not (
        await classify(h, "office plants", [weather_intent(), KB], ctx=ctx, capabilities=CAPS)
    ).fallback


async def test_fallback_never_applied_with_safety_flags() -> None:
    class Flagging:
        def check(self, text: str, ctx: Any) -> str:
            return "flag"

    h = harness(reply(standalone="Tell me about the office plants, thanks"), guard=Flagging())
    ctx = h.context(**with_routing(fallback_intent="kb.answer"))
    result = await classify(h, "office plants?", [weather_intent(), KB], ctx=ctx, capabilities=CAPS)
    assert result.safety_flags == ["suspected_injection"]
    assert not result.fallback and result.candidates == []


# ------------------------------------------------------------------------------------- compound requests

COMPOUND = "what is the weather in hanoi and what is the expense claim deadline"
HINTED = "what is the weather in hanoi and show me the forecast chart"  # one intent, but "looks like" two


async def test_hint_sends_a_rules_settled_message_to_the_model() -> None:
    h = harness()
    result = await classify(h, HINTED)
    assert h.chats == 1  # the rules had settled it; the hint still asks the model whether it is several
    assert result.candidates[0].intent_id == WEATHER


async def test_hinted_message_without_parts_keeps_the_rules_result() -> None:
    h = harness(
        reply(intents=[choose("expense.deadline", 0.95)], standalone="Show the weather in Hanoi as a chart")
    )
    result = await classify(h, HINTED)
    assert result.classifier == "rules"
    assert [c.intent_id for c in result.candidates] == [WEATHER]  # the model's different opinion is not used
    assert result.entities["location"].value == "hanoi"
    assert result.standalone_text == "Show the weather in Hanoi as a chart"
    assert result.parts == []


async def test_hinted_message_with_parts_returns_them() -> None:
    parts = [{"text": "What is the weather in Hanoi?"}, {"text": "When is the expense claim deadline?"}]
    h = harness(reply(intents=[choose(WEATHER, 0.9)], parts=parts))
    result = await classify(h, COMPOUND)
    assert [p.text for p in result.parts] == [p["text"] for p in parts]
    assert result.classifier in ("llm", "rules+llm")


async def test_hinted_message_with_model_unavailable_is_degraded_rules_result() -> None:
    h = unavailable()
    result = await classify(h, HINTED)
    assert result.degraded and result.classifier == "rules"
    assert [(c.intent_id, c.confidence) for c in result.candidates] == [(WEATHER, 0.95)]
    assert result.entities["location"].value == "hanoi"


async def test_allow_parts_false_skips_hint_and_drops_parts() -> None:
    h = harness(reply(parts=[{"text": "one"}, {"text": "two"}]))
    result = await classify(h, HINTED, allow_parts=False)
    assert h.chats == 0 and result.classifier == "rules"  # the hint is skipped: one request, settled
    h = harness(reply(intents=[choose("expense.deadline")], parts=[{"text": "one"}, {"text": "two"}]))
    result = await classify(h, "when do I have to hand in my claims for this", allow_parts=False)
    assert h.chats == 1 and result.parts == []


# -------------------------------------------------------------------------------------------------- misc


async def test_a_tenant_with_no_intents_makes_no_call() -> None:
    h = harness()
    result = await h.classifier.classify("hello", h.context(), [])
    assert result.candidates == [] and (h.chats, h.embedded) == (0, 0)


async def test_hello_is_classified_by_the_model_and_found_to_be_nothing() -> None:
    h = harness()
    result = await classify(h, "hello")
    assert h.chats == 1 and result.candidates == [] and result.classifier == "llm"


async def test_the_embedding_of_the_message_is_charged_to_the_request_for_intent() -> None:
    h = harness()
    await classify(h, "hello")
    query = [c for c in h.gateway.contexts if c.purpose == "intent" and c.request_id is not None]
    assert query  # the message's embedding and the model call
    system = [c for c in h.gateway.contexts if c.tenant_id == "_platform"]
    assert system and all(c.request_id is None and c.purpose == "embed" for c in system)


async def test_the_registry_is_compiled_once_per_revision() -> None:
    h = harness()
    ctx = h.context()
    await classify(h, "weather in hanoi", ctx=ctx)
    compiled = dict(h.classifier._compiled)
    await classify(h, "weather in da nang", ctx=ctx)
    assert h.classifier._compiled == compiled
