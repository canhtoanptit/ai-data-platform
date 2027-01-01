"""The plan validator against input built to break it (WP-4.1). A plan is written by a model from a user's
words.

Whatever arrives — not a plan at all, values JSON cannot hold, ten thousand tasks, nesting a thousand deep,
strings built against the patterns, odd Unicode, numbers at the edges — `validate` answers with a report:
never an exception, never a slow run, never a value of the plan in a message, a detail or a log line, and
never a plan that passed because a check did not run.
"""

import asyncio
import json
import math
import time
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given
from hypothesis import settings as hypothesis_settings
from hypothesis import strategies as st
from structlog.testing import capture_logs

from aep.common.errors import PlatformError
from aep.common.hosts import DeploymentHosts
from aep.common.plan import Plan, PlanGrounding, PlanValidationReport
from aep.common.settings import Settings
from aep.planning import validator as validator_module
from aep.planning.content_rules import is_uri_field, scan
from aep.planning.validator import PlanValidator
from aep.policies.denials import DenialFolder
from aep.policies.models import PolicyDecision, PolicyInput
from aep.policies.service import PolicyService
from tests.support.context import make_ctx
from tests.support.determinism import FixedClock
from tests.support.policy import (
    GrantedPermissions,
    MemoryDecisionEventSink,
    MemoryDecisionRecorder,
    static_policy,
)
from tests.support.registry import registry_with

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
HOSTS = DeploymentHosts(first_party_hosts=["api"], internal_hosts=["localhost"])
SECRET = "SECRET-4111111111111111-hunter2"
SNAPSHOT = registry_with(
    FIXTURES / "testing_pack",
    FIXTURES / "routing_pack",
    enabled={"acme": ["testing_pack", "routing_pack"]},
)
OFFERED = frozenset({"testing.echo.run", "rt.sales.read", "rt.analytics.compare", "testing.slow.run"})
GROUNDING = PlanGrounding(
    offered=OFFERED, user_text="Compare sales for Q2 and Q3", entities={"p": ["2026-Q2"]}
)
MODE = {
    "planner": "planned_multi_step",
    "workflow_manifest": "workflow",
    "direct": "direct",
    "compound": "compound",
}


def make_validator(settings: Settings, **policy: Any) -> tuple[PlanValidator, MemoryDecisionRecorder]:
    permissions = GrantedPermissions()
    permissions.grant("acme", "role:employee", ["testing.use", "rt.sales.read", "rt.analytics.compare"])
    service, _, recorder = static_policy(settings, FixedClock(), permissions, **policy)
    return PlanValidator(SNAPSHOT, service, HOSTS), recorder


@pytest.fixture
def validator(settings: Settings) -> PlanValidator:
    return make_validator(settings)[0]


async def run(validator: PlanValidator, plan: Any, source: str = "workflow_manifest") -> PlanValidationReport:
    return await validator.validate(
        plan,
        make_ctx(),
        source=source,  # type: ignore[arg-type]
        grounding=GROUNDING if source == "planner" else None,
    )


def plan_of(*tasks: Any, source: str = "workflow_manifest", **fields: Any) -> dict[str, Any]:
    return {"plan_id": "plan_h", "goal": "g", "execution_mode": MODE[source], "tasks": list(tasks), **fields}


def echo(task_id: str = "a", text: Any = "x", **fields: Any) -> dict[str, Any]:
    return {"task_id": task_id, "capability_id": "testing.echo.run", "input": {"text": text}, **fields}


def assert_no_check_failed(report: PlanValidationReport) -> None:
    assert not any(i.details.get("reason") == "check_failed" for i in report.issues), report.issues


# ==================================================================================== not a plan at all


