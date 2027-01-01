import copy
from pathlib import Path

import pytest

from aep.registry.contract_hash import Contract, breaking_changes, contract_hash, is_breaking
from aep.registry.rules.context import ExistingItem
from tests.support.packs import pack_builder
from tests.unit.rules_support import MIN_CAP, edit

pytestmark = pytest.mark.unit

IN = {
    "type": "object",
    "additionalProperties": False,
    "required": ["a"],
    "properties": {"a": {"type": "string"}, "b": {"enum": ["x", "y"]}},
}
OUT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["r"],
    "properties": {"r": {"type": "number"}, "s": {"type": "string"}},
}
SPEC = {"description": "reads a thing", "authorization": {"permission": "a.read"}, "risk": {"tier": "R1"}}


def contract(
    spec: dict[str, object] | None = None,
    in_: dict[str, object] | None = None,
    out: dict[str, object] | None = None,
) -> Contract:
    return Contract(copy.deepcopy(spec or SPEC), copy.deepcopy(in_ or IN), copy.deepcopy(out or OUT))


def test_hash_is_stable() -> None:
    a, b = contract(), contract()
    assert contract_hash(a.spec, a.input_schema, a.output_schema) == contract_hash(
        b.spec, b.input_schema, b.output_schema
    )
    assert len(contract_hash(a.spec, a.input_schema, a.output_schema)) == 64
    # key order does not matter: the hash is over the canonical form
    reordered = dict(reversed(list(SPEC.items())))
    assert contract_hash(reordered, IN, OUT) == contract_hash(SPEC, IN, OUT)


def test_hash_changes_with_the_spec_or_a_schema() -> None:
    base = contract_hash(SPEC, IN, OUT)
    assert contract_hash({**SPEC, "description": "other"}, IN, OUT) != base
    assert contract_hash(SPEC, {**IN, "required": []}, OUT) != base


def test_description_change_is_not_breaking() -> None:
    assert not is_breaking(contract(), contract({**SPEC, "description": "reads another thing, politely"}))


def test_new_optional_property_is_not_breaking() -> None:
    new_in = copy.deepcopy(IN)
    new_in["properties"]["c"] = {"type": "string"}  # type: ignore[index]
    assert not is_breaking(contract(), contract(in_=new_in))


def test_new_required_input_is_breaking() -> None:
    new_in = copy.deepcopy(IN)
    new_in["required"] = ["a", "b"]
    assert "newly required" in " ".join(breaking_changes(contract(), contract(in_=new_in)))


def test_removed_output_is_breaking() -> None:
    new_out = copy.deepcopy(OUT)
    del new_out["properties"]["s"]  # type: ignore[attr-defined]
    assert "property removed" in " ".join(breaking_changes(contract(), contract(out=new_out)))


def test_changed_type_narrowed_enum_permission_and_raised_tier_are_breaking() -> None:
    typed = copy.deepcopy(IN)
    typed["properties"]["a"]["type"] = "integer"  # type: ignore[index]
    narrowed = copy.deepcopy(IN)
    narrowed["properties"]["b"]["enum"] = ["x"]  # type: ignore[index]
    assert is_breaking(contract(), contract(in_=typed))
    assert is_breaking(contract(), contract(in_=narrowed))
    assert is_breaking(contract(), contract({**SPEC, "authorization": {"permission": "a.write"}}))
    assert is_breaking(contract(), contract({**SPEC, "risk": {"tier": "R2"}}))
    assert not is_breaking(contract(), contract({**SPEC, "risk": {"tier": "R0"}}))


def test_breaking_without_major_bump_fails_v2(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    old = b.load()
    cap = next(m for m in old.manifests if m.id == "weather.current.read")
    previous = Contract(
        {
            **cap.raw["spec"],
            "authorization": {"permission": "weather.admin"},
        },  # the active version asked for another permission
        None,
        None,
    )
    existing = {("Capability", "weather.current.read"): ExistingItem("valid_minimal", "1.0.0", previous)}
    report = b.validate(existing=existing)
    assert any(i.rule == "V2" and "major bump" in i.message for i in report.errors)

    edit(MIN_CAP, **{"metadata.version": "2.0.0"})(b)
    assert not any(i.rule == "V2" for i in b.validate(existing=existing).issues)
