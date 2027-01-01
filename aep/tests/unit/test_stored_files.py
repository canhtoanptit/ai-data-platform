"""A release is self-contained for serving (08 §2): the templates and prompts a request needs are stored with
the item, the contract hash does not move when they change, and the release's content hash does."""

from pathlib import Path

import pytest

from aep.registry.installer import build_items
from aep.registry.loader import load_pack, locale_siblings, stored_file_refs
from aep.registry.rules.context import Index
from tests.support.intents import SAMPLE_PACK
from tests.support.packs import pack_builder
from tests.support.registry import registry_with

pytestmark = pytest.mark.unit

ENGLISH = "templates/note-summary.md.j2"
SIBLING = (
    "templates/note-summary.xx.md.j2"  # a locale sibling: the mechanism is tested, English is what ships
)


def items(root: Path) -> dict[str, object]:
    bundle = load_pack(root)
    return {i.item_id: i for i in build_items(bundle, Index(bundle, {}))}


def test_installing_sample_pack_stores_the_template_and_the_snapshot_serves_it() -> None:
    snapshot = registry_with(SAMPLE_PACK, enabled={"acme": ["sample_pack"]})
    capability = snapshot.capability("weather.current.read")
    assert capability is not None
    written = "templates/weather-current.md.j2"
    assert dict(capability.files) == {written: (SAMPLE_PACK / written).read_text(encoding="utf-8")}
    served = {c.capability_id: c for c in snapshot.capabilities_for("acme")}
    assert served["weather.current.read"].files[written]  # the same view the request path reads
    with pytest.raises(TypeError):
        capability.files[written] = "changed"  # type: ignore[index]


def test_a_prompt_and_a_template_with_a_locale_sibling_are_stored_under_their_own_paths(
    tmp_path: Path,
) -> None:
    b = pack_builder(tmp_path, "valid_action")
    b.write_text(SIBLING, "Note, in another language: {{ note }}")
    b.write_text("templates/note-summary.fr-CA.md.j2", "a regional sibling")
    b.write_text("templates/note-summary-extra.md.j2", "not a sibling: another template")
    stored = items(b.root)
    [note] = [i for i in stored.values() if ENGLISH in i.files]  # type: ignore[attr-defined]
    assert set(note.files) == {ENGLISH, SIBLING, "templates/note-summary.fr-CA.md.j2"}  # type: ignore[attr-defined]
    assert note.files[SIBLING] == "Note, in another language: {{ note }}"  # type: ignore[attr-defined]
    [agent] = [i for i in stored.values() if "prompts/advisor.md" in i.files]  # type: ignore[attr-defined]
    assert agent.kind == "agent" and set(agent.files) == {"prompts/advisor.md"}  # type: ignore[attr-defined]
    assert agent.files["prompts/advisor.md"] == b.read_text("prompts/advisor.md")  # type: ignore[attr-defined]
    # And the snapshot serves both from the item views.
    snapshot = registry_with(b.root)
    assert any(SIBLING in c.files for c in snapshot.active_capabilities_of("valid_action"))
    assert any("prompts/advisor.md" in a.files for versions in snapshot._agents.values() for a in versions)