@pytest.mark.parametrize(
    "plan",
    [
        None,
        42,
        "a plan",
        [],
        [{"task_id": "a"}],
        {},
        {"goal": "g", "execution_mode": "workflow"},
        {"goal": "g", "execution_mode": "workflow", "tasks": "many"},
        {"goal": 1, "execution_mode": "workflow", "tasks": []},
        {"goal": "g", "execution_mode": "yolo", "tasks": [echo()]},
        {"goal": "g", "execution_mode": "workflow", "tasks": [echo()], "plan_version": "2"},
        {"goal": "g", "execution_mode": "workflow", "tasks": [echo()], "plan_version": 1},
        {"goal": "g", "execution_mode": "workflow", "tasks": [echo()], "source": "workflow_manifest"},
        {"goal": "g", "execution_mode": "workflow", "tasks": [echo(), "task"]},
        {"goal": "g", "execution_mode": "workflow", "tasks": [{"task_id": 7, "capability_id": "x.y"}]},
        {
            "goal": "g",
            "execution_mode": "workflow",
            "tasks": [{"task_id": "a", "capability_id": "x.y", "input": []}],
        },
        {"goal": "g", "execution_mode": "workflow", "tasks": [echo(optional="yes")]},
        {"goal": "g", "execution_mode": "workflow", "tasks": [echo(depends_on="b")]},
        {"goal": "g", "execution_mode": "workflow", "tasks": [echo(input_bindings={"t": {"task": "b"}})]},
        {"goal": "g", "execution_mode": "workflow", "tasks": [echo(**{SECRET: 1})]},
        {
            "goal": "g",
            "execution_mode": "workflow",
            "tasks": [
                echo(poll={"until": {"path": {"task_id": "a"}, "op": "exists"}, "interval_seconds": 1})
            ],
        },
        {
            "goal": "g",
            "execution_mode": "workflow",
            "tasks": [
                echo(poll={"until": {"path": {"task_id": "a"}, "op": "exists"}, "interval_seconds": True})
            ],
        },
        {
            "goal": "g",
            "execution_mode": "workflow",
            "tasks": [echo(approval_evidence=[{"label": "x" * 61, "binding": {"task_id": "a"}}])],
        },
        {"goal": "g", "execution_mode": "workflow", "tasks": [echo()], "reasoning_summary": "r" * 501},
        {
            "goal": "g",
            "execution_mode": "workflow",
            "tasks": [echo(when={"path": {"task_id": "a"}, "op": "matches"})],
        },
    ],
)
async def test_not_a_plan_is_one_schema_issue(validator: PlanValidator, plan: Any) -> None:
    report = await run(validator, plan)
    assert [(i.code, i.details["reason"]) for i in report.issues] == [("plan.schema_invalid", "not_a_plan")]
    assert SECRET not in json.dumps(report.model_dump())


async def test_a_model_instance_is_parsed_again(validator: PlanValidator) -> None:
    forged = Plan.model_construct(plan_id="p", goal="g", execution_mode="workflow", tasks="not a list")
    report = await run(validator, forged)
    assert [i.details["reason"] for i in report.issues] == ["not_a_plan"]
    real = Plan.model_validate(plan_of(echo()))
    assert (await run(validator, real)).valid


@pytest.mark.parametrize(
    "value",
    [math.nan, math.inf, -math.inf, 2**20_000, "nul\x00here", "lone \ud800 surrogate", {"k\x00": 1}],
    ids=["nan", "inf", "-inf", "2**20000", "nul", "surrogate", "nul-key"],
)
async def test_values_json_cannot_hold(validator: PlanValidator, value: Any) -> None:
    report = await run(validator, plan_of(echo(text=value)))
    assert [(i.code, i.details["reason"]) for i in report.issues] == [("plan.schema_invalid", "not_storable")]
    goal = await run(validator, plan_of(echo(), goal="bad \ud800"))
    assert [i.details["reason"] for i in goal.issues] == ["not_storable"]


# ============================================================================================= size


def _nested(depth: int) -> Any:
    value: Any = "leaf"
    for _ in range(depth):
        value = [value]
    return value


async def test_nesting_a_thousand_deep(validator: PlanValidator) -> None:
    started = time.perf_counter()
    report = await run(validator, plan_of(echo(text=_nested(1000))))
    assert [i.details["reason"] for i in report.issues] == ["not_a_plan"]
    # As deep as the parser takes: answered, not a `RecursionError` — the echo text must be a string.
    deep = await run(validator, plan_of(echo(text=_nested(200))))
    assert [i.code for i in deep.issues] == ["plan.input_invalid"]
    dict_deep: Any = "leaf"
    for _ in range(200):
        dict_deep = {"k": dict_deep}
    planner = await run(validator, plan_of(echo(text=dict_deep), source="planner"), "planner")
    assert_no_check_failed(planner)
    assert time.perf_counter() - started < 5


