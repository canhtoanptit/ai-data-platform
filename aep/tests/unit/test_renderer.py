"""The template renderer and passthrough (WP-3.3, 05 §13)."""

from typing import Any

import pytest

from aep.common.capabilities import AgentAnswer, CapabilityResult, CitedResult
from aep.common.errors import PlatformError
from aep.registry.views import CapabilityView
from aep.response.renderer import (
    ResponseRenderer,
    answer_misses,
    artifact_kind,
    template_environment,
    template_path_for,
)
from tests.support.context import make_ctx

pytestmark = pytest.mark.unit

WRITTEN = "templates/weather.md.j2"


def capability(mode: str = "template", **files: str) -> CapabilityView:
    stored = {WRITTEN: "{{ location }} is {{ temperature_c }} degrees in {{ locale }} ({{ timezone }})."}
    stored.update(files)
    return CapabilityView(
        capability_id="weather.current.read",
        version="1.0.0",
        pack_id="sample_pack",
        release_id="rel_1",
        status="active",
        title="Current weather",
        description="",
        domain="weather",
        execution_type="tool",
        routable=True,
        permission="weather.read",
        risk_tier="R0",
        side_effect=False,
        classification="public",
        contract_hash="h",
        response_mode=mode,
        response_template=WRITTEN,
        files=stored,
    )


def result(**output: Any) -> CapabilityResult:
    return CapabilityResult(
        output=output or {"location": "Hanoi", "temperature_c": 24}, output_ref="out_1", tainted=False
    )


def test_the_template_is_rendered_with_the_output_and_the_context() -> None:
    out = ResponseRenderer().render(capability(), result(), make_ctx("alice"))
    assert out.text == "Hanoi is 24 degrees in en (UTC)."
    assert out.data == {"location": "Hanoi", "temperature_c": 24}
    assert out.interpretation is None and out.citations == [] and out.warnings == []


def test_locale_specific_template() -> None:
    files = {"templates/weather.xx.md.j2": "Rendered for xx: {{ location }}"}
    ctx = make_ctx("alice").model_copy(update={"locale": "xx-YY"})  # the primary subtag picks the sibling
    out = ResponseRenderer().render(capability(**files), result(), ctx)
    assert out.text == "Rendered for xx: Hanoi"


def test_falls_back_to_english() -> None:
    files = {"templates/weather.xx.md.j2": "never shown"}
    ctx = make_ctx("alice").model_copy(update={"locale": "fr-CA"})  # the pack has no `fr` sibling
    out = ResponseRenderer().render(capability(**files), result(), ctx)
    assert out.text == "Hanoi is 24 degrees in fr-CA (UTC)."
    assert template_path_for(WRITTEN, "en", {WRITTEN: "x"}) == WRITTEN
    assert template_path_for(WRITTEN, "en", {}) is None


def test_undefined_variable_is_an_error_not_blank() -> None:
    renderer = ResponseRenderer()
    with pytest.raises(PlatformError) as raised:
        renderer.render(capability(), result(location="Hanoi"), make_ctx("alice"))  # no `temperature_c`
    assert raised.value.code == "internal.error" and raised.value.details == {
        "reason": "template_render_failed"
    }


@pytest.mark.parametrize(
    "source",
    [
        "{{ ''.__class__.__mro__ }}",
        "{{ location.__class__ }}",
        "{{ cycler }}",
        "{{ lipsum() }}",
        "{{ range(3) }}",
        "{% for x in location.__class__.__subclasses__() %}{{ x }}{% endfor %}",
    ],
)
def test_sandbox_blocks_attribute_traversal(source: str) -> None:
    view = capability(**{WRITTEN: source})
    with pytest.raises(PlatformError) as raised:
        ResponseRenderer().render(view, result(), make_ctx("alice"))
    assert raised.value.details == {"reason": "template_render_failed"}
    assert template_environment().globals == {}  # no globals at all


def test_a_message_of_the_template_error_is_never_in_the_error() -> None:
    view = capability(**{WRITTEN: "{{ secret_value.__class__ }}"})
    out = result(secret_value="LEAK-MARKER-9")
    with pytest.raises(PlatformError) as raised:
        ResponseRenderer().render(view, out, make_ctx("alice"))
    assert "LEAK-MARKER-9" not in repr(raised.value.details) + raised.value.message


def test_passthrough_has_data_and_no_text() -> None:
    out = ResponseRenderer().render(capability("passthrough"), result(), make_ctx("alice"))
    assert out.text == "" and out.data == {"location": "Hanoi", "temperature_c": 24}


def test_a_passthrough_answer_is_the_text_and_not_repeated_in_data() -> None:
    """05 §13: a top-level string `answer` is the reply's text, for every passthrough capability."""
    out = ResponseRenderer().render(
        capability("passthrough"),
        result(location="Hanoi", temperature_c=24, answer="It is 24°C in Hanoi."),
        make_ctx("alice"),
    )
    assert out.text == "It is 24°C in Hanoi."
    assert out.data == {"location": "Hanoi", "temperature_c": 24}
    # Only a string is a text: any other `answer` is data like the rest.
    for value in (42, {"text": "x"}, ["x"], None):
        out = ResponseRenderer().render(
            capability("passthrough"), result(location="Hanoi", answer=value), make_ctx("alice")
        )
        assert out.text == "" and out.data["answer"] == value
    # A template's output keeps its `answer`: the template decides what is said.
    view = capability(**{WRITTEN: "{{ location }}"})
    out = ResponseRenderer().render(view, result(location="Hanoi", answer="words"), make_ctx("alice"))
    assert out.text == "Hanoi" and out.data["answer"] == "words"


