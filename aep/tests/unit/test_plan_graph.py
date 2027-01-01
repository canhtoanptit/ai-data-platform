"""`aep.planning.graph` (WP-4.1): Kahn's algorithm by levels, the tasks left in a cycle, the stable order and
which task runs before which (02 §9.3 checks 5, 7 and 10; `normalise`)."""

import time

import pytest
from hypothesis import given
from hypothesis import strategies as st

from aep.common.plan import InputBinding, PlanTask
from aep.planning.graph import Ancestry, dependencies, levels, topological_order

pytestmark = pytest.mark.unit


def t(task_id: str, *depends: str, binds: tuple[str, ...] = ()) -> PlanTask:
    return PlanTask(
        task_id=task_id,
        capability_id="testing.echo.run",
        depends_on=list(depends),
        input_bindings={f"arg{i}": InputBinding(task_id=b) for i, b in enumerate(binds)},
    )


def test_levels_of_diamond() -> None:
    tasks = [t("a"), t("b", "a"), t("c", binds=("a",)), t("d", "b", binds=("c",))]
    found, cycle = levels(tasks)
    assert found == [["a"], ["b", "c"], ["d"]] and cycle == []
    assert topological_order(tasks) == ["a", "b", "c", "d"]


def test_cycle_nodes_reported() -> None:
    # a <-> b is a cycle; c merely depends on it, d is fine.
    tasks = [t("d"), t("a", "b"), t("b", binds=("a",)), t("c", "a")]
    found, cycle = levels(tasks)
    assert found == [["d"]]
    assert cycle == ["a", "b"]
    # Every task still has a place in the order: what is left in or after a cycle comes last, in plan order.
    assert topological_order(tasks) == ["d", "a", "b", "c"]


def test_self_dependency() -> None:
    found, cycle = levels([t("a", "a"), t("b")])
    assert found == [["b"]] and cycle == ["a"]
    assert levels([t("a", binds=("a",))])[1] == ["a"]


def test_unknown_references_and_repeated_ids_are_not_edges() -> None:
    tasks = [t("a", "ghost"), t("a", "b"), t("b")]
    found, cycle = levels(tasks)
    assert found == [["a", "b"]] and cycle == []  # the first `a` is the node; "ghost" is check 6's


def test_dependencies_are_depends_on_then_bindings_without_repeats() -> None:
    assert dependencies(t("x", "a", "b", binds=("b", "c", "a"))) == ["a", "b", "c"]


def test_stable_order_prefers_the_earliest_ready_task() -> None:
    tasks = [t("c", "a"), t("b"), t("a")]
    assert topological_order(tasks) == ["b", "a", "c"]
    assert levels(tasks)[0] == [["b", "a"], ["c"]]


def test_a_long_chain_and_a_wide_fan_cost_no_recursion() -> None:
    chain = [t("t0")] + [t(f"t{i}", f"t{i - 1}") for i in range(1, 10_000)]
    started = time.perf_counter()
    found, cycle = levels(chain)
    assert len(found) == 10_000 and cycle == []
    ancestry = Ancestry(chain)
    assert ancestry.runs_before("t0", "t9999") and not ancestry.runs_before("t9999", "t0")
    fan = [t("root")] + [t(f"leaf{i}", "root") for i in range(10_000)]
    assert [len(level) for level in levels(fan)[0]] == [1, 10_000]
    assert time.perf_counter() - started < 5


def test_ancestry_is_transitive_and_excludes_the_task_itself() -> None:
    tasks = [t("a"), t("b", "a"), t("c", binds=("b",)), t("d")]
    ancestry = Ancestry(tasks)
    assert ancestry.runs_before("a", "c") and ancestry.runs_before("b", "c")
    assert not ancestry.runs_before("c", "c") and not ancestry.runs_before("d", "c")
    assert not ancestry.runs_before("ghost", "c")


@st.composite
def dags(draw: st.DrawFn) -> list[PlanTask]:
    n = draw(st.integers(min_value=1, max_value=25))
    tasks = []
    for i in range(n):
        earlier = draw(st.lists(st.integers(min_value=0, max_value=max(i - 1, 0)), max_size=4)) if i else []
        tasks.append(t(f"n{i}", *(f"n{j}" for j in earlier)))
    order = draw(st.permutations(tasks))
    return list(order)


@given(dags())
def test_random_dag_has_no_cycle_nodes(tasks: list[PlanTask]) -> None:
    found, cycle = levels(tasks)
    assert cycle == []
    placed = [tid for level in found for tid in level]
    assert sorted(placed) == sorted(task.task_id for task in tasks)
    position = {tid: n for n, level in enumerate(found) for tid in level}
    order = topological_order(tasks)
    for task in tasks:
        for dep in task.depends_on:
            assert position[dep] < position[task.task_id]
            assert order.index(dep) < order.index(task.task_id)


@given(dags(), st.data())
def test_adding_back_edge_creates_cycle(tasks: list[PlanTask], data: st.DataObject) -> None:
    with_edges = [task for task in tasks if task.depends_on]
    if not with_edges:
        return
    child = data.draw(st.sampled_from(with_edges))
    parent = data.draw(st.sampled_from(child.depends_on))
    changed = [
        task.model_copy(update={"depends_on": [*task.depends_on, child.task_id]})
        if task.task_id == parent
        else task
        for task in tasks
    ]
    cycle = levels(changed)[1]
    assert child.task_id in cycle and parent in cycle
