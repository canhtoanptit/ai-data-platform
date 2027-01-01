"""Every numbered rule of 08 §12 has a pack that breaks exactly it (WP-1.2)."""

from pathlib import Path

import pytest

from tests.support.packs import pack_builder
from tests.unit.rules_cases_core import CASES as CORE
from tests.unit.rules_cases_core import PASSING as CORE_PASSING
from tests.unit.rules_cases_eval import CASES as EVAL
from tests.unit.rules_cases_eval import PASSING as EVAL_PASSING
from tests.unit.rules_cases_python import CASES as PYTHON
from tests.unit.rules_cases_python import PASSING as PYTHON_PASSING
from tests.unit.rules_cases_safety import CASES as SAFETY
from tests.unit.rules_cases_safety import PASSING as SAFETY_PASSING
from tests.unit.rules_support import Case, build

pytestmark = pytest.mark.unit

ALL_CASES: list[Case] = [*CORE, *EVAL, *SAFETY, *PYTHON]
PASSING_CASES: list[Case] = [*CORE_PASSING, *EVAL_PASSING, *SAFETY_PASSING, *PYTHON_PASSING]


@pytest.mark.parametrize("c", ALL_CASES, ids=str)
def test_the_mutation_breaks_its_rule_and_only_its_rule(tmp_path: Path, c: Case) -> None:
    report = build(tmp_path, c).validate(**c.kw)
    found = {i.rule for i in report.issues if i.severity == c.severity}
    assert c.rule in found, (
        f"{c.rule} not reported; got {sorted((i.rule, i.message[:80]) for i in report.issues)}"
    )
    # "and no unrelated error": a mutation that trips a second rule is a bad mutation unless it says so.
    unrelated = {i.rule for i in report.errors} - {c.rule} - c.also
    assert not unrelated, [(i.rule, i.path, i.message) for i in report.errors if i.rule in unrelated]
    assert report.valid is (c.severity != "error")


@pytest.mark.parametrize("c", PASSING_CASES, ids=str)
def test_these_variations_validate(tmp_path: Path, c: Case) -> None:
    report = build(tmp_path, c).validate(**c.kw)
    assert report.valid, [(i.rule, i.path, i.message) for i in report.errors]


def test_valid_minimal_pack_has_no_errors(tmp_path: Path) -> None:
    report = pack_builder(tmp_path, "valid_minimal").validate()
    assert report.valid and not report.errors


# ---------------------------------------------------------------------------------------------------------
# Coverage rules K1-K17: each is a warning, and a warning never makes a pack invalid.

import json  # noqa: E402
import math  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
from typing import Any  # noqa: E402

from aep.common.stats import wilson  # noqa: E402
from aep.registry.issues import ValidationReport  # noqa: E402
from tests.support.packs import PACKS_DIR, PackBuilder  # noqa: E402
from tests.unit.rules_support import (  # noqa: E402
    DELETE,
    KNOW_POL,
    MIN_INTENT,
    MIN_ROUTING,
    call,
    edit,
)

EN_DASH = chr(0x2013)  # the interval of the K15 line is written with an en dash
# What every agent's output schema holds (rule C16).
CITED_CALLS: dict[str, Any] = {"cited_calls": {"type": "array", "items": {"type": "string"}}}
WF = "workflows/promise-flow.yaml"
SEMANTIC_DS = "evaluations/datasets/semantic-query.jsonl"
SEM_VERIFIED = "semantic/collections-verified.yaml"
ROUTING_DS = "evaluations/datasets/routing.jsonl"
JUDGE_DS = "evaluations/datasets/judge.unsupported-statement.jsonl"
PLANNER_DS = "evaluations/datasets/planner.jsonl"


def _expect_an_answer(**fields: Any) -> Any:
    """Turns each case that expects a decline into one that expects an answer, keeping its shape valid."""

    def apply(rows: list[dict[str, Any]]) -> None:
        for r in rows:
            if r.pop("expected_outcome", None) is not None:
                r.update(fields)

    return apply


def warned(report: ValidationReport, rule: str) -> list[str]:
    """The messages of rule `rule`; asserts they are warnings and that the pack is still valid."""
    found = [i for i in report.issues if i.rule == rule]
    assert found, f"{rule} not reported: {[(i.rule, i.message[:60]) for i in report.issues]}"
    assert all(i.severity == "warning" for i in found)
    assert report.valid, [(i.rule, i.message) for i in report.errors]
    return [i.message for i in found]


def silent(report: ValidationReport, rule: str) -> None:
    assert not [i for i in report.issues if i.rule == rule], [
        i.message for i in report.issues if i.rule == rule
    ]


def pack(tmp_path: Path, base: str, *steps: Any) -> PackBuilder:
    b = pack_builder(tmp_path, base)
    for step in steps:
        step(b)
    return b


def _two_intents(b: PackBuilder) -> None:
    other = json.loads(json.dumps(__import__("yaml").safe_load(b.read_text(MIN_INTENT))))
    other["metadata"]["id"] = "weather.other_conditions"
    other["spec"]["examples"] = [f"A different way to ask number {n}" for n in range(8)]
    other["spec"]["patterns"] = ["\\bclimate\\b"]
    b.write_yaml("intents/other.yaml", other)


def test_valid_evaluator_pack_has_no_errors_and_no_k16_or_k17(tmp_path: Path) -> None:
    report = pack_builder(tmp_path, "valid_evaluator").validate()
    assert report.valid
    assert not {i.rule for i in report.issues} & {"K16", "K17"}


