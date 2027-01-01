"""Argument grounding (02 §9.3 check 15, 05 §5.2): a planner arranges values, it does not supply them.

A pure function of the task, the capability's input schema, its `inputDefaults` and its free-text inputs, and
the `PlanGrounding`. For each top-level argument `a` of the task's literal `input` and each leaf `v` under it
(objects and arrays are walked), `v` is grounded when one of these holds:

- Bound: `a` is a bound input (`bound_inputs`, 08 §4.2 `planning.boundInputs`): it takes another task's result
  and no literal for it is grounded, whatever its value (`bound_literals`; check 15 says `bound_input`).
- Free text: `a` is a free-text input (`free_text_inputs`) and `v` is a string of at most 500 characters.
- Closed list: the leaf's schema node declares `enum` or `const`, or `v` is a boolean or null.
- From the request: `v` equals a value flattened from `grounding.entities` (strings by `same_string`,
  numbers by value).
- Default: `v` equals the leaf's schema `default`, or the literal `inputDefaults` entry for `a` (never a
  `$ctx.` one).
- Number in the request: `v` is a number that occurs among the number tokens of `grounding.user_text`
  (`number_tokens`), or a string of 1 to 32 ASCII digits that stands in the user's words as a run of digits
  with no separator (`digit_strings`: `00123` needs `00123`; `1,042` and `10.42` do not give `1042`).

A key of an object that the leaf's schema does not declare (a free-form map) — an argument name the input
schema does not declare included — is a value the planner wrote too: it is grounded by a `propertyNames`
closed list or by the request's strings, like a string leaf.

Nothing here is clever: no fuzzy match, no date arithmetic, no unit conversion. A value is in the request or
it is not. Two strings are the same when they are equal after `aep.common.text.fold` (the one folding the
platform compares names with) and their NFC forms have the same number of characters (`same_string`: folding
drops marks and collapses whitespace, and a value that carries ten thousand of either past the entity it
folds to did not come from the request). Numbers compare as `Decimal`; a string never equals a number, a
boolean never equals either.
"""

import math
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final, Protocol

from aep.common.paths import PathNotFound, Segment, definite_child, extract
from aep.common.patterns import compile_pattern
from aep.common.plan import PlanGrounding, PlanTask
from aep.common.text import fold
from aep.common.types import JsonValue

__all__ = [
    "FREE_TEXT_LIMIT",
    "GroundValues",
    "GroundingFacts",
    "Grounds",
    "bound_inputs",
    "bound_literals",
    "digit_strings",
    "flatten_values",
    "free_text_inputs",
    "ground",
    "number_tokens",
    "same_string",
    "spelling",
    "ungrounded_arguments",
]

FREE_TEXT_LIMIT: Final = 500
_CTX: Final = "$ctx."
# A run of the user's words that may be a number (05 §5.2): ASCII digits in groups joined by single dots or
# commas, taken as long as it can be. RE2 has no look-around, so the characters on either side are tested in
# Python. A run ends before anything that is not `[.,][0-9]`, so a full stop or a comma no digit follows is
# punctuation, outside the run; and the next run starts after a character that is not a digit, so testing the
# ends of each maximal run finds every run the definition does.
_RUN: Final = compile_pattern(r"[0-9]+(?:[.,][0-9]+)*")
_GROUPED: Final = compile_pattern(r"[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?")
_PLAIN: Final = compile_pattern(r"[0-9]+(?:\.[0-9]+)?")
_DIGITS: Final = compile_pattern(r"[0-9]{1,32}")
_SIGNS: Final = frozenset({"-", "\u2212"})
_BEFORE_SIGN: Final = frozenset({"(", "["})


class FreeTextFacts(Protocol):
    @property
    def execution_type(self) -> str: ...
    @property
    def declared_free_text_inputs(self) -> Sequence[str]: ...


class BoundFacts(Protocol):
    @property
    def declared_bound_inputs(self) -> Sequence[str]: ...


class GroundingFacts(FreeTextFacts, BoundFacts, Protocol):
    @property
    def input_schema(self) -> Mapping[str, Any] | None: ...
    @property
    def input_defaults(self) -> Mapping[str, JsonValue]: ...


