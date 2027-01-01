"""Entity extraction (05 §3.3): what is a value, what is ambiguous, what is only a mention."""

import time
from datetime import UTC, datetime

import pytest

from aep.intent.entities import (
    EntityTypes,
    Slot,
    When,
    extract,
    extract_span,
    is_settled,
)
from tests.support.intents import entity_type, location_type

pytestmark = pytest.mark.unit

WHEN = When(datetime(2026, 12, 6, 9, 15, tzinfo=UTC), "Asia/Ho_Chi_Minh")
LOCATION = Slot("location", "sample.location", required=True)

QUARTERS = entity_type(
    "sample.fiscal_quarter",
    "gazetteer",
    values={f"2026-Q{n}": [f"Q{n}", f"Q{n} 2026"] for n in range(1, 5)},
)
LETTERS = entity_type("t.letter", "enum", values={c: [c.upper()] for c in "abcdefg"})


def types(*views: object) -> EntityTypes:
    return EntityTypes({v.entity_type_id: v for v in views})  # type: ignore[attr-defined]


def run(text: str, slot: Slot, *views: object):  # type: ignore[no-untyped-def]
    return extract(text, [slot], types(*views), WHEN)


class TestManyValues:
    def test_many_keeps_every_match_in_order(self) -> None:
        found = run("Revenue for Q2 and Q3", Slot("periods", "sample.fiscal_quarter", many=True), QUARTERS)
        value = found.entities["periods"]
        assert value.value == ["2026-Q2", "2026-Q3"]
        assert value.raw == "Q2, Q3"

    def test_many_drops_repeats_and_caps_at_five(self) -> None:
        slot = Slot("letters", "t.letter", many=True)
        found = run("a b a c d e f g b", slot, LETTERS)
        assert found.entities["letters"].value == ["a", "b", "c", "d", "e"]
        assert found.entities["letters"].raw == "a, b, c, d, e"

    def test_a_many_entity_with_one_match_is_still_a_list(self) -> None:
        found = run("only Q3", Slot("periods", "sample.fiscal_quarter", many=True), QUARTERS)
        assert found.entities["periods"].value == ["2026-Q3"]


class TestSingleValue:
    def test_two_different_values_for_single_entity_are_ambiguous(self) -> None:
        found = run("weather in Hanoi and Da Nang", LOCATION, location_type())
        assert "location" not in found.entities
        options = found.ambiguous["location"]
        assert [(o.value, o.label) for o in options] == [("hanoi", "Hanoi"), ("danang", "Da Nang")]
        assert "location" not in found.unresolved

    def test_same_value_twice_is_one_value(self) -> None:
        found = run("Hanoi, HN", LOCATION, location_type())
        assert found.entities["location"].value == "hanoi"
        assert found.entities["location"].raw == "Hanoi"
        assert found.ambiguous == {}

    def test_gazetteer_longest_alias_wins(self) -> None:
        places = entity_type(
            "t.place", "gazetteer", values={"nyc": ["New York City"], "ny": ["New York", "York"]}
        )
        found = run("weather in New York City", Slot("place", "t.place"), places)
        assert found.entities["place"].value == "nyc"
        assert found.ambiguous == {}  # "New York" and "York" inside it are not further matches

    def test_gazetteer_word_boundary(self) -> None:
        found = run("the shanoiz report", LOCATION, location_type(mentions=()))
        assert found.entities == {} and found.ambiguous == {}
        assert run("hanoi", LOCATION, location_type()).entities["location"].value == "hanoi"

    def test_a_multi_word_alias_may_be_written_with_a_hyphen(self) -> None:
        found = run("weather in Da-Nang", LOCATION, location_type())
        assert found.entities["location"].value == "danang"

    def test_a_comma_does_not_join_two_words_of_an_alias(self) -> None:
        found = run("da, nang", LOCATION, location_type(mentions=()))
        assert found.entities == {}

    def test_raw_span_keeps_original_text(self) -> None:
        zurich = entity_type("t.city", "gazetteer", values={"zurich": ["Zürich"]})
        found = run("weather in ZÜRICH today", Slot("city", "t.city"), zurich)
        assert found.entities["city"].value == "zurich"
        assert found.entities["city"].raw == "ZÜRICH"
        assert found.entities["city"].type == "t.city"

    def test_a_plain_spelling_matches_an_accented_alias(self) -> None:
        zurich = entity_type("t.city", "gazetteer", values={"zurich": ["Zürich"]})
        assert run("zurich", Slot("city", "t.city"), zurich).entities["city"].value == "zurich"


