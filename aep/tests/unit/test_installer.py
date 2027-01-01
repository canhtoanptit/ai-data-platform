"""The installer's pure parts (WP-1.3): the manifest as JSON, the items of a bundle and their contract hashes,
a pack sent as files, and the autoload's one-line refusals. What the installer does to the database is
`tests/integration/test_registry_lifecycle.py`."""

from pathlib import Path

import pytest

from aep.common.errors import PlatformError
from aep.registry.contract_hash import contract_hash
from aep.registry.installer import (
    MAX_UPLOADED_FILES,
    autoload_problem,
    build_items,
    load_pack_from_files,
    to_json,
)
from aep.registry.loader import load_pack
from aep.registry.rules.context import Index
from tests.support.packs import PACKS_DIR, pack_builder

pytestmark = pytest.mark.unit


def test_a_manifest_becomes_json_with_dates_as_text() -> None:
    import datetime

    raw = {
        "a": datetime.date(2026, 12, 1),
        "b": [datetime.datetime(2026, 12, 1, 9, 0, tzinfo=datetime.UTC)],
        "c": ("x", 1),
    }
    assert to_json(raw) == {"a": "2026-12-01", "b": ["2026-12-01T09:00:00+00:00"], "c": ["x", 1]}


def test_every_manifest_but_the_pack_is_an_item_with_its_schemas_and_a_contract_hash() -> None:
    bundle = load_pack(PACKS_DIR / "valid_minimal")
    items = build_items(bundle, Index(bundle, {}))
    assert {(i.kind, i.item_id, i.version) for i in items} == {
        ("capability", "weather.current.read", "1.0.0"),
        ("tool", "weather_provider.current", "1.0.0"),
        ("intent", "weather.current_conditions", "1.0.0"),
        ("entity_type", "weather.location", "1.0.0"),
        ("evaluation_suite", "weather.routing", "1.0.0"),
    }
    capability = next(i for i in items if i.kind == "capability")
    assert capability.input_schema and capability.input_schema["type"] == "object"
    assert capability.contract_hash == contract_hash(
        capability.manifest["spec"],
        capability.input_schema,
        capability.output_schema,  # type: ignore[arg-type]
    )
    intent = next(i for i in items if i.kind == "intent")
    assert intent.input_schema is None and intent.output_schema is None


def test_the_contract_hash_moves_with_the_schema_and_with_the_spec(tmp_path: Path) -> None:
    def hashes(builder: object) -> dict[str, str]:
        bundle = builder.load()  # type: ignore[attr-defined]
        return {i.item_id: i.contract_hash for i in build_items(bundle, Index(bundle, {}))}

    base = pack_builder(tmp_path / "a")
    before = hashes(base)
    assert hashes(pack_builder(tmp_path / "b")) == before  # deterministic
    base.mutate("schemas/weather-current-input.json", lambda doc: doc["properties"].pop("units"))
    changed = hashes(base)
    assert changed["weather.current.read"] != before["weather.current.read"]
    assert changed["weather_provider.current"] == before["weather_provider.current"]
    base.mutate(
        "capabilities/weather-current-read.yaml", lambda doc: doc["spec"]["limits"].update(timeoutSeconds=11)
    )
    assert hashes(base)["weather.current.read"] != changed["weather.current.read"]


def test_an_evaluators_contract_ignores_its_prompt_and_its_sampling(tmp_path: Path) -> None:
    def evaluator_hash(builder: object) -> str:
        bundle = builder.load()  # type: ignore[attr-defined]
        return next(i.contract_hash for i in build_items(bundle, Index(bundle, {})) if i.kind == "evaluator")

    builder = pack_builder(tmp_path, "valid_evaluator")
    before = evaluator_hash(builder)
    judge = "evaluations/evaluators/judge-unsupported-statement.yaml"
    builder.mutate(judge, lambda doc: doc["spec"]["online"].update(sampleRate=0.5))
    assert evaluator_hash(builder) == before  # sampling is not the contract
    builder.mutate(judge, lambda doc: doc["spec"].update(failureMode="wrong_figure"))
    assert evaluator_hash(builder) != before
    builder.mutate(judge, lambda doc: doc["spec"].update(failureMode="unsupported_statement"))
    builder.mutate(judge, lambda doc: doc["spec"]["validation"].update(minTpr=0.9))
    assert evaluator_hash(builder) != before


def test_a_pack_sent_as_files_loads_as_the_directory_would() -> None:
    source = PACKS_DIR / "valid_minimal"
    files = {
        str(path.relative_to(source)): path.read_text(encoding="utf-8")
        for path in sorted(source.rglob("*"))
        if path.is_file()
    }
    sent = load_pack_from_files(files)
    assert sent.dir_name == "valid_minimal"
    assert sent.content_hash == load_pack(source).content_hash


@pytest.mark.parametrize("path", ["", "/etc/passwd", "../x", "a/../../x", "a\\b", "dir/", "a\x00b", "C:/x"])
def test_a_pack_sent_as_files_refuses_paths_that_leave_the_pack(path: str) -> None:
    with pytest.raises(PlatformError) as caught:
        load_pack_from_files({"pack.yaml": "kind: DomainPack\n", path: "x"})
    assert caught.value.code == "request.invalid"


def test_a_pack_sent_as_files_has_a_bounded_number_of_them_and_a_name_even_when_pack_yaml_is_unreadable() -> (
    None
):
    with pytest.raises(PlatformError):
        load_pack_from_files({f"f{i}.md": "x" for i in range(MAX_UPLOADED_FILES + 1)})
    bundle = load_pack_from_files({"pack.yaml": ": : not yaml ["})
    assert bundle.dir_name == "pack" and any(issue.rule == "V1" for issue in bundle.load_issues)
    # A pack.yaml that names a path in its id does not choose where the files are written.
    sneaky = load_pack_from_files({"pack.yaml": "metadata: {id: ../../x}\nkind: DomainPack\n"})
    assert sneaky.dir_name == "pack"


def test_autoload_names_the_directories_that_are_not_there(tmp_path: Path) -> None:
    (tmp_path / "sample_pack").mkdir()
    assert autoload_problem(tmp_path, ["sample_pack"]) is None
    assert autoload_problem(tmp_path, []) is None
    line = autoload_problem(tmp_path, ["sample_pack", "sampel_pack", "other"])
    assert line is not None and "\n" not in line
    assert "'sampel_pack', 'other'" in line and "AEP_PACKS_AUTOLOAD" in line and str(tmp_path) in line
    assert autoload_problem(tmp_path / "missing", ["sample_pack"]) is not None
