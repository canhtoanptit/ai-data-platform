"""`aep.planning.grounding` (WP-4.1): check 15 of 02 §9.3 as a pure function: what the request holds, the
number tokens of the user's words, and the five rules over every leaf of every literal argument."""

import copy
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from aep.common.plan import PlanGrounding, PlanTask
from aep.common.types import JsonValue
from aep.planning.grounding import (
    bound_inputs,
    bound_literals,
    flatten_values,
    free_text_inputs,
    ground,
    number_tokens,
    ungrounded_arguments,
)

pytestmark = pytest.mark.unit


@dataclass
class Cap:
    """A `GroundingFacts`: what the check reads of a capability."""

    input_schema: dict[str, Any] | None
    input_defaults: dict[str, JsonValue] = field(default_factory=dict)
    declared_free_text_inputs: list[str] = field(default_factory=list)
    execution_type: str = "tool"
    # 08 §4.2 `planning.boundInputs` (WP-4.3, after the review): a `GroundingFacts` carries them too.
    declared_bound_inputs: list[str] = field(default_factory=list)


SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "period": {"type": "string"},
        "periods": {"type": "array", "items": {"type": "string"}},
        "range": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"start": {"type": "string"}, "end": {"type": "string"}},
        },
        "mode": {"type": "string", "enum": ["fast", "slow"]},
        "limit": {"type": "integer", "default": 10},
        "count": {"type": "number"},
        "note": {"type": "string", "maxLength": 500},
        "verbose": {"type": "boolean"},
        "filters": {"type": "object", "additionalProperties": {"type": "string"}},
        "labels": {"type": "object", "propertyNames": {"enum": ["team", "region"]}},
    },
}
CAP = Cap(SCHEMA, input_defaults={"page": 1, "lang": "$ctx.locale"}, declared_free_text_inputs=["note"])


def grounding(entities: dict[str, JsonValue] | None = None, text: str = "") -> PlanGrounding:
    return PlanGrounding(offered=frozenset(), user_text=text, entities=entities or {})


def task(**values: JsonValue) -> PlanTask:
    return PlanTask(task_id="t", capability_id="x.y.z", input=dict(values))


def test_flatten_scalar_list_and_object_values() -> None:
    values = flatten_values(
        {
            "city": "Hà Nội",
            "periods": ["2026-Q2", "2026-Q3"],
            "range": {"start": "2026-04-01", "end": "2026-06-30"},
            "ranges": [{"start": "2026-01-01", "end": "2026-03-31"}],
            "amount": 12.50,
            "count": 3,
            "flag": True,
            "nothing": None,
            "deep": {"inner": {"too": "deep"}},
        }
    )
    assert values.strings == {
        "ha noi",
        "2026-q2",
        "2026-q3",
        "2026-04-01",
        "2026-06-30",
        "2026-01-01",
        "2026-03-31",
    }
    assert values.numbers == {Decimal("12.5"), Decimal(3)}  # a boolean is not a number
    assert "deep" not in values.strings and "too" not in values.strings


def D(*values: str | int) -> set[Decimal]:
    return {Decimal(v) for v in values}


def test_number_tokens_ignore_digits_inside_words() -> None:
    assert number_tokens("compare Q2 and Q3 on v1.2") == set()
    assert number_tokens("due on the 5th, at 1.5x the rate") == set()
    assert number_tokens("1e6 rows, 10k users, x_9, 9x") == set()
    assert number_tokens("\uff11\uff12 or \u0663") == set()  # fullwidth and Arabic-Indic digits are not ASCII
    assert number_tokens("top 5 of (7)") == D(5, 7)
    assert number_tokens("") == set()
    many = " ".join(str(n) for n in range(500))
    assert len(number_tokens(many)) == 500  # no cap on how many numbers the user wrote


def test_a_number_at_the_end_of_a_sentence() -> None:
    assert number_tokens("orders over 500.") == D(500)
    assert number_tokens("the cost is 12.50.") == D("12.5")
    assert number_tokens("pi is 3.14. Next") == D("3.14")
    assert number_tokens("5, 6 and 7.") == D(5, 6, 7)


