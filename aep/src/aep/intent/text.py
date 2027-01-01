"""Text for matching (05 §3.1): `fold`, and a folded text that remembers where each character came from.

`fold` is re-exported from `aep.common.text`, the one implementation. `Folded` adds what extraction needs and
`fold` alone cannot give: matching runs on the folded text, but a value's `raw` is the span the person wrote,
so a span of the folded text has to be mapped back.
"""

import unicodedata
from dataclasses import dataclass

from aep.common.text import fold

__all__ = ["Folded", "fold"]


@dataclass(frozen=True)
class Folded:
    original: str
    folded: str
    # For each character of `folded`, the half-open range of `original` it came from. None when the folded
    # text could not be reproduced piece by piece (then a span is returned as folded text, never wrong).
    _spans: tuple[tuple[int, int], ...] | None

    @classmethod
    def of(cls, original: str) -> "Folded":
        folded = fold(original)
        return cls(original, folded, _map(original, folded))

    def original_span(self, start: int, end: int) -> str:
        """The text of `original` behind `folded[start:end]`."""
        if self._spans is None or start >= end:
            return self.folded[start:end]
        first = self._spans[start][0]
        last = self._spans[end - 1][1]
        return self.original[first:last].strip()


def _clusters(text: str) -> list[tuple[int, int]]:
    """A character with the combining marks that follow it: the unit `fold` treats alike wherever it
    stands."""
    out: list[tuple[int, int]] = []
    start = 0
    for i, ch in enumerate(text):
        if i > start and not unicodedata.combining(ch):
            out.append((start, i))
            start = i
    if text:
        out.append((start, len(text)))
    return out


def _map(original: str, folded: str) -> tuple[tuple[int, int], ...] | None:
    built: list[str] = []
    spans: list[tuple[int, int]] = []
    for start, end in _clusters(original):
        piece = unicodedata.normalize("NFKC", original[start:end])
        if piece.strip() == "" and piece != "":
            # Whitespace of any kind: one space, and not at the start or twice in a row.
            if built and built[-1] != " ":
                built.append(" ")
                spans.append((start, end))
            elif spans and built[-1] == " ":
                spans[-1] = (spans[-1][0], end)
            continue
        for ch in fold(original[start:end]):
            built.append(ch)
            spans.append((start, end))
    while built and built[-1] == " ":
        built.pop()
        spans.pop()
    if "".join(built) != folded or len(spans) != len(folded):
        return None
    return tuple(spans)
