"""Validating data against a pack's JSON Schema without handing the pack a backtracking engine.

`jsonschema` evaluates `pattern` and `patternProperties` with Python's `re`, which backtracks: a pack
schema with `(a+)+$` would stall the event loop on a short input. `PackSchemaValidator` is the Draft
2020-12 validator with those two keywords evaluated by `aep.common.patterns` (RE2, linear time), so every
instance of a pack's schema (a tool's arguments, its output, an agent's answer) is checked with it, never
with the stock validator. `format` is an annotation here, as the documents have it: no format checker is
enabled, so none runs anything on the instance.
"""

from collections.abc import Iterator
from functools import lru_cache
from typing import Any

from jsonschema import Draft202012Validator, validators
from jsonschema.exceptions import SchemaError, ValidationError

from aep.common.patterns import CompiledPattern, PatternError, compile_pattern

__all__ = [
    "PackSchemaValidator",
    "SchemaViolation",
    "check_pack_schema",
    "validate_instance",
    "walk_schema",
]

_MAP_KEYWORDS = ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas")
_ONE_KEYWORDS = (
    "items",
    "additionalProperties",
    "not",
    "if",
    "then",
    "else",
    "contains",
    "propertyNames",
    "unevaluatedProperties",
    "unevaluatedItems",
)
_LIST_KEYWORDS = ("anyOf", "oneOf", "allOf", "prefixItems")


def walk_schema(schema: Any, path: str = "") -> list[tuple[str, dict[str, Any]]]:
    """Every subschema of the document, root first, following only structure inside the document."""
    if not isinstance(schema, dict):
        return []
    found: list[tuple[str, dict[str, Any]]] = [(path, schema)]
    for key in _MAP_KEYWORDS:
        value = schema.get(key)
        if isinstance(value, dict):
            for name, sub in value.items():
                found += walk_schema(sub, f"{path}/{key}/{name}")
    for key in _ONE_KEYWORDS:
        found += walk_schema(schema.get(key), f"{path}/{key}")
    for key in _LIST_KEYWORDS:
        value = schema.get(key)
        if isinstance(value, list):
            for i, sub in enumerate(value):
                found += walk_schema(sub, f"{path}/{key}/{i}")
    return found


@lru_cache(maxsize=2048)
def _compiled(source: str) -> CompiledPattern:
    # Compiled once per distinct source, however many instances are checked against it.
    return compile_pattern(source)


def _matches(source: str, text: str) -> bool:
    try:
        return _compiled(source).search(text) is not None
    except PatternError:
        return False  # `check_pack_schema` refuses the schema; an instance can never satisfy it


def _pattern(validator: Any, value: Any, instance: Any, schema: Any) -> Iterator[ValidationError]:
    if validator.is_type(instance, "string") and not _matches(value, instance):
        yield ValidationError(f"does not match the pattern {value!r}")


def _pattern_properties(validator: Any, value: Any, instance: Any, schema: Any) -> Iterator[ValidationError]:
    if not validator.is_type(instance, "object"):
        return
    for source, subschema in value.items():
        for key, sub_instance in instance.items():
            if _matches(source, key):
                yield from validator.descend(sub_instance, subschema, path=key, schema_path=source)


def _additional_properties(
    validator: Any, value: Any, instance: Any, schema: Any
) -> Iterator[ValidationError]:
    # The stock keyword finds "additional" keys with `re.search` over `patternProperties`: it must not run.
    if not validator.is_type(instance, "object"):
        return
    declared = schema.get("properties", {})
    patterns = schema.get("patternProperties", {})
    extras = [key for key in instance if key not in declared and not any(_matches(p, key) for p in patterns)]
    if validator.is_type(value, "object"):
        for key in extras:
            yield from validator.descend(instance[key], value, path=key)
    elif value is False and extras:
        yield ValidationError(f"additional properties are not allowed ({len(extras)} unexpected)")


def _unsupported(validator: Any, value: Any, instance: Any, schema: Any) -> Iterator[ValidationError]:
    yield ValidationError("is not supported in a pack schema")


PackSchemaValidator = validators.extend(  # type: ignore[no-untyped-call]  # jsonschema's `extend` is untyped
    Draft202012Validator,
    {
        "pattern": _pattern,
        "patternProperties": _pattern_properties,
        "additionalProperties": _additional_properties,
        # Stock evaluation runs `re.search` over every `patternProperties` in the schema tree; a pack schema
        # says `additionalProperties` instead (rule V4 asks for it on every object).
        "unevaluatedProperties": _unsupported,
    },
)


class SchemaViolation:
    """Where an instance broke its schema, and which keyword: never the value that did."""

    def __init__(self, path: str, message: str) -> None:
        self.path, self.message = path, message

    def __repr__(self) -> str:
        return f"SchemaViolation({self.path!r}, {self.message!r})"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, SchemaViolation) and (self.path, self.message) == (other.path, other.message)


def validate_instance(schema: Any, instance: Any) -> list[SchemaViolation]:
    """All the ways `instance` breaks `schema`. The messages name the keyword, not the offending value:
    an argument or an answer may hold personal data or a secret, and these messages are logged."""
    out = []
    for err in sorted(
        PackSchemaValidator(schema).iter_errors(instance), key=lambda e: list(map(str, e.path))
    ):
        path = "/" + "/".join(str(p) for p in err.absolute_path)
        message = err.message if err.validator == "pattern" else f"does not satisfy `{err.validator}`"
        out.append(SchemaViolation(path, message))
    return out


def check_pack_schema(schema: Any) -> list[str]:
    """Why `schema` may not be used: not a valid Draft 2020-12 schema, or a regular expression in it
    (`pattern`, a `patternProperties` key) that RE2 does not accept. Empty when it may."""
    try:
        PackSchemaValidator.check_schema(schema)
    except SchemaError as exc:
        return [f"not a valid draft 2020-12 schema: {exc.message}"]
    problems = []
    for path, node in walk_schema(schema):
        if "unevaluatedProperties" in node:
            problems.append(
                f"{path}/unevaluatedProperties: not supported in a pack schema; use additionalProperties"
            )
        sources = [(f"{path}/pattern", node["pattern"])] if isinstance(node.get("pattern"), str) else []
        pp = node.get("patternProperties")
        sources += [(f"{path}/patternProperties/{k}", k) for k in pp] if isinstance(pp, dict) else []
        for where, source in sources:
            try:
                compile_pattern(source)
            except PatternError as exc:
                problems.append(f"{where or '/'}: {exc}")
    return problems