class TestOtherExtractors:
    def test_regex_named_group(self) -> None:
        invoice = entity_type("t.invoice", "regex", pattern=r"\b(?P<value>inv-\d{3,})\b", normalize="upper")
        found = run("status of Inv-1234 please", Slot("invoice", "t.invoice", required=True), invoice)
        assert found.entities["invoice"].value == "INV-1234"
        assert found.entities["invoice"].raw == "Inv-1234"

    def test_regex_without_a_group_uses_the_whole_match(self) -> None:
        code = entity_type("t.code", "regex", pattern=r"\b[a-z]{2}\d{2}\b")
        assert run("code ab12 now", Slot("code", "t.code"), code).entities["code"].value == "ab12"

    def test_regex_int_that_does_not_normalise_is_a_mention_not_a_value(self) -> None:
        count = entity_type("t.count", "regex", pattern=r"(?P<value>\d[\d,]*x)", normalize="int")
        found = run("repeat 5x", Slot("count", "t.count"), count)
        assert found.entities == {} and found.unresolved == {"count": "5x"}

    def test_regex_int_and_decimal(self) -> None:
        count = entity_type("t.count", "regex", pattern=r"count (?P<value>[\d,.]+)", normalize="int")
        assert run("count 1,200", Slot("count", "t.count"), count).entities["count"].value == 1200
        price = entity_type("t.price", "regex", pattern=r"price (?P<value>[\d.]+)", normalize="decimal")
        assert (
            run("price 12.50", Slot("price", "t.price"), price).entities["price"].value == "12.50"
        )  # as written, not rounded

    def test_enum_alias(self) -> None:
        status = entity_type("t.status", "enum", values={"open": ["opened", "active"], "closed": ["done"]})
        found = run("show Active tickets", Slot("status", "t.status"), status)
        assert found.entities["status"].value == "open"
        assert found.entities["status"].raw == "Active"

    def test_quantity_with_unit(self) -> None:
        found = run("order 5 kg of rice", Slot("amount", "platform.quantity"))
        assert found.entities["amount"].value == {"amount": 5, "unit": "kg"}
        assert found.entities["amount"].raw == "5 kg"

    def test_quantity_does_not_take_a_function_word_for_a_unit(self) -> None:
        assert run("3 and 4", Slot("amount", "platform.quantity")).entities == {}

    def test_number_keeps_the_first_and_reads_thousands(self) -> None:
        found = run("orders over 1,500 and under 20", Slot("n", "platform.number"))
        assert found.entities["n"].value == 1500
        assert run("rate of 2.5 percent", Slot("n", "platform.number")).entities["n"].value == 2.5

    def test_a_date_is_not_a_number(self) -> None:
        assert run("on 2026-12-01", Slot("n", "platform.number")).entities == {}

    def test_a_quarter_label_is_not_a_number(self) -> None:
        assert run("q3 sales", Slot("n", "platform.number")).entities == {}

    def test_date_expression(self) -> None:
        found = run("forecast for next week", Slot("when", "platform.date_expression"))
        assert found.entities["when"].value == {"start": "2026-12-07", "end": "2026-12-13"}
        assert found.entities["when"].raw == "next week"

    def test_email(self) -> None:
        found = run("send it to Some.One@Example.org now", Slot("to", "platform.email"))
        assert found.entities["to"].value == "some.one@example.org"
        assert found.entities["to"].raw == "Some.One@Example.org"

    def test_an_unknown_type_finds_nothing(self) -> None:
        assert run("anything", Slot("x", "no.such.type")).entities == {}


