"""A hostile pack is a report, never a stalled or crashed validator (WP-4.1 round 4, findings B1, B2, B9).

B1: a pack's YAML holds no anchor, alias or merge key, in any file, and one reader (`aep.sdk.pack_yaml`)
parses all of it — the ten-line "billion laughs" is a load error with its line, found in well under a second.
B2: every rule runs under a guard, and rule C10 reads only string capability ids. B9: a schema node has at
most 64 `patternProperties`.
"""

import re
import time
from pathlib import Path
from typing import Any

import pytest

from aep.common.schemas import MAX_PATTERN_PROPERTIES, check_pack_schema
from aep.registry import validator as validator_module
from aep.registry.installer import _gazetteer_values, load_pack_from_files
from aep.registry.loader import load_pack
from aep.registry.rules import ALL_RULES
from aep.sdk.pack_yaml import PackYamlError, line_of, load_pack_yaml
from tests.support.packs import PackBuilder, pack_builder

pytestmark = pytest.mark.unit

SRC = Path(__file__).resolve().parents[2] / "src" / "aep"


def bomb(levels: int = 9, fan: int = 10, indent: str = "") -> str:
    """The billion laughs: `fan ** levels` leaves from a file of a few hundred bytes."""
    lines = [f"{indent}l0: &l0 [" + ", ".join(['"lol"'] * fan) + "]"]
    lines += [f"{indent}l{i}: &l{i} [" + ", ".join([f"*l{i - 1}"] * fan) + "]" for i in range(1, levels)]
    return "\n".join(lines) + "\n"


def validated(b: PackBuilder) -> tuple[Any, float]:
    started = time.perf_counter()
    report = b.validate()
    return report, time.perf_counter() - started


# ========================================================================================== B1: the reader


def test_an_ordinary_file_still_loads() -> None:
    text = "a: 1\nb: [x, 'y', 2026-12-01]\nc:\n  d: {e: null, f: true}\n  g: |\n    two\n    lines\n"
    assert load_pack_yaml(text) == {
        "a": 1,
        "b": ["x", "y", __import__("datetime").date(2026, 12, 1)],
        "c": {"d": {"e": None, "f": True}, "g": "two\nlines\n"},
    }
    assert load_pack_yaml("") is None


@pytest.mark.parametrize(
    ("text", "problem", "line"),
    [
        ("a: &x 1\nb: 2\n", "an anchor is not allowed in a pack", 1),
        ("a: 1\nb: *x\n", "an alias is not allowed in a pack", 2),
        ("a: 1\nb: [1, 2]\nc:\n  <<: {d: 1}\n", "a merge key is not allowed in a pack", 4),
        ("a: 1\nb:\n  - &i {x: 1}\n", "an anchor is not allowed in a pack", 3),
        (bomb(), "an anchor is not allowed in a pack", 1),
        ("a: " + "[" * 3000 + "]" * 3000 + "\n", "nested too deeply", None),
    ],
    ids=["anchor", "alias", "merge-key", "anchor-in-a-list", "bomb", "deep"],
)
def test_what_a_pack_may_not_use_is_refused_with_its_line(text: str, problem: str, line: int | None) -> None:
    started = time.perf_counter()
    with pytest.raises(PackYamlError) as refused:
        load_pack_yaml(text)
    assert time.perf_counter() - started < 1
    assert refused.value.problem == problem and line_of(refused.value) == line


def test_a_pack_yaml_error_is_a_yaml_error() -> None:
    # Every caller already handles `yaml.YAMLError`: the reader's refusal is one.
    import yaml

    assert issubclass(PackYamlError, yaml.YAMLError)


