"""Which engine runs a validated plan (05 §6.5, 02 §10.6): a pure function of the plan, its report, the
capabilities it names and the requested mode.

Time is not a criterion and there is no budget argument: a read that outlasts the caller's wait is answered
`202` and finishes inline (02 §5.1). Sending every plan whose budget exceeds the wait to the durable engine
would send all of them — the default budget is 120 seconds and the default wait 25. `temporal` selected while
`AEP_DURABLE_ENGINE=none` is the caller's `workflow.durable_engine_unavailable`: the platform never downgrades
a write to the non-durable engine.
"""

from collections.abc import Mapping
from typing import Literal

from aep.common.plan import Plan, PlanValidationReport
from aep.registry.views import CapabilityView

__all__ = ["EngineName", "select_engine"]

EngineName = Literal["inline", "temporal"]


def select_engine(
    plan: Plan, report: PlanValidationReport, caps: Mapping[str, CapabilityView], requested_mode: str
) -> EngineName:
    if requested_mode == "async":
        return "temporal"
    if report.approvals_required:
        return "temporal"
    if any(caps[t.capability_id].side_effect for t in plan.tasks):
        return "temporal"
    if any(caps[t.capability_id].execution_type == "workflow" for t in plan.tasks):
        return "temporal"
    if any(t.poll is not None for t in plan.tasks):
        return "temporal"
    return "inline"