@pytest.mark.parametrize(
    "name", ["valid_knowledge", "valid_semantic", "valid_action", "valid_plan", "valid_python"]
)
def test_the_clean_fixture_packs_report_nothing_at_all(tmp_path: Path, name: str) -> None:
    report = pack_builder(tmp_path, name).validate()
    assert report.issues == [], [(i.rule, i.message) for i in report.issues]


def test_valid_knowledge_pack_is_clean(tmp_path: Path) -> None:
    assert pack_builder(tmp_path, "valid_knowledge").validate().issues == []


def test_valid_semantic_pack_is_clean(tmp_path: Path) -> None:
    assert pack_builder(tmp_path, "valid_semantic").validate().issues == []


def test_valid_action_pack_is_clean(tmp_path: Path) -> None:
    assert pack_builder(tmp_path, "valid_action").validate().issues == []


def test_valid_plan_pack_is_clean(tmp_path: Path) -> None:
    assert pack_builder(tmp_path, "valid_plan").validate().issues == []


def test_valid_evaluator_dataset_is_the_generators_output(tmp_path: Path) -> None:
    out = tmp_path / "regenerated.jsonl"
    subprocess.run(
        [sys.executable, str(PACKS_DIR / "make_valid_evaluator_dataset.py"), str(out)], check=True, timeout=30
    )
    committed = (
        PACKS_DIR / "valid_evaluator" / "evaluations" / "datasets" / "judge.unsupported-statement.jsonl"
    )
    assert out.read_bytes() == committed.read_bytes()


def test_intent_without_patterns_is_valid(tmp_path: Path) -> None:
    report = pack(tmp_path, "valid_minimal", edit(MIN_INTENT, **{"spec.patterns": []})).validate()
    assert report.valid
    assert "SF11" not in report.rule_ids()


def test_intent_with_neither_patterns_nor_examples_fails_s11(tmp_path: Path) -> None:
    report = pack(
        tmp_path, "valid_minimal", edit(MIN_INTENT, **{"spec.patterns": [], "spec.examples": []})
    ).validate()
    assert "SF11" in report.rule_ids() and not report.valid


# K1 - K4 -------------------------------------------------------------------------------------------------


def test_k1_few_examples(tmp_path: Path) -> None:
    report = pack(
        tmp_path, "valid_minimal", edit(MIN_INTENT, **{"spec.examples": ["a", "b", "c"]})
    ).validate()
    assert "3 examples" in warned(report, "K1")[0]


def test_k1_patterns_without_examples(tmp_path: Path) -> None:
    report = pack(tmp_path, "valid_minimal", edit(MIN_INTENT, **{"spec.examples": []})).validate()
    assert "patterns but no examples" in warned(report, "K1")[0]


def test_k2_required_entity_without_prompt(tmp_path: Path) -> None:
    report = pack(
        tmp_path, "valid_minimal", edit(MIN_INTENT, **{"spec.entities.0.prompt": DELETE})
    ).validate()
    warned(report, "K2")


def test_k3_too_few_dataset_cases(tmp_path: Path) -> None:
    messages = warned(pack_builder(tmp_path, "valid_minimal").validate(), "K3")
    assert any("for weather.current_conditions" in m for m in messages)
    assert any("expecting no intent" in m for m in messages)


def test_k3_is_quiet_when_the_cases_are_there(tmp_path: Path) -> None:
    silent(pack_builder(tmp_path, "valid_plan").validate(), "K3")


def test_k4_dataset_case_repeats_example(tmp_path: Path) -> None:
    b = pack(
        tmp_path,
        "valid_minimal",
        call(
            ROUTING_DS,
            lambda rows: rows.append(
                {
                    "id": "dup",
                    "text": "what is the  WEATHER in Hanoi today?",
                    "as_user": "alice",
                    "expected_capability": "weather.current.read",
                    "expected_mode": "run",
                }
            ),
        ),
    )
    assert "repeats an example" in warned(b.validate(), "K4")[0]


def test_k4_example_shared_by_two_intents(tmp_path: Path) -> None:
    def share(b: PackBuilder) -> None:
        _two_intents(b)
        b.mutate("intents/other.yaml", lambda d: d["spec"]["examples"].append("Is Da Nang hot today?"))

    assert "shared by" in warned(pack(tmp_path, "valid_minimal", share).validate(), "K4")[0]


def test_k4_positive_example_matches_a_pattern_of_another_intent(tmp_path: Path) -> None:
    def clash(b: PackBuilder) -> None:
        _two_intents(b)
        b.mutate("intents/other.yaml", lambda d: d["spec"].update(patterns=["\\bumbrella\\b"]))

    assert "matches a pattern of" in warned(pack(tmp_path, "valid_minimal", clash).validate(), "K4")[0]


# K5 - K9 -------------------------------------------------------------------------------------------------


def test_k5_few_verified_queries(tmp_path: Path) -> None:
    report = pack(
        tmp_path, "valid_semantic", call(SEM_VERIFIED, lambda q: q.__delitem__(slice(3, None)))
    ).validate()
    assert "3 verified queries" in warned(report, "K5")[0]


def test_k5_member_used_by_no_verified_query(tmp_path: Path) -> None:
    b = pack(
        tmp_path,
        "valid_semantic",
        call("semantic/collections-metrics.yaml", lambda d: d["spec"]["measures"].append({"name": "lonely"})),
    )
    assert "'lonely'" in warned(b.validate(), "K5")[0]


def test_k6_too_few_semantic_cases(tmp_path: Path) -> None:
    report = pack(
        tmp_path, "valid_semantic", call(SEMANTIC_DS, lambda rows: rows.__delitem__(slice(10, 25)))
    ).validate()
    assert any("at least 30" in m for m in warned(report, "K6"))


