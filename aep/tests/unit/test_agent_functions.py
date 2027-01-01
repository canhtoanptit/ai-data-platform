"""What an agent's model is offered (WP-4.4, 05 §8 "Functions offered to the model"): the allow-list meets
what policy allows the subject with the agent acting, each capability projected to a function spec by name,
description and input schema, plus `final_answer` whose parameters are the agent's output schema."""

import pytest

from aep.agents.functions import (
    FINAL_ANSWER,
    final_answer_spec,
    from_function_name,
    offerable,
    offered_functions,
    to_function_name,
)
from aep.common.budget import budget_scope
from aep.common.types import ExecutionBudget
from aep.models.fake import FakeModelGateway
from tests.support.agents import AgentCaller, briefing_agent, final, runtime, sample_registry, turn
from tests.support.context import make_ctx

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "capability_id", ["weather.current.read", "sales.revenue.read", "analytics.compare_periods", "a.b_c.d"]
)
def test_name_mapping_round_trips(capability_id: str) -> None:
    name = to_function_name(capability_id)
    assert "." not in name
    assert from_function_name(name) == capability_id
    assert to_function_name("weather.current.read") == "weather__current__read"


async def test_offers_only_allowlisted_and_authorised() -> None:
    snapshot = sample_registry()
    # The allow-list also names a capability that writes, one that is not registered and one whose id could
    # not be read back from a function name: none of them is ever a candidate.
    agent = briefing_agent(
        snapshot,
        allowed_capabilities=[
            "weather.current.read",
            "sales.revenue.read",
            "procurement.purchase_order.create",
            "no.such.capability",
            "weather__current.read",
        ],
    )
    assert [v.capability_id for v in offerable(agent, snapshot)] == [
        "weather.current.read",
        "sales.revenue.read",
    ]
    # Policy allows only the weather for this subject: sales is not offered, final_answer always is.
    caller = AgentCaller(allowed={"weather.current.read"})
    model = FakeModelGateway([(turn(0), final(cited=()))])
    async with budget_scope(ExecutionBudget()):
        result = await runtime(model, caller, snapshot=snapshot).run(
            agent, {"location": "hanoi"}, make_ctx(), scope=_scope()
        )
    assert result.status == "completed"
    assert [t.name for t in model.requests[0].tools] == ["weather__current__read", FINAL_ANSWER]
    # Policy was asked once, with the agent acting, about the candidates only.
    [(asked, acting)] = caller.asked
    assert asked == ["weather.current.read", "sales.revenue.read"]
    assert (acting.id, acting.version) == (agent.agent_id, agent.version)
    assert acting.allowed_capabilities == agent.allowed_capabilities


def test_final_answer_schema_is_the_output_schema() -> None:
    agent = briefing_agent()
    spec = final_answer_spec(agent)
    assert spec.name == FINAL_ANSWER
    assert spec.parameters == agent.output_schema
    assert set(spec.parameters["properties"]) == {"answer", "cited_calls"}  # type: ignore[arg-type]


def test_descriptions_come_from_capability_manifests() -> None:
    snapshot = sample_registry()
    candidates = offerable(briefing_agent(snapshot), snapshot)
    specs = offered_functions(candidates, {"weather.current.read", "sales.revenue.read"})
    for spec, view in zip(specs, candidates, strict=True):
        assert spec.description == view.description
        assert spec.parameters == view.input_schema
    assert offered_functions(candidates, set()) == []


def _scope():  # type: ignore[no-untyped-def]
    from aep.agents.ports import AgentRunScope

    return AgentRunScope(capability_id="sample.briefing.create", task_id="direct")
