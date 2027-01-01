"""Redaction: what may be stored or logged of a value (04 §9.2).

`redact(value, *, field_paths=(), patterns=GLOBAL_PATTERNS) -> RedactionResult` returns a copy of a JSON value
in which

- every value at one of `field_paths` — the manifest's `redaction.inputFields` / `outputFields` — is replaced
  by `[REDACTED:field]`, whatever it holds (an object or a list included);
- every remaining string in which a global pattern is found is replaced, **whole**, by `[REDACTED:<kind>]`;
- every object key in which a pattern is found is replaced the same way — a key is a string too, and with
  `additionalProperties` it can be an e-mail address or a card number: the first of a kind in an object
  becomes `[REDACTED:<kind>]`, the next `[REDACTED:<kind>]#2`, and so on in the order met. A declared field
  path still matches on the original key; the report names the replaced one.

Whole strings, not the part that matched: a private key's header is what a pattern can recognise, and the key
is the text after it; an e-mail address inside a sentence says who the sentence is about. What is stored is
the placeholder and where it was, never any of the original.

The report (`RedactionResult.redacted`) lists the paths and the kinds, never a value, so it may be logged.

**Field paths** are dot-separated keys from the top of the value: `customer.email`. An array is entered with
`[]` after a key (`items[].card_number`), and `*` stands for every key of an object or every element of an
array (`items.*.card_number`). A path that names nothing in the value touches nothing.

**Patterns** run on RE2 (`aep.common.patterns`), in time linear in the text: a value can be a megabyte long
and chosen by whoever called the tool. The kinds: a private key's header; an AWS access key id (`AKIA`/`ASIA`
and 16 more, wherever it stands: the sixteen are check enough); an `sk-`/`pk-`/`rk-` key after anything that
is not a letter or a digit (`my_sk-test_…` included); a bearer token; HTTP basic credentials (`Basic` and a
token that really is base64 of `something:something`); a `password|passwd|pwd|secret|token|api_key|apikey|
api-key` followed by `=` or `:` and a value of eight characters or more that holds a digit and a letter; a
JWT; an e-mail address; a card number. National identifiers are the packs' own (04 §9.2).

Stored text is a safety net behind the declared fields: it catches the forms secrets really take and leaves
ordinary words and identifiers alone. "Basic authentication required", "token: unauthorized" and "api_key:
missing" are error messages, not credentials; a letters-only password is missed, which is accepted.

A **card number** is digits in groups with single spaces, dashes or dots between them (`4111 1111 1111
1111`). The candidates in a run are the whole run when it totals 13 to 19 digits and, when it has separators,
every stretch of consecutive *whole* groups that does — never a window inside a group — and each must begin
with a digit from 2 to 6 (the card schemes) and pass the Luhn check: the definition of 02 §20.5
(`card_number`). So digits before or after a grouped card (`ref 123 4111 1111 1111 1111`) do not hide it,
while a contiguous order number is one candidate, taken for a card about one time in twenty and not more
often. A number is one group, an integral float (`4.111111111111111e15`) like an integer. The work is bounded:
past 1,000 digit runs, or past 20,000 candidates in one string, the string is taken for a card rather than
searched further, so a long value cannot hide one behind decoys or make redaction slow.
"""

import base64
import binascii
import functools
import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final, Protocol

from pydantic import Field

from aep.common.patterns import CompiledPattern, compile_pattern
from aep.common.types import ContractModel, JsonValue

__all__ = [
    "GLOBAL_PATTERNS",
    "CardNumbers",
    "Detector",
    "KnownValues",
    "Redacted",
    "RedactionPattern",
    "RedactionResult",
    "card_number",
    "luhn_valid",
    "placeholder",
    "redact",
    "values_at",
]

