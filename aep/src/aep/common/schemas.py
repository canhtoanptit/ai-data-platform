"""Validating data against a pack's JSON Schema without handing the pack a backtracking engine.

`jsonschema` evaluates `pattern` and `patternProperties` with Python's `re`, which backtracks: a pack
schema with `(a+)+$` would stall the event loop on a short input. `PackSchemaValidator` is the Draft
2020-12 validator with those two keywords evaluated by `aep.common.patterns` (RE2, linear time), so every
instance of a pack's schema (a tool's arguments, its output, an agent's answer) is checked with it, never
with the stock validator. `format` is an annotation here, as the documents have it: no format checker is
enabled, so none runs anything on the instance.
"""

from collections.abc import Iterator, Sequence
from functools import lru_cache
from typing import Any

from jsonschema import Draft202012Validator, validators
from jsonschema.exceptions import SchemaError, ValidationError

from aep.common.patterns import CompiledPattern, PatternError, compile_pattern

__all__ = [
    "MAX_PATTERN_PROPERTIES",
    "PackSchemaValidator",
    "SchemaViolation",
    "check_pack_schema",
    "resolve_local_refs",
    "validate_instance",
    "validate_with_unknowns",
    "walk_schema",
]

# A schema node holds at most this many `patternProperties` (checked at pack validation): each key of an
# instance is tried against every one of them.
MAX_PATTERN_PROPERTIES = 64
# Bounds on following a schema's local references (`#/$defs/…`): how many may be open along one path, and how
# many nodes the resolved copy may hold. Past either, a reference is left as written (a reader is uncertain).
MAX_REF_DEPTH = 16
MAX_RESOLVED_NODES = 20_000
# Keywords whose values are data, not schemas: never searched for `$ref`.
_DATA_KEYWORDS = frozenset({"const", "enum", "default", "examples", "$defs", "definitions"})
# Keywords that apply a subschema to the same instance: where an argument's own schema may also be written.
_SAME_INSTANCE = ("allOf", "anyOf", "oneOf", "not", "if", "then", "else")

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
    if not validator.is_type(instance, "object") or value is True or value == {}:
        return  # every extra key is admitted: nothing to find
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


def _pointer_target(root: Any, ref: str) -> Any:
    """The node a local reference (`#`, `#/$defs/x`) points at in `root`, or None."""
    if ref == "#":
        return root
    if not ref.startswith("#/"):
        return None
    node = root
    for raw in ref[2:].split("/"):
        part = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            return None
    return node


def resolve_local_refs(schema: Any) -> Any:
    """`schema` with its local references (`#/$defs/…`, `#/definitions/…`) followed: each replaced by what it
    points at — merged with the keywords beside it when none is repeated, else beside it as `allOf` — so a
    reader that looks at a node's own keywords (a closed list, `format: uri`, a type) sees them. Finite and
    bounded: a reference already open along the path (a recursive schema), more than `MAX_REF_DEPTH` open
    at once, or a copy past `MAX_RESOLVED_NODES` nodes leaves the reference as written, where a reader is
    uncertain, as before. The input is not changed."""
    if not isinstance(schema, dict):
        return schema
    budget = [MAX_RESOLVED_NODES]

    def walk(node: Any, open_refs: tuple[str, ...]) -> Any:
        if budget[0] <= 0:
            return node
        budget[0] -= 1
        if isinstance(node, list):
            return [walk(item, open_refs) for item in node]
        if not isinstance(node, dict):
            return node
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#"):
            target = _pointer_target(schema, ref)
            if isinstance(target, dict) and ref not in open_refs and len(open_refs) < MAX_REF_DEPTH:
                resolved = walk(target, (*open_refs, ref))
                siblings = {k: walk(v, open_refs) for k, v in node.items() if k != "$ref"}
                if not isinstance(resolved, dict) or "$ref" in resolved:
                    return node
                if not siblings.keys() & resolved.keys():
                    return {**resolved, **siblings}
                return {**siblings, "allOf": [*siblings.get("allOf", []), resolved]}
            return node
        return {k: (v if k in _DATA_KEYWORDS else walk(v, open_refs)) for k, v in node.items()}

    return walk(schema, ())