def test_grouped_thousands() -> None:
    assert number_tokens("orders above 1,000.") == D(1000, 1, 0)
    assert number_tokens("1,234.56 in total") == D("1234.56", 1, "234.56")
    assert number_tokens("12,345,678") == D(12345678, 12, 345, 678)
    assert number_tokens("1,2345") == D(1, 2345)  # a later group of four digits: a list, not a grouped number


def test_a_list_written_with_commas() -> None:
    assert number_tokens("rows 5,10") == D(5, 10)
    assert number_tokens("100,200,300") == D(100, 200, 300, 100200300)
    assert number_tokens("1.5,2.5") == D("1.5", "2.5")


def test_a_negative_number() -> None:
    assert number_tokens("below -5 degrees") == D(5, -5)
    assert number_tokens("\u22127 and (-3) and [-2.5]") == D(7, -7, 3, -3, "2.5", "-2.5")
    assert number_tokens("-1,000 net") == D(-1000, 1000, 1, 0)
    assert number_tokens("-5,10") == D(5, 10)  # the negative of the whole reading only, and there is none
    assert number_tokens("x,-5 and a-5") == D(5)  # the sign must follow whitespace, a bracket or the start


def test_a_range_and_a_code_with_a_hyphen() -> None:
    assert number_tokens("rows 5-10") == D(5, 10)
    assert number_tokens("SKU-1042") == D(1042)
    assert number_tokens("accounts 30-60 days past due") == D(30, 60)


def test_a_date() -> None:
    assert number_tokens("2025-12-01") == D(2025, 12, 1)
    assert number_tokens("on 01.02.2026") == set()  # two dots: not a number


def test_a_version_and_an_address() -> None:
    assert number_tokens("version 1.2.3 and 10.0.0.1") == set()
    assert number_tokens("v2 of 4.") == D(4)
    assert number_tokens("$500 or 100%") == D(500, 100)


def test_nested_argument_leaves_are_each_checked() -> None:
    g = grounding({"periods": ["2026-Q2", "2026-Q3"], "team": "early"})
    assert ungrounded_arguments(task(periods=["2026-Q2", "2026-Q3"]), CAP, g) == []
    assert ungrounded_arguments(task(periods=["2026-Q2", "2025-Q1"]), CAP, g) == ["periods"]
    assert ungrounded_arguments(task(range={"start": "2026-Q2", "end": "invented"}), CAP, g) == ["range"]
    # A free-form map: its values are leaves, and a key it does not declare is a value too.
    assert ungrounded_arguments(task(filters={"early": "2026-Q3"}), CAP, g) == []
    assert ungrounded_arguments(task(filters={"invented_key": "early"}), CAP, g) == ["filters"]
    assert (
        ungrounded_arguments(task(labels={"team": "early"}), CAP, g) == []
    )  # `propertyNames` is a closed list
    # One name per argument, in the order the task writes them.
    assert ungrounded_arguments(task(period="nope", mode="fast", count=99), CAP, g) == ["period", "count"]


def test_the_five_rules() -> None:
    g = grounding({"city": "Hanoi", "n": 5}, text="the top 3 for Hanoi")
    # Free text: a declared input, a string of at most 500 characters.
    assert ungrounded_arguments(task(note="anything the user asked"), CAP, g) == []
    assert ungrounded_arguments(task(note="x" * 501), CAP, g) == ["note"]
    # Closed list; booleans and null.
    assert ungrounded_arguments(task(mode="slow", verbose=False), CAP, g) == []
    # From the request: strings the same after folding and as long (round 4), numbers by value.
    assert ungrounded_arguments(task(period="HANOI"), CAP, g) == []
    assert ungrounded_arguments(task(period="  HANOI "), CAP, g) == ["period"]  # longer than the entity
    assert ungrounded_arguments(task(count=5.0), CAP, g) == []
    # Default: the schema's, or a literal `inputDefaults` entry — never a `$ctx.` one.
    assert ungrounded_arguments(task(limit=10), CAP, g) == []
    assert ungrounded_arguments(task(limit=11), CAP, g) == ["limit"]
    open_cap = Cap(
        {"type": "object", "properties": {"page": {"type": "integer"}, "lang": {"type": "string"}}},
        input_defaults={"page": 1, "lang": "$ctx.locale"},
    )
    assert ungrounded_arguments(task(page=1), open_cap, g) == []
    assert ungrounded_arguments(task(lang="$ctx.locale"), open_cap, g) == ["lang"]
    assert ungrounded_arguments(task(lang="en"), open_cap, g) == ["lang"]
    # A number in the user's words.
    assert ungrounded_arguments(task(count=3), CAP, g) == []
    assert ungrounded_arguments(task(count=4), CAP, g) == ["count"]