async def test_ten_thousand_tasks(settings: Settings) -> None:
    validator, recorder = make_validator(settings)
    started = time.perf_counter()
    for tasks in (
        [echo(f"t{i}") for i in range(10_000)],
        [echo(f"T{i}", depends_on=[f"T{i - 1}"]) for i in range(10_000)],
        [{"not": "a task"}] * 10_000,
    ):
        report = await run(validator, plan_of(*tasks))
        # Refused before anything is parsed: one issue, no decision, whatever the tasks hold.
        assert [(i.code, i.details) for i in report.issues] == [
            (
                "plan.schema_invalid",
                {"reason": "too_large", "limit": "tasks", "value": 10_000, "allowed": 200},
            )
        ]
    assert recorder.records == []
    assert time.perf_counter() - started < 1


async def test_two_hundred_tasks_run_every_check_and_stay_fast(settings: Settings) -> None:
    validator, recorder = make_validator(settings)
    chain = [
        echo(
            f"t{i}",
            depends_on=[f"t{i - 1}"] if i else [],
            when={"path": {"task_id": f"t{max(i - 1, 0)}", "path": "$.text"}, "op": "exists"},
        )
        for i in range(200)
    ]
    chain[10] = echo("t10", text="x; rm -rf /", depends_on=["t9"])
    chain[20]["task_id"] = "Bad"
    started = time.perf_counter()
    report = await run(validator, plan_of(*chain))
    assert time.perf_counter() - started < 1
    assert_no_check_failed(report)
    found = {(i.code, i.details.get("reason")) for i in report.issues}
    assert found >= {
        ("plan.schema_invalid", "task_id_pattern"),
        ("plan.unknown_task_ref", "unknown"),
        ("plan.budget_exceeded", "max_tasks"),
        ("plan.budget_exceeded", "depth"),
        ("plan.forbidden_content", "forbidden_pattern"),
    }
    assert recorder.records == []  # over `max_tasks`: not put to policy
    wrong = await run(validator, plan_of(*(echo(f"T{i}") for i in range(200))))
    assert [i.details["reason"] for i in wrong.issues] == ["task_id_pattern"] * 200 + ["max_tasks"]


async def test_the_largest_plan_the_budget_allows(settings: Settings) -> None:
    validator, recorder = make_validator(settings)
    # Eight tasks (`max_tasks`): at most eight decisions, one per distinct capability and summary; here two.
    tasks = [
        {"task_id": f"r{i}", "capability_id": "rt.sales.read", "input": {"period": "2026-Q2"}}
        for i in range(7)
    ] + [
        {
            "task_id": "compare",
            "capability_id": "rt.analytics.compare",
            "input_bindings": {
                "previous": {"task_id": "r0", "path": "$.revenue"},
                "current": {"task_id": "r6", "path": "$.revenue"},
            },
        }
    ]
    started = time.perf_counter()
    report = await run(validator, plan_of(*tasks, source="planner"), "planner")
    assert report.valid, report.issues
    assert time.perf_counter() - started < 1
    assert len(recorder.records) == 2


# =========================================================================================== strings


HOSTILE_STRINGS = [
    "a" * 200_000 + "!",
    "select " * 30_000,
    "drop " * 20_000 + "table",
    "$" * 100_000,
    "`" * 100_001,
    ";" * 100_000 + " rm",
    "(" * 100_000,
    "á" * 50_000,
    "‮​﻿" * 30_000,
    "\uff11\uff12\uff13\uff14\uff15\uff16" * 10_000,  # fullwidth digits
    "😀" * 50_000,
    "http" * 50_000 + "://",
]


@pytest.mark.parametrize("text", HOSTILE_STRINGS, ids=range(len(HOSTILE_STRINGS)))
async def test_strings_built_against_the_patterns_are_fast(validator: PlanValidator, text: str) -> None:
    started = time.perf_counter()
    for source in ("workflow_manifest", "planner"):
        report = await run(validator, plan_of(echo(text=text), source=source), source)
        assert_no_check_failed(report)
        assert text[:200] not in json.dumps(report.model_dump())
    path = await run(validator, plan_of(echo(input_bindings={"note": {"task_id": "a", "path": "$" + text}})))
    assert_no_check_failed(path)
    assert time.perf_counter() - started < 3