def free_text_inputs(capability: FreeTextFacts) -> list[str]:
    """The inputs a planner may write itself: the manifest's `planning.freeTextInputs`, and `question` for a
    retrieval capability (02 §9.1). The one answer for this check and for the planner's prompt."""
    names = list(dict.fromkeys(capability.declared_free_text_inputs))
    if capability.execution_type == "retrieval" and "question" not in names:
        names.append("question")
    return names


def bound_inputs(capability: BoundFacts) -> list[str]:
    """The inputs a planner may fill only through a binding to an earlier task's output: the manifest's
    `planning.boundInputs` (08 §4.2). The one answer for check 15 and for the planner's prompt."""
    return list(dict.fromkeys(capability.declared_bound_inputs))


def bound_literals(task: PlanTask, capability: BoundFacts) -> list[str]:
    """The task's literal arguments that are bound inputs of its capability, in the order the task writes
    them: each is refused whatever its value (02 §9.3 check 15, `details.reason = "bound_input"`)."""
    bound = frozenset(bound_inputs(capability))
    return [name for name in task.input if name in bound]


def spelling(text: str) -> tuple[str, int]:
    """What two strings must share to be the same for grounding: the folded text and the number of characters
    of the NFC form. One function for every string check 15 compares — an entity's value, a key or an
    argument name against the request's strings, a schema `default`, a literal `inputDefaults` entry."""
    return fold(text), len(unicodedata.normalize("NFC", text))


def same_string(value: str, other: str) -> bool:
    return spelling(value) == spelling(other)


@dataclass(frozen=True)
class GroundValues:
    strings: frozenset[str]  # folded
    numbers: frozenset[Decimal]
    spellings: frozenset[tuple[str, int]]  # `spelling` of each string


def _number(value: object) -> Decimal | None:
    """A JSON number as a `Decimal`, compared by value (`5` equals `5.0`); None for anything else."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if isinstance(value, float):
        return Decimal(repr(value)) if math.isfinite(value) else None
    return Decimal(value)


def flatten_values(entities: Mapping[str, JsonValue]) -> GroundValues:
    """The values an entity can contribute: a scalar, each item of a list, each scalar field of an object (a
    date range gives its `start` and `end`), and each scalar field of an object in a list (several date
    ranges). Nothing deeper: an extractor's normalised value is never deeper than that."""
    strings: set[str] = set()
    numbers: set[Decimal] = set()
    spellings: set[tuple[str, int]] = set()

    def add(value: object) -> None:
        if isinstance(value, str):
            strings.add(fold(value))
            spellings.add(spelling(value))
        else:
            number = _number(value)
            if number is not None:
                numbers.add(number)

    def add_fields(value: object) -> None:
        if isinstance(value, dict):
            for field in value.values():
                add(field)

    for value in entities.values():
        if isinstance(value, list):
            for item in value:
                add(item)
                add_fields(item)
        else:
            add(value)
            add_fields(value)
    return GroundValues(frozenset(strings), frozenset(numbers), frozenset(spellings))


def _is_word(ch: str) -> bool:
    # Python's `\w`: a letter or digit of any script, or the underscore.
    return ch.isalnum() or ch == "_"


def _reading(part: str) -> Decimal | None:
    """An integer or a decimal with one dot; None for anything else (`1.2.3`, a comma)."""
    return Decimal(part) if _PLAIN.fullmatch(part) is not None else None


def _run_values(run: str) -> tuple[Decimal | None, list[Decimal]]:
    """A run's whole reading — the integer, the one-dot decimal or the grouped number — and, when it has
    commas, the reading of each comma-separated part (`5,10` is a list as well as not a grouped number)."""
    if "," not in run:
        return _reading(run), []
    whole = Decimal(run.replace(",", "")) if _GROUPED.fullmatch(run) is not None else None
    parts = [value for part in run.split(",") if (value := _reading(part)) is not None]
    return whole, parts


