"""Text normalisation shared by the registry's coverage rules and the intent classifier (05 §3.1)."""

import re
import unicodedata

_SPACES = re.compile(r"\s+")


def fold(s: str) -> str:
    """NFKC, lower-case, NFD, combining marks dropped, whitespace collapsed.

    One implementation, so the validator's "same example after folding" and the classifier's exact
    match can never disagree about what equal means.
    """
    text = unicodedata.normalize("NFD", unicodedata.normalize("NFKC", s).lower())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return _SPACES.sub(" ", text).strip()
