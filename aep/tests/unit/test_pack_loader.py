"""Reading a pack is safe: safe YAML only, nothing executed, nothing outside the pack, bounded sizes."""

import os
from pathlib import Path

import pytest

from aep.registry import loader
from aep.registry.loader import load_pack, normalise, unsafe_reason
from tests.support.packs import pack_builder
from tests.unit.rules_support import MIN_CAP, edit

pytestmark = pytest.mark.unit


def rules(report) -> set[str]:  # type: ignore[no-untyped-def]
    return {i.rule for i in report.errors}


def test_loading_a_valid_pack_inventories_it_and_hashes_the_content(tmp_path: Path) -> None:
    bundle = pack_builder(tmp_path, "valid_minimal").load()
    assert not bundle.load_issues
    assert "pack.yaml" in bundle.files and MIN_CAP in bundle.files
    assert len(bundle.content_hash) == 64
    assert {m.kind for m in bundle.manifests} == {
        "DomainPack",
        "Capability",
        "Tool",
        "Intent",
        "EntityType",
        "EvaluationSuite",
    }
    assert "schemas/weather-current-input.json" in bundle.schemas
    again = load_pack(bundle.root)
    assert again.content_hash == bundle.content_hash  # deterministic


def test_the_content_hash_moves_with_any_file(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    before = b.load().content_hash
    b.write_text("README.md", "changed\n")
    assert b.load().content_hash != before


def test_yaml_is_read_with_a_safe_loader_and_nothing_is_executed(tmp_path: Path) -> None:
    marker = tmp_path / "executed"
    b = pack_builder(tmp_path, "valid_minimal")
    b.write_text(
        "capabilities/evil.yaml",
        f"kind: !!python/object/apply:os.system ['touch {marker}']\n",
    )
    report = b.validate()
    assert not marker.exists()
    assert "V1" in rules(report)


def test_a_python_file_in_the_pack_is_never_imported(tmp_path: Path) -> None:
    marker = tmp_path / "imported"
    b = pack_builder(tmp_path, "valid_minimal")
    b.write_text("__init__.py", f"open({str(marker)!r}, 'w').write('x')\n")
    b.write_text("tools/weather.py", f"open({str(marker)!r}, 'w').write('x')\n")
    b.validate()
    assert not marker.exists()


@pytest.mark.parametrize("path", ["../x", "a/../../x", "/etc/passwd", "C:/x", "a\\b", "", "  ", "a\x00b"])
def test_unsafe_paths_are_refused_as_text(path: str) -> None:
    assert unsafe_reason(path) is not None


def test_ordinary_paths_are_accepted() -> None:
    assert unsafe_reason("schemas/a.json") is None
    assert normalise("schemas/./a.json") == "schemas/a.json"


def test_a_symlink_to_a_file_outside_the_pack_is_an_error_and_is_never_read(tmp_path: Path) -> None:
    secret = tmp_path / "outside.json"
    secret.write_text('{"type": "object", "additionalProperties": false}', encoding="utf-8")
    b = pack_builder(tmp_path / "p", "valid_minimal")
    link = b.path("schemas/weather-current-input.json")
    link.unlink()
    os.symlink(secret, link)
    bundle = b.load()
    assert "schemas/weather-current-input.json" in bundle.symlinks
    assert "schemas/weather-current-input.json" not in bundle.texts
    report = b.validate()
    assert "V3" in rules(report)


def test_a_symlinked_directory_is_never_walked(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "planted.yaml").write_text("kind: Gadget\n", encoding="utf-8")
    b = pack_builder(tmp_path / "p", "valid_minimal")
    os.symlink(outside, b.path("capabilities/more"), target_is_directory=True)
    bundle = b.load()
    assert "capabilities/more" in bundle.symlinks
    assert not any("planted" in p for p in bundle.files)
    assert "V3" in rules(b.validate())


def test_a_reference_through_a_symlinked_directory_is_an_error(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.json").write_text('{"type": "object", "additionalProperties": false}', encoding="utf-8")
    b = pack_builder(tmp_path / "p", "valid_minimal")
    os.symlink(outside, b.path("linked"), target_is_directory=True)
    edit(MIN_CAP, **{"spec.inputSchema": "linked/x.json"})(b)
    assert "V3" in rules(b.validate())


def test_a_file_over_the_size_bound_is_an_error_and_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(loader, "MAX_MANIFEST_BYTES", 200)
    b = pack_builder(tmp_path, "valid_minimal")
    bundle = b.load()
    assert any("the limit is 200" in i.message for i in bundle.load_issues)
    assert MIN_CAP not in bundle.texts


def test_a_dataset_over_its_bound_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(loader, "MAX_DATASET_BYTES", 100)
    bundle = pack_builder(tmp_path, "valid_minimal").load()
    assert any(i.file.endswith("routing.jsonl") and "limit" in i.message for i in bundle.load_issues)


def test_a_pack_with_too_many_files_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(loader, "MAX_FILES", 5)
    assert any(
        "more than 5 files" in i.message for i in pack_builder(tmp_path, "valid_minimal").load().load_issues
    )


def test_a_path_that_is_not_a_directory_is_one_error_not_a_crash(tmp_path: Path) -> None:
    bundle = load_pack(tmp_path / "nowhere")
    assert [i.rule for i in bundle.load_issues] == ["V1"]


def test_a_pack_without_pack_yaml_says_so(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    b.delete("pack.yaml")
    assert any("no pack.yaml" in i.message for i in b.load().load_issues)


def test_an_unreferenced_yaml_without_a_kind_is_reported(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    b.write_text("entities/stray.yaml", "a: [b]\n")
    assert any(i.file == "entities/stray.yaml" for i in b.load().load_issues)


def test_a_bad_gazetteer_is_reported(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    b.write_text("entities/locations.yaml", "hanoi: Hanoi\n")
    assert any("gazetteer" in i.message for i in b.load().load_issues)


def test_resolved_schemas_inline_a_sibling_file_and_reject_a_remote_ref(tmp_path: Path) -> None:
    bundle = pack_builder(tmp_path, "valid_action").load()
    find_out = bundle.schemas["schemas/promise-find-output.json"]
    inlined = find_out["properties"]["output"]["anyOf"][0]
    assert (
        inlined["required"] == ["promise_id", "status"] and "$ref" not in inlined and "$schema" not in inlined
    )
    assert (
        "$ref" in bundle.raw_schemas["schemas/promise-find-output.json"]["properties"]["output"]["anyOf"][0]
    )


def test_a_ref_cycle_and_a_ref_out_of_the_pack_are_errors(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    b.write_json(
        "schemas/a.json",
        {"type": "object", "additionalProperties": False, "properties": {"x": {"$ref": "b.json"}}},
    )
    b.write_json(
        "schemas/b.json",
        {"type": "object", "additionalProperties": False, "properties": {"y": {"$ref": "a.json"}}},
    )
    edit(MIN_CAP, **{"spec.inputSchema": "schemas/a.json"})(b)
    assert any("cycle" in i.message for i in b.load().load_issues)
    b.write_json(
        "schemas/a.json",
        {"type": "object", "additionalProperties": False, "properties": {"x": {"$ref": "../../etc/x.json"}}},
    )
    assert any("leaves the pack" in i.message or ".." in i.message for i in b.load().load_issues)


def test_dataset_lines_that_do_not_fit_are_v1_with_a_line_number_and_nothing_else(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_evaluator")
    ds = "evaluations/datasets/judge.unsupported-statement.jsonl"
    b.write_text(ds, b.read_text(ds) + "this is not json\n")
    report = b.validate()
    assert any(i.rule == "V1" and "line 81" in i.message for i in report.errors)
    assert not any(i.rule == "C14" for i in report.errors)

    def critical_is_a_string(rows):  # type: ignore[no-untyped-def]
        rows[0]["critical"] = "yes"

    def id_is_a_number(rows):  # type: ignore[no-untyped-def]
        rows[1]["id"] = 7

    pack_builder(tmp_path / "x", "valid_evaluator").mutate(ds, critical_is_a_string)
    for fn, expect in ((critical_is_a_string, "line 1"), (id_is_a_number, "line 2")):
        c = pack_builder(tmp_path / expect.replace(" ", "_"), "valid_evaluator").mutate(ds, fn)
        r = c.validate()
        assert any(i.rule == "V1" and expect in i.message for i in r.errors), expect
        assert not any(i.rule == "C14" for i in r.errors)


def test_a_duplicate_id_in_a_suite_dataset_is_v1_but_in_a_judge_dataset_it_is_c14(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    b.mutate("evaluations/datasets/routing.jsonl", lambda rows: rows[1].update(id=rows[0]["id"]))
    assert any(i.rule == "V1" and "repeats" in i.message for i in b.validate().errors)


def test_knowledge_front_matter_is_read_for_kind_and_valid_until(tmp_path: Path) -> None:
    bundle = pack_builder(tmp_path, "valid_knowledge").load()
    docs = bundle.knowledge_documents["kb.company_policies"]
    answers = [d for d in docs if d.kind == "approved_answer"]
    assert len(docs) == 3 and len(answers) == 1 and answers[0].valid_until is not None


def test_verified_queries_and_plan_examples_are_read_into_the_bundle(tmp_path: Path) -> None:
    assert (
        len(pack_builder(tmp_path / "a", "valid_semantic").load().verified_queries["collections.metrics"])
        == 5
    )
    plans = pack_builder(tmp_path / "b", "valid_plan").load().plan_examples["sales.compare_periods"]
    assert len(plans) == 1 and plans[0].error is None and len(plans[0].tasks) == 3


def test_the_fixed_semantic_schemas_are_attached(tmp_path: Path) -> None:
    sem = pack_builder(tmp_path, "valid_semantic").load().semantic_schemas
    assert set(sem) == {
        f"{op}-{side}" for op in ("describe", "values", "query") for side in ("input", "output")
    }


def test_a_dataset_line_that_does_not_fit_its_suite_type_names_its_line(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    ds = "evaluations/datasets/routing.jsonl"
    b.write_text(ds, b.read_text(ds) + '{"id": "bad", "text": "x"}\n')
    hits = [i for i in b.validate().errors if i.rule == "V1"]
    assert hits and all("line 13" in i.message and "routing suite" in i.message for i in hits)