def test_the_path_is_the_one_the_manifest_writes(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_action")
    b.mutate(
        "capabilities/note-add.yaml",
        lambda d: d["spec"]["approval"].update(summaryTemplate="./templates/note-summary.md.j2"),
    )
    keys = {k for i in items(b.root).values() for k in i.files}  # type: ignore[attr-defined]
    assert "./templates/note-summary.md.j2" in keys


def test_a_locale_sibling_is_only_a_template_with_a_language_tag_between_name_and_extension() -> None:
    texts = {
        "templates/a.md.j2": "",
        "templates/a.xx.md.j2": "",
        "templates/a.xx-YY.md.j2": "",
        "templates/a.b.md.j2": "",  # one letter is not a language tag
        "templates/ab.xx.md.j2": "",  # another name
        "other/a.xx.md.j2": "",  # another directory
    }
    assert locale_siblings("templates/a.md.j2", texts) == ["templates/a.xx-YY.md.j2", "templates/a.xx.md.j2"]


def test_the_installer_stores_what_the_validator_checks(tmp_path: Path) -> None:
    """One list of which fields name files: `referenced_files`. A path it finds under templates/ or prompts/
    is a path that is stored; nothing else is."""
    bundle = load_pack(pack_builder(tmp_path, "valid_action").root)
    named: set[str] = set()
    for manifest in bundle.manifests:
        named |= {ref.rel for ref in stored_file_refs(manifest)}
    stored: set[str] = set()
    for item in build_items(bundle, Index(bundle, {})):
        stored |= set(item.files)
    assert named == stored and any(p.startswith("prompts/") for p in named)
    assert not any(not p.startswith(("templates/", "prompts/")) for p in stored)


def test_a_missing_template_is_refused_by_v3_and_is_not_stored(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    b.delete("templates/weather-current.md.j2")
    report = b.validate()
    assert [(i.rule, i.path) for i in report.errors if i.rule == "V3"] == [("V3", "/spec/response/template")]
    assert "does not exist" in next(i.message for i in report.errors if i.rule == "V3")
    assert all(not i.files for i in build_items(b.load(), Index(b.load(), {})))


def test_a_missing_prompt_is_refused_by_v3(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_action")
    b.delete("prompts/advisor.md")
    assert [i.rule for i in b.validate().errors if i.file.endswith("case-advisor.yaml")] == ["V3"]


# ---- limits (V6) ---------------------------------------------------------------------------------------


def v6(b):  # type: ignore[no-untyped-def]
    return [i for i in b.validate().errors if i.rule == "V6"]


def test_a_template_over_256_kib_is_refused_naming_the_file(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    b.write_text("templates/weather-current.md.j2", "x" * (256 * 1024 + 1))
    [issue] = v6(b)
    assert issue.file == "templates/weather-current.md.j2" and "262145" in issue.message


def test_a_template_of_exactly_256_kib_is_accepted(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    b.write_text("templates/weather-current.md.j2", "x" * (256 * 1024))
    assert v6(b) == []


def test_the_files_of_one_item_over_1_mib_are_refused(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    for tag in ("aa", "bb", "cc", "dd"):
        b.write_text(f"templates/weather-current.{tag}.md.j2", "x" * (250 * 1024))
    b.write_text("templates/weather-current.md.j2", "x" * (250 * 1024))
    [issue] = v6(b)
    assert "1048576" in issue.message and issue.file.startswith("templates/weather-current")


def test_a_gazetteer_over_5000_values_or_20000_aliases_is_refused_naming_the_file(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    b.write_yaml("entities/locations.yaml", {f"v{n}": [f"a{n}"] for n in range(5001)})
    [issue] = v6(b)
    assert issue.file == "entities/locations.yaml" and "5001 values" in issue.message
    b.write_yaml("entities/locations.yaml", {f"v{n}": [f"a{n}-{k}" for k in range(4001)] for n in range(5)})
    [issue] = v6(b)
    assert issue.file == "entities/locations.yaml" and "20005 aliases" in issue.message
    b.write_yaml("entities/locations.yaml", {f"v{n}": [f"a{n}"] for n in range(5000)})
    assert v6(b) == []


# ---- the hashes (ADR-004) ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pack", "path", "item_id"),
    [
        ("valid_minimal", "templates/weather-current.md.j2", "weather.current.read"),
        ("valid_action", "prompts/advisor.md", None),
        ("valid_minimal", "entities/locations.yaml", "sample.location"),
    ],
)
def test_the_contract_hash_does_not_move_when_a_stored_file_changes_but_the_content_hash_does(
    tmp_path: Path, pack: str, path: str, item_id: str | None
) -> None:
    one = pack_builder(tmp_path / "one", pack)
    two = pack_builder(tmp_path / "two", pack)
    if path.endswith(".yaml"):
        two.write_yaml(path, {"hanoi": ["Hanoi", "Ha Noi"], "extra": ["Elsewhere"]})
    else:
        two.write_text(path, two.read_text(path) + "\nOne more line.\n")
    first, second = load_pack(one.root), load_pack(two.root)
    assert first.content_hash != second.content_hash  # the release covers every file
    before = {(i.kind, i.item_id): i for i in build_items(first, Index(first, {}))}
    after = {(i.kind, i.item_id): i for i in build_items(second, Index(second, {}))}
    assert before.keys() == after.keys()
    assert {k: v.contract_hash for k, v in before.items()} == {k: v.contract_hash for k, v in after.items()}
    if not path.endswith(".yaml"):
        assert {k: v.files for k, v in before.items()} != {k: v.files for k, v in after.items()}
