"""Entity extraction (05 §3.3): from a message to normalised values, never by asking a model for a value.

An intent lists the entities it takes (`Slot`); each has a type, and a type has an extractor — gazetteer,
regex, enum, number, quantity, date expression, or lookup. Matching runs on the folded text (05 §3.1) and the
value's `raw` is the span the person wrote.

What comes back is three maps, which routing reads differently:

- `entities`: a name that got exactly one value (or, for `many`, a list of them);
- `ambiguous`: a name whose one value could be several — "in Hanoi and Da Nang" for a single `location`. It is
  never resolved by picking the first; routing asks which one is meant;
- `unresolved`: text that looks like a value and is not one (a place the gazetteer does not know), and the
  mention of every `lookup` entity, which this module never resolves.

Every pattern a pack supplies — a `regex` type's, each of `mentionPatterns` — is compiled with
`aep.common.patterns.compile_pattern` (RE2, linear time), never with `re`, so a pattern cannot stall the loop
whatever it says. The patterns of the platform's own built-in types are written here and are simple enough for
`re`, which they use.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Final

import structlog

from aep.common.patterns import CompiledPattern, PatternError, compile_pattern
from aep.common.routing_types import EntityOption, EntityValue
from aep.common.types import JsonValue
from aep.intent.dates import parse_date_expression
from aep.intent.text import Folded, fold
from aep.registry.views import EntityTypeView, IntentEntityView

_log = structlog.get_logger(__name__)

MAX_MANY: Final = 5  # most values a `many` entity keeps, and most options an ambiguity offers
MAX_MATCHES: Final = 50  # most matches looked at in one text: a hostile text cannot make this loop long
MAX_MENTION_CHARACTERS: Final = 200

DATE_TYPE: Final = "platform.date_expression"
NUMBER_TYPE: Final = "platform.number"
QUANTITY_TYPE: Final = "platform.quantity"
EMAIL_TYPE: Final = "platform.email"

_TOKEN = re.compile(r"[^\W_]+")
# What may stand between two words of one alias in the text: spaces, a hyphen, a full stop, an apostrophe, a
# slash or an ampersand — "da-nang", "st. mary" — and nothing that ends a phrase (a comma, a question mark).
_JOIN = re.compile(r"[\s.\-'/&]{1,3}")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_NUMBER = re.compile(r"(?<![\w.])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?!\w)")
_QUANTITY = re.compile(r"(?<![\w.])([-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*([a-z%]+)\b")
# Words that follow a number without being its unit: "3 and 4", "5 of them".
_NOT_UNITS: Final = frozenset(
    "a an and are as at be by for from i in is it of on or per than that the then to was were with".split()
)
_EMAIL = r"(?P<value>[a-z0-9._%+\-]+@[a-z0-9\-]+(?:\.[a-z0-9\-]+)+)"


@dataclass(frozen=True)
class Slot:
    """One entity of one intent: what to look for, and whether routing needs it."""

    name: str
    type_id: str
    required: bool = False
    many: bool = False

    @classmethod
    def of(cls, view: IntentEntityView) -> "Slot":
        return cls(view.name, view.type, view.required, view.many)


@dataclass(frozen=True)
class When:
    """What a date expression is resolved against: the request's instant, zone and locale."""

    now: datetime
    tz: str = "UTC"
    locale: str = "en"


@dataclass(frozen=True)
class Match:
    value: JsonValue
    start: int  # in the folded text
    end: int


@dataclass
class Extraction:
    entities: dict[str, EntityValue] = field(default_factory=dict)
    unresolved: dict[str, str] = field(default_factory=dict)
    ambiguous: dict[str, list[EntityOption]] = field(default_factory=dict)


# --------------------------------------------------------------------------------------------- the types


def _tokens(folded: str) -> list[tuple[str, int, int]]:
    return [(m.group(), m.start(), m.end()) for m in _TOKEN.finditer(folded)]


def _compile(source: str, where: str) -> CompiledPattern | None:
    try:
        return compile_pattern(source)
    except PatternError as exc:
        # Pack validation (rule SF11) refuses such a pattern, so this is a registry written some other way:
        # the pattern is skipped and said so, and a request is never failed for it.
        _log.warning("entity.pattern_skipped", where=where, reason=str(exc))
        return None


