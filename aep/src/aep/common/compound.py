"""The compound hint (05 §3.5): a cheap, model-free sign that a message may hold two requests."""

import re

# Folded text only: callers pass `fold(message)`. `;`, `. ` and `? ` end a sentence; the words join two.
JOINERS: tuple[str, ...] = (" and ", " also ", " then ", " plus ", " as well as ", " & ", ";", ". ", "? ")
COMPOUND_MIN_SIDE_TOKENS = 3

_WORD = re.compile(r"\w+")


def compound_hint(folded_text: str) -> bool:
    """True for two or more `?`, or a joiner with at least three word tokens on each side.

    A heuristic with a known gap (a second request of one or two words goes unnoticed); it only
    postpones a fast path, and the model decides whether there really are parts.
    """
    if folded_text.count("?") >= 2:
        return True
    for joiner in JOINERS:
        start = 0
        while (at := folded_text.find(joiner, start)) != -1:
            left = _WORD.findall(folded_text[:at])
            right = _WORD.findall(folded_text[at + len(joiner) :])
            if len(left) >= COMPOUND_MIN_SIDE_TOKENS and len(right) >= COMPOUND_MIN_SIDE_TOKENS:
                return True
            start = at + 1
    return False