def test_k6_no_decline_cases(tmp_path: Path) -> None:
    report = pack(
        tmp_path,
        "valid_semantic",
        call(SEMANTIC_DS, _expect_an_answer(reference_sql="select 1")),
    ).validate()
    assert any("cannot_answer" in m for m in warned(report, "K6"))


def test_k6_single_user(tmp_path: Path) -> None:
    report = pack(
        tmp_path, "valid_semantic", call(SEMANTIC_DS, lambda rows: [r.update(as_user="alice") for r in rows])
    ).validate()
    assert any("only one user" in m for m in warned(report, "K6"))


def test_k7_case_repeats_verified_question(tmp_path: Path) -> None:
    report = pack(
        tmp_path,
        "valid_semantic",
        call(SEMANTIC_DS, lambda rows: rows[0].update(question="Cure rate BY team")),
    ).validate()
    assert "repeats a verified question" in warned(report, "K7")[0]


def test_k8_too_few_retrieval_cases(tmp_path: Path) -> None:
    report = pack(
        tmp_path,
        "valid_knowledge",
        call("evaluations/datasets/retrieval-policies.jsonl", lambda rows: rows.__delitem__(slice(10, None))),
    ).validate()
    assert "10 retrieval cases" in warned(report, "K8")[0]


def test_k8_too_few_grounding_cases(tmp_path: Path) -> None:
    report = pack(
        tmp_path,
        "valid_knowledge",
        call("evaluations/datasets/grounding-policies.jsonl", lambda rows: rows.__delitem__(slice(0, 4))),
    ).validate()
    assert any("grounding cases" in m for m in warned(report, "K8"))


def test_k8_no_insufficient_cases(tmp_path: Path) -> None:
    report = pack(
        tmp_path,
        "valid_knowledge",
        call(
            "evaluations/datasets/grounding-policies.jsonl",
            _expect_an_answer(expected_facts=["f"], must_cite=["d"]),
        ),
    ).validate()
    assert any("insufficient" in m for m in warned(report, "K8"))


def test_k8_single_user(tmp_path: Path) -> None:
    def one_user(rows: list[dict[str, Any]]) -> None:
        for r in rows:
            r["as_user"] = "alice"

    b = pack(
        tmp_path,
        "valid_knowledge",
        call("evaluations/datasets/grounding-policies.jsonl", one_user),
        call("evaluations/datasets/retrieval-policies.jsonl", one_user),
    )
    assert any("only one user" in m for m in warned(b.validate(), "K8"))


def test_k9_approved_answer_expiring(tmp_path: Path) -> None:
    path = "knowledge/policies/annual-leave-answer.md"

    def expiring(b: PackBuilder) -> None:
        b.write_text(path, b.read_text(path).replace("validUntil: 2099-01-01", "validUntil: 2026-12-20"))

    assert "valid until 2026-12-20" in warned(pack(tmp_path, "valid_knowledge", expiring).validate(), "K9")[0]

    def lapsed(b: PackBuilder) -> None:
        b.write_text(path, b.read_text(path).replace("validUntil: 2099-01-01", "validUntil: 2025-01-01"))

    silent(pack(tmp_path / "again", "valid_knowledge").validate(), "K9")
    warned(pack(tmp_path / "later", "valid_knowledge", lapsed).validate(), "K9")


# K10 - K11 -----------------------------------------------------------------------------------------------


def test_k10_too_few_compound_cases(tmp_path: Path) -> None:
    messages = warned(pack(tmp_path, "valid_minimal", _two_intents).validate(), "K10")
    assert any("compound routing cases" in m for m in messages)


def test_k10_too_few_look_alike_cases(tmp_path: Path) -> None:
    compound = [
        {
            "id": f"c{n}",
            "text": f"first thing number {n} and second thing number {n}",
            "as_user": "alice",
            "expected_parts": [
                {"text": "a", "expected_capability": "weather.current.read", "expected_status": "run"},
                {"text": "b", "expected_capability": "weather.current.read", "expected_status": "run"},
            ],
        }
        for n in range(5)
    ]
    b = pack(tmp_path, "valid_minimal", _two_intents, call(ROUTING_DS, lambda rows: rows.extend(compound)))
    messages = warned(b.validate(), "K10")
    assert len(messages) == 1 and "trip the compound hint" in messages[0]


def test_k10_not_applied_to_a_single_intent_pack(tmp_path: Path) -> None:
    silent(pack_builder(tmp_path, "valid_minimal").validate(), "K10")


def test_k11_plan_intent_without_example(tmp_path: Path) -> None:
    report = pack(
        tmp_path, "valid_plan", edit("intents/compare-periods.yaml", **{"spec.planExamples": []})
    ).validate()
    assert "no plan example" in warned(report, "K11")[0]


def test_k11_too_few_planner_cases(tmp_path: Path) -> None:
    report = pack(
        tmp_path, "valid_plan", call(PLANNER_DS, lambda rows: rows.__delitem__(slice(0, 5)))
    ).validate()
    assert any("planner cases" in m for m in warned(report, "K11"))


def test_k11_no_decline_cases(tmp_path: Path) -> None:
    report = pack(
        tmp_path,
        "valid_plan",
        call(PLANNER_DS, _expect_an_answer(expected={"capabilities": ["sales.revenue.read"]})),
    ).validate()
    assert any("not_possible" in m for m in warned(report, "K11"))


