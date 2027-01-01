"""The rule classifier (05 §3.2): patterns and exact examples, no model."""

import time

import pytest

from aep.intent.rules import RuleClassifier
from aep.intent.text import fold
from tests.support.intents import expense_intent, intent, weather_intent

pytestmark = pytest.mark.unit


def match(rules: RuleClassifier, text: str) -> dict[str, float]:
    return {c.intent_id: c.confidence for c in rules.match(fold(text))}


def test_single_match_is_095() -> None:
    rules = RuleClassifier([weather_intent(), expense_intent()])
    assert match(rules, "What is the WEATHER like?") == {"weather.current_conditions": 0.95}


def test_two_matches_are_060_each() -> None:
    both = intent("travel.forecast", patterns=[r"\bforecast\b"])
    rules = RuleClassifier([weather_intent(), both])
    assert match(rules, "give me the forecast") == {
        "travel.forecast": 0.60,
        "weather.current_conditions": 0.60,
    }


def test_no_match_is_empty() -> None:
    assert RuleClassifier([weather_intent(), expense_intent()]).match(fold("tell me a joke")) == []


def test_exclude_pattern_vetoes() -> None:
    weather = weather_intent(exclude=[r"\baverage\b", r"\bhistor"])
    rules = RuleClassifier([weather])
    assert match(rules, "weather today") == {"weather.current_conditions": 0.95}
    assert match(rules, "what is the average weather in july") == {}


def test_weather_sentence() -> None:
    rules = RuleClassifier([weather_intent(), expense_intent()])
    assert match(rules, "What is the weather in Hanoi today?") == {"weather.current_conditions": 0.95}


def test_exact_example_matches_without_pattern() -> None:
    plain = intent("hr.leave", examples=["How many days of leave do I have?"])
    rules = RuleClassifier([plain])
    assert match(rules, "How many days of leave do I have?") == {"hr.leave": 0.95}
    assert match(rules, "How many days of leave do I have left?") == {}  # exact, not near


def test_exact_example_ignores_case_and_accents() -> None:
    plain = intent("hr.leave", examples=["Café opening hours?"])
    rules = RuleClassifier([plain])
    assert match(rules, "  CAFE   opening HOURS?") == {"hr.leave": 0.95}


def test_an_example_claimed_by_two_intents_counts_as_two_matches() -> None:
    a = intent("a.one", examples=["status please"])
    b = intent("b.two", examples=["Status, please".replace(",", "")])
    assert match(RuleClassifier([a, b]), "status please") == {"a.one": 0.60, "b.two": 0.60}


def test_an_intent_matched_by_pattern_and_example_is_one_match() -> None:
    both = intent("x.y", patterns=[r"\bstatus\b"], examples=["status"])
    assert match(RuleClassifier([both]), "status") == {"x.y": 0.95}


def test_intent_without_patterns_is_never_matched_by_pattern() -> None:
    plain = intent("hr.leave", examples=["How many days of leave do I have?"])
    rules = RuleClassifier([plain, weather_intent()])
    assert "hr.leave" not in match(rules, "leave days weather")


def test_pack_pattern_cannot_stall_the_classifier() -> None:
    """`(a+)+$` against 5,000 `a` and a `b` returns at once: patterns run on RE2, not `re`."""
    hostile = intent("x.hostile", patterns=[r"(a+)+$"], exclude=[r"(a|aa)+$"])
    rules = RuleClassifier([hostile])
    text = "a" * 5000 + "b"
    started = time.perf_counter()
    assert rules.match(fold(text)) == []
    assert time.perf_counter() - started < 2.0


def test_a_pattern_that_will_not_compile_is_skipped() -> None:
    broken = intent("x.broken", patterns=[r"(?=look)ahead", r"\bok\b"])
    assert match(RuleClassifier([broken]), "all ok") == {"x.broken": 0.95}  # the good one still works
