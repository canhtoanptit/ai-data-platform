"""A reply is a reply (02 §8.5, 05 §4.3, WP-4.5 C5): a message continues the question the conversation is
waiting on only when it does not look like several requests, the rules find no other intent in it, and it
is an option, the missing values with at most `PENDING_REPLY_EXTRA_WORDS` other words, or a lookup mention.
Otherwise it is classified from scratch and the question is dropped.

The real `RoutingService` over the testing pack (`tests.support.compound`): a continued reply never reaches
the classifier; a message that is not a reply does."""

from datetime import UTC, datetime, timedelta

import pytest

from aep.common.ports import Resolved
from aep.common.routing_types import EntityOption, PendingClarification, Routed
from aep.common.settings import Settings
from aep.memory.context_window import ConversationContext
from aep.routing.thresholds import PENDING_REPLY_EXTRA_WORDS
from tests.support.compound import CompoundRouter, ScriptedClassifier, compound_router, intent_result
from tests.support.entities import FakeEntityResolver

pytestmark = pytest.mark.unit

ASKED = datetime(2026, 12, 1, tzinfo=UTC)


def pending(intent: str, capability: str, missing: str, **fields: object) -> PendingClarification:
    return PendingClarification.model_validate(
        {
            "request_id": "req_asked",
            "intent": intent,
            "capability": capability,
            "missing": [missing],
            "asked_at": ASKED,
            "expires_at": ASKED + timedelta(minutes=10),
            **fields,
        }
    )


SLOW_SECONDS = pending("testing.slow_request", "testing.slow.run", "seconds")
WHO = pending("testing.search_request", "testing.search.run", "person")


async def reply(
    settings: Settings,
    waiting: PendingClarification,
    message: str,
    *,
    resolver: FakeEntityResolver | None = None,
) -> tuple[Routed, CompoundRouter]:
    h = compound_router(settings, ScriptedClassifier(intent_result()), resolver=resolver)
    routed = await h.route(message, window=ConversationContext(pending_clarification=waiting))
    return routed, h


def continued(routed: Routed, h: CompoundRouter) -> bool:
    """Taken as the reply: nothing classified it, and the question it answered is used up."""
    return h.classifier.calls == [] and routed.answered_request_id is None and routed.clear_pending


def classified_afresh(routed: Routed, h: CompoundRouter, message: str) -> bool:
    return [text for text, _ in h.classifier.calls] == [message] and routed.clear_pending


async def test_an_option_by_its_position_is_a_reply(settings: Settings) -> None:
    options = [EntityOption(value="p-1", label="Ann Lee"), EntityOption(value="p-2", label="Ann Marie")]
    routed, h = await reply(settings, WHO.model_copy(update={"options": {"person": options}}), "2")
    assert continued(routed, h)
    assert routed.decision.entities["person"].value == "p-2"
    assert routed.decision.execution_mode == "direct_tool"


async def test_a_value_with_two_other_words_is_a_reply(settings: Settings) -> None:
    routed, h = await reply(settings, SLOW_SECONDS, "ok 0.3 please")
    assert continued(routed, h)
    assert routed.decision.entities["seconds"].value == 0.3
    assert routed.decision.capability == "testing.slow.run"


async def test_a_value_with_six_other_words_is_a_request_of_its_own(settings: Settings) -> None:
    assert PENDING_REPLY_EXTRA_WORDS == 4
    message = "ok so 0.3 is what i want"
    routed, h = await reply(settings, SLOW_SECONDS, message)
    assert classified_afresh(routed, h, message)
    assert routed.pending is None


async def test_a_message_the_rules_give_another_intent_is_not_a_reply(settings: Settings) -> None:
    # "3" would fill the missing number of seconds; "echo" makes it a request of its own.
    message = "echo 3"
    routed, h = await reply(settings, SLOW_SECONDS, message)
    assert classified_afresh(routed, h, message)


async def test_a_message_with_the_compound_hint_is_not_a_reply(settings: Settings) -> None:
    # Two question marks are the hint (05 §3.5); the value and one other word alone would be a reply.
    message = "0.3?? ok"
    routed, h = await reply(settings, SLOW_SECONDS, message)
    assert classified_afresh(routed, h, message)


async def test_a_lookup_mention_is_a_reply(settings: Settings) -> None:
    resolver = FakeEntityResolver(
        {("testing.person", "Carla Reyes"): Resolved(value="p-9", label="Carla Reyes")}
    )
    routed, h = await reply(settings, WHO, "Carla Reyes", resolver=resolver)
    assert continued(routed, h)
    assert [raw for _, raw in resolver.calls] == ["Carla Reyes"]  # the whole reply is the mention
    assert routed.decision.entities["person"].value == "p-9"


async def test_the_pending_intents_own_pattern_is_not_another_intent(settings: Settings) -> None:
    # "slow" is the slow intent's own pattern: the reply still answers the question it asked.
    routed, h = await reply(settings, SLOW_SECONDS, "slow 2")
    assert continued(routed, h)
    assert routed.decision.entities["seconds"].value == 2


async def test_a_reply_to_a_parts_question_continues_the_part(settings: Settings) -> None:
    part = SLOW_SECONDS.model_copy(update={"part_text": "slow it down"})
    routed, h = await reply(settings, part, "0.3")
    assert continued(routed, h)
    assert routed.continued_part == "slow it down"
    assert routed.origin == "proposal"  # the part's wording is a model's (02 §3.3)
    assert routed.decision.entities["seconds"].raw == "0.3"  # the value is the user's own words