def _proposing_agent(b: PackBuilder) -> None:
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "required": ["question"],
        "properties": {"question": {"type": "string", "maxLength": 500}},
    }
    out = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "required": ["answer", "cited_calls"],
        "properties": {"answer": {"type": "string"}, **CITED_CALLS},
    }
    b.write_json("schemas/agent-in.json", schema).write_json("schemas/agent-out.json", out)
    b.write_text("prompts/agent.md", "<!-- prompt: sales.advisor@1.0.0 -->\nHelp.\n")
    meta = {"version": "1.0.0", "owner": "o", "title": "t", "description": "d"}
    b.write_yaml(
        "agents/advisor.yaml",
        {
            "apiVersion": "aep.platform/v1",
            "kind": "Agent",
            "metadata": {"id": "sales.advisor", **meta},
            "spec": {
                "purpose": "p",
                "modelProfile": "general-reasoning",
                "prompt": "prompts/agent.md",
                "allowedCapabilities": ["sales.revenue.read"],
                "mayPropose": ["analytics.compare_periods"],
                "inputSchema": "schemas/agent-in.json",
                "outputSchema": "schemas/agent-out.json",
            },
        },
    )
    b.write_yaml(
        "capabilities/advise.yaml",
        {
            "apiVersion": "aep.platform/v1",
            "kind": "Capability",
            "metadata": {"id": "sales.advise", **meta},
            "spec": {
                "domain": "sales",
                "executionType": "agent",
                "routable": True,
                "implementation": {"agentRef": "sales.advisor@1"},
                "inputSchema": "schemas/agent-in.json",
                "outputSchema": "schemas/agent-out.json",
                "inputDefaults": {"question": "$ctx.message"},
                "authorization": {"permission": "sales.revenue.read"},
                "risk": {"tier": "R0", "idempotent": True},
                "approval": {"mode": "none"},
                "response": {"mode": "passthrough"},
            },
        },
    )
    b.mutate(
        "capabilities/compare-periods.yaml",
        lambda d: d["spec"].update(
            routable=True, proposal={"summaryTemplate": "Compare {{ previous }} with {{ current }}"}
        ),
    )
    b.mutate("intents/compare-periods.yaml", lambda d: d["spec"]["capabilities"].append("sales.advise"))


def test_k11_plan_intent_lists_a_proposing_agent(tmp_path: Path) -> None:
    report = pack(tmp_path, "valid_plan", _proposing_agent).validate()
    assert any("proposes actions" in m for m in warned(report, "K11"))


# K12 -----------------------------------------------------------------------------------------------------

NOTE = "capabilities/note-add.yaml"


def test_k12_write_without_summary_template(tmp_path: Path) -> None:
    report = pack(
        tmp_path, "valid_action", edit(NOTE, **{"spec.approval.summaryTemplate": DELETE})
    ).validate()
    assert "clause 1" in warned(report, "K12")[0]


def test_k12_r3_step_without_evidence_or_acknowledgements(tmp_path: Path) -> None:
    report = pack(
        tmp_path,
        "valid_action",
        call(WF, lambda d: d["spec"]["steps"][1].pop("approvalEvidence")),
        edit("capabilities/promise-create.yaml", **{"spec.approval.acknowledgements": []}),
    ).validate()
    messages = warned(report, "K12")
    assert any("approvalEvidence" in m for m in messages) and any("acknowledgements" in m for m in messages)


def test_k12_r2_write_that_only_a_person_can_settle(tmp_path: Path) -> None:
    def compensated_note(b: PackBuilder) -> None:
        b.mutate(
            WF,
            lambda d: d["spec"]["steps"].append(
                {
                    "id": "note",
                    "capability": "collections.note.add",
                    "dependsOn": ["read"],
                    "input": {"case_id": "${input.case_id}", "note": "recorded"},
                    "compensation": {
                        "capability": "collections.promise.cancel",
                        "input": {"promise_id": "${steps.read.output.case_id}"},
                    },
                }
            ),
        )
        b.mutate(
            "capabilities/promise-cancel.yaml",
            lambda d: d["spec"]["risk"]["undoes"].append("collections.note.add"),
        )
        b.mutate(NOTE, lambda d: d["spec"]["risk"].update(idempotent=False))
        # the compensation may use only workflow input and its own step: say so with the step's own output
        b.mutate(
            WF,
            lambda d: d["spec"]["steps"][2]["compensation"]["input"].update(
                promise_id="${steps.note.output.note_id}"
            ),
        )

    report = pack(tmp_path, "valid_action", compensated_note).validate()
    assert "clause 3" in warned(report, "K12")[0]


def test_k12_idempotent_write_with_retry_none(tmp_path: Path) -> None:
    report = pack(tmp_path, "valid_action", edit(NOTE, **{"spec.limits": {"retryPolicy": "none"}})).validate()
    assert "clause 4" in warned(report, "K12")[0]


# K13 - K14 -----------------------------------------------------------------------------------------------