def number_tokens(text: str) -> frozenset[Decimal]:
    """The numbers in the user's words (05 §5.2).

    A run is `[0-9]+(?:[.,][0-9]+)*`, as long as it can be, not preceded by a word character or a dot and not
    followed by a word character. It gives its integer (`500`), its one-dot decimal (`12.50`, `3.14.` — the
    last dot is punctuation), or its grouped number (`1,000`, `1,234.56`: a first group of one to three
    digits, every later one of exactly three); with commas, each comma-separated part too (`5,10` gives 5 and
    10; `1,000` gives 1000, 1 and 0). A part with two dots (`1.2.3`) gives nothing. A run directly after `-`
    or U+2212 that is itself at the start or after whitespace, `(` or `[` also gives the negative of its
    whole reading (`below -5` gives 5 and -5). The hyphen is otherwise a boundary: `5-10` gives 5 and 10,
    `SKU-1042` gives 1042, `2025-12-01` gives 2025, 12 and 1. `Q2`, `v1.2`, `5th`, `1.5x`, `1e6`, `10k` and
    fullwidth digits give nothing. Linear in the text."""
    found: set[Decimal] = set()
    for match in _RUN.finditer(text, limit=len(text) + 1):
        start, end = match.span()
        before = text[start - 1] if start > 0 else ""
        after = text[end] if end < len(text) else ""
        if (before and (_is_word(before) or before == ".")) or (after and _is_word(after)):
            continue
        whole, parts = _run_values(text[start:end])
        found.update(parts)
        if whole is None:
            continue
        found.add(whole)
        if before in _SIGNS:
            ahead = text[start - 2] if start > 1 else ""
            if not ahead or ahead.isspace() or ahead in _BEFORE_SIGN:
                found.add(-whole)
    return frozenset(found)


def digit_strings(text: str) -> frozenset[str]:
    """The runs of the user's words that are digits alone — 1 to 32 ASCII digits, no dot or comma inside —
    under `number_tokens`' boundary rules, as written: what grounds an identifier the schema types as a string
    (`invoice 1042` grounds `"1042"`; `00123` is grounded by `00123` alone). Linear in the text."""
    found: set[str] = set()
    for match in _RUN.finditer(text, limit=len(text) + 1):
        start, end = match.span()
        before = text[start - 1] if start > 0 else ""
        after = text[end] if end < len(text) else ""
        if (before and (_is_word(before) or before == ".")) or (after and _is_word(after)):
            continue
        run = text[start:end]
        if _DIGITS.fullmatch(run) is not None:
            found.add(run)
    return frozenset(found)


@dataclass(frozen=True)
class Grounds:
    """A `PlanGrounding` worked out once: the entities' values, and the numbers of the user's words."""

    strings: frozenset[str]  # folded, kept for readers; matching reads `spellings`
    numbers: frozenset[Decimal]
    spellings: frozenset[tuple[str, int]]
    digits: frozenset[str]  # `digit_strings` of the user's words


def ground(grounding: PlanGrounding) -> Grounds:
    values = flatten_values(grounding.entities)
    return Grounds(
        values.strings,
        values.numbers | number_tokens(grounding.user_text),
        values.spellings,
        digit_strings(grounding.user_text),
    )


def _named(text: str, grounds: Grounds) -> bool:
    """A string the request gave: the same as one of the entities' strings."""
    return spelling(text) in grounds.spellings


def _same(value: object, other: object) -> bool:
    """Equal for grounding: strings by `same_string`, numbers by value, booleans and null only to
    themselves."""
    if isinstance(value, bool) or isinstance(other, bool):
        return isinstance(value, bool) and isinstance(other, bool) and value is other
    if value is None or other is None:
        return value is None and other is None
    if isinstance(value, str) or isinstance(other, str):
        return isinstance(value, str) and isinstance(other, str) and same_string(value, other)
    a, b = _number(value), _number(other)
    return a is not None and b is not None and a == b


