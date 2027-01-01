"""Text normalisation shared by the registry's coverage rules and the intent classifier (05 §3.1), and the
cleaning every request's text gets at ingress (05 §2.2 step 3)."""

import re
import unicodedata
from typing import Final

from aep.common.errors import PlatformError

_SPACES = re.compile(r"\s+")

MAX_INPUT_CHARACTERS: Final = 4000
# What is removed: control characters (Cc, including NUL), format characters (Cf: zero-width space, joiners,
# the bidirectional controls, the byte-order mark, the soft hyphen) and lone surrogates (Cs). Unicode
# whitespace is not removed but becomes a space first, so a tab or a line break still separates two words.
_REMOVED_CATEGORIES: Final = frozenset({"Cc", "Cf", "Cs"})


def fold(s: str) -> str:
    """NFKC, lower-case, NFD, combining marks dropped, whitespace collapsed.

    One implementation, so the validator's "same example after folding" and the classifier's exact
    match can never disagree about what equal means.
    """
    text = unicodedata.normalize("NFD", unicodedata.normalize("NFKC", s).lower())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return _SPACES.sub(" ", text).strip()


def one_line(text: str, limit: int) -> str:
    """`text` folded to one line — every line break and run of whitespace (`str.split`: every Unicode
    whitespace, line and paragraph separators included) becomes one space — and cut at `limit` characters.

    The one rule for a string a tool wrote that is copied into an interpretation (02 §5.2): a whole answer's
    interpretation cuts each copied string at 500 characters, a plan's numbered line at 200. Either way a
    tool's text is shown as the one line it is meant to be and cannot add lines to a list of them.
    """
    return " ".join(text.split())[:limit].rstrip()


def clean_text(text: str) -> str:
    """The cleaning of 05 §2.2 step 3, without its errors: Unicode NFKC, control, zero-width and
    bidirectional characters removed, whitespace collapsed to one line, trimmed. What `normalise_input` does
    to a request's text, and what a text the classifier model wrote for the request — a part of a compound
    request, the stand-alone wording — goes through before anything reads it (05 §3.4). It may be empty."""
    spaced = _SPACES.sub(" ", unicodedata.normalize("NFKC", text))
    kept = "".join(ch for ch in spaced if unicodedata.category(ch) not in _REMOVED_CATEGORIES)
    return _SPACES.sub(" ", kept).strip()


def normalise_input(text: str) -> str:
    """The text of a request as everything downstream sees it: Unicode NFKC, control, zero-width and
    bidirectional characters removed, whitespace collapsed, trimmed (05 §2.2 step 3).

    Empty after cleaning, or longer than 4000 characters, is `request.invalid`. The length is measured on
    the cleaned text, which NFKC can make longer than what was sent (a ligature becomes two letters).
    """
    cleaned = clean_text(text)
    if not cleaned:
        raise PlatformError("request.invalid", "The message is empty.")
    if len(cleaned) > MAX_INPUT_CHARACTERS:
        raise PlatformError(
            "request.invalid", f"The message is longer than {MAX_INPUT_CHARACTERS} characters."
        )
    return cleaned