def _agent_over(*allowed: str, external: bool = True) -> Any:
    def apply(b: PackBuilder) -> None:
        sch = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "additionalProperties": False,
            "required": ["question"],
            "properties": {"question": {"type": "string", "maxLength": 500}},
        }
        b.write_json("schemas/q-in.json", sch).write_json(
            "schemas/q-out.json",
            {**sch, "required": ["answer"], "properties": {"answer": {"type": "string"}}},
        )
        b.write_json(
            "schemas/r-out.json",
            {
                **sch,
                "required": ["answer", "cited_calls"],
                "properties": {"answer": {"type": "string"}, **CITED_CALLS},
            },
        )
        meta = {"version": "1.0.0", "owner": "o", "title": "t", "description": "d"}
        if external:
            b.write_yaml(
                "tools/web.yaml",
                {
                    "apiVersion": "aep.platform/v1",
                    "kind": "Tool",
                    "metadata": {"id": "kb_web.search", **meta},
                    "spec": {
                        "implementation": {
                            "type": "http",
                            "method": "GET",
                            "urlTemplate": "https://api.example.com/search",
                            "query": {"q": "{question}"},
                        },
                        "inputSchema": "schemas/q-in.json",
                        "outputSchema": "schemas/q-out.json",
                        "permission": "kb.general.read",
                        "riskTier": "R0",
                        "idempotent": True,
                        "connector": {
                            "identity": "connector.web",
                            "auth": {"mode": "none"},
                            "egress": {"allowedHosts": ["api.example.com"]},
                        },
                    },
                },
            )
            b.write_yaml(
                "capabilities/web.yaml",
                {
                    "apiVersion": "aep.platform/v1",
                    "kind": "Capability",
                    "metadata": {"id": "kb.web.search", **meta},
                    "spec": {
                        "domain": "kb",
                        "executionType": "tool",
                        "routable": False,
                        "implementation": {"toolRef": "kb_web.search@1"},
                        "inputSchema": "schemas/q-in.json",
                        "outputSchema": "schemas/q-out.json",
                        "authorization": {"permission": "kb.general.read"},
                        "risk": {"tier": "R0", "idempotent": True, "externalCommunication": True},
                        "approval": {"mode": "none"},
                        "response": {"mode": "passthrough"},
                    },
                },
            )
        b.write_text("prompts/r.md", "<!-- prompt: kb.researcher@1.0.0 -->\nResearch.\n")
        b.write_yaml(
            "agents/researcher.yaml",
            {
                "apiVersion": "aep.platform/v1",
                "kind": "Agent",
                "metadata": {"id": "kb.researcher", **meta},
                "spec": {
                    "purpose": "p",
                    "modelProfile": "general-reasoning",
                    "prompt": "prompts/r.md",
                    "allowedCapabilities": list(allowed),
                    "inputSchema": "schemas/q-in.json",
                    "outputSchema": "schemas/r-out.json",
                },
            },
        )

    return apply


def test_k13_agent_that_reads_untrusted_content_and_can_call_outside(tmp_path: Path) -> None:
    b = pack(tmp_path, "valid_knowledge", _agent_over("kb.policies.search", "kb.web.search"))
    assert len(warned(b.validate(), "K13")) == 1


def test_k13_trusted_local_source_is_not_an_untrusted_reader(tmp_path: Path) -> None:
    trusted = edit(
        KNOW_POL,
        **{"spec.trusted": True, "spec.trustBasis": "Published only by the HR policy team after review."},
    )
    silent(
        pack(
            tmp_path, "valid_knowledge", trusted, _agent_over("kb.policies.search", "kb.web.search")
        ).validate(),
        "K13",
    )


def test_k13_trusted_but_pushed_source_is_still_an_untrusted_reader(tmp_path: Path) -> None:
    trusted = edit(
        "knowledge/collections-policy.yaml",
        **{"spec.trusted": True, "spec.trustBasis": "Published only by the policy team after review."},
    )
    report = pack(
        tmp_path, "valid_knowledge", trusted, _agent_over("kb.collections.search", "kb.web.search")
    ).validate()
    assert len(warned(report, "K13")) == 1
    assert any("guards.trusted_sources" in line for line in report.info)


def test_k14_write_step_bound_to_a_bounded_output(tmp_path: Path) -> None:
    def triage(b: PackBuilder) -> None:
        closed = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "additionalProperties": False,
            "required": ["urgency"],
            "properties": {"urgency": {"enum": ["low", "high"]}},
        }
        b.write_json("schemas/triage-out.json", closed).write_json(
            "schemas/triage-in.json",
            {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "type": "object",
                "additionalProperties": False,
                "required": ["case_id"],
                "properties": {"case_id": {"type": "string"}},
            },
        )
        meta = {"version": "1.0.0", "owner": "o", "title": "t", "description": "d"}
        b.write_yaml(
            "tools/triage.yaml",
            {
                "apiVersion": "aep.platform/v1",
                "kind": "Tool",
                "metadata": {"id": "collections_api.triage", **meta},
                "spec": {
                    "implementation": {
                        "type": "http",
                        "method": "GET",
                        "urlTemplate": "http://api:8000/api/triage",
                    },
                    "inputSchema": "schemas/triage-in.json",
                    "outputSchema": "schemas/triage-out.json",
                    "permission": "collections.case.read",
                    "riskTier": "R0",
                    "idempotent": True,
                    "connector": {
                        "identity": "connector.collections_api",
                        "auth": {"mode": "transaction_token", "audiences": ["api"]},
                        "egress": {"allowedHosts": ["api:8000"]},
                    },
                },
            },
        )
        b.write_yaml(
            "capabilities/triage.yaml",
            {
                "apiVersion": "aep.platform/v1",
                "kind": "Capability",
                "metadata": {"id": "collections.case.triage", **meta},
                "spec": {
                    "domain": "collections",
                    "executionType": "tool",
                    "routable": False,
                    "implementation": {"toolRef": "collections_api.triage@1"},
                    "inputSchema": "schemas/triage-in.json",
                    "outputSchema": "schemas/triage-out.json",
                    "authorization": {"permission": "collections.case.read"},
                    "risk": {"tier": "R0", "idempotent": True, "boundedOutput": True},
                    "approval": {"mode": "none"},
                    "response": {"mode": "passthrough"},
                },
            },
        )
        b.mutate(
            WF,
            lambda d: d["spec"]["steps"].extend(
                [
                    {
                        "id": "triage",
                        "capability": "collections.case.triage",
                        "input": {"case_id": "${input.case_id}"},
                    },
                    {
                        "id": "note",
                        "capability": "collections.note.add",
                        "dependsOn": ["triage"],
                        "input": {"case_id": "${input.case_id}", "note": "${steps.triage.output.urgency}"},
                    },
                ]
            ),
        )

    messages = warned(pack(tmp_path, "valid_action", triage).validate(), "K14")
    assert "'note'" in messages[0] and "'triage'" in messages[0]


