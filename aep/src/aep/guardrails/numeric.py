"""Numeric grounding (05 §8 "Evidence", §13): every figure in a model's answer must be one the results it
rests on hold — a difference, a share or a total the model worked out itself has no evidence and is flagged.

`ungrounded_numbers(text, evidence)` returns the number tokens of `text` that no result in `evidence` holds,
as they are written, once each, in order. It is a rule, not a detector: deterministic and always the same
answer. What it checks:

- **How the text is read.** After Unicode NFKC, and with every format character (`Cf`: zero-width spaces and
  joiners, the word joiner, the soft hyphen) and combining mark (`Mn`) removed — so a figure cannot hide
  behind an invisible character, a superscript or full-width digits. The evidence's strings are read the same
  way. NFKC turns the no-break, narrow no-break and thin spaces into spaces, so a space is a group separator
  like `,`.
- **A number token** is a run of digits, with `,` or a space between groups of three, an optional decimal
  part after `.`, and an optional `%`. It is read as written and unsigned: prose says "a fall of 160,000"
  where the result holds `-160000`. A token may touch letters (`SKU-1042`): a figure is still a figure.
- **A scale** after a number — a letter suffix attached to it (`k`, `K`, `M`, `B`, `bn`) or a word after an
  optional space or hyphen (thousand, million, billion, trillion) — is part of the token.
- **Exempt**: an integer from 0 to 10 written without a decimal part, `%` or scale, and a year — four digits
  from 1900 to 2100, with no separator, decimal part, `%` or scale. Counting words and dates of that kind are
  not figures a result could be misquoted by. "9 million" and "2050 thousand" are figures.
- **Grounded**: a token is grounded when some number in the evidence, in absolute value and rounded to the
  token's own precision (its digits after the point) — half up or half to even — equals it. "A number in the
  evidence" is a numeric value anywhere in it, or a number token inside one of its strings or keys (with its
  scale, when it has one): a figure a tool returned, in a field or in a sentence, is not made up. What a
  hostile result can make a model repeat is the business of taint, marking and the output stage, not of this
  check.
- **A scaled token** is grounded when such a number, taken at that scale, equals it ("1.4 million" by
  `1410000`: at the million, to one place), or when the evidence holds the number as written **as a value**:
  a numeric value, or a string that is nothing but one number (`{"revenue_musd": 9}`, `"9.0"`). Digits
  inside other text do not ground it as written — the hour of `2026-12-06T09:15:30Z` does not make
  "9 million" a figure that was read.
- **Not read**: numbers spelled out in words ("one million five hundred thousand"). The check is a rule over
  digits, and says so.

The answer is flagged, never blocked: the caller adds the warning `ungrounded_numbers` and records
`guard.flagged` through a `FlagRecorder` — the count, never the text or the numbers, which are model output.
"""

import re
import unicodedata
from collections.abc import Iterable, Iterator
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Final, Literal, Protocol

from aep.common.types import Actor, ContractModel, JsonValue
from aep.observability.audit import AuditEmitter, AuditEvent
from aep.storage.engine import Engines
from aep.storage.session import tenant_session

__all__ = [
    "UNGROUNDED_NUMBERS",
    "AuditFlagRecorder",
    "FlagRecorder",
    "GroundingFlag",
    "readable",
    "ungrounded_numbers",
]

UNGROUNDED_NUMBERS: Final = "ungrounded_numbers"  # the warning (02 §5.2) and the finding's label

# Digits with `,` or a space between groups of three, else a plain run of digits; then an optional decimal
# part and percent sign. Not preceded by a digit: a match never starts inside one. Then an optional scale: a
# letter suffix attached to the number and not followed by a letter, or a word after an optional space or
# hyphen.
_NUMBER: Final = re.compile(
    r"(?<!\d)(?P<number>(?:\d{1,3}(?:[, ]\d{3})+|\d+)(?:\.\d+)?)(?P<percent>%)?(?!\d)"
    r"(?:(?P<suffix>k|K|M|B|bn)(?![^\W\d_])|[ -]?(?P<word>(?i:thousand|million|billion|trillion))\b)?"
)
# A string that is nothing but one number: what an interface that sends decimals as text holds.
_ALONE: Final = re.compile(r"[+-]?(?:\d{1,3}(?:[, ]\d{3})+|\d+)(?:\.\d+)?")
_SEPARATORS: Final = str.maketrans("", "", ", ")
_SCALES: Final[dict[str, int]] = {
    "k": 3,
    "K": 3,
    "thousand": 3,
    "M": 6,
    "million": 6,
    "B": 9,
    "bn": 9,
    "billion": 9,
    "trillion": 12,
}
_HIDDEN: Final = frozenset({"Cf", "Mn"})
_SMALL: Final = Decimal(10)
_YEARS: Final = (Decimal(1900), Decimal(2100))


def readable(text: str) -> str:
    """`text` as the guard reads it: NFKC, then without format (`Cf`) and combining (`Mn`) characters."""
    folded = unicodedata.normalize("NFKC", text)
    return "".join(ch for ch in folded if unicodedata.category(ch) not in _HIDDEN)


class _Token:
    __slots__ = ("exempt", "places", "scale", "text", "value")

    def __init__(self, text: str, value: Decimal, places: int, scale: int, exempt: bool) -> None:
        self.text = text
        self.value = value
        self.places = places
        self.scale = scale  # the power of ten the token's scale stands for; 0 without one
        self.exempt = exempt


