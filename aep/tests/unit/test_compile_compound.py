"""`compile_compound` (WP-4.5, 02 §8.7 step 5, 05 §5.3): the platform's own plan of a compound request's
runnable parts — one optional, independent task per part, with the arguments the direct path would pass —
and what the validator makes of it with `source = "compound"`."""

import pytest

from aep.common.plan import MAX_GOAL_CHARACTERS
from aep.common.routing_types import EntityValue, PartRouting, RoutingDecision
from aep.common.settings import Settings
from aep.orchestration.direct import DirectExecutor
from aep.planning.compiler import compile_compound
from aep.planning.validator import PlanValidator
from aep.registry.snapshot import RegistrySnapshot
from aep.routing.thresholds import DECISION_TABLE_VERSION
from tests.support.callers import ScriptedCaller
from tests.support.compound import TESTING_PACK
from tests.support.context import make_ctx
from tests.support.determinism import FixedClock
from tests.support.policy import GrantedPermissions, static_policy
from tests.support.registry import registry_with
from tests.support.routing import SAMPLE_PACK
from tests.support.stack import FixedRandom, RecordingSleeper

pytestmark = pytest.mark.unit


def _decision(capability: str | None, *, mode: str = "direct_tool", **fields: object) -> RoutingDecision:
    return RoutingDecision.model_validate(
        {
            "execution_mode": mode,
            "intent": None,
            "intent_confidence": 0.95,
            "entities": {},
            "capability": capability,
            "capability_version": None if capability is None else "1.0.0",
            "candidates": [],
            "planner_required": False,
            "approval_required": False,
            "reason_codes": ["single_capability", "read_only"],
            "decision_table_version": DECISION_TABLE_VERSION,
            **fields,
        }
    )


def _echo(word: str) -> RoutingDecision:
    return _decision(
        "testing.echo.run",
        intent="testing.echo_request",
        entities={"message": EntityValue(type="testing.echo_text", value=word, raw=word)},
    )


def _slow(seconds: float) -> RoutingDecision:
    return _decision(
        "testing.slow.run",
        intent="testing.slow_request",
        entities={"seconds": EntityValue(type="platform.number", value=seconds, raw=str(seconds))},
    )


@pytest.fixture(scope="module")
def testing() -> RegistrySnapshot:
    return registry_with(TESTING_PACK, enabled={"acme": ["testing_pack"]})


def test_one_optional_independent_task_per_run_part(testing: RegistrySnapshot) -> None:
    parts = [
        PartRouting(index=1, text="echo hello", status="run", decision=_echo("hello")),
        PartRouting(index=2, text="write note alpha", status="deferred", reason="own_request"),
        PartRouting(index=3, text="slow 0.3", status="run", decision=_slow(0.3)),
        PartRouting(index=4, text="echo", status="needs_input", decision=_decision(None, mode="clarify")),
        PartRouting(
            index=5, text="nope", status="refused", decision=_decision(None, mode="refuse_or_escalate")
        ),
    ]
    message = "echo hello, write note alpha, slow 0.3, echo, nope " + "x" * MAX_GOAL_CHARACTERS
    plan = compile_compound(parts, testing, make_ctx("alice", origin="text"), goal=message)
    assert plan.execution_mode == "compound" and plan.plan_id.startswith("plan_")
    assert plan.goal == message[:MAX_GOAL_CHARACTERS]
    assert [(t.task_id, t.capability_id, t.capability_version) for t in plan.tasks] == [
        ("part_1", "testing.echo.run", "1.0.0"),
        ("part_3", "testing.slow.run", "1.0.0"),
    ]
    assert all(t.optional and not t.depends_on and not t.input_bindings for t in plan.tasks)
    assert all(t.when is None and t.poll is None and t.compensation is None for t in plan.tasks)
    assert plan.output_bindings == {}
    assert [t.input for t in plan.tasks] == [{"text": "hello"}, {"seconds": 0.3}]


class _Registry:
    def __init__(self, snapshot: RegistrySnapshot) -> None:
        self.snapshot = snapshot

    async def current(self) -> RegistrySnapshot:
        return self.snapshot


async def test_arguments_equal_the_direct_path() -> None:
    sample = registry_with(SAMPLE_PACK, enabled={"acme": ["sample_pack"]})
    decision = _decision(
        "weather.current.read",
        intent="weather.current_conditions",
        entities={
            "location": EntityValue(type="sample.location", value="danang", raw="Da Nang"),
            "date_expression": EntityValue(type="platform.date_expression", value="2026-12-01", raw="today"),
        },
        capability_version="1.5.0",
    )
    ctx = make_ctx("alice", origin="text")
    caller = ScriptedCaller(output={"temperature_c": 24})
    direct = DirectExecutor(caller, _Registry(sample), sleeper=RecordingSleeper(), rng=FixedRandom())  # type: ignore[arg-type]
    await direct.run(decision, ctx, message="the weather in Da Nang today")
    [call] = caller.calls
    part = PartRouting(index=2, text="the weather in Da Nang today", status="run", decision=decision)
    [task] = compile_compound([part], sample, ctx, goal="m").tasks
    assert task.input == call.arguments == {"location": "danang", "date": "2026-12-01"}
    assert (task.capability_id, task.capability_version) == (call.capability_id, call.capability_version)


def _validator(settings: Settings, snapshot: RegistrySnapshot) -> PlanValidator:
    permissions = GrantedPermissions()
    permissions.grant("acme", "role:employee", {"testing.use"})
    policy, _, _ = static_policy(settings, FixedClock(), permissions)
    return PlanValidator(snapshot, policy, settings)


async def test_plan_passes_the_validator_as_compound(settings: Settings, testing: RegistrySnapshot) -> None:
    parts = [
        PartRouting(index=1, text="echo hello", status="run", decision=_echo("hello")),
        PartRouting(index=2, text="slow 0.3", status="run", decision=_slow(0.3)),
    ]
    ctx = make_ctx("alice", origin="text")
    plan = compile_compound(parts, testing, ctx, goal="echo hello and slow 0.3")
    validator = _validator(settings, testing)
    report = await validator.validate(plan, ctx, source="compound")
    assert report.valid, [issue.model_dump() for issue in report.issues]
    normalised = validator.normalise(plan, report)
    assert [t.task_id for t in normalised.tasks] == ["part_1", "part_2"]
    assert all(t.optional for t in normalised.tasks)


async def test_side_effecting_capability_would_fail_check_12(
    settings: Settings, testing: RegistrySnapshot
) -> None:
    # Constructed directly: routing never produces it (a write is deferred as `own_request`, row 8).
    write = _decision(
        "testing.write.run",
        intent="testing.write_request",
        entities={"note": EntityValue(type="testing.note_text", value="alpha", raw="alpha")},
    )
    parts = [
        PartRouting(index=1, text="echo hello", status="run", decision=_echo("hello")),
        PartRouting(index=2, text="write note alpha", status="run", decision=write),
    ]
    ctx = make_ctx("alice", origin="text")
    plan = compile_compound(parts, testing, ctx, goal="echo hello and write note alpha")
    report = await _validator(settings, testing).validate(plan, ctx, source="compound")
    assert not report.valid
    assert [(i.code, i.task_id, i.details.get("reason")) for i in report.issues] == [
        ("plan.forbidden_content", "part_2", "side_effect_in_model_plan")
    ]