# K15 -----------------------------------------------------------------------------------------------------


def _gates(*gates: dict[str, Any], lines: int) -> list[Any]:
    def set_gates(d: Any) -> None:
        d["spec"]["gates"] = list(gates)

    def resize(rows: list[dict[str, Any]]) -> None:
        template = dict(rows[0])
        rows[:] = [
            {**template, "id": f"x{n}", "text": f"Weather question number {n} for the report"}
            for n in range(lines)
        ]

    return [call(MIN_ROUTING, set_gates), call(ROUTING_DS, resize)]


def _percents(message: str) -> tuple[int, int]:
    import re

    m = re.search(rf"(\d+) % {EN_DASH} (\d+) %", message)
    assert m, message
    return int(m.group(1)), int(m.group(2))


def test_k15_share_gate_over_few_cases_without_min_cases(tmp_path: Path) -> None:
    gate = {"metric": "capability_accuracy", "op": ">=", "threshold": 0.90}
    assert len(warned(pack(tmp_path, "valid_minimal", *_gates(gate, lines=20)).validate(), "K15")) == 1


def test_k15_report_line_prints_the_interval(tmp_path: Path) -> None:
    gate = {"metric": "capability_accuracy", "op": ">=", "threshold": 0.90}
    message = warned(pack(tmp_path, "valid_minimal", *_gates(gate, lines=20)).validate(), "K15")[0]
    assert "70 %" in message and "97 %" in message
    lo, hi = wilson(18, 20)
    assert _percents(message) == (round(lo * 100), round(hi * 100))
    silent(pack(tmp_path / "thirty", "valid_minimal", *_gates(gate, lines=30)).validate(), "K15")


def test_k15_min_cases_silences_it(tmp_path: Path) -> None:
    gate = {"metric": "capability_accuracy", "op": ">=", "threshold": 0.90, "minCases": 20}
    silent(pack(tmp_path, "valid_minimal", *_gates(gate, lines=20)).validate(), "K15")


def test_k15_interval_for_a_le_gate(tmp_path: Path) -> None:
    gate = {"metric": "false_split_rate", "op": "<=", "threshold": 0.05}
    message = warned(pack(tmp_path, "valid_minimal", *_gates(gate, lines=20)).validate(), "K15")[0]
    lo, hi = wilson(math.floor(0.05 * 20 + 1e-9), 20)
    assert _percents(message) == (round(lo * 100), round(hi * 100))


def test_k15_dataset_with_no_lines(tmp_path: Path) -> None:
    gate = {"metric": "capability_accuracy", "op": ">=", "threshold": 0.90}
    message = warned(pack(tmp_path, "valid_minimal", *_gates(gate, lines=0)).validate(), "K15")
    assert len(message) == 1 and f"0 % {EN_DASH} 100 %" in message[0]


def test_k15_exact_gate_is_not_a_share(tmp_path: Path) -> None:
    gates = (
        {"metric": "planner_avoidance", "op": "==", "threshold": 1.0},
        {"metric": "false_split_rate", "op": "<=", "threshold": 0},
    )
    silent(pack(tmp_path, "valid_minimal", *_gates(*gates, lines=5)).validate(), "K15")


# K16 - K17 -----------------------------------------------------------------------------------------------

QUALITY = "spec.quality"


def test_k16_agent_or_retrieval_capability_without_objective(tmp_path: Path) -> None:
    messages = warned(
        pack(tmp_path, "valid_knowledge", edit("pack.yaml", **{f"{QUALITY}.objectives": []})).validate(),
        "K16",
    )
    assert any("kb.policies.search" in m for m in messages) and any(
        "kb.collections.search" in m for m in messages
    )


def test_k16_pack_without_owner(tmp_path: Path) -> None:
    messages = warned(
        pack(tmp_path, "valid_knowledge", edit("pack.yaml", **{f"{QUALITY}.owner": DELETE})).validate(), "K16"
    )
    assert len(messages) == 1 and "quality.owner" in messages[0]
    silent(pack_builder(tmp_path / "plain", "valid_minimal").validate(), "K16")


def test_k16_other_capabilities_need_no_objective(tmp_path: Path) -> None:
    silent(pack_builder(tmp_path, "valid_minimal").validate(), "K16")


def test_k16_pack_without_quality_block(tmp_path: Path) -> None:
    messages = warned(
        pack(tmp_path, "valid_knowledge", edit("pack.yaml", **{QUALITY: DELETE})).validate(), "K16"
    )
    assert any("clause 1" in m for m in messages) and any("clause 2" in m for m in messages)


def _routable_tool(b: PackBuilder) -> None:
    sch = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "required": ["id"],
        "properties": {"id": {"type": "string"}},
    }
    b.write_json("schemas/st-in.json", sch).write_json("schemas/st-out.json", sch)
    meta = {"version": "1.0.0", "owner": "o", "title": "t", "description": "d"}
    b.write_yaml(
        "tools/status.yaml",
        {
            "apiVersion": "aep.platform/v1",
            "kind": "Tool",
            "metadata": {"id": "kb_status.read", **meta},
            "spec": {
                "implementation": {"type": "http", "method": "GET", "urlTemplate": "http://api:8000/status"},
                "inputSchema": "schemas/st-in.json",
                "outputSchema": "schemas/st-out.json",
                "permission": "kb.general.read",
                "riskTier": "R0",
                "idempotent": True,
                "connector": {
                    "identity": "connector.status",
                    "auth": {"mode": "none"},
                    "egress": {"allowedHosts": ["api:8000"]},
                },
            },
        },
    )
    b.write_yaml(
        "capabilities/status.yaml",
        {
            "apiVersion": "aep.platform/v1",
            "kind": "Capability",
            "metadata": {"id": "kb.status.read", **meta},
            "spec": {
                "domain": "kb",
                "executionType": "tool",
                "routable": True,
                "implementation": {"toolRef": "kb_status.read@1"},
                "inputSchema": "schemas/st-in.json",
                "outputSchema": "schemas/st-out.json",
                "authorization": {"permission": "kb.general.read"},
                "risk": {"tier": "R0", "idempotent": True},
                "approval": {"mode": "none"},
                "response": {"mode": "passthrough"},
            },
        },
    )
    b.mutate(
        "pack.yaml",
        lambda d: d["spec"]["quality"]["objectives"].append(
            {"capability": "kb.status.read", "minPassShare": 0.9}
        ),
    )


