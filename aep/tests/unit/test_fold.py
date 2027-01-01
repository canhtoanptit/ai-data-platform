"""`fold` (05 §3.1) and the folded text that remembers where it came from (WP-2.3)."""

import pytest

from aep.intent.text import Folded, fold

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Zürich", "zurich"),
        ("Café", "cafe"),
        ("HANOI", "hanoi"),
        ("Da   Nang", "da nang"),
        ("  Ha Noi\t", "ha noi"),
        ("ＨＡＮＯＩ", "hanoi"),  # noqa: RUF001  # full-width letters
        ("ｈａｎｏｉ　ｗｅａｔｈｅｒ", "hanoi weather"),  # noqa: RUF001  # full-width, ideographic space
        ("ﬁle", "file"),  # a ligature
        ("Crème brûlée", "creme brulee"),
        ("Q²", "q2"),
    ],
)
def test_folds_equal(a: str, b: str) -> None:
    assert fold(a) == fold(b) == b


def test_the_classifier_and_the_validator_use_one_fold() -> None:
    from aep.common.text import fold as common_fold

    assert fold is common_fold


class TestFoldedSpans:
    def test_a_span_maps_back_to_the_original_spelling(self) -> None:
        text = Folded.of("What is the weather in  Zürich today?")
        start = text.folded.index("zurich")
        assert text.original_span(start, start + len("zurich")) == "Zürich"

    def test_case_and_spacing_come_back_as_written(self) -> None:
        text = Folded.of("Weather in   DA   NANG now")
        start = text.folded.index("da nang")
        assert text.original_span(start, start + len("da nang")) == "DA   NANG"

    def test_an_expanding_character_maps_to_its_source(self) -> None:
        text = Folded.of("the ﬁnal report")
        start = text.folded.index("final")
        assert text.original_span(start, start + len("final")) == "ﬁnal"

    def test_leading_space_is_not_in_the_span(self) -> None:
        text = Folded.of("   hello world")
        assert text.original_span(0, 5) == "hello"

    def test_the_whole_text_round_trips(self) -> None:
        original = "  Café  au   LAIT?  "
        text = Folded.of(original)
        assert text.original_span(0, len(text.folded)) == "Café  au   LAIT?"

    def test_an_empty_span_is_empty(self) -> None:
        assert Folded.of("abc").original_span(2, 2) == ""
