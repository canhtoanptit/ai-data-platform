"""A part's values are the user's (WP-4.5, 02 §8.7 step 3, 05 §4.6): `ground_part_entities` keeps a value
only where the same extractor finds it in the user's own words — the message and the user's earlier turns
(`routing.plan_values.user_words`), never an assistant's turn or the part's model-written wording."""

from datetime import UTC, datetime

import pytest

from aep.common.routing_types import EntityOption, IntentResult
from aep.common.settings import Settings
from aep.intent.entities import EntityTypes, Slot, When, extract
from aep.memory.context_window import ContextMessage, ConversationContext
from aep.registry.snapshot import RegistrySnapshot
from aep.registry.views import IntentView
from aep.routing.compound import ground_part_entities
from aep.routing.plan_values import user_words
from tests.support.compound import (
    TESTING_PACK,
    ScriptedClassifier,
    compound_router,
    intent_result,
    parts,
    value,
)
from tests.support.registry import registry_with
from tests.support.routing import SAMPLE_PACK

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 1, tzinfo=UTC)
WHEN = When(NOW, "UTC", "en")
DA_NANG = value("sample.location", "danang", "Da Nang")


def _types(snapshot: RegistrySnapshot) -> EntityTypes:
    return EntityTypes({t.entity_type_id: t for t in snapshot.entity_types_for("acme")})


def _intent(snapshot: RegistrySnapshot, intent_id: str) -> IntentView:
    return next(i for i in snapshot.intents_for("acme") if i.intent_id == intent_id)


@pytest.fixture(scope="module")
def sample() -> RegistrySnapshot:
    return registry_with(SAMPLE_PACK, enabled={"acme": ["sample_pack"]})


def _weather_part(**fields: object) -> IntentResult:
    return intent_result("weather.current_conditions", entities={"location": DA_NANG}).model_copy(
        update=fields
    )


def _turn(role: str, content: str, index: int) -> ContextMessage:
    return ContextMessage(message_id=f"m{index}", role=role, content=content, created_at=NOW)


def _grounded(sample: RegistrySnapshot, part: IntentResult, user_text: str) -> IntentResult:
    return ground_part_entities(
        part, _intent(sample, part.candidates[0].intent_id), user_text, types=_types(sample), when=WHEN
    )


def test_value_in_user_message_is_kept(sample: RegistrySnapshot) -> None:
    grounded = _grounded(sample, _weather_part(), "What is the weather in Da Nang and compare sales for Q2")
    assert grounded.entities == {"location": DA_NANG}


def test_value_only_in_part_wording_is_dropped(sample: RegistrySnapshot) -> None:
    # The part says "Da Nang"; the user wrote "there" and never named a city.
    message = "Compare sales for Q2 and Q3, and what is the weather there?"
    grounded = _grounded(sample, _weather_part(), message)
    assert grounded.entities == {}


def test_value_from_an_earlier_user_turn_is_kept(sample: RegistrySnapshot) -> None:
    window = ConversationContext(
        messages=[
            _turn("user", "I am flying to Da Nang tomorrow", 1),
            _turn("assistant", "Have a good trip.", 2),
        ]
    )
    text = user_words("What is the weather there and the sales for Q2?", window)
    assert _grounded(sample, _weather_part(), text).entities == {"location": DA_NANG}


def test_value_from_an_assistant_turn_is_dropped(sample: RegistrySnapshot) -> None:
    window = ConversationContext(
        messages=[
            _turn("user", "Where should I go this weekend?", 1),
            _turn("assistant", "Da Nang is lovely this time of year.", 2),
        ]
    )
    text = user_words("What is the weather there and the sales for Q2?", window)
    assert "Da Nang" not in text
    assert _grounded(sample, _weather_part(), text).entities == {}


def test_model_worded_user_turn_grounds_nothing(sample: RegistrySnapshot) -> None:
    # A user turn that was the platform's own offered wording sent back (05 §2.3) is not the user's words.
    window = ConversationContext(
        messages=[
            ContextMessage(
                message_id="m1",
                role="user",
                content="What is the weather in Da Nang",
                created_at=NOW,
                model_worded=True,
            )
        ]
    )
    text = user_words("What is the weather there and the sales for Q2?", window)
    assert _grounded(sample, _weather_part(), text).entities == {}


def test_many_entity_keeps_only_grounded_items(sample: RegistrySnapshot) -> None:
    three = extract(
        "Q2, Q3 and Q4", [Slot("periods", "sample.fiscal_quarter", True, True)], _types(sample), WHEN
    ).entities["periods"]
    assert three.value == ["2026-Q2", "2026-Q3", "2026-Q4"]
    part = intent_result("sales.compare_periods", entities={"periods": three})
    grounded = _grounded(sample, part, "Compare sales for Q2 and Q3 and what is the weather in Hanoi")
    kept = grounded.entities["periods"]
    assert kept.value == ["2026-Q2", "2026-Q3"] and kept.raw == "Q2, Q3"
    none = _grounded(sample, part, "Compare sales for the last two quarters and the weather in Hanoi")
    assert none.entities == {}