def test_k16_objective_on_a_non_retrieval_capability_needs_a_review_permission(tmp_path: Path) -> None:
    report = pack(
        tmp_path / "a", "valid_action", edit("pack.yaml", **{f"{QUALITY}.reviewPermission": None})
    ).validate()
    messages = warned(report, "K16")
    assert len(messages) == 1 and "collections.case.advise" in messages[0]
    silent(pack_builder(tmp_path / "b", "valid_action").validate(), "K16")
    assert len(warned(pack(tmp_path / "c", "valid_knowledge", _routable_tool).validate(), "K16")) == 1
    silent(pack_builder(tmp_path / "d", "valid_knowledge").validate(), "K16")

    def with_agent(allowed: list[str]) -> Any:
        def apply(b: PackBuilder) -> None:
            _agent_over(*allowed, external=False)(b)
            b.write_yaml(
                "capabilities/ask.yaml",
                {
                    "apiVersion": "aep.platform/v1",
                    "kind": "Capability",
                    "metadata": {
                        "id": "kb.ask",
                        "version": "1.0.0",
                        "owner": "o",
                        "title": "t",
                        "description": "d",
                    },
                    "spec": {
                        "domain": "kb",
                        "executionType": "agent",
                        "routable": True,
                        "implementation": {"agentRef": "kb.researcher@1"},
                        "inputSchema": "schemas/q-in.json",
                        "outputSchema": "schemas/r-out.json",
                        "inputDefaults": {"question": "$ctx.message"},
                        "authorization": {"permission": "kb.general.read"},
                        "risk": {"tier": "R0", "idempotent": True},
                        "approval": {"mode": "none"},
                        "response": {"mode": "passthrough"},
                    },
                },
            )
            b.mutate(
                "pack.yaml",
                lambda d: d["spec"]["quality"]["objectives"].append(
                    {"capability": "kb.ask", "minPassShare": 0.9}
                ),
            )

        return apply

    silent(pack(tmp_path / "e", "valid_knowledge", with_agent(["kb.policies.search"])).validate(), "K16")
    assert (
        len(
            warned(
                pack(
                    tmp_path / "f",
                    "valid_knowledge",
                    _routable_tool,
                    with_agent(["kb.policies.search", "kb.status.read"]),
                ).validate(),
                "K16",
            )
        )
        == 2
    )


def test_k17_too_few_test_lines(tmp_path: Path) -> None:
    def demote(rows: list[dict[str, Any]]) -> None:
        for r in [r for r in rows if r["split"] == "test" and r["label"] == "fail"][:6]:
            r["split"] = "dev"

    messages = warned(pack(tmp_path, "valid_evaluator", call(JUDGE_DS, demote)).validate(), "K17")
    assert len(messages) == 1 and "29 test lines labelled fail" in messages[0]
    silent(pack_builder(tmp_path / "fine", "valid_evaluator").validate(), "K17")


def test_k17_quotes_and_judge_without_evaluator(tmp_path: Path) -> None:
    judged = edit(
        "capabilities/kb-policies-search.yaml", **{"spec.implementation.verify": "quotes_and_judge"}
    )
    assert len(warned(pack(tmp_path / "a", "valid_knowledge", judged).validate(), "K17")) == 1

    def evaluator(prompt: str, profile: str) -> Any:
        def apply(b: PackBuilder) -> None:
            b.write_text(JUDGE_DS, (PACKS_DIR / "valid_evaluator" / JUDGE_DS).read_text(encoding="utf-8"))
            b.write_text("prompts/judge.md", "<!-- prompt: kb.judge.unsupported@1.0.0 -->\nJudge.\n")
            spec: dict[str, Any] = {
                "target": {"capability": "kb.policies.search"},
                "failureMode": "unsupported_statement",
                "prompt": prompt,
                "profile": profile,
                "shows": ["question", "answer", "evidence"],
                "validation": {"dataset": JUDGE_DS},
            }
            b.write_yaml(
                "evaluations/evaluators/judge.yaml",
                {
                    "apiVersion": "aep.platform/v1",
                    "kind": "Evaluator",
                    "metadata": {
                        "id": "kb.judge.unsupported",
                        "version": "1.0.0",
                        "owner": "o",
                        "title": "t",
                        "description": "d",
                    },
                    "spec": spec,
                },
            )

        return apply

    ok = pack(
        tmp_path / "b", "valid_knowledge", judged, evaluator("platform.knowledge.judge@1", "fast-classifier")
    )
    report = ok.validate()
    assert report.valid
    silent(report, "K17")
    own = pack(tmp_path / "c", "valid_knowledge", judged, evaluator("prompts/judge.md", "fast-classifier"))
    assert len(warned(own.validate(), "K17")) == 1


# ---------------------------------------------------------------------------------------------------------
# The rules themselves: all of 08 §12 is registered, and every one that does something has a test.

