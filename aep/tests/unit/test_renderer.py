"""The template renderer and passthrough (WP-3.3, 05 §13)."""

from typing import Any

import pytest

from aep.common.capabilities import CapabilityResult
from aep.common.errors import PlatformError
from aep.registry.views import CapabilityView
from aep.response.renderer import ResponseRenderer, template_environment, template_path_for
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
