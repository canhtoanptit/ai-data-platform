"""`conditions.evaluate` (02 §9.2), `plan_result` and `deadline_for` (02 §9.2, §10.3): the pure parts of the
engines' side, without a database."""

from datetime import timedelta
from typing import Any

import pytest

from aep.common.plan import Condition, InputBinding
from aep.common.types import JsonValue, TenantSettings
from aep.orchestration.conditions import ConditionUnresolved, evaluate, holds
from aep.orchestration.service import deadline_for, leaves, plan_result
from tests.support.context import make_ctx
from tests.support.intents import capability
from tests.support.orchestration import T0, plan, task

pytestmark = pytest.mark.unit

OUTPUT: dict[str, JsonValue] = {
    "n": 3,
    "f": 2.5,
    "s": "open",
    "b": True,
    "z": None,
    "l": [1, "a"],
    "o": {"k": 1},
}


def cond(path: str, op: str, value: Any = None) -> Condition:
    return Condition(path=InputBinding(task_id="a", path=path), op=op, value=value)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("path", "op", "value", "expected"),
    [
        ("$.n", "exists", None, True),
        ("$.z", "exists", None, True),  # null is a value
        ("$.missing", "exists", None, False),
        ("$.n", "equals", 3, True),
        ("$.n", "equals", 3.0, True),  # JSON numbers by value
        ("$.b", "equals", 1, False),  # a boolean is never a number
        ("$.b", "equals", True, True),
        ("$.s", "equals", "open", True),
        ("$.l", "equals", [1, "a"], True),
        ("$.o", "equals", {"k": 1.0}, True),
        ("$.o", "equals", {"k": 2}, False),
        ("$.l", "equals", [1], False),
        ("$.s", "not_equals", "closed", True),
        ("$.s", "not_equals", "open", False),
        ("$.missing", "not_equals", "open", False),  # nothing was found to differ
        ("$.s", "in", ["open", "closed"], True),
        ("$.s", "in", ["closed"], False),
        ("$.s", "in", "open", False),  # a value that is not a list
        ("$.n", "gt", 2, True),
        ("$.f", "lt", 3, True),
        ("$.n", "gt", 3, False),
        ("$.b", "gt", 0, False),  # booleans are not numbers
        ("$.s", "gt", 1, False),
        ("$.l[1]", "equals", "a", True),
        ("$.l[5]", "equals", "a", False),
    ],
)
def test_operators(path: str, op: str, value: Any, expected: bool) -> None:
    assert holds(cond(path, op, value), OUTPUT) is expected


async def test_evaluate_reads_through_the_loader() -> None:
    async def load(task_id: str) -> JsonValue | None:
        return OUTPUT if task_id == "a" else None

    assert await evaluate(cond("$.n", "equals", 3), load) is True

    async def nothing(task_id: str) -> JsonValue | None:
        return None

    with pytest.raises(ConditionUnresolved):
        await evaluate(cond("$.n", "exists"), nothing)


def test_plan_result_precedence() -> None:
    two = plan(task("a"), task("b"), task("c", "a"))
    assert leaves(two) == ["b", "c"]
    outputs: dict[str, dict[str, JsonValue]] = {"a": {"x": 1}, "b": {"y": 2}, "c": {"z": 3}}
    done = {"a": "succeeded", "b": "succeeded", "c": "succeeded"}
    assert plan_result(done, two, outputs) == {"b": {"y": 2}, "c": {"z": 3}}
    # A skipped leaf and a failed optional one are omitted.
    assert plan_result({**done, "b": "skipped"}, two, outputs) == {"c": {"z": 3}}
    assert plan_result({**done, "c": "failed"}, two, outputs) == {"b": {"y": 2}}
    single = plan(task("a"), task("b", "a"))
    assert plan_result({"a": "succeeded", "b": "succeeded"}, single, outputs) == {"y": 2}
    assert plan_result({"a": "succeeded", "b": "skipped"}, single, outputs) == {}
    bound = plan(task("a"), task("b")).model_copy(
        update={
            "output_bindings": {
                "first": InputBinding(task_id="a", path="$.x"),
                "gone": InputBinding(task_id="b", path="$.nothing"),
                "skipped": InputBinding(task_id="c", path="$.z"),
            }
        }
    )
    assert plan_result({"a": "succeeded", "b": "succeeded"}, bound, outputs) == {"first": 1}


def test_deadline_by_source() -> None:
    ctx = make_ctx(tenant_settings=TenantSettings())
    caps = {"testing.echo.run": capability("testing.echo.run")}
    one = plan(task("a"))
    runtime = timedelta(seconds=ctx.budget.max_runtime_seconds)
    assert deadline_for("planner", one, ctx, caps, now=T0, confirmation_ttl_s=900) == T0 + runtime
    assert deadline_for("compound", one, ctx, caps, now=T0, confirmation_ttl_s=900) == T0 + runtime
    day = ctx.tenant_settings.approvals.default_expiry_seconds
    direct = deadline_for("direct", one, ctx, caps, now=T0, confirmation_ttl_s=900)
    assert direct == T0 + timedelta(seconds=900 + day, hours=1)
    short = {"testing.echo.run": caps["testing.echo.run"].model_copy(update={"approval_expiry_seconds": 60})}
    assert deadline_for("direct", one, ctx, short, now=T0, confirmation_ttl_s=900) == T0 + timedelta(
        seconds=960, hours=1
    )
    none = {"testing.echo.run": caps["testing.echo.run"].model_copy(update={"approval_mode": "none"})}
    assert deadline_for("direct", one, ctx, none, now=T0, confirmation_ttl_s=900) == T0 + timedelta(
        seconds=900, hours=1
    )
    manifest = deadline_for(
        "workflow_manifest", one, ctx, caps, now=T0, confirmation_ttl_s=900, deadline_seconds=5
    )
    assert manifest == T0 + timedelta(seconds=5)
    with pytest.raises(ValueError):
        deadline_for("workflow_manifest", one, ctx, caps, now=T0, confirmation_ttl_s=900)