FIELD_KIND: Final = "field"
# A hostile value may hold any number of digit runs; past this many candidates the string is treated as a card
# number rather than searched on, so a long string cannot hide one behind a thousand decoys.
_MAX_CARD_RUNS: Final = 1000
# And past this many candidates in one string: one very long run of groups is as good a hiding place.
_MAX_CARD_CANDIDATES_PER_STRING: Final = 20_000
# How many matches of a pattern with a check (`accept`) are checked before the string is taken as holding one.
_MAX_CHECKED_MATCHES: Final = 1000


def placeholder(kind: str) -> str:
    return f"[REDACTED:{kind}]"


def luhn_valid(digits: str) -> bool:
    """The Luhn (mod 10) check of a string of digits."""
    total = 0
    for position, char in enumerate(reversed(digits)):
        value = ord(char) - 48
        if position % 2 == 1:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


@dataclass(frozen=True)
class RedactionPattern:
    """A kind of secret or identifier: a pattern, and optionally a check each match must also pass."""

    kind: str
    pattern: CompiledPattern
    accept: Callable[[str], bool] | None = None

    def found_in(self, text: str) -> bool:
        if self.accept is None:
            return self.pattern.search(text) is not None
        matches = self.pattern.finditer(text, limit=_MAX_CHECKED_MATCHES + 1)
        if len(matches) > _MAX_CHECKED_MATCHES:
            return True
        return any(self.accept(m.group(0) or "") for m in matches)


class Detector(Protocol):
    """What `redact` runs on each string: a kind, and whether the string holds one."""

    @property
    def kind(self) -> str: ...

    def found_in(self, text: str) -> bool: ...


@dataclass(frozen=True)
class KnownValues:
    """The values a caller already knows must not be stored — those at a manifest's declared fields — found
    wherever else they are repeated: a tool that writes the argument it was given into its error message does
    not get it stored there. A value shorter than four characters would match too much and is not sought."""

    values: tuple[str, ...]
    kind: str = FIELD_KIND

    @classmethod
    def of(cls, found: Sequence[JsonValue]) -> "KnownValues":
        texts = [
            v if isinstance(v, str) else str(v)
            for v in found
            if isinstance(v, str | int | float) and not isinstance(v, bool)
        ]
        return cls(tuple(sorted({t for t in texts if len(t) >= 4})))

    def found_in(self, text: str) -> bool:
        return any(value in text for value in self.values)


_CARD_SEPARATOR: Final = re.compile(r"[ .-]")
# The first digit of a payment card is its industry: 2 to 6 are the card schemes (02 §20.5).
_CARD_FIRST_DIGITS: Final = frozenset("23456")


def card_number(digits: str) -> bool:
    """A payment card number as 02 §20.5 defines one: 13 to 19 digits, a first digit of 2 to 6, and the Luhn
    check. The one definition: what is redacted from storage here is what the output rule removes there."""
    return 13 <= len(digits) <= 19 and digits[0] in _CARD_FIRST_DIGITS and luhn_valid(digits)


def _group_candidates(groups: Sequence[str], budget: int) -> tuple[bool, int]:
    """Whether a stretch of consecutive whole groups totalling 13-19 digits passes the Luhn check, and the
    candidate budget left. Past the budget the answer is yes: the run is taken for a card rather than searched
    further. Each start looks at most 19 groups ahead, since every group holds a digit."""
    for start in range(len(groups)):
        total = 0
        for end in range(start, len(groups)):
            total += len(groups[end])
            if total > 19:
                break
            if total >= 13:
                budget -= 1
                if budget < 0 or card_number("".join(groups[start : end + 1])):
                    return True, budget
    return False, budget


@functools.lru_cache(maxsize=4096)
def _short_run(run: str) -> tuple[bool, int]:
    """A run short enough to remember: the answer and the candidates it took (a repeated value is common)."""
    found, left = _group_candidates(_CARD_SEPARATOR.split(run), _MAX_CARD_CANDIDATES_PER_STRING)
    return found, _MAX_CARD_CANDIDATES_PER_STRING - left