class CompiledType:
    """An entity type ready to run: aliases folded and indexed, patterns compiled — once per registry
    revision, not per request."""

    def __init__(self, view: EntityTypeView) -> None:
        self.type_id = view.entity_type_id
        self.extractor = view.extractor
        self.normalize = view.normalize
        self.label = view.label.get("en", view.entity_type_id)
        self.aliases: dict[tuple[str, ...], str] = {}
        self.longest = 0
        if view.extractor in ("gazetteer", "enum"):
            for canonical, names in view.values.items():
                for alias in (canonical, *names):
                    key = tuple(t for t, _, _ in _tokens(fold(alias)))
                    if key:
                        # Two values claiming one alias: the first in the file keeps it.
                        self.aliases.setdefault(key, canonical)
                        self.longest = max(self.longest, len(key))
        if view.extractor in ("gazetteer", "enum") and not self.aliases:
            # An item installed before the installer stored a gazetteer's entries, or an empty file: every
            # mention of this type will be unresolved, and somebody should know why.
            _log.warning("entity.no_values", entity_type=view.entity_type_id)
        self.pattern = _compile(view.pattern, view.entity_type_id) if view.pattern else None
        self.mention_patterns = [
            p
            for source in view.mention_patterns
            if (p := _compile(source, f"{view.entity_type_id}.mentionPatterns")) is not None
        ]

    @classmethod
    def builtin(cls, type_id: str, extractor: str, *, pattern: str | None = None) -> "CompiledType":
        return cls(
            EntityTypeView(
                entity_type_id=type_id,
                version="1.0.0",
                pack_id="platform",
                release_id="builtin",
                status="active",
                extractor=extractor,
                pattern=pattern,
                normalize="lower" if pattern else None,
            )
        )

    @property
    def has_mention_patterns(self) -> bool:
        return bool(self.mention_patterns)


class EntityTypes:
    """The entity types of one tenant at one registry revision, with the built-in ones."""

    def __init__(self, views: Mapping[str, EntityTypeView] | None = None) -> None:
        self._types: dict[str, CompiledType] = {
            DATE_TYPE: CompiledType.builtin(DATE_TYPE, "date_expression"),
            NUMBER_TYPE: CompiledType.builtin(NUMBER_TYPE, "number"),
            QUANTITY_TYPE: CompiledType.builtin(QUANTITY_TYPE, "quantity"),
            EMAIL_TYPE: CompiledType.builtin(EMAIL_TYPE, "regex", pattern=_EMAIL),
        }
        for type_id, view in (views or {}).items():
            self._types[type_id] = CompiledType(view)

    def get(self, type_id: str) -> CompiledType | None:
        return self._types.get(type_id)


# ------------------------------------------------------------------------------------------- finding values


def _alias_matches(ctype: CompiledType, folded: str) -> list[Match]:
    """Longest alias wins, scanning left to right, on word boundaries (the tokens are whole words)."""
    tokens = _tokens(folded)
    out: list[Match] = []
    i = 0
    while i < len(tokens) and len(out) < MAX_MATCHES:
        hit: tuple[int, str] | None = None
        for length in range(min(ctype.longest, len(tokens) - i), 0, -1):
            key = tuple(t for t, _, _ in tokens[i : i + length])
            canonical = ctype.aliases.get(key)
            if canonical is None:
                continue
            gaps = (folded[tokens[j][2] : tokens[j + 1][1]] for j in range(i, i + length - 1))
            if all(_JOIN.fullmatch(g) for g in gaps):
                hit = (length, canonical)
                break
        if hit is None:
            i += 1
            continue
        length, canonical = hit
        out.append(Match(canonical, tokens[i][1], tokens[i + length - 1][2]))
        i += length
    return out


def _normalise(ctype: CompiledType, value: str) -> JsonValue | None:
    match ctype.normalize:
        case "upper":
            return value.upper()
        case "lower":
            return value.lower()
        case "int":
            digits = value.replace(",", "").strip()
            return int(digits) if re.fullmatch(r"[-+]?\d+", digits) else None
        case "decimal":
            try:
                return str(Decimal(value.replace(",", "").strip()))
            except InvalidOperation:
                return None
        case _:
            return value


def _regex_matches(ctype: CompiledType, folded: str) -> tuple[list[Match], list[Match]]:
    """(values, rejected): a match whose text does not normalise is a mention, not a value."""
    if ctype.pattern is None:
        return [], []
    good: list[Match] = []
    bad: list[Match] = []
    named = "value" in ctype.pattern.group_names
    for m in ctype.pattern.finditer(folded, MAX_MATCHES):
        text = m.group("value" if named else 0)
        if text is None:
            continue
        start, end = m.span("value" if named else 0)
        value = _normalise(ctype, text)
        (bad if value is None else good).append(Match(text if value is None else value, start, end))
    return good, bad


def _number(text: str) -> JsonValue:
    cleaned = text.replace(",", "")
    return float(cleaned) if "." in cleaned else int(cleaned)


def _mask_dates(folded: str) -> str:
    # An ISO date is a date, not three numbers.
    return _ISO_DATE.sub(lambda m: " " * len(m.group()), folded)


def _number_matches(folded: str) -> list[Match]:
    return [
        Match(_number(m.group()), m.start(), m.end())
        for m in list(_NUMBER.finditer(_mask_dates(folded)))[:MAX_MATCHES]
    ]


def _quantity_matches(folded: str) -> list[Match]:
    out: list[Match] = []
    for m in list(_QUANTITY.finditer(_mask_dates(folded)))[:MAX_MATCHES]:
        if m.group(2) in _NOT_UNITS:
            continue
        out.append(Match({"amount": _number(m.group(1)), "unit": m.group(2)}, m.start(), m.end()))
    return out


