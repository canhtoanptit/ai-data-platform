"""`DirectExecutor` and `arguments_of` (WP-3.3): the retry loop over a scripted invoker, with a sleeper that
takes no time and a jitter that is fixed; and what a routed message hands the capability as arguments."""

import pytest

from aep.common.approvals import ApprovalSpec
from aep.common.capabilities import PreflightFailed, PreflightNeedsApproval
from aep.common.errors import PlatformError
from aep.common.routing_types import EntityValue, RoutingDecision
from aep.orchestration.direct import DirectExecutor, arguments_of
from aep.orchestration.retry import NAMED_POLICIES, delay_ms
from aep.registry.views import CapabilityView, IntentEntityView, IntentView
from tests.support.callers import ScriptedCaller
from tests.support.context import make_ctx
from tests.support.intents import SAMPLE_PACK
from tests.support.registry import registry_with
from tests.support.stack import JITTER, FixedRandom, RecordingSleeper

pytestmark = pytest.mark.unit


class Registry:
    def __init__(self, enabled: bool = True) -> None:
        self.snapshot = registry_with(SAMPLE_PACK, enabled={"acme": ["sample_pack"] if enabled else []})

    async def current(self):  # type: ignore[no-untyped-def]
        return self.snapshot


def decision(**fields: object) -> RoutingDecision:
    base: dict[str, object] = {
        "execution_mode": "direct_tool",
        "intent": "weather.current_conditions",
        "intent_confidence": 0.95,
        "entities": {"location": EntityValue(type="sample.location", value="hanoi", raw="Hanoi")},
        "capability": "weather.current.read",
        "capability_version": "1.1.0",
        "candidates": [],
        "planner_required": False,
        "approval_required": False,
        "reason_codes": ["single_capability", "read_only"],
        "decision_table_version": "test/1",
    }
    return RoutingDecision.model_validate({**base, **fields})


def executor(caller: ScriptedCaller, sleeper: RecordingSleeper) -> DirectExecutor:
    return DirectExecutor(caller, Registry(), sleeper=sleeper, rng=FixedRandom())  # type: ignore[arg-type]


async def test_a_message_is_run_with_its_entities_as_arguments_and_its_text() -> None:
    caller = ScriptedCaller(output={"temperature_c": 24})
    result = await executor(caller, RecordingSleeper()).run(decision(), make_ctx("alice"), message="weather?")
    assert result.output == {"temperature_c": 24}
    [call] = caller.calls
    assert call.capability_id == "weather.current.read" and call.capability_version == "1.1.0"
    assert call.arguments == {"location": "hanoi"}  # what `mapsTo` says; `inputDefaults` are the invoker's
    assert (call.scope_id, call.task_id, call.message) == (make_ctx().request_id, "direct", "weather?")


async def test_the_key_is_the_first_attempts_on_every_attempt() -> None:
    caller = ScriptedCaller(
        outcomes=[PlatformError("tool.timeout"), PlatformError("tool.timeout"), {"ok": 1}]
    )
    sleeper = RecordingSleeper()
    await executor(caller, sleeper).run(decision(), make_ctx("alice"), message=None)
    assert caller.invoked == ["idem_x"] * 3
    policy = NAMED_POLICIES["transient-only"]
    assert sleeper.delays == [delay_ms(policy, 1, JITTER), delay_ms(policy, 2, JITTER)]


async def test_a_call_that_keeps_failing_is_tried_three_times_and_raises_the_last_error() -> None:
    caller = ScriptedCaller(error="tool.upstream_unavailable")
    sleeper = RecordingSleeper()
    with pytest.raises(PlatformError) as raised:
        await executor(caller, sleeper).run(decision(), make_ctx("alice"), message=None)
    assert raised.value.code == "tool.upstream_unavailable" and len(caller.invoked) == 3
    assert len(sleeper.delays) == 2