def test_types_never_cross() -> None:
    g = grounding({"n": 5, "s": "5", "flag": True}, text="")
    assert ungrounded_arguments(task(period="5"), CAP, g) == []
    assert ungrounded_arguments(task(count=5), CAP, g) == []
    # The string "5" is not the number 5, nor the boolean true the number 1.
    assert ungrounded_arguments(task(count=1), CAP, grounding({"flag": True})) == ["count"]
    assert ungrounded_arguments(task(period="True"), CAP, grounding({"flag": True})) == ["period"]


def test_free_text_inputs_add_question_for_a_retrieval() -> None:
    assert free_text_inputs(Cap(None, declared_free_text_inputs=["note"])) == ["note"]
    assert free_text_inputs(Cap(None, execution_type="retrieval")) == ["question"]
    assert free_text_inputs(
        Cap(None, declared_free_text_inputs=["question"], execution_type="retrieval")
    ) == ["question"]


def test_names_an_open_schema_does_not_declare_come_from_the_request() -> None:
    g = grounding({"x": "hanoi"})
    for schema in (None, {"type": "object", "additionalProperties": True}):
        open_cap = Cap(schema)
        assert ungrounded_arguments(task(hanoi="Hanoi"), open_cap, g) == []
        assert ungrounded_arguments(task(hanoi={"hanoi": True}), open_cap, g) == []
        # An argument name, or a key, the planner chose is a value like any other.
        assert ungrounded_arguments(task(a="Hanoi"), open_cap, g) == ["a"]
        assert ungrounded_arguments(task(hanoi={"other": "hanoi"}), open_cap, g) == ["hanoi"]


def test_bound_arguments_are_not_examined() -> None:
    bound = PlanTask.model_validate(
        {"task_id": "t", "capability_id": "x.y.z", "input_bindings": {"period": {"task_id": "a"}}}
    )
    assert ungrounded_arguments(bound, CAP, grounding()) == []


def test_a_bound_input_is_never_grounded_and_reported_apart() -> None:
    """A literal for a bound input (08 §4.2) is refused whatever its value — `bound_literals` names it, and
    `ungrounded_arguments` does not examine it, so check 15 reports it once, as `bound_input`."""
    cap = Cap(SCHEMA, declared_bound_inputs=["period", "period", "range"])
    assert bound_inputs(cap) == ["period", "range"]  # declared order, once each
    g = grounding({"periods": ["2026-Q2"]})
    written = task(period="2026-Q2", count=7, range={"start": "2026-Q2"})
    assert bound_literals(written, cap) == ["period", "range"]  # grounded or not
    assert ungrounded_arguments(written, cap, g) == ["count"]
    through_a_binding = PlanTask.model_validate(
        {"task_id": "t", "capability_id": "x.y.z", "input_bindings": {"period": {"task_id": "a"}}}
    )
    assert bound_literals(through_a_binding, cap) == []
    assert bound_inputs(CAP) == [] and bound_literals(written, CAP) == []


def test_function_is_pure() -> None:
    g = grounding({"periods": ["2026-Q2"]}, text="top 3")
    t = task(periods=["2026-Q2"], filters={"k": "v"}, count=3)
    cap = Cap(copy.deepcopy(SCHEMA), input_defaults={"page": 1})
    before = (t.model_dump(), copy.deepcopy(cap), g.model_dump())
    first = ungrounded_arguments(t, cap, g)
    second = ungrounded_arguments(t, cap, ground(g))
    assert first == second == ["filters"]
    assert (t.model_dump(), cap, g.model_dump()) == before


_leaf = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(),
    st.floats(allow_nan=False, allow_infinity=False),
    st.text(max_size=8),
)
_json = st.recursive(
    _leaf,
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=4), inner, max_size=3),
    max_leaves=12,
)


