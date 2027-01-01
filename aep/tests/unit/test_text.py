"""`normalise_input`: what every request's text goes through at ingress (05 \u00a72.2 step 3)."""

import pytest

from aep.common.errors import PlatformError
from aep.common.text import MAX_INPUT_CHARACTERS, fold, normalise_input

pytestmark = pytest.mark.unit


def test_nfkc() -> None:
    # A ligature, a full-width letter and a superscript become their plain forms.
    assert normalise_input("\ufb01le \uff21 x\u00b2") == "file A x2"


def test_strips_zero_width_and_bidi() -> None:
    zero_width = "he\u200bl\u200cl\u200do\u2060"  # space, non-joiner, joiner, word joiner
    bidi = "\u202ewor\u202cld\u2066!\u2069\u200f"  # override, pop, isolate, pop, right-to-left mark
    assert normalise_input(zero_width + " " + bidi + "\ufeff\x00\x07") == "hello world!"


def test_collapses_whitespace() -> None:
    assert normalise_input("  what\tis \n\n the\u00a0weather\u2028 today  ") == "what is the weather today"


def test_empty_after_normalisation_rejected() -> None:
    for empty in ("", "   ", "\u200b\u200c\ufeff", "\t\n\x00 \u202e"):
        with pytest.raises(PlatformError) as refused:
            normalise_input(empty)
        assert refused.value.code == "request.invalid"


def test_length_is_measured_after_cleaning() -> None:
    assert len(normalise_input("a" * MAX_INPUT_CHARACTERS)) == MAX_INPUT_CHARACTERS
    # Zero-width characters do not count: the cleaned text is what is stored.
    assert normalise_input("a" * MAX_INPUT_CHARACTERS + "\u200b" * 50) == "a" * MAX_INPUT_CHARACTERS
    with pytest.raises(PlatformError) as refused:
        normalise_input("a" * (MAX_INPUT_CHARACTERS + 1))
    assert refused.value.code == "request.invalid"
    # NFKC can lengthen text: a ligature of two letters is counted as two.
    with pytest.raises(PlatformError):
        normalise_input("\ufb01" * (MAX_INPUT_CHARACTERS // 2 + 1))


def test_fold_is_unchanged() -> None:
    assert fold("  Caf\u00e9   AU lait ") == "cafe au lait"
