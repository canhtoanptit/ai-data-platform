"""`markdown_value` (05 §13): a value a template interpolates renders as the text it is, never as Markdown."""

import pytest

from aep.common.templates import markdown_value

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("value", "escaped"),
    [
        ("echo hello", "echo hello"),
        ("slow 0.3", "slow 0.3"),  # a digit and a dot inside a line open nothing
        ("a **bold** _word_", "a \\*\\*bold\\*\\* \\_word\\_"),
        ("[link](https://x.example) ![img](y)", "\\[link\\](https://x.example) !\\[img\\](y)"),
        ("`code` <b>raw</b> a | b", "\\`code\\` \\<b\\>raw\\</b\\> a \\| b"),
        ("back\\slash", "back\\\\slash"),
        ("# heading", "\\# heading"),
        ("> quote", "\\> quote"),
        ("- item", "\\- item"),
        ("+ item", "\\+ item"),
        ("12. item", "12\\. item"),
        ("line one\n\n# line two", "line one # line two"),  # one line: a "#" inside it opens nothing
        ("a\x00b\u202ec\u200bd", "abcd"),  # cleaned as a request's text is
    ],
)
def test_a_value_is_one_line_escaped_for_markdown(value: str, escaped: str) -> None:
    assert markdown_value(value) == escaped