def _find(ctype: CompiledType, folded: str, when: When) -> tuple[list[Match], list[Match]]:
    """(values found, matches that looked like one and did not normalise), in order of appearance."""
    match ctype.extractor:
        case "gazetteer" | "enum":
            return _alias_matches(ctype, folded), []
        case "regex":
            return _regex_matches(ctype, folded)
        case "number":
            return _number_matches(folded), []
        case "quantity":
            return _quantity_matches(folded), []
        case "date_expression":
            found = parse_date_expression(folded, when.now, when.tz, when.locale)
            return ([] if found is None else [Match(found.value, found.start, found.end)]), []
        case _:  # lookup: never resolved here
            return [], []


def _mentions(ctype: CompiledType, text: Folded) -> list[str]:
    """What the type's `mentionPatterns` capture — where a value was named, valid or not — in the person's own
    spelling, in order of appearance, without repeats."""
    found: list[tuple[int, str]] = []
    for pattern in ctype.mention_patterns:
        if "value" not in pattern.group_names:
            continue
        for m in pattern.finditer(text.folded, MAX_MATCHES):
            start, end = m.span("value")
            if start < 0:
                continue
            mention = text.original_span(start, end).strip()
            if mention:
                found.append((start, mention[:MAX_MENTION_CHARACTERS]))
    ordered: list[str] = []
    for _, mention in sorted(found):
        if fold(mention) not in {fold(o) for o in ordered}:
            ordered.append(mention)
    return ordered


# ------------------------------------------------------------------------------------------------ resolving


_ONE_VALUE_EXTRACTORS: Final = frozenset({"gazetteer", "enum", "regex"})


def _same(a: JsonValue, b: JsonValue) -> bool:
    return bool(a == b)


def _distinct(matches: Sequence[Match]) -> list[Match]:
    kept: list[Match] = []
    for m in matches:
        if not any(_same(m.value, k.value) for k in kept):
            kept.append(m)
    return kept


def _resolve(slot: Slot, ctype: CompiledType, text: Folded, when: When, into: Extraction) -> None:
    matches, rejected = _find(ctype, text.folded, when)
    if ctype.extractor == "lookup":
        # Never resolved here: routing searches as the caller (05 §4.5). Every mention goes to routing.
        mentions = _mentions(ctype, text)
        if mentions:
            into.unresolved[slot.name] = ", ".join(mentions[:MAX_MANY]) if slot.many else mentions[0]
        return
    if not matches:
        # Looks like a value and is not one: recorded, never guessed ("weather in Atlantis" is a question).
        mentions = [text.original_span(r.start, r.end) for r in rejected]
        if slot.required and ctype.extractor in _ONE_VALUE_EXTRACTORS:
            mentions += _mentions(ctype, text)
        if mentions:
            into.unresolved[slot.name] = mentions[0]
        return
    distinct = _distinct(matches)

    def raw(m: Match) -> str:
        return text.original_span(m.start, m.end)

    if slot.many:
        kept = distinct[:MAX_MANY]
        into.entities[slot.name] = EntityValue(
            type=slot.type_id, value=[m.value for m in kept], raw=", ".join(raw(m) for m in kept)
        )
    elif len(distinct) == 1 or ctype.extractor not in _ONE_VALUE_EXTRACTORS:
        first = matches[0]
        into.entities[slot.name] = EntityValue(type=slot.type_id, value=first.value, raw=raw(first))
    else:
        into.ambiguous[slot.name] = [EntityOption(value=m.value, label=raw(m)) for m in distinct[:MAX_MANY]]


def extract(
    text: str, slots: Sequence[Slot], types: EntityTypes, when: When, *, folded: Folded | None = None
) -> Extraction:
    """Every slot's entity in `text`. A slot whose type is unknown to the registry finds nothing."""
    prepared = folded or Folded.of(text)
    out = Extraction()
    for slot in slots:
        ctype = types.get(slot.type_id)
        if ctype is not None and slot.name not in out.entities:
            _resolve(slot, ctype, prepared, when, out)
    return out


def extract_span(span: str, slot: Slot, types: EntityTypes, when: When) -> Extraction:
    """What a model's span, copied from the message, comes to for one slot: the same extractor, run on the
    span alone. A span that finds nothing is `unresolved`, for a lookup entity too (the model never supplies a
    value, only where one was named)."""
    out = extract(span, [Slot(slot.name, slot.type_id, True, slot.many)], types, when)
    ctype = types.get(slot.type_id)
    if (
        slot.name not in out.entities
        and slot.name not in out.ambiguous
        and slot.name not in out.unresolved
        and span.strip()
        and ctype is not None
    ):
        out.unresolved[slot.name] = span.strip()[:MAX_MENTION_CHARACTERS]
    return out


def is_settled(slot: Slot, found: Extraction, types: EntityTypes) -> bool:
    """05 §3.5: a required entity is settled when it has a value, or a mention of it was captured
    (routing will
    resolve or ask about it), or its type declares `mentionPatterns` and none matched (it was not mentioned,
    and routing will ask for it). One that is unresolved and whose type has no `mentionPatterns` is not: the
    model is asked to look for the span."""
    if slot.name in found.entities or slot.name in found.unresolved or slot.name in found.ambiguous:
        return True
    ctype = types.get(slot.type_id)
    return ctype is not None and ctype.has_mention_patterns
