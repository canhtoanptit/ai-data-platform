"""Paths into a task's output (02 §9.2): `$`, `$.total`, `$.rows[0].team`.

A path is data, not an expression: `$` then zero or more `.name` or `[index]` segments — no wildcard, no
filter, no expression, and no library that would read one. A name is what the capability invoker follows
(`[A-Za-z_][A-Za-z0-9_]*`), so a path the validator accepts is one the invoker can walk.

- `parse_path(text)` — the segments, or `PathError`. A hand-written scanner: linear, no pattern engine.
- `extract(value, path)` — the value at the path, or `PathNotFound`. No coercion: a name never reads a list,
  an index never reads an object.
- `resolve_in_schema(schema, path)` — where the path lands in a JSON Schema (05 §5.2): `found` (with the
  node), `unknown_allowed` (the path enters an object that allows keys it does not declare, or a schema
  that says nothing), or `invalid` (the schema rules it out). `properties` for `.name`, `items` for `[n]`.
- `definite_child(node, segment)` — the one schema a value's member must satisfy when that can be told without
  choosing between branches, or None: what the content scan and the grounding check read (checks 13, 15).

Nothing here recurses on the length of a path, and the one recursion — into `anyOf`, `oneOf` and `allOf` — is
bounded, so a hostile path or a deep schema is answered, never a `RecursionError`.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Final, Literal

from aep.common.patterns import CompiledPattern, PatternError, compile_pattern

__all__ = [
    "PathError",
    "PathNotFound",
    "Resolved",
    "Segment",
    "definite_child",
    "extract",
    "parse_path",
    "pointer",
    "resolve_in_schema",
]

Segment = str | int

# An index longer than this is not a position in any output that can be stored (and `int` of thousands of
# digits is refused by Python itself).
MAX_INDEX_DIGITS: Final = 18
# How deep `anyOf` / `oneOf` / `allOf` may nest on the way down a path before the schema is not followed.
_MAX_BRANCH_DEPTH: Final = 16


class PathError(ValueError):
    """Not a path of the grammar. The message names the position, never the text."""


class PathNotFound(LookupError):
    """The value has nothing at the path."""


def _name_start(ch: str) -> bool:
    return ch == "_" or "a" <= ch <= "z" or "A" <= ch <= "Z"


def _name_char(ch: str) -> bool:
    return _name_start(ch) or "0" <= ch <= "9"


def parse_path(text: str) -> tuple[Segment, ...]:
    if not isinstance(text, str) or not text.startswith("$"):
        raise PathError("a path begins with $")
    segments: list[Segment] = []
    i, n = 1, len(text)
    while i < n:
        ch = text[i]
        if ch == ".":
            start = i + 1
            if start >= n or not _name_start(text[start]):
                raise PathError(f"a name must follow the dot at position {i}")
            end = start + 1
            while end < n and _name_char(text[end]):
                end += 1
            segments.append(text[start:end])
            i = end
        elif ch == "[":
            start = end = i + 1
            while end < n and "0" <= text[end] <= "9":
                end += 1
            if end == start or end >= n or text[end] != "]":
                raise PathError(f"an index is digits in brackets, at position {i}")
            if end - start > MAX_INDEX_DIGITS:
                raise PathError(f"the index at position {i} is too long")
            segments.append(int(text[start:end]))
            i = end + 1
        else:
            raise PathError(f"a segment begins with . or [, at position {i}")
    return tuple(segments)


def _segments(path: str | Sequence[Segment]) -> tuple[Segment, ...]:
    return parse_path(path) if isinstance(path, str) else tuple(path)


def extract(value: Any, path: str | Sequence[Segment]) -> Any:
    """The value at `path`; `PathNotFound` when there is none. Not a copy."""
    current = value
    for segment in _segments(path):
        if isinstance(segment, bool):
            raise PathNotFound("not a segment")
        if isinstance(segment, int):
            if not isinstance(current, list) or segment >= len(current):
                raise PathNotFound("no such index")
            current = current[segment]
        else:
            if not isinstance(current, dict) or segment not in current:
                raise PathNotFound("no such name")
            current = current[segment]
    return current


def pointer(segments: Sequence[Segment]) -> str:
    """The JSON-pointer spelling of segments, for a message: `/rows/0/team`."""
    return "/" + "/".join(str(s) for s in segments) if segments else "/"


# ------------------------------------------------------------------------------------------- the schema walk


@dataclass(frozen=True)
class Resolved:
    outcome: Literal["found", "unknown_allowed", "invalid"]
    node: Mapping[str, Any] | None = None  # the schema at the path, when `found`
    # The walk went through `anyOf`/`oneOf`/`allOf`: `node` is one reading of the path, not the only one.
    branched: bool = False


_UNKNOWN: Final = Resolved("unknown_allowed")
_INVALID: Final = Resolved("invalid")
_BRANCHING: Final = ("anyOf", "oneOf", "allOf")


def _types(node: Mapping[str, Any]) -> set[str]:
    declared = node.get("type")
    if isinstance(declared, str):
        return {declared}
    if isinstance(declared, list):
        return {t for t in declared if isinstance(t, str)}
    return set()


# Large enough that every pattern of the schemas one validation reads is compiled once: 64 per node (the cap
# `check_pack_schema` holds a pack to) for dozens of nodes.
@lru_cache(maxsize=8192)
def _compiled(source: str) -> CompiledPattern | None:
    try:
        return compile_pattern(source)
    except PatternError:
        return None  # pack validation refuses such a schema; here it simply admits nothing


def _pattern_child(node: Mapping[str, Any], name: str) -> Any:
    """The `patternProperties` schema a name matches, or None. The patterns are the pack's and run on RE2."""
    patterns = node.get("patternProperties")
    if not isinstance(patterns, Mapping):
        return None
    for source, sub in patterns.items():
        compiled = _compiled(source) if isinstance(source, str) else None
        if compiled is not None and compiled.search(name) is not None:
            return sub
    return None