class CardNumbers:
    """Card numbers in text (see the module docstring): group-aligned candidates of every run, bounded."""

    kind: Final = "card"
    _run: Final = compile_pattern(r"\d(?:[ .-]?\d){12,}")

    def found_in(self, text: str) -> bool:
        runs = self._run.finditer(text, limit=_MAX_CARD_RUNS + 1)
        if len(runs) > _MAX_CARD_RUNS:
            return True
        budget = _MAX_CARD_CANDIDATES_PER_STRING
        for match in runs:
            run = match.group(0) or ""
            if len(run) <= 64:
                found, used = _short_run(run)
                budget -= used
            else:
                found, budget = _group_candidates(_CARD_SEPARATOR.split(run), budget)
            if found or budget < 0:
                return True
        return False


def _number_is_card(value: int | float) -> bool:
    """A card number sent as a JSON number — an integral float too — is still a card number: one group."""
    if isinstance(value, float):
        # A float holds 17 significant digits: past 19 integer digits it is not a card whatever it spells.
        if not math.isfinite(value) or not value.is_integer() or abs(value) >= 1e19:
            return False
        value = int(value)
    return card_number(str(abs(value)))


def _basic_credentials(match: str) -> bool:
    """`Basic <token>` is a credential only when the token is strict base64 of `something:something`."""
    token = match.split()[-1]
    if len(token) % 4:
        return False
    try:
        decoded = base64.b64decode(token, validate=True)
    except (binascii.Error, ValueError):
        return False
    return b":" in decoded


def _credential_value(match: str) -> bool:
    """A `keyword = value` is a credential when the value holds a digit and a letter: "token: unauthorized"
    is a message, `password=hunter2secret` is not."""
    value = _CREDENTIAL_VALUE.split(match, maxsplit=1)[-1].strip().lstrip("\"'")
    return any(c.isdigit() for c in value) and any(c.isalpha() for c in value)


_CREDENTIAL_VALUE: Final = re.compile(r"[:=]")


