"""Reading JSON Schemas the way the validator's rules need to, and nothing more."""

import json
from collections.abc import Mapping
from typing import Any

from aep.common.schemas import walk_schema

Schema = Mapping[str, Any]
_SCALARS = {"string", "integer", "number", "boolean"}


def deref(node: Any, root: Schema, depth: int = 0) -> Any:
    """Follow a local `#/...` reference; a pack's cross-file references are already inlined."""
    while isinstance(node, Mapping) and isinstance(node.get("$ref"), str) and depth < 20:
        ref: str = node["$ref"]
        if not ref.startswith("#"):
            return node
        target: Any = root
        for part in ref[1:].lstrip("/").split("/"):
            if part == "":
                continue
            part = part.replace("~1", "/").replace("~0", "~")
            if isinstance(target, Mapping) and part in target:
                target = target[part]
            else:
                return {}
        node = target
        depth += 1
    return node


def props(schema: Schema | None, root: Schema | None = None) -> dict[str, Any]:
    if schema is None:
        return {}
    s = deref(schema, root or schema)
    p = s.get("properties") if isinstance(s, Mapping) else None
    return dict(p) if isinstance(p, Mapping) else {}


def required(schema: Schema | None) -> list[str]:
    if schema is None:
        return []
    r = schema.get("required")
    return [x for x in r if isinstance(x, str)] if isinstance(r, list) else []


def types_of(schema: Any, root: Schema) -> set[str]:
    s = deref(schema, root)
    if not isinstance(s, Mapping):
        return set()
    t = s.get("type")
    if isinstance(t, str):
        return {t}
    if isinstance(t, list):
        return {x for x in t if isinstance(x, str)}
    return set()


def at_path(schema: Schema | None, path: str, root: Schema | None = None) -> Any | None:
    """The subschema at a dotted path (`a.b`, a number steps into `items`); None when it does not resolve."""
    if schema is None:
        return None
    top = root or schema
    node: Any = deref(schema, top)
    for part in [p for p in path.split(".") if p]:
        node = deref(node, top)
        if not isinstance(node, Mapping):
            return None
        if part.isdigit() and "items" in node:
            node = node["items"]
        elif part in props(node, top):
            node = props(node, top)[part]
        else:
            return None
    return deref(node, top)


def is_scalar_schema(node: Any, root: Schema) -> bool:
    ts = types_of(node, root)
    return bool(ts) and ts <= _SCALARS | {"null"} and ts != {"null"}


def is_scalar_or_scalar_array(node: Any, root: Schema) -> bool:
    if is_scalar_schema(node, root):
        return True
    s = deref(node, root)
    if isinstance(s, Mapping) and "array" in types_of(s, root):
        return is_scalar_schema(s.get("items"), root)
    return False


def canonical(schema: Any) -> str:
    return json.dumps(schema, sort_keys=True, separators=(",", ":"))


def _number(value: Any, default: float) -> float:
    # A schema with `minLength: "x"` is V4's to report; generating an example from it must not crash.
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else default


def example(schema: Any, root: Schema, depth: int = 0) -> Any:
    """An instance of the schema for rendering templates: `examples[0]`, else a dummy of the right type."""
    s = deref(schema, root)
    if not isinstance(s, Mapping) or depth > 6:
        return "x"
    ex = s.get("examples")
    if isinstance(ex, list) and ex:
        return ex[0]
    if "const" in s:
        return s["const"]
    if isinstance(s.get("enum"), list) and s["enum"]:
        return s["enum"][0]
    if "default" in s:
        return s["default"]
    ts = types_of(s, root) - {"null"}
    t = sorted(ts)[0] if ts else "string"
    if t == "object":
        return {k: example(v, root, depth + 1) for k, v in props(s, root).items()}
    if t == "array":
        return [example(s.get("items", {}), root, depth + 1)]
    if t == "integer":
        return max(1, int(_number(s.get("minimum"), 1)))
    if t == "number":
        return max(1.0, float(_number(s.get("minimum"), 1.0)))
    if t == "boolean":
        return True
    return "x" * max(1, min(int(_number(s.get("minLength"), 1)), 1000))


def walk(schema: Schema, path: str = "") -> list[tuple[str, Mapping[str, Any]]]:
    """Every schema in the document with its JSON-pointer-ish path, root first."""
    return [(p, node) for p, node in walk_schema(schema, path)]


def is_closed_schema(schema: Any, *, ignore: tuple[str, ...] = ("cited_calls",)) -> bool:
    """Closed by an allow-list (08 §12, SF29): true only for what is recognised, false for anything else.

    The root is an object with `properties` and `additionalProperties: false`; each property is a boolean,
    an enum of at most 50 scalars or a const, an integer whose range is at most 100, an array of unique enum
    values, or such an object. Everything else — a free string, a number, null, any `format`, `$ref`, `oneOf`,
    `anyOf`, `allOf`, `not`, `if`, `patternProperties`, a list of types, an empty schema — is not closed.
    """
    return _closed_object(schema, ignore)


_REFUSED = {"$ref", "oneOf", "anyOf", "allOf", "not", "if", "patternProperties", "format"}


def _closed_object(node: Any, ignore: tuple[str, ...], *, root: bool = True) -> bool:
    if not isinstance(node, Mapping) or _REFUSED & set(node) or node.get("type") != "object":
        return False
    p = node.get("properties")
    if not isinstance(p, Mapping) or node.get("additionalProperties") is not False:
        return False
    return all(_closed_property(sub, ignore) for name, sub in p.items() if not (root and name in ignore))


def _closed_enum(node: Mapping[str, Any]) -> bool:
    values = node.get("enum")
    return (
        isinstance(values, list)
        and 0 < len(values) <= 50
        and all(v is None or isinstance(v, str | int | float | bool) for v in values)
        and None not in values
    )


def _closed_property(node: Any, ignore: tuple[str, ...]) -> bool:
    if not isinstance(node, Mapping) or _REFUSED & set(node):
        return False
    t = node.get("type")
    if "const" in node and t is None:
        return isinstance(node["const"], str | int | float | bool)
    if "enum" in node:
        return _closed_enum(node) and (t is None or isinstance(t, str))
    if t == "boolean":
        return True
    if t == "integer":
        lo, hi = node.get("minimum"), node.get("maximum")
        return (
            isinstance(lo, int | float)
            and isinstance(hi, int | float)
            and not isinstance(lo, bool)
            and not isinstance(hi, bool)
            and hi - lo <= 100
        )
    if t == "array":
        items = node.get("items")
        return (
            node.get("uniqueItems") is True
            and isinstance(items, Mapping)
            and "enum" in items
            and _closed_enum(items)
        )
    if t == "object":
        return _closed_object(node, ignore, root=False)
    return False
