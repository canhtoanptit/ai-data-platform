"""The orchestration core is pure and deterministic (05 §1 contract 3, 02 §10.4, ADR-002).

`test_core_is_pure` reads `core.py` and `state.py` as syntax trees: they import only an allow-list of the
standard library, `pydantic` and `aep.common` — and `core` its own `state` — and name no clock, no random
source, no id generator and no event loop. An import-linter contract says the same of the import graph
(`aep/.importlinter`). `test_core_is_deterministic` replays one event sequence twice.
"""

import ast
from pathlib import Path

import pytest

from aep.common.types import UsageSummary
from aep.orchestration import core
from aep.orchestration.state import (
    CancelRequested,
    Event,
    PlanValidated,
    PreflightNeedsApproval,
    PreflightPassed,
    RetryDue,
    TaskFailed,
    TaskSucceeded,
    WorkflowStarted,
)
from tests.support.orchestration import T0, err, meta, plan, spec, state_of, task

pytestmark = pytest.mark.unit

ORCHESTRATION = Path(core.__file__).resolve().parent
STDLIB_ALLOWED = frozenset(
    {"collections", "dataclasses", "datetime", "decimal", "enum", "typing", "__future__"}
)
FORBIDDEN_NAMES = frozenset(
    {"now", "utcnow", "today", "random", "uuid4", "uuid1", "time", "monotonic", "sleep"}
)


def imported_modules(tree: ast.Module) -> list[str]:
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "relative imports are not used here"
            found.append(node.module or "")
    return found


@pytest.mark.parametrize("name", ["core.py", "state.py"])
def test_core_is_pure(name: str) -> None:
    tree = ast.parse((ORCHESTRATION / name).read_text(encoding="utf-8"))
    for module in imported_modules(tree):
        top = module.split(".")[0]
        allowed = (
            top in STDLIB_ALLOWED
            or top == "pydantic"
            or module == "aep.common"
            or module.startswith("aep.common.")
            or (name == "core.py" and module == "aep.orchestration.state")
        )
        assert allowed, f"{name} imports {module}"
        assert top not in {"time", "random", "uuid", "asyncio", "os", "sqlalchemy", "httpx", "structlog"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr not in FORBIDDEN_NAMES, f"{name} uses .{node.attr}"
        if isinstance(node, ast.Name):
            assert node.id not in {"random", "uuid", "asyncio", "time"}, f"{name} names {node.id}"


def test_core_is_deterministic() -> None:
    the_plan = plan(task("a"), task("b"), task("c", "a", "b"), task("d", "c", optional=True))
    metas = {"a": meta(retry="transient-only"), "b": meta(), "c": meta(), "d": meta()}
    events: list[Event] = [
        WorkflowStarted(),
        PlanValidated(ok=True),
        PreflightPassed(task_id="a", idempotency_key="ka"),
        PreflightPassed(task_id="b", idempotency_key="kb"),
        TaskFailed(task_id="a", error=err("tool.timeout"), jitter_u=0.3, usage=UsageSummary(tool_calls=1)),
        TaskSucceeded(task_id="b", output_ref="out_b", tainted=True, taint_sources=("output:b",)),
        RetryDue(task_id="a"),
        PreflightPassed(task_id="a", idempotency_key="ka"),
        TaskSucceeded(task_id="a", output_ref="out_a", usage=UsageSummary(tool_calls=1)),
        PreflightNeedsApproval(task_id="c", approval_spec=spec()),
        CancelRequested(),
        CancelRequested(),
    ]

    def replay() -> tuple[str, list[str]]:
        state = state_of(the_plan, metas)
        log: list[str] = []
        for i, event in enumerate(events):
            state, effects = core.apply(state, event, T0.replace(second=i))
            log.append(",".join(e.model_dump_json() for e in effects))
        return state.model_dump_json(), log

    first, second = replay(), replay()
    assert first == second
    assert first[0].encode() == second[0].encode()