# Order matters only for which kind a string that holds two is labelled with: the more damaging first.
GLOBAL_PATTERNS: Final[tuple[Detector, ...]] = (
    RedactionPattern("private_key", compile_pattern(r"(?i)-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----")),
    # No boundary before it: `key_AKIA…` and `xAKIA…` are keys too, and sixteen characters are check enough.
    RedactionPattern("aws_access_key", compile_pattern(r"(?:AKIA|ASIA)[0-9A-Z]{16}")),
    # After anything that is not a letter or a digit — `_` included (`my_sk-test_…`) — or at the start.
    RedactionPattern(
        "api_key", compile_pattern(r"(?:^|[^A-Za-z0-9])(?:sk|pk|rk)[-_][A-Za-z0-9][A-Za-z0-9_-]{15,}")
    ),
    RedactionPattern("bearer_token", compile_pattern(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}")),
    RedactionPattern(
        "basic_auth", compile_pattern(r"\bBasic\s+[A-Za-z0-9+/]{4,}={0,2}"), accept=_basic_credentials
    ),
    RedactionPattern(
        "jwt", compile_pattern(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
    ),
    RedactionPattern(
        "credential",
        compile_pattern(
            r"(?i)(?:password|passwd|pwd|secret|token|api_key|apikey|api-key)[\"']?\s*[:=]\s*[\"']?[^\s\"']{8,}"
        ),
        accept=_credential_value,
    ),
    RedactionPattern(
        "email",
        compile_pattern(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9-]+)+"),
    ),
    CardNumbers(),
)


class Redacted(ContractModel):
    """One value that was replaced: where, and what it was taken for. Never the value."""

    path: str  # JSON Pointer (RFC 6901) into the value
    kind: str


class RedactionResult(ContractModel):
    value: JsonValue
    redacted: list[Redacted] = Field(default_factory=list)

    @property
    def fields(self) -> list[str]:
        return [r.path for r in self.redacted]


def _segments(path: str) -> list[str]:
    parts: list[str] = []
    for raw in path.split("."):
        if not raw:
            raise ValueError(f"{path!r} is not a field path")
        if raw.endswith("[]"):
            parts += [raw[:-2], "*"] if raw[:-2] else ["*"]
        else:
            parts.append(raw)
    return parts


def _pointer(parts: Sequence[str]) -> str:
    return "".join("/" + p.replace("~", "~0").replace("/", "~1") for p in parts)


def values_at(value: JsonValue, field_paths: Sequence[str]) -> list[JsonValue]:
    """The values at `field_paths` in `value` — scalars only, an object or a list descended into."""
    paths = [_segments(p) for p in field_paths]
    found: list[JsonValue] = []

    def collect(node: JsonValue) -> None:
        if isinstance(node, dict):
            for item in node.values():
                collect(item)
        elif isinstance(node, list):
            for item in node:
                collect(item)
        elif node is not None and not isinstance(node, bool):
            found.append(node)

    def walk(node: JsonValue, rest: list[str]) -> None:
        if not rest:
            collect(node)
            return
        head, tail = rest[0], rest[1:]
        if isinstance(node, dict):
            for key, item in node.items():
                if head in ("*", key):
                    walk(item, tail)
        elif isinstance(node, list) and head == "*":
            for item in node:
                walk(item, tail)

    for path in paths:
        walk(value, path)
    return found


def redact(
    value: JsonValue,
    *,
    field_paths: Sequence[str] = (),
    patterns: Sequence[Detector] = GLOBAL_PATTERNS,
) -> RedactionResult:
    """A copy of `value` with the declared fields and every secret-shaped string replaced. See the module."""
    paths = [_segments(p) for p in field_paths]
    found: list[Redacted] = []

    def declared(at: list[str]) -> bool:
        return any(
            len(p) == len(at) and all(s in ("*", a) for s, a in zip(p, at, strict=True)) for p in paths
        )

    def detect(text: str) -> str | None:
        return next((pattern.kind for pattern in patterns if pattern.found_in(text)), None)

    def keys(node: dict[str, JsonValue], shown: list[str]) -> dict[str, str]:
        """Each key as it may be stored: a key a pattern finds is replaced like a value — the first of a
        kind `[REDACTED:<kind>]`, the next `[REDACTED:<kind>]#2`, in the order met — and never collides with
        a key the object really has."""
        renamed: dict[str, str] = {}
        counts: dict[str, int] = {}
        taken = set(node)
        for key in node:
            kind = detect(key)
            if kind is None:
                renamed[key] = key
                continue
            while True:
                counts[kind] = counts.get(kind, 0) + 1
                name = placeholder(kind) if counts[kind] == 1 else f"{placeholder(kind)}#{counts[kind]}"
                if name not in taken:
                    break
            taken.add(name)
            renamed[key] = name
            found.append(Redacted(path=_pointer([*shown, name]), kind=kind))
        return renamed

    # `at` is the path by the original keys — what a declared field path names; `shown` is the path by the
    # keys as stored — what the report says, so no original key reaches it.
    def walk(node: JsonValue, at: list[str], shown: list[str]) -> JsonValue:
        if at and declared(at):
            found.append(Redacted(path=_pointer(shown), kind=FIELD_KIND))
            return placeholder(FIELD_KIND)
        if isinstance(node, dict):
            renamed = keys(node, shown)
            return {
                renamed[key]: walk(item, [*at, key], [*shown, renamed[key]]) for key, item in node.items()
            }
        if isinstance(node, list):
            return [walk(item, [*at, str(i)], [*shown, str(i)]) for i, item in enumerate(node)]
        if isinstance(node, str):
            kind = detect(node)
            if kind is not None:
                found.append(Redacted(path=_pointer(shown), kind=kind))
                return placeholder(kind)
        elif isinstance(node, int | float) and not isinstance(node, bool) and _number_is_card(node):
            # A card number sent as a JSON number is still a card number.
            found.append(Redacted(path=_pointer(shown), kind="card"))
            return placeholder("card")
        return node

    return RedactionResult(value=walk(value, [], []), redacted=found)