@pytest.mark.parametrize(
    "code", ["tool.business_rule", "tool.input_invalid", "budget.exhausted", "tool.upstream_error"]
)
async def test_an_error_that_will_not_change_is_not_retried(code: str) -> None:
    caller = ScriptedCaller(error=code)
    sleeper = RecordingSleeper()
    with pytest.raises(PlatformError) as raised:
        await executor(caller, sleeper).run(decision(), make_ctx("alice"), message=None)
    assert raised.value.code == code and len(caller.invoked) == 1 and sleeper.delays == []


async def test_a_refused_preflight_raises_its_own_error_and_runs_nothing() -> None:
    error = PlatformError("capability.revoked", details={"kind": "capability"}).to_error_info()
    caller = ScriptedCaller(preflight=PreflightFailed(error=error))
    with pytest.raises(PlatformError) as raised:
        await executor(caller, RecordingSleeper()).run(decision(), make_ctx("alice"), message=None)
    assert raised.value.code == "capability.revoked" and raised.value.details == {"kind": "capability"}
    assert caller.invoked == []


async def test_a_call_that_needs_approval_is_not_run() -> None:
    spec = ApprovalSpec(
        capability_id="weather.current.read",
        capability_version="1.1.0",
        arguments={},
        payload_hash="h",
        approver_principals=["role:approver"],
        min_approvals=1,
        expires_in_seconds=60,
        confirmation_required=False,
        policy_rule="r",
    )
    caller = ScriptedCaller(preflight=PreflightNeedsApproval(spec=spec))
    with pytest.raises(PlatformError) as raised:
        await executor(caller, RecordingSleeper()).run(decision(), make_ctx("alice"), message=None)
    assert raised.value.code == "workflow.durable_engine_unavailable" and caller.invoked == []


async def test_a_decision_without_a_capability_or_one_the_registry_lacks_is_an_error() -> None:
    direct = executor(ScriptedCaller(output={}), RecordingSleeper())
    with pytest.raises(PlatformError) as none:
        await direct.run(decision(capability=None), make_ctx("alice"), message=None)
    assert none.value.code == "internal.error"
    with pytest.raises(PlatformError) as gone:
        await direct.run(
            decision(capability="nothing.here", capability_version=None), make_ctx("alice"), message=None
        )
    assert gone.value.code == "capability.not_found"


def intent(*entities: IntentEntityView) -> IntentView:
    return IntentView(
        intent_id="i", version="1", pack_id="p", release_id="r", status="active", title="t", description="d",
        strategy="single", entities=list(entities),
    )  # fmt: skip


def test_arguments_of_maps_entities_to_inputs_and_uses_a_declared_default() -> None:
    spec = intent(
        IntentEntityView(name="location", type="t", maps_to="place"),
        IntentEntityView(name="units", type="t", default="metric"),
        IntentEntityView(name="when", type="t", maps_to="date"),
    )
    found = decision(entities={"location": EntityValue(type="t", value="hanoi", raw="Hanoi")})
    assert arguments_of(found, spec, None) == {
        "place": "hanoi",
        "units": "metric",
    }  # no `when`: left to defaults


def test_arguments_of_a_structured_call_is_its_own_and_a_given_argument_wins() -> None:
    assert arguments_of(decision(intent=None, entities={}), None, {"a": 1}) == {"a": 1}
    spec = intent(IntentEntityView(name="location", type="t"))
    assert arguments_of(decision(), spec, {"location": "given"}) == {"location": "given"}
    assert arguments_of(decision(intent=None, entities={}), None, None) == {}


def test_the_weather_capability_view_carries_what_the_direct_path_reads() -> None:
    view: CapabilityView = registry_with(SAMPLE_PACK, enabled={"acme": ["sample_pack"]}).capability(  # type: ignore[assignment]
        "weather.current.read"
    )
    assert (view.response_mode, view.response_template) == ("template", "templates/weather-current.md.j2")
    assert (view.retry_policy, view.idempotent, view.side_effect, view.bounded_output) == (
        "transient-only",
        True,
        False,
        False,
    )
    assert view.approver_principals == ["role:approver"] and view.approval_expiry_seconds is None
