"""The routing fixture pack (WP-2.4) is a valid pack: it passes the real validator, every rule included, and
holds one capability per execution type — so that every row of the decision table has a case before the real
implementations exist."""

import json
import shutil
from pathlib import Path

import pytest

from tests.support.packs import PackBuilder
from tests.support.registry import registry_with
from tests.support.routing import ROUTING_PACK

pytestmark = pytest.mark.unit


def test_the_routing_pack_passes_the_validator() -> None:
    report = PackBuilder(ROUTING_PACK).validate()
    assert report.valid
    assert [
        i.rule for i in report.issues if i.severity == "error"
    ] == []  # warnings are the coverage rules K*


def test_one_capability_per_execution_type_and_the_shapes_the_cases_need() -> None:
    snapshot = registry_with(ROUTING_PACK, enabled={"acme": ["routing_pack"]})
    caps = {c.capability_id: c for c in snapshot.capabilities_for("acme")}
    assert {c.execution_type for c in caps.values()} == {"tool", "retrieval", "agent", "workflow"}
    assert caps["rt.kb.search"].execution_type == "retrieval" and not caps["rt.kb.search"].input_defaults
    assert (caps["rt.note.write"].side_effect, caps["rt.note.write"].risk_tier) == (True, "R2")
    assert (caps["rt.order.submit"].side_effect, caps["rt.order.submit"].routable) == (True, False)
    assert caps["rt.order.submit"].risk_tier == "R3" and caps["rt.customers.search"].routable is False
    intents = {i.intent_id: i for i in snapshot.intents_for("acme")}
    assert intents["rt.compare_periods"].strategy == "plan"
    assert [i for i, v in intents.items() if not v.patterns] == ["rt.briefing", "rt.note_write"]
    customer = next(t for t in snapshot.entity_types_for("acme") if t.entity_type_id == "rt.customer")
    assert customer.extractor == "lookup" and customer.lookup is not None
    assert customer.lookup.capability == "rt.customers.search"


def test_the_routing_dataset_has_at_least_28_cases_and_no_policy_file_ships() -> None:
    lines = (
        (ROUTING_PACK / "evaluations" / "datasets" / "routing.jsonl").read_text(encoding="utf-8").splitlines()
    )
    cases = [json.loads(line) for line in lines if line.strip()]
    assert len(cases) >= 28 and len({c["id"] for c in cases}) == len(cases)
    assert not (ROUTING_PACK / "policies").exists()


def test_c7_covers_a_retrieval_question_without_an_entity_and_still_catches_other_inputs(
    tmp_path: Path,
) -> None:
    """08 §4.1, §12 C7: a retrieval capability's `question` is filled from the message, so an intent over it
    needs no entity; every other required input that nothing fills is still an error."""
    copy = tmp_path / "routing_pack"
    shutil.copytree(ROUTING_PACK, copy)
    builder = PackBuilder(copy)
    assert [i for i in builder.validate().issues if i.rule == "C7"] == []
    builder.mutate("intents/order_create.yaml", lambda doc: doc["spec"].update(entities=[]))
    errors = [i for i in builder.validate().issues if i.rule == "C7"]
    assert [(i.severity, i.file) for i in errors] == [("error", "intents/order_create.yaml")]
    assert "required input 'sku'" in errors[0].message