def _is_closed(node: Any) -> bool:
    """The leaf's schema names every value it may take: `enum`, `const`, an `allOf` with a member that does
    (every member applies), or `anyOf`/`oneOf` branches that each do (or are null)."""
    if not isinstance(node, Mapping):
        return False
    if "enum" in node or "const" in node:
        return True
    every = node.get("allOf")
    if isinstance(every, list) and any(
        isinstance(b, Mapping) and ("enum" in b or "const" in b) for b in every
    ):
        return True
    for key in ("anyOf", "oneOf"):
        branches = node.get(key)
        if isinstance(branches, list) and branches:
            return all(
                isinstance(b, Mapping) and ("enum" in b or "const" in b or b.get("type") == "null")
                for b in branches
            )
    return False


def _closed_keys(node: Any) -> bool:
    names = node.get("propertyNames") if isinstance(node, Mapping) else None
    return _is_closed(names)


def _declared(node: Any, key: str) -> bool:
    props = node.get("properties") if isinstance(node, Mapping) else None
    return isinstance(props, Mapping) and key in props


def _default_at(default: JsonValue | None, has_default: bool, path: tuple[Segment, ...]) -> tuple[bool, Any]:
    """The literal `inputDefaults` entry's value at the leaf's path within the argument, if there is one. A
    `$ctx.…` string is never a value a planner may write, wherever it stands."""
    if not has_default:
        return False, None
    try:
        value = extract(default, path)
    except PathNotFound:
        return False, None
    if isinstance(value, str) and value.startswith(_CTX):
        return False, None
    return True, value


def _leaf_grounded(
    value: object,
    node: Any,
    *,
    free_text: bool,
    grounds: Grounds,
    default: tuple[bool, Any],
) -> bool:
    if free_text and isinstance(value, str) and len(value) <= FREE_TEXT_LIMIT:
        return True
    if isinstance(value, bool) or value is None or _is_closed(node):
        return True
    if isinstance(value, str):
        if _named(value, grounds):
            return True
        if _DIGITS.fullmatch(value) is not None and value in grounds.digits:
            return True
    else:
        number = _number(value)
        if number is not None and number in grounds.numbers:
            return True
    if isinstance(node, Mapping) and "default" in node and _same(value, node["default"]):
        return True
    has, literal = default
    return has and _same(value, literal)


def _argument_grounded(
    name: str,
    value: JsonValue,
    capability: GroundingFacts,
    grounds: Grounds,
    free: frozenset[str],
) -> bool:
    schema = capability.input_schema
    # An argument name the schema does not declare (an open root) is a value the planner chose, like a key.
    if not _declared(schema, name) and not (_closed_keys(schema) or _named(name, grounds)):
        return False
    arg_node = definite_child(schema, name) if schema is not None else None
    defaults = capability.input_defaults
    default = defaults.get(name)
    has_default = name in defaults and not (isinstance(default, str) and default.startswith(_CTX))
    stack: list[tuple[Any, Any, tuple[Segment, ...]]] = [(value, arg_node, ())]
    while stack:
        current, node, path = stack.pop()
        if isinstance(current, dict):
            for key, item in current.items():
                if not _declared(node, key) and not (_closed_keys(node) or _named(key, grounds)):
                    return False
                stack.append((item, definite_child(node, key), (*path, key)))
        elif isinstance(current, list):
            for index, item in enumerate(current):
                stack.append((item, definite_child(node, index), (*path, index)))
        elif not _leaf_grounded(
            current,
            node,
            free_text=name in free,
            grounds=grounds,
            default=_default_at(default, has_default, path),
        ):
            return False
    return True


def ungrounded_arguments(
    task: PlanTask, capability: GroundingFacts, grounding: PlanGrounding | Grounds
) -> list[str]:
    """The top-level arguments of the task's literal `input` with a leaf that came from nowhere in the
    request, in the order the task writes them. Arguments given through a binding are not literals and are not
    examined; a literal for a bound input is not either — `bound_literals` reports it, whatever its value."""
    grounds = ground(grounding) if isinstance(grounding, PlanGrounding) else grounding
    free = frozenset(free_text_inputs(capability))
    bound = frozenset(bound_inputs(capability))
    return [
        name
        for name, value in task.input.items()
        if name not in bound and not _argument_grounded(name, value, capability, grounds, free)
    ]
