"""The answer of a planner's plan (WP-4.3, 05 §13): the final capability's template when it has one, otherwise
`llm_summary` over the plan's result in a marked data block, with the leaf outputs as artifacts; a failed run
worded by `fail.plan_step`. The registry is the sample pack in memory; the model is `FakeModelGateway`."""

import random
import re
from typing import Any

import pytest

from aep.common.budget import budget_scope
from aep.common.errors import ErrorInfo, PlatformError
from aep.common.fit import ROWS_OMITTED
from aep.common.i18n import t
from aep.common.plan import Plan
from aep.common.types import ExecutionBudget, JsonValue
from aep.guardrails.marking import MARKING_INSTRUCTION
from aep.models.fake import FakeModelGateway
from aep.response.summariser import SUMMARY_PROFILE, LlmSummariser, PlannedAnswer
from aep.storage.repositories.requests import StoredRequest
from aep.storage.repositories.workflows import StoredTask, StoredWorkflow
from tests.support.models import make_call_ctx
from tests.support.planning import is_summary_prompt
from tests.support.registry import registry_with
from tests.support.stack import DOMAIN_PACKS

pytestmark = pytest.mark.unit

SAMPLE = registry_with(DOMAIN_PACKS / "sample_pack", enabled={"acme": ["sample_pack"]})
Q2: dict[str, JsonValue] = {
    "period": "2026-Q2",
    "total": 1250000,
    "currency": "USD",
    "rows": [
        {"region": "north", "revenue": 500000},
        {"region": "central", "revenue": 350000},
        {"region": "south", "revenue": 400000},
    ],
}
Q3: dict[str, JsonValue] = {**Q2, "period": "2026-Q3", "total": 1410000}
COMPARED: dict[str, JsonValue] = {
    "previous_period": "2026-Q2",
    "previous_total": 1250000,
    "current_period": "2026-Q3",
    "current_total": 1410000,
    "currency": "USD",
    "absolute_change": 160000,
    "percent_change": 12.8,
    "by_region": [],
    "interpretation": "2026-Q3 compared with 2026-Q2",
}


def plan(*tasks: dict[str, Any]) -> Plan:
    return Plan.model_validate(
        {"plan_id": "plan_1", "goal": "g", "execution_mode": "planned_multi_step", "tasks": list(tasks)}
    )


READS = plan(
    {"task_id": "task_q2", "capability_id": "sales.revenue.read", "input": {"period": "2026-Q2"}},
    {"task_id": "task_q3", "capability_id": "sales.revenue.read", "input": {"period": "2026-Q3"}},
)
COMPARE = plan(
    {"task_id": "task_q2", "capability_id": "sales.revenue.read", "input": {"period": "2026-Q2"}},
    {"task_id": "task_q3", "capability_id": "sales.revenue.read", "input": {"period": "2026-Q3"}},
    {
        "task_id": "task_compare",
        "capability_id": "analytics.compare_periods",
        "input_bindings": {"previous": {"task_id": "task_q2"}, "current": {"task_id": "task_q3"}},
        "depends_on": ["task_q2", "task_q3"],
    },
)


def request() -> StoredRequest:
    return StoredRequest.model_construct(
        request_id="req_1",
        tenant_id="acme",
        subject_id="user-alice",
        locale="en",
        timezone="Asia/Ho_Chi_Minh",
    )


def run(
    the_plan: Plan,
    status: str = "completed",
    states: dict[str, str] | None = None,
    error: ErrorInfo | None = None,
) -> StoredWorkflow:
    states = states or {}
    tasks = [
        StoredTask.model_construct(
            task_id=task.task_id,
            status=states.get(task.task_id, "succeeded"),
            output_ref=f"out_{task.task_id}",
        )
        for task in the_plan.tasks
    ]
    return StoredWorkflow.model_construct(workflow_id="wf_1", status=status, tasks=tasks, error=error)


def answer(gateway: FakeModelGateway, *, limit: int | None = None) -> PlannedAnswer:
    return PlannedAnswer(SAMPLE, LlmSummariser(gateway, random.Random(7)), limit=limit)


# ============================================================================================ the template


async def test_the_final_capabilitys_template_answers_a_single_leaf() -> None:
    gateway = FakeModelGateway()  # nothing scripted: a model call would fail the test
    outputs = {"task_q2": Q2, "task_q3": Q3, "task_compare": COMPARED}
    output = await answer(gateway).render(request(), run(COMPARE), COMPARE, COMPARED, outputs=outputs)
    assert output.text == (
        "Sales changed by 160000 USD (12.8%) from 2026-Q2 (1250000 USD) to 2026-Q3 (1410000 USD)."
    )
    assert output.data == COMPARED and output.artifacts == []
    assert output.interpretation is not None and output.interpretation.startswith("1. Sales revenue")
    assert gateway.requests == []


# ============================================================================================ the summary