def _step(node: Mapping[str, Any], segment: Segment) -> Any:
    """One step down the node's own keywords: the child schema, or a `Resolved` that ends the walk."""
    types = _types(node)
    if isinstance(segment, str):
        if types and "object" not in types:
            return _INVALID
        props = node.get("properties")
        if isinstance(props, Mapping) and segment in props:
            return props[segment]
        by_pattern = _pattern_child(node, segment)
        if by_pattern is not None:
            return by_pattern
        extra = node.get("additionalProperties", True)
        if extra is False:
            return _INVALID
        if isinstance(extra, Mapping):
            return extra
        return _UNKNOWN
    if types and "array" not in types:
        return _INVALID
    max_items = node.get("maxItems")
    if isinstance(max_items, int) and not isinstance(max_items, bool) and segment >= max_items:
        return _INVALID
    prefix = node.get("prefixItems")
    if isinstance(prefix, list) and segment < len(prefix):
        return prefix[segment]
    items = node.get("items", True)
    if items is False:
        return _INVALID
    if isinstance(items, Mapping):
        return items
    return _UNKNOWN


def _best(results: Sequence[Resolved]) -> Resolved:
    """`anyOf` / `oneOf`: the path is as good as the best branch."""
    for outcome in ("found", "unknown_allowed"):
        for r in results:
            if r.outcome == outcome:
                return r
    return _INVALID


def _all(results: Sequence[Resolved]) -> Resolved:
    """Every part must admit the path (`allOf`, and a node's own keywords beside its branches)."""
    if any(r.outcome == "invalid" for r in results):
        return _INVALID
    return next((r for r in results if r.outcome == "found"), _UNKNOWN)


def _resolve(node: Any, segments: tuple[Segment, ...], i: int, depth: int) -> Resolved:
    while True:
        if node is True:
            return _UNKNOWN
        if not isinstance(node, Mapping):
            return _INVALID
        if i == len(segments):
            return Resolved("found", node)
        if any(isinstance(node.get(k), list) for k in _BRANCHING):
            if depth >= _MAX_BRANCH_DEPTH:
                return _INVALID
            child = _step(node, segments[i])
            parts = [child if isinstance(child, Resolved) else _resolve(child, segments, i + 1, depth + 1)]
            for key in ("anyOf", "oneOf"):
                branches = node.get(key)
                if isinstance(branches, list):
                    parts.append(_best([_resolve(b, segments, i, depth + 1) for b in branches]))
            every = node.get("allOf")
            if isinstance(every, list):
                parts.extend(_resolve(b, segments, i, depth + 1) for b in every)
            result = _all(parts)
            return Resolved(result.outcome, result.node, branched=True)
        child = _step(node, segments[i])
        if isinstance(child, Resolved):
            return child
        node, i = child, i + 1


def resolve_in_schema(schema: Any, path: str | Sequence[Segment]) -> Resolved:
    """Where `path` lands in `schema`. A path that does not parse is `invalid`."""
    try:
        segments = _segments(path)
    except PathError:
        return _INVALID
    return _resolve(schema, segments, 0, 0)


def definite_child(node: Any, segment: Segment) -> Mapping[str, Any] | None:
    """The schema a member of a value must satisfy, when the node says so without branches: `properties`,
    `patternProperties`, an `additionalProperties` schema, `prefixItems`, `items`. None otherwise — a reader
    that needs certainty (is this field `format: uri`? is it a closed list?) then assumes nothing."""
    if not isinstance(node, Mapping) or any(k in node for k in _BRANCHING):
        return None
    child = _step(node, segment)
    return child if isinstance(child, Mapping) else None