async def test_no_value_of_the_plan_reaches_an_issue_or_a_log_line(validator: PlanValidator) -> None:
    hostile = plan_of(
        {"task_id": SECRET, "capability_id": "testing.echo.run", "input": {"text": "x"}},
        {"task_id": "b", "capability_id": SECRET, "input": {"text": "x"}},
        {
            "task_id": "c",
            "capability_id": "testing.echo.run",
            "input": {"text": f"select {SECRET} from t", SECRET: SECRET},
        },
        {
            "task_id": "d",
            "capability_id": "rt.analytics.compare",
            "input_bindings": {
                SECRET: {"task_id": "c", "path": f"$.{SECRET}"},
                "previous": {"task_id": "c", "path": "$." + SECRET.replace("-", "_")},
            },
            "depends_on": [SECRET],
        },
        {
            "task_id": "e",
            "capability_id": "rt.sales.read",
            "input": {"period": SECRET},
            "approval_evidence": [{"label": "L", "binding": {"task_id": SECRET}}],
        },
        {
            "task_id": "f",
            "capability_id": "testing.echo.run",
            "input": {"text": {"nested": [SECRET, {SECRET: "<script>"}]}},
        },
        goal=SECRET,
        completion_criteria=[SECRET],
        output_bindings={SECRET: {"task_id": SECRET, "path": SECRET}},
    )
    with capture_logs() as logs:
        for source in ("workflow_manifest", "planner"):
            report = await run(validator, {**hostile, "execution_mode": MODE[source]}, source)
            assert not report.valid
            assert_no_check_failed(report)
            assert SECRET not in json.dumps(report.model_dump()), report.issues
    assert logs and SECRET not in json.dumps(logs, default=str)


@pytest.mark.parametrize(
    "number",
    [1e308, -0.0, 2**63, -(2**63), 5e-324, 0, True, 10**4000],
    ids=["1e308", "-0.0", "2**63", "-2**63", "5e-324", "0", "True", "10**4000"],
)
async def test_numbers_at_the_edges(validator: PlanValidator, number: Any) -> None:
    slow = {"task_id": "s", "capability_id": "testing.slow.run", "input": {"seconds": number}}
    for source in ("workflow_manifest", "planner"):
        report = await run(validator, plan_of(slow, source=source), source)
        assert_no_check_failed(report)


# ===================================================================================== what goes wrong


async def test_policy_unavailable_is_raised_not_reported(settings: Settings) -> None:
    class Down:
        async def evaluate(self, request: PolicyInput) -> PolicyDecision:
            raise PlatformError("policy.unavailable")

        async def revision(self) -> str:
            return "down"

    async def anywhere(_tenant_id: str) -> str:
        return "any"

    service = PolicyService(
        Down(), MemoryDecisionRecorder(), GrantedPermissions(), anywhere, settings, FixedClock()
    )  # type: ignore[arg-type]
    validator = PlanValidator(SNAPSHOT, service, HOSTS)
    with pytest.raises(PlatformError) as raised:
        await run(validator, plan_of(echo()))
    assert raised.value.code == "policy.unavailable"


