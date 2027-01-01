"""Engine selection (05 §6.5, 02 §10.6): one case per branch; the default budget's read plan is inline; time
and budget are not arguments."""

import inspect

import pytest

from aep.common.plan import Condition, InputBinding, PlanValidationReport, PollSpec
from aep.common.settings import Settings
from aep.common.types import ExecutionBudget
from aep.orchestration.select import select_engine
from aep.registry.views import CapabilityView
from tests.support.intents import capability
from tests.support.orchestration import plan, task

pytestmark = pytest.mark.unit

READ = capability("t.read", execution_type="tool")
WRITE = capability("t.write", execution_type="tool", side_effect=True)
WORKFLOW = capability("t.flow", execution_type="workflow")
CAPS: dict[str, CapabilityView] = {c.capability_id: c for c in (READ, WRITE, WORKFLOW)}


def report(**fields: object) -> PlanValidationReport:
    base: dict[str, object] = {
        "valid": True,
        "issues": [],
        "resolved_versions": {},
        "approvals_required": [],
        "confirmations_required": [],
        "estimated": {},
    }
    base.update(fields)
    return PlanValidationReport.model_validate(base)


READS = plan(task("a", capability_id="t.read"), task("b", "a", capability_id="t.read"))


def test_async_mode_is_temporal() -> None:
    assert select_engine(READS, report(), CAPS, "async") == "temporal"


def test_approval_required_is_temporal() -> None:
    assert select_engine(READS, report(approvals_required=["a"]), CAPS, "auto") == "temporal"


def test_side_effect_is_temporal() -> None:
    writes = plan(task("a", capability_id="t.read"), task("b", capability_id="t.write"))
    assert select_engine(writes, report(), CAPS, "auto") == "temporal"


def test_workflow_capability_is_temporal() -> None:
    nested = plan(task("a", capability_id="t.flow"))
    assert select_engine(nested, report(), CAPS, "auto") == "temporal"


def test_poll_is_temporal() -> None:
    poll = PollSpec(until=Condition(path=InputBinding(task_id="a"), op="exists"))
    polled = plan(task("a", capability_id="t.read", poll=poll))
    assert select_engine(polled, report(), CAPS, "auto") == "temporal"


def test_reads_are_inline() -> None:
    assert select_engine(READS, report(), CAPS, "auto") == "inline"


def test_default_budget_read_plan_is_inline(settings: Settings) -> None:
    # 120 s of budget against a 25 s wait: the read still runs inline and is answered 202 if it outlasts the
    # wait (02 §5.1).
    assert ExecutionBudget().max_runtime_seconds == 120
    assert settings.sync_timeout_s == 25
    assert (
        select_engine(READS, report(estimated={"tasks": 2, "depth": 2, "max_parallel": 1}), CAPS, "auto")
        == "inline"
    )


def test_signature_has_no_budget_argument() -> None:
    assert list(inspect.signature(select_engine).parameters) == ["plan", "report", "caps", "requested_mode"]
