import pytest

from aep.common.compound import COMPOUND_MIN_SIDE_TOKENS, JOINERS, compound_hint
from aep.common.text import fold

pytestmark = pytest.mark.unit

CASES = [
    ("weather in hanoi and da nang", False),  # two tokens after the joiner
    ("compare sales for q2 and q3", False),
    ("what is the weather in hanoi and what is the expense deadline", True),
    ("which team has the highest cure rate, and what counts as a cure?", True),
    ("what is the weather in hanoi? what is the weather in da nang?", True),
    ("open cases over 90 days and by team", False),  # two tokens after
    (
        "open cases over 90 days and sort by balance",
        True,
    ),  # a look-alike the model will return as one request
    ("show me the revenue for q2. then compare it with q3", True),
    ("show revenue for last quarter; show revenue for this quarter", True),
    ("show revenue for q2 & show cost for q2", True),
    ("show revenue for q2 also show cost for q2", True),
    ("show revenue for q2 plus show cost for q2", True),
    ("show the revenue as well as show the cost", True),
    ("revenue and cost", False),
    ("one two and three four five", False),  # two tokens on the left
    ("one two three and four", False),
    ("a b c and d e f", True),  # exactly three on each side
    ("what is the weather?", False),  # one question
    ("weather", False),
    ("", False),
    ("ok. fine", False),
    ("show the revenue then show the cost for the year", True),
]


@pytest.mark.parametrize(("text", "expected"), CASES)
def test_compound_hint(text: str, expected: bool) -> None:
    assert compound_hint(fold(text)) is expected


def test_the_thresholds_are_the_ones_of_05_3_5() -> None:
    assert COMPOUND_MIN_SIDE_TOKENS == 3
    assert " and " in JOINERS and ";" in JOINERS


def test_hint_is_pure() -> None:
    text = "what is the weather in hanoi and what is the expense deadline"
    assert [compound_hint(text) for _ in range(3)] == [True, True, True]