async def test_several_leaves_are_summarised_with_their_outputs_as_artifacts() -> None:
    gateway = FakeModelGateway([(is_summary_prompt, "Q2 was 1250000 USD; Q3 was 1410000 USD.")])
    result: dict[str, JsonValue] = {"task_q2": Q2, "task_q3": Q3}
    async with budget_scope(ExecutionBudget()):
        output = await answer(gateway).render(
            request(), run(READS), READS, result, outputs={"task_q2": Q2, "task_q3": Q3}
        )
    assert output.text == "Q2 was 1250000 USD; Q3 was 1410000 USD."
    assert [(a.kind, a.title, a.capability_id, a.output_ref) for a in output.artifacts] == [
        ("table", "Sales revenue", "sales.revenue.read", "out_task_q2"),
        ("table", "Sales revenue", "sales.revenue.read", "out_task_q3"),
    ]
    assert output.artifacts[0].data == Q2  # as returned, never re-typed
    [sent] = gateway.requests
    assert (sent.profile, sent.tools, sent.temperature, sent.data_classification) == (
        SUMMARY_PROFILE,
        [],
        0.0,
        "internal",
    )
    context = gateway.contexts[0]
    assert (context.purpose, context.workflow_id, context.request_id) == ("respond", "wf_1", "req_1")
    assert context.subject_ref != "user-alice"


async def test_a_skipped_leaf_is_not_an_artifact() -> None:
    gateway = FakeModelGateway([(is_summary_prompt, "Only Q2 is available.")])
    states = {"task_q3": "skipped"}
    output = await answer(gateway).render(
        request(), run(READS, states=states), READS, {"task_q2": Q2}, outputs={"task_q2": Q2}
    )
    assert [a.output_ref for a in output.artifacts] == ["out_task_q2"]
    assert output.interpretation is not None and "2. Sales revenue (skipped)" in output.interpretation


def test_the_summary_prompt_marks_the_data_and_names_the_locale() -> None:
    summariser = LlmSummariser(FakeModelGateway(), random.Random(7))
    system, user = summariser.messages({"task_q2": Q2}, locale="en-GB")
    assert (system.content or "").startswith("<!-- prompt: platform.respond.summary@1 -->")
    assert MARKING_INSTRUCTION in (system.content or "")
    text = user.content or ""
    assert text.startswith("Answer in the language of the locale en-GB.\n\nResults:\n")
    block = re.search(r"<<<DATA ([0-9a-f]{16})>>>\n(.*)\n<<<END \1>>>", text, re.S)
    assert block is not None and '"period":"2026-Q2"' in block.group(2)
    # A boundary drawn from the injected source: the same seed, the same boundary.
    again = LlmSummariser(FakeModelGateway(), random.Random(7)).messages({"task_q2": Q2}, locale="en-GB")
    assert again[1].content == text


def test_the_summary_is_shortened_by_whole_rows() -> None:
    summariser = LlmSummariser(FakeModelGateway(), random.Random(7))
    _, user = summariser.messages(Q2, locale="en", limit=120)
    text = user.content or ""
    data = text.split(">>>\n", 1)[1].rsplit("\n<<<END", 1)[0]
    assert len(data) <= 120 and f'"{ROWS_OMITTED}":' in data


async def test_an_empty_summary_is_a_model_error() -> None:
    summariser = LlmSummariser(FakeModelGateway([(is_summary_prompt, "   ")]), random.Random(7))
    with pytest.raises(PlatformError) as caught:
        await summariser.summarise(Q2, locale="en", call=make_call_ctx(), classification="internal")
    assert caught.value.code == "model.output_invalid"


async def test_a_model_error_is_raised_as_it_is() -> None:
    gateway = FakeModelGateway([(is_summary_prompt, PlatformError("model.unavailable"))])
    with pytest.raises(PlatformError) as caught:
        await answer(gateway).render(request(), run(READS), READS, {}, outputs={"task_q2": Q2, "task_q3": Q3})
    assert caught.value.code == "model.unavailable"


# ============================================================================================== failure


async def test_a_failed_step_is_named_by_its_capability_title() -> None:
    failed = PlatformError("tool.entity_not_found", details={"task_id": "task_q3"}).to_error_info()
    words = await answer(FakeModelGateway()).failure_text(
        request(), run(COMPARE, "failed", error=failed), COMPARE
    )
    assert words == t("fail.plan_step", "en", step="Sales revenue")
    assert words is not None and "Nothing was changed." in words


async def test_a_failure_with_no_step_keeps_the_errors_own_message() -> None:
    gateway = FakeModelGateway()
    lost = PlatformError("internal.error").to_error_info()
    assert await answer(gateway).failure_text(request(), run(COMPARE, "failed", error=lost), COMPARE) is None
    assert await answer(gateway).failure_text(request(), run(COMPARE, "failed"), COMPARE) is None
    assert await answer(gateway).failure_text(request(), run(COMPARE, "cancelled"), COMPARE) is None


async def test_a_step_whose_capability_is_gone_is_named_by_its_id() -> None:
    gone = plan({"task_id": "t", "capability_id": "finance.ledger.read", "input": {}})
    failed = PlatformError("tool.timeout", details={"task_id": "t"}).to_error_info()
    words = await answer(FakeModelGateway()).failure_text(request(), run(gone, "failed", error=failed), gone)
    assert words == t("fail.plan_step", "en", step="finance.ledger.read")
