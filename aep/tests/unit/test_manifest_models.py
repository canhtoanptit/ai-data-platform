"""The manifest models accept every example manifest of 08, and refuse what they should."""

import copy
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from aep.registry.manifests import KIND_MODELS, PLATFORM_FAILURE_MODES, CapabilityManifest, DomainPackManifest

pytestmark = pytest.mark.unit

DOC = Path(__file__).resolve().parents[3] / "docs" / "platform" / "08-domain-pack-sdk.md"


def _examples() -> list[tuple[str, dict[str, Any]]]:
    text = DOC.read_text(encoding="utf-8")
    found = []
    for n, block in enumerate(re.findall(r"```yaml\n(.*?)```", text, re.DOTALL), start=1):
        if not re.search(r"^kind: \w+", block, re.MULTILINE):
            continue
        doc = yaml.safe_load(block)
        found.append((f"block {n}: {doc['kind']} {doc['metadata']['id']}", doc))
    return found


EXAMPLES = _examples()


def _example(kind: str) -> dict[str, Any]:
    """A fresh copy of the first example of a kind: a test that breaks it must not break the next test."""
    return copy.deepcopy(next(doc for _, doc in EXAMPLES if doc["kind"] == kind))


def test_the_document_has_examples_of_every_kind_of_manifest_it_defines() -> None:
    kinds = {doc["kind"] for _, doc in EXAMPLES}
    assert kinds == set(KIND_MODELS)


@pytest.mark.parametrize(("label", "doc"), EXAMPLES, ids=[label for label, _ in EXAMPLES])
def test_every_example_manifest_in_08_parses(label: str, doc: dict[str, Any]) -> None:
    model = KIND_MODELS[doc["kind"]].model_validate(doc)
    assert model.metadata.id == doc["metadata"]["id"]


def test_the_examples_survive_a_round_trip_with_their_camel_case_keys() -> None:
    for _, doc in EXAMPLES:
        model = KIND_MODELS[doc["kind"]].model_validate(doc)
        again = KIND_MODELS[doc["kind"]].model_validate(model.model_dump(by_alias=True, mode="json"))
        assert again == model


def test_a_misspelt_key_is_an_error_not_ignored() -> None:
    doc = _example("Capability")
    doc["spec"]["routabel"] = True
    with pytest.raises(ValidationError):
        CapabilityManifest.model_validate(doc)


def test_the_python_name_of_a_field_is_accepted_beside_its_alias() -> None:
    doc = _example("DomainPack")
    doc["spec"]["platform_compat"] = doc["spec"].pop("platformCompat")
    assert DomainPackManifest.model_validate(doc).spec.platform_compat


def test_a_role_binding_for_a_service_principal_is_refused_as_rule_r3() -> None:
    doc = _example("DomainPack")
    doc["spec"]["roleBindings"][0]["principal"] = "service:kb-sync"
    with pytest.raises(ValidationError) as exc:
        DomainPackManifest.model_validate(doc)
    assert exc.value.errors()[0]["type"] == "rule_R3"


def test_the_platforms_starting_failure_modes_are_the_eight_of_08() -> None:
    text = DOC.read_text(encoding="utf-8")
    assert len(PLATFORM_FAILURE_MODES) == 8
    for mode in PLATFORM_FAILURE_MODES:
        assert f"| `{mode}` |" in text


def test_a_retrieval_capability_has_no_threshold_field() -> None:
    doc = _example("Capability")
    doc["spec"]["executionType"] = "retrieval"
    doc["spec"]["implementation"] = {"knowledgeSources": ["a.b"], "threshold": 0.5}
    with pytest.raises(ValidationError):
        CapabilityManifest.model_validate(doc)
