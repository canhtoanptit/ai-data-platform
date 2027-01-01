"""Pack-supplied patterns run in a linear-time engine (RE2): what it accepts and refuses, and no stall."""

import time
from pathlib import Path

import pytest

from aep.common.patterns import MAX_PATTERN_LENGTH, PatternError, compile_pattern, min_width
from tests.support.packs import pack_builder
from tests.unit.rules_support import MIN_INTENT, edit

pytestmark = pytest.mark.unit


def test_named_groups_and_spans() -> None:
    p = compile_pattern(r"\b(?:in|at)\s+(?P<value>[a-z ]{2,20}?)(?:\s+today|$)")
    m = p.search("weather in da nang today")
    assert m is not None
    assert m.group("value") == "da nang" and m.groupdict() == {"value": "da nang"}
    assert m.span() == (8, 24) and m.group() == "in da nang today"
    assert p.group_names == frozenset({"value"})
    assert p.search("nothing here") is None


def test_unicode_text_and_character_offsets() -> None:
    m = compile_pattern(r"(?P<value>é\w+)").search("xx éclair yy")
    assert m is not None and m.group("value") == "éclair" and m.span() == (3, 9)
    assert compile_pattern(r"\p{Greek}+").search("abc αβγ") is not None


def test_fullmatch() -> None:
    p = compile_pattern(r"PO-\d{6}")
    assert p.fullmatch("PO-104522") is not None and p.fullmatch("PO-1045221") is None


@pytest.mark.parametrize(
    ("source", "what"),
    [
        ("(?<=a)b", "(?<="),  # lookbehind
        ("(?<!a)b", "(?<"),
        ("a(?=b)", "(?="),  # lookahead
        ("a(?!b)", "(?!"),
        (r"(a)\1", "\\1"),  # backreference
        ("a++", "++"),  # possessive quantifier
        ("a*+", "*+"),
        ("(?>a)", "(?>"),  # atomic group
        ("(unclosed", "missing"),
    ],
)
def test_unsupported_constructs_are_refused_naming_what_was_found(source: str, what: str) -> None:
    with pytest.raises(PatternError) as exc:
        compile_pattern(source)
    message = str(exc.value)
    assert what in message and "\n" not in message and message.startswith("not valid RE2 syntax")


def test_a_pattern_over_the_length_bound_is_refused() -> None:
    compile_pattern("a" * MAX_PATTERN_LENGTH)
    with pytest.raises(PatternError, match="longer than 500"):
        compile_pattern("a" * (MAX_PATTERN_LENGTH + 1))


@pytest.mark.parametrize("source", ["(a+)+$", "(a|aa)+$", "(a*)*$", "(.*a){20}$"])
def test_catastrophic_pattern_is_linear(source: str) -> None:
    text = "a" * 5000 + "b"
    pattern = compile_pattern(source)
    started = time.perf_counter()
    pattern.search(text)  # whether it matches is not the point: that it returns is
    assert time.perf_counter() - started < 1.0  # a backtracking engine would not finish in a lifetime


def test_min_width_reads_the_parse_tree_of_an_accepted_pattern() -> None:
    assert min_width(r"PO-\d{6}") == 9
    assert min_width(r"(?:PO-\d{6})?") == 0
    assert min_width(r"\pL+") is None  # RE2-only syntax the width reader does not know: a caller refuses it


def test_pack_patterns_do_not_use_the_backtracking_engine(tmp_path: Path) -> None:
    # By behaviour: `re` accepts a lookbehind, so a pack with one is refused only if the engine is RE2.
    import re

    re.compile("(?<=in )hanoi")
    b = pack_builder(tmp_path, "valid_minimal")
    edit(MIN_INTENT, **{"spec.patterns.0": "(?<=in )hanoi"})(b)
    report = b.validate()
    assert not report.valid and any(i.rule == "SF11" and "RE2" in i.message for i in report.errors)
    e = pack_builder(tmp_path / "f", "valid_minimal")
    edit("entities/location.yaml", **{"spec.mentionPatterns.0": "(?<=in )(?P<value>\\w+)"})(e)
    assert any(i.rule == "SF11" and "RE2" in i.message for i in e.validate().errors)


def test_a_catastrophic_pattern_in_a_pack_validates_and_cannot_stall_a_later_match(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    edit(MIN_INTENT, **{"spec.patterns.0": "(a+)+$"})(b)
    started = time.perf_counter()
    assert b.validate().valid
    compile_pattern("(a+)+$").search("a" * 5000 + "b")
    assert time.perf_counter() - started < 2.0