def test_ambiguous_options_are_kept_only_where_written(sample: RegistrySnapshot) -> None:
    options = [
        EntityOption(value="hanoi", label="Hanoi"),
        EntityOption(value="danang", label="Da Nang"),
        EntityOption(value="hcmc", label="Ho Chi Minh City"),
    ]
    part = intent_result("weather.current_conditions", ambiguous={"location": options})
    both = _grounded(sample, part, "the weather in Hanoi or Da Nang, and sales for Q2")
    assert both.ambiguous_mentions == {"location": options[:2]}
    one = _grounded(sample, part, "the weather in Hanoi, and sales for Q2")
    assert one.ambiguous_mentions == {}  # one option left is not a choice; nothing is chosen for the user


def test_lookup_mention_must_occur_in_user_text() -> None:
    testing = registry_with(TESTING_PACK, enabled={"acme": ["testing_pack"]})
    intent = _intent(testing, "testing.search_request")
    written = intent_result("testing.search_request", unresolved={"person": "Ann Lee"})
    invented = intent_result("testing.search_request", unresolved={"person": "Hidden Harriet"})
    user_text = "search for ann lee and echo hello"
    kept = ground_part_entities(written, intent, user_text, types=_types(testing), when=WHEN)
    assert kept.unresolved_mentions == {"person": "ann lee"}  # compared folded; the user's own spelling kept
    dropped = ground_part_entities(invented, intent, user_text, types=_types(testing), when=WHEN)
    assert dropped.unresolved_mentions == {}


def _mention(mention: str, user_text: str) -> dict[str, str]:
    testing = registry_with(TESTING_PACK, enabled={"acme": ["testing_pack"]})
    intent = _intent(testing, "testing.search_request")
    part = intent_result("testing.search_request", unresolved={"person": mention})
    return ground_part_entities(part, intent, user_text, types=_types(testing), when=WHEN).unresolved_mentions


@pytest.mark.parametrize(
    ("mention", "user_text"),
    [
        ("Stone", "echo hello and search the milestones list"),  # inside a longer word
        ("Ann", "echo hello and search the annex"),  # the start of a longer word
        ("Lee", "echo hello and search for Ashlee"),  # the end of a longer word
        ("Ann", "echo hello and search for Ann2"),  # a digit joins a word as a letter does
    ],
)
def test_mention_inside_a_longer_word_is_not_the_users(mention: str, user_text: str) -> None:
    # 02 §8.7 step 3: whole words of the user's text, or nothing to search and nothing to quote.
    assert _mention(mention, user_text) == {}


@pytest.mark.parametrize(
    ("mention", "user_text", "span"),
    [
        ("ann lee", "Ann Lee, search for her", "Ann Lee"),  # at the start, next to a comma
        ("ANN LEE", "echo hello and search for Ann Lee", "Ann Lee"),  # at the end; the user's spelling
        ("Ann Lee", "search for (ann lee) and echo hello", "ann lee"),  # between brackets
        ("Bob Stone", "echo hello and search for Bob Stone?", "Bob Stone"),  # before a question mark
        ("Ann-Marie", "search for ANN-MARIE and echo hello", "ANN-MARIE"),  # returned as the user wrote it
    ],
)
def test_mention_in_whole_words_becomes_the_users_span(mention: str, user_text: str, span: str) -> None:
    assert _mention(mention, user_text) == {"person": span}


def test_mention_from_an_earlier_line_is_returned_in_its_spelling() -> None:
    # `user_words` puts each earlier user turn on a line of its own: a match never spans two of them.
    assert _mention("carla reyes", "Carla Reyes\necho hello and search for her") == {"person": "Carla Reyes"}
    assert _mention("reyes echo", "Carla Reyes\necho hello") == {}


async def test_dropped_required_entity_becomes_missing_input(settings: Settings) -> None:
    # The user never wrote a number of seconds; the part's wording "slow 0.3" did.
    classifier = ScriptedClassifier(
        intent_result(parts=parts("echo hello", "slow 0.3")),
        {
            "echo hello": intent_result(
                "testing.echo_request", entities={"message": value("testing.echo_text", "hello", "hello")}
            ),
            "slow 0.3": intent_result(
                "testing.slow_request", entities={"seconds": value("platform.number", 0.3, "0.3")}
            ),
        },
    )
    routed = await compound_router(settings, classifier).route("echo hello and then go slow for a bit")
    second = routed.decision.parts[1]
    assert second.status == "needs_input"
    assert second.decision is not None and second.decision.entities == {}
    assert second.decision.clarification is not None
    assert second.decision.clarification.missing == ["seconds"]
    assert second.decision.reason_codes == ["missing_input"]
    assert routed.pending is not None and routed.pending.intent == "testing.slow_request"