def _relaxed(node: Any, names: frozenset[str]) -> Any:
    """A copy of `node` in which each of `names` is an argument whose value is not known: its schema under
    `properties` is `true` at this level and in the subschemas that apply to the same object."""
    if not isinstance(node, dict):
        return node
    out = dict(node)
    props = node.get("properties")
    if isinstance(props, dict):
        out["properties"] = {k: (True if k in names else v) for k, v in props.items()}
    for key in _SAME_INSTANCE:
        value = node.get(key)
        if isinstance(value, list):
            out[key] = [_relaxed(v, names) for v in value]
        elif isinstance(value, dict):
            out[key] = _relaxed(value, names)
    return out


def _mentions(node: Any, unknown: frozenset[str]) -> bool:
    """Whether a subschema may constrain the value of an unknown argument: it names one under `properties`,
    or holds `patternProperties` or an `additionalProperties` schema, which may apply to one."""
    for _, sub in walk_schema(node):
        props = sub.get("properties")
        if isinstance(props, dict) and unknown & props.keys():
            return True
        if "patternProperties" in sub or isinstance(sub.get("additionalProperties"), dict):
            return True
    return False


def _uncertain(schema: Any, schema_path: Sequence[Any], unknown: frozenset[str]) -> bool:
    """Whether the verdict a keyword reached may turn on an unknown argument's value: on the way to it, a
    `not`, a `oneOf` or an `if` whose subschema may constrain one (relaxing a value inside those can turn a
    pass into a failure), or a `then`/`else` whose `if` may."""
    node = schema
    for key in schema_path:
        if isinstance(node, dict):
            if key in ("not", "oneOf", "if") and _mentions(node.get(key), unknown):
                return True
            if key in ("then", "else") and _mentions(node.get("if"), unknown):
                return True
            node = node.get(key)
        elif isinstance(node, list) and isinstance(key, int) and 0 <= key < len(node):
            node = node[key]
        else:
            return False
    return False


def validate_with_unknowns(schema: Any, literal: Any, unknown: frozenset[str]) -> list[SchemaViolation]:
    """The ways the literal arguments certainly break `schema`, when the arguments in `unknown` — bound to
    another task's output, or filled at preflight — will be present with values not known yet (05 §7: the
    invoker validates the resolved arguments). They count as present wherever the schema asks for them
    (`required`, `anyOf` of `required`, `minProperties`, `dependentRequired`, `if`/`then`). Nothing is said of
    their values: their schemas are `true` here, a violation under one of them is dropped, and so is a
    verdict that may turn on one (`_uncertain`; an `enum` or `const` over the whole object)."""
    if not isinstance(literal, dict) or not unknown:
        return validate_instance(schema, literal)
    absent = frozenset(name for name in unknown if name not in literal)
    if not absent:
        return validate_instance(schema, literal)
    instance = {**literal, **dict.fromkeys(absent)}
    out = []
    errors = PackSchemaValidator(_relaxed(schema, absent)).iter_errors(instance)
    for err in sorted(errors, key=lambda e: list(map(str, e.path))):
        path = list(err.absolute_path)
        if path and path[0] in absent:
            continue
        if not path and err.validator in ("enum", "const"):
            continue
        if _uncertain(schema, list(err.absolute_schema_path), absent):
            continue
        where = "/" + "/".join(str(p) for p in path)
        message = err.message if err.validator == "pattern" else f"does not satisfy `{err.validator}`"
        out.append(SchemaViolation(where, message))
    return out


def check_pack_schema(schema: Any) -> list[str]:
    """Why `schema` may not be used: not a valid Draft 2020-12 schema, a regular expression in it (`pattern`,
    a `patternProperties` key) that RE2 does not accept, or a node with more than `MAX_PATTERN_PROPERTIES`
    `patternProperties`. Empty when it may."""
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
        if isinstance(pp, dict) and len(pp) > MAX_PATTERN_PROPERTIES:
            problems.append(
                f"{path}/patternProperties: {len(pp)} patterns; "
                f"a schema node has at most {MAX_PATTERN_PROPERTIES}"
            )
        for where, source in sources:
            try:
                compile_pattern(source)
            except PatternError as exc:
                problems.append(f"{where or '/'}: {exc}")
    return problems
