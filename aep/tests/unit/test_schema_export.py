"""The JSON Schemas under aep/schemas are committed and current: what the models generate (ADR-004)."""

import json
from importlib.resources import files
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

from aep.registry.manifests import KIND_MODELS
from aep.registry.schema_export import SCHEMA_DIR, export_schemas, schema_text
from tests.support.packs import PACKS_DIR
from tests.unit.test_manifest_models import EXAMPLES, _example

pytestmark = pytest.mark.unit

SEMANTIC_DIR = SCHEMA_DIR.parent / "semantic"


@pytest.mark.parametrize("kind", sorted(KIND_MODELS))
def test_a_committed_schema_is_what_the_models_generate(kind: str) -> None:
    # The stand-in for `git diff --exit-code schemas/`: a model change that was not exported fails here.
    committed = SCHEMA_DIR / f"{kind}.json"
    assert committed.is_file(), f"run `aep registry export-schemas` and commit {committed.name}"
    assert committed.read_text(encoding="utf-8") == schema_text(kind)


def test_there_is_no_schema_for_a_kind_that_does_not_exist() -> None:
    assert {p.stem for p in SCHEMA_DIR.glob("*.json")} == set(KIND_MODELS)


def test_exporting_twice_changes_nothing(tmp_path: Path) -> None:
    first = {p.name: p.read_bytes() for p in export_schemas(tmp_path)}
    second = {p.name: p.read_bytes() for p in export_schemas(tmp_path)}
    assert first == second


def test_the_output_is_stable_text(tmp_path: Path) -> None:
    for kind in KIND_MODELS:
        text = schema_text(kind)
        doc = json.loads(text)
        assert text == json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        assert "timestamp" not in text.lower() and "generated" not in text.lower()


@pytest.mark.parametrize("kind", sorted(KIND_MODELS))
def test_each_schema_is_a_valid_draft_2020_12_schema(kind: str) -> None:
    Draft202012Validator.check_schema(json.loads((SCHEMA_DIR / f"{kind}.json").read_text(encoding="utf-8")))


def test_the_committed_schemas_accept_the_examples_of_08_and_the_fixture_packs() -> None:
    schemas = {
        k: Draft202012Validator(json.loads((SCHEMA_DIR / f"{k}.json").read_text(encoding="utf-8")))
        for k in KIND_MODELS
    }
    checked = 0
    for _, doc in EXAMPLES:
        schemas[doc["kind"]].validate(doc)
        checked += 1
    for path in sorted(PACKS_DIR.glob("valid_*/**/*.yaml")):
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(doc, dict) and doc.get("kind") in schemas:
            schemas[doc["kind"]].validate(doc)
            checked += 1
    assert checked > 60


def test_a_schema_refuses_a_misspelt_key() -> None:
    schema = Draft202012Validator(json.loads((SCHEMA_DIR / "Capability.json").read_text(encoding="utf-8")))
    doc = _example("Capability")
    doc["spec"]["routabel"] = True
    assert not schema.is_valid(doc)


def test_the_fixed_semantic_schemas_are_valid_and_cover_the_three_operations() -> None:
    names = sorted(p.stem for p in SEMANTIC_DIR.glob("*.json"))
    assert names == sorted(
        f"{op}-{side}" for op in ("describe", "values", "query") for side in ("input", "output")
    )
    for p in SEMANTIC_DIR.glob("*.json"):
        Draft202012Validator.check_schema(json.loads(p.read_text(encoding="utf-8")))


def test_the_query_schema_is_the_language_of_02_11_6() -> None:
    q = Draft202012Validator(json.loads((SEMANTIC_DIR / "query-input.json").read_text(encoding="utf-8")))
    assert q.is_valid(
        {
            "measures": ["collections.cure_rate"],
            "dimensions": ["collections.team"],
            "order": [{"member": "collections.cure_rate", "direction": "desc"}],
        }
    )
    assert not q.is_valid({})  # a query selects a measure or a dimension
    assert not q.is_valid({"measures": ["cure_rate"]})  # members are qualified
    assert not q.is_valid({"measures": ["collections.a"], "sql": "select 1"})  # no SQL, no expression
    assert not q.is_valid({"measures": ["collections.a"], "limit": 101})
    assert q.is_valid(
        {
            "measures": ["collections.a"],
            "time_dimension": {
                "dimension": "collections.d",
                "date_range": "last 3 months",
                "compare_date_range": "previous_period",
            },
        }
    )
    assert not q.is_valid(
        {
            "measures": ["collections.a"],
            "time_dimension": {"dimension": "collections.d", "date_range": "sometime"},
        }
    )


def test_schemas_are_package_data() -> None:
    # Read through the package, as an installed wheel would be: nothing relies on the source tree's layout.
    root = files("aep") / "schemas"
    for kind in KIND_MODELS:
        assert json.loads((root / "manifests" / f"{kind}.json").read_text(encoding="utf-8"))["title"]
    for name in (
        "describe-input",
        "describe-output",
        "values-input",
        "values-output",
        "query-input",
        "query-output",
    ):
        assert (
            json.loads((root / "semantic" / f"{name}.json").read_text(encoding="utf-8"))["type"] == "object"
        )
