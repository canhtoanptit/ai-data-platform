"""The contract of one registry item (ADR-004, 08 §14): a hash to compare versions by, and the structural
test for whether a difference could break a caller or a pinned plan."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from aep.common.hashing import canonical_json, sha256_hex

_TIERS = ("R0", "R1", "R2", "R3", "R4")


@dataclass(frozen=True)
class Contract:
    """What an item promises: its spec and its resolved schemas."""

    spec: Mapping[str, Any]
    input_schema: Mapping[str, Any] | None = None
    output_schema: Mapping[str, Any] | None = None


def contract_hash(
    spec: Mapping[str, Any], input_schema: Mapping[str, Any] | None, output_schema: Mapping[str, Any] | None
) -> str:
    """SHA-256 over the canonical spec plus the resolved schemas; wording belongs to the spec too, so a
    description change moves the hash and `is_breaking` is what says whether it matters."""
    return sha256_hex(canonical_json({"spec": spec, "input": input_schema, "output": output_schema}))


def _types(schema: Mapping[str, Any]) -> set[str]:
    t = schema.get("type")
    if t is None:
        return set()
    return {t} if isinstance(t, str) else {str(x) for x in t}


def _walk(old: Mapping[str, Any], new: Mapping[str, Any], *, is_input: bool, path: str) -> list[str]:
    found: list[str] = []
    if _types(old) and _types(old) != _types(new):
        found.append(f"{path or '/'}: type changed")
    old_enum, new_enum = old.get("enum"), new.get("enum")
    if isinstance(old_enum, list) and (
        not isinstance(new_enum, list) or any(v not in new_enum for v in old_enum)
    ):
        found.append(f"{path or '/'}: enum narrowed")
    old_props = old.get("properties") or {}
    new_props = new.get("properties") or {}
    for name, sub in old_props.items():
        if name not in new_props:
            found.append(f"{path}/{name}: property removed")
        elif isinstance(sub, Mapping) and isinstance(new_props[name], Mapping):
            found.extend(_walk(sub, new_props[name], is_input=is_input, path=f"{path}/{name}"))
    if is_input:
        for name in set(new.get("required") or []) - set(old.get("required") or []):
            found.append(f"{path}/{name}: newly required")
    old_items, new_items = old.get("items"), new.get("items")
    if isinstance(old_items, Mapping) and isinstance(new_items, Mapping):
        found.extend(_walk(old_items, new_items, is_input=is_input, path=f"{path}[]"))
    return found


def _lookup(spec: Mapping[str, Any], *keys: str) -> Any:
    node: Any = spec
    for key in keys:
        if not isinstance(node, Mapping) or key not in node:
            return None
        node = node[key]
    return node


def breaking_changes(old: Contract, new: Contract) -> list[str]:
    """Each way `new` could break something that worked against `old`; empty when none."""
    found: list[str] = []
    if old.input_schema is not None:
        found += _walk(old.input_schema, new.input_schema or {}, is_input=True, path="input")
    if old.output_schema is not None:
        found += _walk(old.output_schema, new.output_schema or {}, is_input=False, path="output")
    old_perm = _lookup(old.spec, "authorization", "permission") or old.spec.get("permission")
    new_perm = _lookup(new.spec, "authorization", "permission") or new.spec.get("permission")
    if old_perm != new_perm:
        found.append("permission changed")
    old_tier = _lookup(old.spec, "risk", "tier") or old.spec.get("riskTier")
    new_tier = _lookup(new.spec, "risk", "tier") or new.spec.get("riskTier")
    if old_tier in _TIERS and new_tier in _TIERS and _TIERS.index(new_tier) > _TIERS.index(old_tier):
        found.append(f"tier raised from {old_tier} to {new_tier}")
    return found


def is_breaking(old: Contract, new: Contract) -> bool:
    return bool(breaking_changes(old, new))
