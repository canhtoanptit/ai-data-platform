"""What a planned request executed, as the user reads it (02 §5.2 `interpretation`, 05 §5.4).

`render_plan_interpretation(plan, state, outputs, registry)` writes one numbered line per task, in plan order:
`<n>. <capability title>`, then `: ` and the task output's own `interpretation` when it has one — folded to
one line (every line break and run of whitespace becomes one space) and cut at 200 characters, so a tool's
text cannot add a line to the list — otherwise up to three of the task's literal scalar arguments in brackets
(`(name: value, …)`, each value cut at 40 characters). A task that did not succeed says so in brackets:
`(skipped)`, and likewise `(failed)` for an optional task that failed in a run that still completed. It is a
template over stored facts — the plan, the tasks' final statuses, their outputs and the capabilities' titles —
and no model is involved.

An argument is shown as the task's stored input is (WP-4.2): a field the capability or its tool declares in
`redactInputFields`, or a value a secret pattern finds, is shown redacted.

`state` is the tasks' final statuses by task id (the run's rows), not the engine's state: this module is on
the planning side and does not import the orchestrator (05 §1).
"""

import re
from collections.abc import Mapping
from typing import Final

from aep.common.errors import PlatformError
from aep.common.plan import Plan, PlanTask
from aep.common.redaction import redact
from aep.common.text import one_line
from aep.common.types import JsonValue
from aep.registry.snapshot import RegistrySnapshot
from aep.registry.views import CapabilityView

__all__ = ["MAX_ARGUMENTS", "MAX_OWN_CHARACTERS", "MAX_VALUE_CHARACTERS", "render_plan_interpretation"]

MAX_ARGUMENTS: Final = 3
MAX_VALUE_CHARACTERS: Final = 40
MAX_OWN_CHARACTERS: Final = 200  # a task output's own `interpretation`, once folded to one line
_MARKED: Final = frozenset({"skipped", "failed", "cancelled"})
# `toolRef` is `<tool id>@<major>` (08 §4), as the invoker reads it.
_TOOL_REF: Final = re.compile(r"^(?P<tool>[A-Za-z0-9_.\-]+)@(?P<major>[0-9]+)$")


def _view(task: PlanTask, registry: RegistrySnapshot) -> CapabilityView | None:
    """The capability version the task ran; None when the registry no longer serves it (a version stopped
    since): the line then names the capability by its id."""
    try:
        return registry.capability(task.capability_id, task.capability_version)
    except PlatformError:
        return None


def _title(task: PlanTask, registry: RegistrySnapshot) -> str:
    view = _view(task, registry)
    return view.title if view is not None and view.title else task.capability_id


def _shown(value: JsonValue) -> str | None:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, str):
        return value if len(value) <= MAX_VALUE_CHARACTERS else value[:MAX_VALUE_CHARACTERS]
    return None  # an object, a list or null is not a scalar worth a bracket


def _arguments(task: PlanTask, registry: RegistrySnapshot) -> str:
    view = _view(task, registry)
    fields = [] if view is None else list(view.redact_input_fields)
    match = None if view is None or view.execution_type != "tool" else _TOOL_REF.match(view.tool_ref or "")
    tool = None if match is None else registry.tool(match["tool"], match["major"])
    fields += [] if tool is None else [f for f in tool.redact_input_fields if f not in fields]
    redacted = redact(dict(task.input), field_paths=fields).value
    if not isinstance(redacted, dict):
        return ""
    parts: list[str] = []
    for name, value in redacted.items():
        shown = _shown(value)
        if shown is not None:
            parts.append(f"{name}: {shown}")
        if len(parts) == MAX_ARGUMENTS:
            break
    return f" ({', '.join(parts)})" if parts else ""


def _line(
    number: int,
    task: PlanTask,
    status: str | None,
    output: Mapping[str, JsonValue] | None,
    registry: RegistrySnapshot,
) -> str:
    head = f"{number}. {_title(task, registry)}"
    if status in _MARKED:
        return f"{head} ({status})"
    own = None if output is None else output.get("interpretation")
    folded = one_line(own, MAX_OWN_CHARACTERS) if isinstance(own, str) else ""
    if folded:
        return f"{head}: {folded}"
    return head + _arguments(task, registry)


def render_plan_interpretation(
    plan: Plan,
    state: Mapping[str, str],
    outputs: Mapping[str, Mapping[str, JsonValue]],
    registry: RegistrySnapshot,
) -> str:
    """One numbered line per task of `plan`, in plan order (see the module); `""` for a plan of no task."""
    return "\n".join(
        _line(n, task, state.get(task.task_id), outputs.get(task.task_id), registry)
        for n, task in enumerate(plan.tasks, start=1)
    )