@given(
    st.dictionaries(st.text(max_size=6), _json, max_size=4),
    st.dictionaries(st.text(max_size=4), _json, max_size=3),
    st.text(max_size=40),
)
def test_any_input_is_answered_with_a_subset_of_its_arguments(
    values: dict[str, JsonValue], entities: dict[str, JsonValue], text: str
) -> None:
    plan_task = PlanTask(task_id="t", capability_id="x.y.z", input=values)
    found = ungrounded_arguments(plan_task, CAP, grounding(entities, text))
    assert set(found) <= set(values) and len(found) == len(set(found))


# ================================================================== round 4: as long after folding (B4)


def test_a_string_is_grounded_only_by_one_as_long_after_folding() -> None:
    g = grounding({"city": "Hanoi", "name": "Acme Corp", "cafe": "Caf\u00e9"})
    same = [
        "hanoi",  # case
        "HANOI",
        "Acme\tCorp",  # a tab in place of a space
        "Cafe\u0301",  # decomposed: its NFC form is the composed one
        "Caf\u00e9",
    ]
    for value in same:
        assert ungrounded_arguments(task(period=value), CAP, g) == [], repr(value)
    longer = [
        "Acme Corp" + "\u0301\u0302\u0303\u0304" * 2500,  # ten thousand combining marks fold away
        "Acme" + " \t\n\u3000" * 12_500 + "Corp",  # fifty thousand characters of whitespace collapse to one
        "Ha\u200bnoi",  # a zero-width character inserted
        "Acme  Corp",
        " Hanoi ",
    ]
    for value in longer:
        assert ungrounded_arguments(task(period=value), CAP, g) == ["period"], repr(value[:20])


def test_one_rule_for_every_string_check_15_compares() -> None:
    """The same rule grounds a key and an argument name by the request's strings, a schema `default` and a
    literal `inputDefaults` entry (`spelling`)."""
    g = grounding({"k": "team"})
    keys = grounding({"k": "team", "v": "x"})
    assert ungrounded_arguments(task(filters={"TEAM": "x"}), CAP, keys) == []
    assert ungrounded_arguments(task(filters={"te\u200bam": "x"}), CAP, keys) == ["filters"]
    open_cap = Cap({"type": "object", "additionalProperties": True, "properties": {}})
    assert ungrounded_arguments(task(Team=1), open_cap, grounding({"k": "team", "n": 1})) == []
    assert ungrounded_arguments(task(**{"Team  ": 1}), open_cap, grounding({"k": "team", "n": 1})) == [
        "Team  "
    ]
    defaults = Cap(
        {
            "type": "object",
            "properties": {"a": {"type": "string", "default": "Acme Corp"}, "b": {"type": "string"}},
        },
        input_defaults={"b": "Hanoi City"},
    )
    assert ungrounded_arguments(task(a="ACME CORP", b="hanoi city"), defaults, g) == []
    assert ungrounded_arguments(task(a="Acme   Corp", b="Hanoi  City"), defaults, g) == ["a", "b"]


# ============================================================= round 4: digits that stand as a run (B10)


@pytest.mark.parametrize(
    ("value", "words", "grounded"),
    [
        ("1042", "invoice 1042 is late", True),
        ("1042", "invoice #1042", True),
        ("00123", "ticket 00123", True),
        ("123", "ticket 00123", False),  # `00123` needs `00123`, and is needed by it
        ("00123", "ticket 123", False),
        ("1042", "paid 1,042 dollars", False),
        ("1042", "rate 10.42", False),
        ("12", "on 2026-12-01", True),  # a hyphen is a boundary, as for numbers
        ("1042", "SKU1042", False),  # inside a word
        ("1" * 32, "ref " + "1" * 32, True),
        ("1" * 33, "ref " + "1" * 33, False),  # 1 to 32 digits
        ("\uff11\uff10", "ref \uff11\uff10", False),  # fullwidth digits are not ASCII
    ],
)
def test_a_digit_string_is_grounded_by_the_same_digits_standing_alone(
    value: str, words: str, grounded: bool
) -> None:
    result = ungrounded_arguments(task(period=value), CAP, grounding(text=words))
    assert result == ([] if grounded else ["period"])