def test_the_bomb_in_a_plan_example_is_a_load_error(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_plan")
    text = "request: Compare sales for Q2 and Q3\nentities:\n" + bomb(indent="  ")
    b.write_text("plans/compare-two-periods.yaml", text + "tasks: []\n")
    report, seconds = validated(b)
    assert seconds < 1
    v1 = [(i.file, i.message) for i in report.errors if i.rule == "V1"]
    assert v1 == [("plans/compare-two-periods.yaml", "an anchor is not allowed in a pack at line 3")]
    assert any(i.rule == "C10" and "does not parse" in i.message for i in report.errors)


def test_the_bomb_in_a_manifest_is_a_load_error(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    b.write_text(
        "intents/weather-current-conditions.yaml",
        b.read_text("intents/weather-current-conditions.yaml") + "x:\n" + bomb(indent="  "),
    )
    report, seconds = validated(b)
    assert seconds < 1 and not report.valid
    assert ("V1", "intents/weather-current-conditions.yaml") in {(i.rule, i.file) for i in report.errors}
    assert any("an anchor is not allowed in a pack at line" in i.message for i in report.errors)


def test_the_bomb_in_pack_yaml_is_a_load_error_and_names_nothing(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    b.write_text("pack.yaml", b.read_text("pack.yaml") + "x:\n" + bomb(indent="  "))
    report, seconds = validated(b)
    assert seconds < 1
    assert ("V1", "pack.yaml") in {(i.rule, i.file) for i in report.errors}
    # An uploaded pack whose pack.yaml holds an anchor is named by nothing in it.
    uploaded = load_pack_from_files({"pack.yaml": "metadata: &m {id: other_pack}\n"})
    assert uploaded.dir_name == "pack"


def test_the_bomb_in_a_gazetteer_is_a_load_error(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    b.write_text("entities/locations.yaml", "hanoi: [Hanoi]\n" + bomb())
    report, seconds = validated(b)
    assert seconds < 1
    assert ("V1", "entities/locations.yaml") in {(i.rule, i.file) for i in report.errors}
    # The installer, which copies a gazetteer's entries into the stored item, reads it with the same reader.
    bundle = load_pack(b.root)
    assert _gazetteer_values(bundle, {"gazetteer": "entities/locations.yaml"}) is None


def test_the_bomb_in_front_matter_is_a_load_error(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_knowledge")
    doc = "knowledge/policies/annual-leave-answer.md"
    body = b.read_text(doc).split("---", 2)[2]
    b.write_text(doc, "---\ntitle: x\n" + bomb() + "---" + body)
    report, seconds = validated(b)
    assert seconds < 1
    found = [i.message for i in report.errors if i.rule == "V1" and i.file == doc]
    assert found == ["an anchor is not allowed in a pack at line 2"]


def test_one_reader_parses_a_packs_yaml() -> None:
    """No module of the platform parses YAML but through the pack reader — except the two that read files no
    pack supplies: the platform's message catalogues and the development model's fixtures."""
    allowed = {SRC / "sdk" / "pack_yaml.py", SRC / "common" / "i18n.py", SRC / "devtools" / "mock_llm.py"}
    parsing = re.compile(r"\byaml\.(?:safe_load|load|full_load|unsafe_load|compose|load_all|safe_load_all)\b")
    offenders = [
        str(path.relative_to(SRC))
        for path in sorted(SRC.rglob("*.py"))
        if path not in allowed and parsing.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []


# ================================================================================ B2: rules under a guard


def test_a_rule_that_raises_is_an_error_of_that_rule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(bundle: Any, env: Any) -> list[Any]:
        raise TypeError("a pack this rule was not written for")

    rules = [(rule_id, broken if rule_id == "C10" else fn) for rule_id, fn in ALL_RULES]
    monkeypatch.setattr(validator_module, "ALL_RULES", rules)
    report = pack_builder(tmp_path, "valid_plan").validate()
    assert [(i.rule, i.message) for i in report.errors] == [("C10", "the rule could not be checked")]
    assert not report.valid


def test_an_index_that_cannot_be_built_is_an_invalid_pack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The index every rule reads is built before any rule runs: a pack it cannot be built from is invalid on
    that alone, never a traceback."""

    def broken(bundle: Any, existing: Any) -> Any:
        raise KeyError("a pack the index was not written for")

    monkeypatch.setattr(validator_module, "Index", broken)
    report = pack_builder(tmp_path, "valid_plan").validate()
    assert [(i.rule, i.message) for i in report.errors] == [("V1", "the pack could not be indexed")]
    assert not report.valid


def test_c10_reads_only_string_capability_ids(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_plan")
    for cid in ("[1, 2]", "5", "{a: 1}", "null"):
        b.write_text(
            "plans/compare-two-periods.yaml",
            f"request: Compare sales for Q2 and Q3\ntasks:\n- task_id: a\n  capability_id: {cid}\n",
        )
        report = b.validate()
        c10 = [i.message for i in report.errors if i.rule == "C10"]
        assert c10 == ["plans/compare-two-periods.yaml: the capability_id of task 0 is not a string"], cid


# ============================================================================= B9: patternProperties bound


def test_a_schema_node_has_at_most_64_pattern_properties() -> None:
    def schema(n: int) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "m": {
                    "type": "object",
                    "patternProperties": {f"^zz{i}_[0-9]+$": {"type": "string"} for i in range(n)},
                }
            },
        }

    assert MAX_PATTERN_PROPERTIES == 64
    assert check_pack_schema(schema(64)) == []
    assert check_pack_schema(schema(65)) == [
        "/properties/m/patternProperties: 65 patterns; a schema node has at most 64"
    ]
