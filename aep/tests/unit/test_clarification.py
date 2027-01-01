"""The wording of questions and refusals, and what a reply is matched against (05 §4.3, 02 §8.5)."""

from datetime import UTC, datetime, timedelta

import pytest

from aep.common.i18n import t
from aep.common.routing_types import AskHints, Clarification, EntityOption
from aep.routing import clarification as ask
from aep.routing.thresholds import MAX_CHOICES, PENDING_TTL

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "key",
    [
        "refuse.unsupported",
        "refuse.unsupported_with_list",
        "refuse.unauthorized",
        "refuse.no_capability",
        "refuse.planning_disabled",
        "refuse.blocked",
        "clarify.missing_input",
        "clarify.unresolved",
        "clarify.ambiguous_entity",
        "clarify.ambiguous_intent",
        "clarify.one_at_a_time",
    ],
)
def test_every_key_routing_asks_for_is_in_the_catalogue(key: str) -> None:
    text = t(key, "en", raw="x", entity_label="thing", entity_label_plural="things", titles="a; b")
    assert text and "{" not in text


def test_plural_of_an_entity_label() -> None:
    assert [ask.plural(w) for w in ("customer", "city", "box", "day", "branch")] == [
        "customers",
        "cities",
        "boxes",
        "days",
        "branches",
    ]


def test_the_choices_of_a_short_list_are_offered_alphabetically_and_a_long_one_is_not() -> None:
    values = {"hcmc": ["Ho Chi Minh City", "Saigon"], "danang": ["Da Nang"], "hanoi": ["Hanoi"]}
    assert [(o.value, o.label) for o in ask.option_choices(values)] == [
        ("danang", "Da Nang"),
        ("hanoi", "Hanoi"),
        ("hcmc", "Ho Chi Minh City"),
    ]
    assert ask.option_choices({f"v{i}": [f"Value {i}"] for i in range(MAX_CHOICES + 1)}) == []
    assert ask.option_choices({}) == []


def options() -> list[EntityOption]:
    return [
        EntityOption(value="c-1", label="Acme Corporation"),
        EntityOption(value="c-2", label="Acme Holdings"),
    ]


def test_a_pending_clarification_expires_after_ten_minutes_and_keeps_only_options_that_were_offered() -> None:
    kept = ask.pending_for(
        request_id="req_1",
        intent="i",
        capability="c",
        entities={},
        clarification=Clarification(question="?", missing=["customer"]),
        options={"customer": options(), "other": []},
        now=NOW,
    )
    assert kept.expires_at - kept.asked_at == PENDING_TTL == timedelta(minutes=10)
    assert sorted(kept.options) == ["customer"] and kept.missing == ["customer"]


@pytest.mark.parametrize(
    ("reply", "value"),
    [
        ("Acme Holdings", "c-2"),
        ("  acme   HOLDINGS. ", "c-2"),
        ("1", "c-1"),
        ("2", "c-2"),
        ("2.", "c-2"),
    ],
)
def test_a_reply_chooses_an_option_by_its_folded_label_or_its_position(reply: str, value: str) -> None:
    kept = ask.pending_for(
        request_id="req_1",
        intent="i",
        capability="c",
        entities={},
        clarification=Clarification(question="?", missing=["customer"]),
        options={"customer": options()},
        now=NOW,
    )
    assert ask.match_reply(kept, reply)["customer"].value == value


@pytest.mark.parametrize("reply", ["3", "0", "acme", "Globex", "the second one", "-1"])
def test_a_reply_that_is_not_an_option_chooses_nothing(reply: str) -> None:
    kept = ask.pending_for(
        request_id="req_1",
        intent="i",
        capability="c",
        entities={},
        clarification=Clarification(question="?", missing=["customer"]),
        options={"customer": options()},
        now=NOW,
    )
    assert ask.match_reply(kept, reply) == {}


def test_an_entity_that_offered_no_options_is_extracted_not_matched() -> None:
    kept = ask.pending_for(
        request_id="req_1",
        intent="i",
        capability="c",
        entities={},
        clarification=Clarification(question="?", missing=["sku"]),
        options={},
        now=NOW,
    )
    assert ask.match_reply(kept, "1") == {}  # "1" is not a position in a list that was never shown


def test_a_manifest_prompt_is_the_question_and_the_generic_one_names_the_label() -> None:
    with_prompt = AskHints(prompts={"sku": "Which SKU do you want to order?"})
    assert ask.ask_missing("sku", with_prompt).question == "Which SKU do you want to order?"
    without = AskHints(labels={"sku": "SKU"})
    assert ask.ask_missing("sku", without).question == "Which SKU do you mean?"
    assert ask.ask_missing("due_date", AskHints()).question == "Which due date do you mean?"


def test_unsupported_lists_at_most_five_titles() -> None:
    titles = [f"Title {i}" for i in range(8)]
    message = ask.unsupported(AskHints(catalogue=titles)).message
    assert message.count("Title ") == 5 and "Title 5" not in message
