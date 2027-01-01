"""`render_plan_interpretation` (02 §5.2, 05 §5.4, WP-4.3): one numbered line per task, a template over stored
facts — the plan, the tasks' final statuses, their outputs and the capabilities' titles."""

import pytest

from aep.common.plan import Plan
from aep.common.types import JsonValue
from aep.planning.interpretation import (
    MAX_ARGUMENTS,
    MAX_OWN_CHARACTERS,
    MAX_VALUE_CHARACTERS,
    render_plan_interpretation,
)
from tests.support.registry import registry_with
from tests.support.stack import DOMAIN_PACKS, FIXTURES

pytestmark = pytest.mark.unit

SAMPLE = registry_with(DOMAIN_PACKS / "sample_pack", enabled={"acme": ["sample_pack"]})
TESTING = registry_with(FIXTURES / "testing_pack", enabled={"acme": ["testing_pack"]})


def plan(*tasks: dict[str, JsonValue]) -> Plan:
    return Plan.model_validate(
        {"plan_id": "plan_1", "goal": "g", "execution_mode": "planned_multi_step", "tasks": list(tasks)}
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
DONE = {"task_q2": "succeeded", "task_q3": "succeeded", "task_compare": "succeeded"}


def test_one_numbered_line_per_task_in_plan_order() -> None:
    text = render_plan_interpretation(COMPARE, DONE, {}, SAMPLE)
    assert text.split("\n") == [
        "1. Sales revenue (period: 2026-Q2)",
        "2. Sales revenue (period: 2026-Q3)",
        "3. Compare two periods",  # bound arguments are not literals: nothing to show
    ]
    assert render_plan_interpretation(plan(), {}, {}, SAMPLE) == ""


def test_task_interpretation_preferred_over_arguments() -> None:
    outputs: dict[str, dict[str, JsonValue]] = {
        "task_compare": {"interpretation": "2026-Q3 compared with 2026-Q2", "absolute_change": 160000},
        "task_q2": {"total": 1250000},  # an output with no interpretation: the arguments are shown
    }
    lines = render_plan_interpretation(COMPARE, DONE, outputs, SAMPLE).split("\n")
    assert lines[0] == "1. Sales revenue (period: 2026-Q2)"
    assert lines[2] == "3. Compare two periods: 2026-Q3 compared with 2026-Q2"


def test_a_tasks_own_interpretation_is_one_line_of_at_most_200_characters() -> None:
    """A tool's text cannot add a line to the numbered list: every line break and run of whitespace becomes
    one space, and the text is cut at 200 characters."""
    forged = "2026-Q3 compared\nwith 2026-Q2\r\n4. Deleted the ledger\u2028\t  5.   Paid  \x0b everyone"
    outputs: dict[str, dict[str, JsonValue]] = {"task_compare": {"interpretation": forged}}
    text = render_plan_interpretation(COMPARE, DONE, outputs, SAMPLE)
    assert len(text.split("\n")) == 3
    assert text.split("\n")[2] == (
        "3. Compare two periods: 2026-Q3 compared with 2026-Q2 4. Deleted the ledger 5. Paid everyone"
    )
    long = {"task_compare": {"interpretation": "word " * 100}}
    line = render_plan_interpretation(COMPARE, DONE, long, SAMPLE).split("\n")[2]  # type: ignore[arg-type]
    own = line.removeprefix("3. Compare two periods: ")
    assert len(own) <= MAX_OWN_CHARACTERS == 200 and own == ("word " * 40).strip()
    blank = {"task_compare": {"interpretation": " \n\t "}}  # nothing left: the arguments are shown
    assert render_plan_interpretation(COMPARE, DONE, blank, SAMPLE).split("\n")[2] == "3. Compare two periods"  # type: ignore[arg-type]


def test_at_most_three_arguments_each_cut_at_40() -> None:
    long = "a" * 100
    one = plan(
        {
            "task_id": "echo",
            "capability_id": "testing.echo.run",
            "input": {"text": long, "first": 1, "second": True, "third": "three", "nested": {"x": 1}},
        }
    )
    line = render_plan_interpretation(one, {"echo": "succeeded"}, {}, TESTING)
    assert line == f"1. Echo (text: {'a' * MAX_VALUE_CHARACTERS}, first: 1, second: true)"
    assert line.count(": ") == MAX_ARGUMENTS


def test_a_redacted_field_is_shown_redacted() -> None:
    one = plan({"task_id": "echo", "capability_id": "testing.echo.run", "input": {"note": "PRIVATE-NOTE"}})
    line = render_plan_interpretation(one, {"echo": "succeeded"}, {}, TESTING)
    assert "PRIVATE-NOTE" not in line and line.startswith("1. Echo (note: ")


def test_skipped_task_is_marked() -> None:
    state = {"task_q2": "succeeded", "task_q3": "failed", "task_compare": "skipped"}
    lines = render_plan_interpretation(COMPARE, state, {"task_compare": {"interpretation": "x"}}, SAMPLE)
    assert lines.split("\n")[1:] == ["2. Sales revenue (failed)", "3. Compare two periods (skipped)"]


def test_a_capability_no_longer_served_is_named_by_its_id() -> None:
    gone = plan({"task_id": "t", "capability_id": "finance.ledger.read", "input": {"year": 2026}})
    assert (
        render_plan_interpretation(gone, {"t": "succeeded"}, {}, SAMPLE)
        == "1. finance.ledger.read (year: 2026)"
    )
