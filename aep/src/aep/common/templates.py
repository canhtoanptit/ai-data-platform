"""How a value a template interpolates is treated (05 §13, "Whatever wrote the text, it passes the same
stage").

`markdown_value(value)` is the `markdown` kind's treatment: the value is cleaned (05 §2.2 step 3 — control,
zero-width and bidirectional characters removed), its line breaks become spaces, and every character that
can open a Markdown construct anywhere in a line — `` \\ ` * _ [ ] < > | `` — is backslash-escaped, as is a
leading `#`, `>`, `-`, `+` or digit-and-dot. A value cannot become a link, an image, emphasis, a heading, a
list or a table row.

What uses it today: a compound request's answer quotes each part's wording — a model's — in its heading and
in the deferred sentences (05 §13, WP-4.5), so a part cannot close its own heading and write another's.
WP-6.8 builds `template_environment(kind)` in this module and installs this function as the `markdown`
environment's `finalize`, so that every response template interpolates its values through it too.
"""

import re
from typing import Final

from aep.common.text import clean_text

__all__ = ["markdown_value"]

# Anywhere in a line: what opens code, emphasis, a link or an image, raw HTML, or a table cell.
_INLINE: Final = re.compile(r"([\\`*_\[\]<>|])")
# At the start of a line: a heading, a quote, a list item or a numbered one.
_LEADING: Final = re.compile(r"^(#|>|-|\+|\d+\.)")


def markdown_value(value: str) -> str:
    """`value` as one line that renders as the text it is, never as Markdown (see the module)."""
    cleaned = clean_text(value)  # one line: every run of whitespace, line breaks included, is one space
    escaped = _INLINE.sub(r"\\\1", cleaned)
    match = _LEADING.match(escaped)
    if match is None:
        return escaped
    lead = match.group(1)
    if lead[0].isdigit():
        return f"{lead[:-1]}\\.{escaped[len(lead) :]}"
    return f"\\{escaped}"