class TestMentions:
    def test_unresolved_mention_recorded(self) -> None:
        found = run("weather in Atlantis", LOCATION, location_type())
        assert found.entities == {}
        assert found.unresolved == {"location": "Atlantis"}

    def test_an_unresolved_mention_keeps_the_persons_spelling(self) -> None:
        found = run("weather in   ATLANTIS  ?", LOCATION, location_type())
        assert found.unresolved["location"] == "ATLANTIS"

    def test_an_optional_gazetteer_entity_records_no_mention(self) -> None:
        found = run("weather in Atlantis", Slot("location", "sample.location"), location_type())
        assert found.unresolved == {}

    def test_a_matched_value_is_not_also_a_mention(self) -> None:
        found = run("weather in Hanoi", LOCATION, location_type())
        assert found.unresolved == {} and found.entities["location"].value == "hanoi"

    def test_lookup_mention_is_recorded_not_resolved(self) -> None:
        customer = entity_type(
            "crm.customer",
            "lookup",
            lookup="crm.customers.search",
            mentions=[r"\bfor\s+(?P<value>[\w\s&]{2,40}?)(?:[?.!]|$)"],
        )
        found = run("Show orders for Acme Corp?", Slot("customer", "crm.customer", required=True), customer)
        assert found.entities == {}
        assert found.unresolved == {"customer": "Acme Corp"}

    def test_lookup_without_mention_patterns_records_nothing(self) -> None:
        customer = entity_type("crm.customer", "lookup", lookup="crm.customers.search")
        found = run("Show orders for Acme Corp", Slot("customer", "crm.customer", required=True), customer)
        assert found.entities == {} and found.unresolved == {} and found.ambiguous == {}


class TestSettled:
    def test_a_value_settles_it(self) -> None:
        t = types(location_type())
        found = extract("weather in hanoi", [LOCATION], t, WHEN)
        assert is_settled(LOCATION, found, t)

    def test_a_mention_settles_it(self) -> None:
        t = types(location_type())
        found = extract("weather in Atlantis", [LOCATION], t, WHEN)
        assert is_settled(LOCATION, found, t)

    def test_a_type_with_mention_patterns_that_found_none_is_settled(self) -> None:
        t = types(location_type())
        found = extract("what is the weather", [LOCATION], t, WHEN)
        assert is_settled(LOCATION, found, t)  # not mentioned: routing will ask for it

    def test_a_type_without_mention_patterns_that_found_none_is_not(self) -> None:
        t = types(location_type(mentions=()))
        found = extract("what is the weather", [LOCATION], t, WHEN)
        assert not is_settled(LOCATION, found, t)


class TestModelSpans:
    def test_a_span_is_run_through_the_same_extractor(self) -> None:
        found = extract_span("Saigon", LOCATION, types(location_type()), WHEN)
        assert found.entities["location"].value == "hcmc"

    def test_a_span_that_does_not_normalise_is_unresolved(self) -> None:
        found = extract_span("Atlantis", LOCATION, types(location_type()), WHEN)
        assert found.unresolved == {"location": "Atlantis"} and found.entities == {}

    def test_a_lookup_span_is_always_unresolved(self) -> None:
        customer = entity_type("crm.customer", "lookup", lookup="crm.customers.search")
        slot = Slot("customer", "crm.customer", required=True)
        found = extract_span("Acme Corp", slot, types(customer), WHEN)
        assert found.unresolved == {"customer": "Acme Corp"} and found.entities == {}


def test_pack_pattern_cannot_stall_the_classifier() -> None:
    """A regex type's pattern and every `mentionPatterns` entry run on RE2: `(a+)+$` against 5,000 `a` and a
    `b` returns at once, where `re` would not return in this lifetime."""
    hostile = entity_type(
        "t.hostile", "regex", pattern=r"(?P<value>(a+)+$)", mentions=[r"(?P<value>(a+)+$)"], normalize="upper"
    )
    text = "a" * 5000 + "b"
    started = time.perf_counter()
    found = run(text, Slot("x", "t.hostile", required=True), hostile)
    assert time.perf_counter() - started < 2.0
    assert found.entities == {}


def test_a_pattern_that_will_not_compile_is_skipped_not_raised() -> None:
    broken = entity_type("t.broken", "regex", pattern=r"(?=lookahead)x", mentions=[r"(?P<value>(?!x)y)"])
    assert run("anything", Slot("x", "t.broken", required=True), broken).entities == {}


def test_a_very_long_input_is_bounded() -> None:
    text = "hanoi " * 700  # the longest a message can be is 4,000 characters
    started = time.perf_counter()
    found = run(text, Slot("location", "sample.location", many=True), location_type())
    assert time.perf_counter() - started < 2.0
    assert found.entities["location"].value == ["hanoi"]


def test_a_gazetteer_with_no_entries_says_so() -> None:
    import structlog

    empty = entity_type("t.city", "gazetteer", values={})
    with structlog.testing.capture_logs() as logs:
        found = run("weather in Hanoi", Slot("city", "t.city", required=True), empty)
    assert [e["event"] for e in logs] == ["entity.no_values"]
    assert found.entities == {}