async def test_a_check_that_raises_is_an_issue(
    validator: PlanValidator, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(run: object) -> list[object]:
        raise RuntimeError(SECRET)

    monkeypatch.setattr(validator_module, "check_13_content", broken)
    with capture_logs() as logs:
        report = await run(validator, plan_of(echo()))
    assert not report.valid
    assert [(i.code, i.details) for i in report.issues] == [
        ("plan.schema_invalid", {"reason": "check_failed", "check": 13})
    ]
    assert SECRET not in json.dumps(logs, default=str)
    assert any(e.get("event") == "plan.check_failed" and e.get("error") == "RuntimeError" for e in logs)


async def test_a_repeated_refusal_is_one_recorded_decision(settings: Settings) -> None:
    clock = FixedClock()
    validator, recorder = make_validator(settings, folder=DenialFolder(MemoryDecisionEventSink(), clock))
    refused = {"task_id": "a", "capability_id": "rt.account.read", "input": {"customer_id": "c1"}}
    for _ in range(3):
        report = await run(validator, plan_of(refused))
        assert [i.code for i in report.issues] == ["plan.unauthorized_task"]
    # The test clock is fixed: an identical denial within 60 seconds folds into the first (02 §12.5).
    assert len(recorder.records) == 1


# ================================================================================== content, directly


def test_is_uri_field() -> None:
    assert is_uri_field({"type": "string", "format": "uri"})
    assert is_uri_field({"anyOf": [{"type": "string", "format": "uri"}, {"type": "null"}]})
    assert not is_uri_field({"anyOf": [{"type": "string", "format": "uri"}, {"type": "string"}]})
    assert not is_uri_field({"type": "string", "format": "uri-reference"})
    assert not is_uri_field(None)


@pytest.mark.parametrize(
    "text",
    [
        "Compare sales for Q2 and Q3",
        "What is our refund policy for orders over 500 dollars?",
        "Hanoi; Da Nang",
        "Q2 & Q3 | totals",
        "a > b and c < d",
        "the 2026-04-01 to 2026-06-30 range",
        "email me at someone@example.com",
    ],
)
def test_ordinary_words_are_not_forbidden(text: str) -> None:
    assert scan(text, {"type": "string"}) == []


def test_scan_reports_where_never_what() -> None:
    findings = scan({"a": ["ok", {"b": "see https://x.example"}]}, None)
    assert [(f.path, f.kind) for f in findings] == [(("a", 1, "b"), "url")]


# ========================================================================================== fuzzing


_leaf = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(10**30), max_value=10**30),
    st.floats(allow_nan=True, allow_infinity=True),
    st.text(max_size=12),
    st.sampled_from(["testing.echo.run", "rt.sales.read", "a", "undo_a", "$", "$.text", "2026-Q2", SECRET]),
)
_json = st.recursive(
    _leaf,
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=6), inner, max_size=3),
    max_leaves=20,
)
_task_ids = st.sampled_from(["a", "b", "c", "undo_a", "A", ""])
_binding = st.fixed_dictionaries(
    {"task_id": _task_ids},
    optional={"path": st.sampled_from(["$", "$.text", "$.revenue", "$[0]", "x", "$.*"])},
)
_task = st.fixed_dictionaries(
    {
        "task_id": _task_ids,
        "capability_id": st.sampled_from(
            [
                "testing.echo.run",
                "rt.sales.read",
                "rt.analytics.compare",
                "testing.write.run",
                "rt.order.create",
                "nope.x",
            ]
        ),
    },
    optional={
        "input": st.dictionaries(
            st.sampled_from(["text", "period", "previous", "x", SECRET]), _json, max_size=3
        ),
        "input_bindings": st.dictionaries(
            st.sampled_from(["text", "previous", "current", "y"]), _binding, max_size=2
        ),
        "depends_on": st.lists(_task_ids, max_size=3),
        "optional": st.booleans(),
        "capability_version": st.sampled_from([None, "1.0.0", "2.0.0", "1"]),
        "when": st.fixed_dictionaries(
            {"path": _binding, "op": st.sampled_from(["equals", "exists", "gt"]), "value": _json}
        ),
        "poll": st.fixed_dictionaries(
            {
                "until": st.fixed_dictionaries({"path": _binding, "op": st.just("exists")}),
                "interval_seconds": st.integers(5, 600),
                "timeout_seconds": st.integers(10, 86400),
            }
        ),
        "compensation": st.fixed_dictionaries(
            {"capability_id": st.sampled_from(["testing.echo.run", "nope.x"])},
            optional={"input_bindings": st.dictionaries(st.just("text"), _binding, max_size=1)},
        ),
        "approval_evidence": st.lists(
            st.fixed_dictionaries({"label": st.text(max_size=10), "binding": _binding}), max_size=2
        ),
    },
)
_plans = st.fixed_dictionaries(
    {"goal": st.text(max_size=10), "tasks": st.lists(_task, max_size=6)},
    optional={
        "output_bindings": st.dictionaries(st.text(max_size=5), _binding, max_size=2),
        "plan_id": st.just("p"),
    },
)


@hypothesis_settings(
    max_examples=150,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@given(plan=_plans, source=st.sampled_from(["planner", "workflow_manifest", "direct", "compound"]))
def test_any_plan_is_answered_with_a_report(
    validator: PlanValidator, plan: dict[str, Any], source: str
) -> None:
    async def check() -> None:
        report = await run(validator, {**plan, "execution_mode": MODE[source]}, source)
        assert_no_check_failed(report)
        assert report.valid == (report.issues == [])
        assert SECRET not in json.dumps(report.model_dump())
        if report.valid and "plan_id" in plan:
            # What `normalise` stores is what `validate` accepted, and validates the same.
            stored = validator.normalise(
                Plan.model_validate({**plan, "execution_mode": MODE[source]}), report
            )
            again = await run(validator, stored.model_dump(), source)
            assert again.valid and again.resolved_versions == report.resolved_versions
            assert validator.normalise(stored, again) == stored

    asyncio.run(check())