def test_artifact_kind_is_table_for_a_top_level_rows_array() -> None:
    """02 §5.2: one rule, the table a result is shortened by."""
    assert artifact_kind({"rows": []}) == "table"
    assert artifact_kind({"period": "2026-Q3", "rows": [{"region": "north"}]}) == "table"
    assert artifact_kind({"columns": ["a"], "rows": [[1]]}) == "table"
    assert artifact_kind({"columns": ["a"]}) == "json"
    assert artifact_kind({"rows": "north"}) == "json"
    assert artifact_kind({"data": {"rows": []}}) == "json"  # a member's rows: not the artifact's own table
    assert artifact_kind({"location": "hanoi", "temperature_c": 24.0}) == "json"


def test_a_tools_own_interpretation_is_copied() -> None:
    out = ResponseRenderer().render(
        capability("passthrough"), result(interpretation="Sales, Q2"), make_ctx("alice")
    )
    assert out.interpretation == "Sales, Q2"


def test_llm_summary_is_unavailable_until_the_model_path_exists() -> None:
    with pytest.raises(PlatformError) as raised:
        ResponseRenderer().render(capability("llm_summary"), result(), make_ctx("alice"))
    assert raised.value.code == "capability.unavailable"


def test_a_template_that_was_not_stored_is_a_defect_not_a_blank_answer() -> None:
    view = capability().model_copy(update={"files": {}})
    with pytest.raises(PlatformError) as raised:
        ResponseRenderer().render(view, result(), make_ctx("alice"))
    assert raised.value.details == {"reason": "template_missing"}


def test_a_copied_interpretation_is_one_line_of_at_most_500_characters() -> None:
    written = "Sales,\nQ2\u2028and Q3 " + "x" * 600
    out = ResponseRenderer().render(
        capability("passthrough"), result(interpretation=written), make_ctx("alice")
    )
    assert out.interpretation is not None
    assert "\n" not in out.interpretation and "\u2028" not in out.interpretation
    assert out.interpretation.startswith("Sales, Q2 and Q3 x")
    assert len(out.interpretation) == 500


def _agent_result(**changes: Any) -> CapabilityResult:
    weather = {"location": "hanoi", "temperature_c": 24.0, "interpretation": "Weather:\nHanoi, now"}
    sales = {"period": "2026-Q3", "total": 1410000, "rows": [{"region": "north", "revenue": 1}]}
    answer = AgentAnswer(
        agent_run_id="run_1",
        stop_reason="final_answer",
        evidence=[
            CitedResult(
                call_id="call_1",
                capability_id="weather.current.read",
                title="Current weather",
                output_ref="out_a",
                output=weather,
            ),
            CitedResult(
                call_id="call_2",
                capability_id="sales.revenue.read",
                title="Sales revenue",
                output_ref="out_b",
                output=sales,
            ),
        ],
    )
    output = {"answer": "Hanoi is 24°C; Q3 revenue was 1,410,000 USD.", "cited_calls": ["call_1", "call_2"]}
    return CapabilityResult(
        output=output, output_ref="out_c", tainted=False, agent=answer.model_copy(update=changes)
    )


def test_an_agents_evidence_becomes_artifacts_and_its_interpretation() -> None:
    view = capability("passthrough").model_copy(update={"execution_type": "agent"})
    out = ResponseRenderer().render(view, _agent_result(), make_ctx("alice"))
    assert [(a.kind, a.title, a.capability_id, a.output_ref) for a in out.artifacts] == [
        ("json", "Current weather", "weather.current.read", "out_a"),
        ("table", "Sales revenue", "sales.revenue.read", "out_b"),
    ]
    assert out.artifacts[1].data == _agent_result().agent.evidence[1].output  # type: ignore[union-attr]
    # The cited outputs' own lines, folded: the agent's answer adds none of its own.
    assert out.interpretation == "Weather: Hanoi, now"
    assert out.warnings == []
    # The answer is the text, and `data` does not repeat it.
    assert out.text == "Hanoi is 24°C; Q3 revenue was 1,410,000 USD."
    assert out.data == {"cited_calls": ["call_1", "call_2"]}


def test_an_agents_ungrounded_number_is_flagged_only_when_the_capability_asks() -> None:
    made_up = _agent_result()
    made_up.output["answer"] = "Hanoi is 24°C; Q3 revenue was 1,500,000 USD."
    plain = capability("passthrough").model_copy(update={"execution_type": "agent"})
    grounded = plain.model_copy(update={"numeric_grounding": True})
    assert ResponseRenderer().render(plain, made_up, make_ctx("alice")).warnings == []
    assert ResponseRenderer().render(grounded, made_up, make_ctx("alice")).warnings == ["ungrounded_numbers"]
    # The guard reads the reply's text, and nothing else.
    assert answer_misses(grounded, made_up, "Q3 revenue was 1,500,000 USD.") == ["1,500,000"]
    assert answer_misses(grounded, made_up, "") == []
    assert ResponseRenderer().render(grounded, _agent_result(), make_ctx("alice")).warnings == []
    forced = _agent_result(stop_reason="forced_final")
    assert ResponseRenderer().render(grounded, forced, make_ctx("alice")).warnings == ["limit_exceeded"]
