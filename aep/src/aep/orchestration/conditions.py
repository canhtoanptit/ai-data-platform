"""`evaluate(condition, load_output)`: a workflow step's `when`, or a poll's `until`, against a stored output
(02 §9.2). The I/O side of the rule: engines call it through the task runner and report what it found as an
event (`PreflightSkipped`, `TaskSucceeded.poll_satisfied`); the core never reads an output.

A condition is data: `{ path: {task_id, path}, op, value }`, the path read by `aep.common.paths.extract` — the
one path reader — and nothing evaluated. What each operator means:

- `exists` — the path leads to a value (`null` included);
- `equals` / `not_equals` — JSON equality: `1` equals `1.0`, a boolean is never a number;
- `in` — the value found is one of the condition's list (a condition whose `value` is not a list is false);
- `gt` / `lt` — both are numbers, booleans excluded.

A path that leads nowhere makes every operator false — `not_equals` included: nothing was found to differ.
An output that is not there at all (its producer stored none) is `ConditionUnresolved`, which the runner
reports as the task's failure: the validator only lets a condition read a task that runs first (02 §9.3 check
9).
"""

from collections.abc import Awaitable, Callable
from typing import Any

from aep.common.paths import PathError, PathNotFound, extract
from aep.common.plan import Condition
from aep.common.types import JsonValue

__all__ = ["ConditionUnresolved", "OutputLoader", "evaluate", "holds"]

OutputLoader = Callable[[str], Awaitable[JsonValue | None]]


class ConditionUnresolved(LookupError):
    """The task a condition reads has no stored output."""


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _same(left: Any, right: Any) -> bool:
    """JSON equality: numbers by value, a boolean only equal to a boolean, containers element by element."""
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if _number(left) and _number(right):
        return bool(left == right)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_same(a, b) for a, b in zip(left, right, strict=True))
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_same(left[k], right[k]) for k in left)
    return type(left) is type(right) and bool(left == right)


def holds(condition: Condition, output: JsonValue) -> bool:
    """The condition against one output, already loaded."""
    try:
        found = extract(output, condition.path.path)
    except (PathNotFound, PathError):
        return False
    op, expected = condition.op, condition.value
    if op == "exists":
        return True
    if op == "equals":
        return _same(found, expected)
    if op == "not_equals":
        return not _same(found, expected)
    if op == "in":
        return isinstance(expected, list) and any(_same(found, item) for item in expected)
    if op == "gt":
        return _number(found) and _number(expected) and bool(found > expected)
    if op == "lt":
        return _number(found) and _number(expected) and bool(found < expected)
    return False


async def evaluate(condition: Condition, load_output: OutputLoader) -> bool:
    output = await load_output(condition.path.task_id)
    if output is None:
        raise ConditionUnresolved(condition.path.task_id)
    return holds(condition, output)