def _tokens(text: str) -> Iterator[_Token]:
    for match in _NUMBER.finditer(readable(text)):
        number = match["number"]
        plain = number.translate(_SEPARATORS)
        try:
            value = Decimal(plain)
        except InvalidOperation:  # cannot happen for what the pattern matches; a token that did is skipped
            continue
        percent = match["percent"] is not None
        named = None if percent else (match["suffix"] or match["word"])
        scale = _SCALES[named if named in _SCALES else named.lower()] if named else 0
        written = match.group(0) if named else number + ("%" if percent else "")
        _, _, decimals = plain.partition(".")
        whole = not decimals and not percent and not scale
        year = whole and number.isdigit() and len(number) == 4 and _YEARS[0] <= value <= _YEARS[1]
        yield _Token(written, value, len(decimals), scale, whole and (value <= _SMALL or year))


def _numbers(value: JsonValue) -> Iterator[tuple[Decimal, bool]]:
    """Every number the evidence holds, in absolute value, and whether it is held as a value: numeric values
    and strings that are nothing but one number are; the number tokens inside other strings and inside keys —
    a scaled token both as written and at its scale — are not."""
    if isinstance(value, bool) or value is None:
        return
    if isinstance(value, int):
        yield abs(Decimal(value)), True
    elif isinstance(value, float):
        if value == value and value not in (float("inf"), float("-inf")):
            yield abs(Decimal(str(value))), True
    elif isinstance(value, str):
        yield from _token_numbers(value, member=True)
    elif isinstance(value, dict):
        for key, member in value.items():
            yield from _token_numbers(key, member=False)
            yield from _numbers(member)
    elif isinstance(value, list):
        for item in value:
            yield from _numbers(item)


def _token_numbers(text: str, *, member: bool) -> Iterator[tuple[Decimal, bool]]:
    """The number tokens of a string of the evidence. A string member that is nothing but one number, with no
    scale (`"9"`, `"1,410,000.50"`; an optional sign), is a value, as a number would be."""
    alone = member and _ALONE.fullmatch(readable(text).strip()) is not None
    for token in _tokens(text):
        yield token.value, alone
        if token.scale:
            yield token.value.scaleb(token.scale), False


def _rounded(number: Decimal, places: int) -> set[Decimal]:
    quantum = Decimal(1).scaleb(-places)
    try:
        return {number.quantize(quantum, rounding=ROUND_HALF_UP), number.quantize(quantum, ROUND_HALF_EVEN)}
    except InvalidOperation:  # a number too long to round at that precision is equal to nothing there
        return set()


def ungrounded_numbers(text: str, evidence: Iterable[JsonValue]) -> list[str]:
    """The number tokens of `text` that no number of `evidence` grounds (see the module), as written, once
    each, in order. Empty when every figure is grounded or exempt."""
    wanted = [token for token in _tokens(text) if not token.exempt]
    if not wanted:
        return []
    held = [found for item in evidence for found in _numbers(item)]
    # Each evidence number rounded to a precision, taken at a scale (0: as it is); `values`: only those the
    # evidence holds as a value.
    seen: dict[tuple[int, int, bool], set[Decimal]] = {}

    def held_at(places: int, scale: int, *, values: bool = False) -> set[Decimal]:
        if (places, scale, values) not in seen:
            seen[places, scale, values] = {
                r for n, value in held if value or not values for r in _rounded(n.scaleb(-scale), places)
            }
        return seen[places, scale, values]

    missing: list[str] = []
    for token in wanted:
        if token.scale:
            grounded = token.value in held_at(token.places, token.scale) or token.value in held_at(
                token.places, 0, values=True
            )
        else:
            grounded = token.value in held_at(token.places, 0)
        if not grounded and token.text not in missing:
            missing.append(token.text)
    return missing


# ============================================================================================== recording


class GroundingFlag(ContractModel):
    """What a flagged answer records (02 §16.2 `guard.flagged`, §20.6): where and how many — never the text or
    the numbers, which are model output."""

    tenant_id: str
    request_id: str | None
    subject_id: str | None
    actor: list[Actor]
    trace_id: str | None = None
    workflow_id: str | None = None
    capability_id: str | None = None
    answer: Literal["agent", "plan_summary"]
    count: int


class FlagRecorder(Protocol):
    async def record(self, flag: GroundingFlag) -> None: ...


class AuditFlagRecorder:
    """`guard.flagged` in the request's tenant's trail, in a transaction of its own: guard
    `numeric_grounding`, label `ungrounded_numbers`, action `flag`, stage `output`, source `model` (the text's
    writer, 02 §20.1); `mode` is null — a rule has none, it is not a detector — and `count` is how many
    figures were missing."""

    def __init__(self, engines: Engines, audit: AuditEmitter) -> None:
        self._engines = engines
        self._audit = audit

    async def record(self, flag: GroundingFlag) -> None:
        # metric: aep_guard_findings_total{stage="output", guard="numeric_grounding", label, action="flag",
        #   source_kind="model"} — with the guard pipeline's findings (WP-6.4)
        event = AuditEvent(
            tenant_id=flag.tenant_id,
            event_type="guard.flagged",
            outcome="success",
            actor=flag.actor,
            subject_id=flag.subject_id,
            capability_id=flag.capability_id,
            target={"type": "request", "id": flag.request_id} if flag.request_id else {},
            request_id=flag.request_id,
            workflow_id=flag.workflow_id,
            trace_id=flag.trace_id,
            details={
                "guard": "numeric_grounding",
                "label": UNGROUNDED_NUMBERS,
                "action": "flag",
                "stage": "output",
                "mode": None,
                "source": "model",
                "answer": flag.answer,
                "count": flag.count,
            },
        )
        async with tenant_session(self._engines, flag.tenant_id) as conn:
            await self._audit.emit(conn, event)