import re  # noqa: E402

from aep.registry.rules import ALL_RULES, GROUPS  # noqa: E402

DOCS = Path(__file__).resolve().parents[3] / "docs"
DEFERRED: set[str] = set()  # none left: SF9 arrived with WP-3.1 (C1-C3 and SF13 with WP-1.4)
# Rules whose breaking packs need what a unit test does not have, each driven where it is: SF9 runs the OPA
# command line (`opa parse`, `opa test`).
ELSEWHERE = {"SF9": "tests/security/test_pack_policy_cannot_allow.py"}


def _rule_ids(path: Path, start: str, stop: str | None) -> list[str]:
    text = path.read_text(encoding="utf-8")
    body = text[text.index(start) :]
    if stop:
        body = body[: body.index(stop)]
    return re.findall(r"^\| ((?:V|R|C|SF|K)\d+) \|", body, re.MULTILINE)


def test_every_rule_of_08_section_12_is_registered_exactly_once() -> None:
    documented = _rule_ids(DOCS / "platform" / "08-domain-pack-sdk.md", "## 12. Validation rules", "## 13.")
    registered = [rule_id for rule_id, _ in ALL_RULES]
    order = ["V", "R", "C", "SF", "K"]
    key = lambda r: (order.index(re.sub(r"\d", "", r)), int(re.sub(r"\D", "", r)))  # noqa: E731
    assert sorted(documented, key=key) == registered
    assert len(set(registered)) == len(registered) == 6 + 4 + 16 + 33 + 18


def test_the_rule_groups_are_the_modules_the_work_package_names() -> None:
    assert [name for name, _ in GROUPS] == ["structure", "references", "contracts", "safety", "coverage"]
    ids = {name: [r for r, _ in rules] for name, rules in GROUPS}
    assert ids["structure"] == ["V1", "V2", "V3", "V4", "V5", "V6"]
    assert ids["references"] == ["R1", "R2", "R3", "R4"]
    assert ids["contracts"] == [f"C{n}" for n in range(1, 17)]
    assert ids["safety"] == [f"SF{n}" for n in range(1, 34)]
    assert ids["coverage"] == [f"K{n}" for n in range(1, 19)]


def test_the_work_package_names_no_rule_that_08_does_not_define() -> None:
    wp = (DOCS / "implementation" / "M1-identity-registry.md").read_text(encoding="utf-8")
    section = wp[wp.index("## WP-1.2") : wp.index("## WP-1.3")]
    named = set(re.findall(r"\|\s*((?:V|R|C|SF|K)\d+)\s*(?:\(|\|)", section))
    assert named and named <= {r for r, _ in ALL_RULES}


def test_deferred_rules_are_registered_as_no_ops(tmp_path: Path) -> None:
    bundle = pack_builder(tmp_path, "valid_action").load()
    report = pack_builder(tmp_path / "x", "valid_action").validate()
    assert DEFERRED <= {r for r, _ in ALL_RULES}
    for rule_id, fn in ALL_RULES:
        if rule_id in DEFERRED:
            from aep.registry.rules.context import Index, RuleEnv
            from tests.support.packs import HOSTS, TODAY_CLOCK

            env = RuleEnv("1.0.0", "isolated_remote", {}, HOSTS, TODAY_CLOCK.now().date())
            env.ix = Index(bundle, {})
            assert fn(bundle, env) == []
    assert report.valid


def test_every_rule_that_does_something_has_a_pack_that_breaks_exactly_it() -> None:
    covered = {c.rule for c in ALL_CASES}
    warnings = {
        "K" + n
        for n in re.findall(r"^def test_k(\d+)_", Path(__file__).read_text(encoding="utf-8"), re.MULTILINE)
    }
    missing = {r for r, _ in ALL_RULES} - DEFERRED - covered - warnings - set(ELSEWHERE)
    assert not missing, sorted(missing)
    root = Path(__file__).resolve().parents[2]
    for rule_id, where in ELSEWHERE.items():
        assert f'"{rule_id}"' in (root / where).read_text(encoding="utf-8"), (rule_id, where)


# K18 -----------------------------------------------------------------------------------------------------


ASK_CAP = "capabilities/metrics-ask.yaml"


def test_k18_numeric_grounding_with_nothing_to_check(tmp_path: Path) -> None:
    """`response.numericGrounding` where it cannot take effect: on a tool, and on a passthrough agent whose
    output has no top-level string `answer`."""
    on_a_tool = pack(
        tmp_path / "tool",
        "valid_semantic",
        lambda b: b.mutate(
            "capabilities/metrics-values.yaml", lambda d: d["spec"]["response"].update(numericGrounding=True)
        ),
    )
    [message] = warned(on_a_tool.validate(), "K18")
    assert "collections.metrics.values is a tool" in message
    without_answer = pack(
        tmp_path / "answer",
        "valid_semantic",
        lambda b: b.mutate(
            "schemas/ask-output.json",
            lambda d: d["properties"].update(answer={"type": "integer"}),
        ),
    )
    [message] = warned(without_answer.validate(), "K18")
    assert "top-level string `answer`" in message


def test_k18_is_silent_where_the_check_has_something_to_read(tmp_path: Path) -> None:
    # The agent capability of the fixture answers by passthrough with a string `answer`.
    silent(pack(tmp_path, "valid_semantic").validate(), "K18")
    # A template answer is read as the rendered text: nothing to warn about either.
    silent(
        pack(
            tmp_path / "template",
            "valid_semantic",
            lambda b: b.mutate(ASK_CAP, lambda d: d["spec"]["response"].update(mode="template")),
        ).validate(),
        "K18",
    )
