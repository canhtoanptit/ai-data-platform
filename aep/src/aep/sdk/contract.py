"""Does a tool's Pydantic model agree with the JSON Schema its manifest names? (08 §12, rule C2)

The comparison is over what a caller can observe: which properties exist, which are required and which JSON
types each accepts — after the normalisation the specification names (drop `title`, sort `required`, inline
`$defs`). `description`, `default`, `format`, `examples` and the like are not compared: they do not change
which instances are accepted in a way a caller's argument or a result's consumer depends on.

The functions are pure and import nothing but the standard library, so they serve two callers: the
pack's own test (`assert_tool_contract`, which has the real model and asks Pydantic for its schema) and the
validator, which must not run a pack's code and builds the same shape of schema by reading the source.
"""

from collections.abc import Mapping
from typing import Any

__all__ = ["compare_schemas", "normalise_schema"]

_ANY = "any"
_MAX_DEPTH = 12


def _json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object"


def _resolve(node: Any, defs: Mapping[str, Any], depth: int) -> Any:
    """Inline `#/$defs/<name>` references and drop `title`; a recursive model stops at `_MAX_DEPTH`."""
    if depth > _MAX_DEPTH:
        return {}
    if isinstance(node, list):
        return [_resolve(item, defs, depth) for item in node]
    if not isinstance(node, dict):
        return node
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/") and ref[8:] in defs:
        merged = {**defs[ref[8:]], **{k: v for k, v in node.items() if k != "$ref"}}
        return _resolve(merged, defs, depth + 1)
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in ("title", "$defs", "$schema", "$id"):
            continue
        # Property names are data, not keywords: a property called `title` must survive.
        if key == "properties" and isinstance(value, dict):
            out[key] = {name: _resolve(sub, defs, depth) for name, sub in value.items()}
        elif key == "required" and isinstance(value, list):
            out[key] = sorted(str(item) for item in value)
        else:
            out[key] = _resolve(value, defs, depth)
    return out


def normalise_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """The schema with `$defs` inlined, `title` dropped and `required` sorted."""
    defs = schema.get("$defs", {})
    resolved = _resolve(dict(schema), defs if isinstance(defs, dict) else {}, 0)
    return resolved if isinstance(resolved, dict) else {}


def _types(node: Mapping[str, Any]) -> frozenset[str]:
    declared = node.get("type")
    if isinstance(declared, str):
        return frozenset({declared})
    if isinstance(declared, list):
        return frozenset(str(item) for item in declared)
    if "enum" in node and isinstance(node["enum"], list):
        return frozenset(_json_type(item) for item in node["enum"])
    if "const" in node:
        return frozenset({_json_type(node["const"])})
    for key in ("anyOf", "oneOf"):
        branches = node.get(key)
        if isinstance(branches, list) and branches:
            found: set[str] = set()
            for branch in branches:
                found |= _types(branch) if isinstance(branch, dict) else {_ANY}
            return frozenset(found)
    return frozenset({_ANY})


def _compare(
    a: Mapping[str, Any], b: Mapping[str, Any], path: str, out: list[str], names: tuple[str, str]
) -> None:
    left, right = names
    ta, tb = _types(a), _types(b)
    if ta != tb:
        out.append(f"{path or '/'}: type {sorted(ta)} in the {left}, {sorted(tb)} in the {right}")
        return
    # Object members, wherever the object is: directly, or one branch of a nullable union.
    pa, pb = _members(a), _members(b)
    if pa is not None and pb is not None:
        for name in sorted(set(pa) - set(pb)):
            out.append(f"{path}/{name}: in the {left} only")
        for name in sorted(set(pb) - set(pa)):
            out.append(f"{path}/{name}: in the {right} only")
        for name in sorted(set(pa) & set(pb)):
            _compare(pa[name], pb[name], f"{path}/{name}", out, names)
        ra, rb = _required(a), _required(b)
        if ra != rb:
            out.append(f"{path or '/'}: required {sorted(ra)} in the {left}, {sorted(rb)} in the {right}")
    ia, ib = _items(a), _items(b)
    if ia is not None and ib is not None:
        _compare(ia, ib, f"{path}[]", out, names)


def _branches(node: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    found = [node]
    for key in ("anyOf", "oneOf"):
        branches = node.get(key)
        if isinstance(branches, list):
            found += [b for b in branches if isinstance(b, dict)]
    return found


def _members(node: Mapping[str, Any]) -> Mapping[str, Mapping[str, Any]] | None:
    for part in _branches(node):
        props = part.get("properties")
        if isinstance(props, dict):
            return {k: v for k, v in props.items() if isinstance(v, dict)}
    return None


def _required(node: Mapping[str, Any]) -> frozenset[str]:
    for part in _branches(node):
        if isinstance(part.get("properties"), dict):
            req = part.get("required", [])
            return frozenset(str(r) for r in req) if isinstance(req, list) else frozenset()
    return frozenset()


def _items(node: Mapping[str, Any]) -> Mapping[str, Any] | None:
    for part in _branches(node):
        items = part.get("items")
        if isinstance(items, dict):
            return items
    return None


def compare_schemas(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    *,
    names: tuple[str, str] = ("model", "manifest"),
) -> list[str]:
    """Why two schemas are not equivalent, one line per difference; empty when they are."""
    out: list[str] = []
    _compare(normalise_schema(left), normalise_schema(right), "", out, names)
    return out
