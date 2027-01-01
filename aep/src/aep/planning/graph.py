"""The dependency graph of a plan (02 §9.2, 05 §5.2).

A task depends on every task in its `depends_on` and on every task its `input_bindings` name (the implied
dependency the validator adds). A reference to an id that is not a task is not an edge here: check 6 reports
it. When an id appears twice, its first task is the node and the second is check 2's to report.

- `levels(tasks)` — Kahn's algorithm by levels: each level is the tasks whose dependencies all lie in earlier
  levels, in plan order. The second value is the tasks left in a cycle: those on a cycle or between two, not
  the ones that merely depend on one.
- `topological_order(tasks)` — the stable order: of the tasks that are ready, the earliest in the plan first.
  Tasks left in a cycle follow, in plan order, so every task has a place.
- `Ancestry` — whether one task runs, directly or through others, before another.

Loops and heaps only, no recursion: a plan of ten thousand tasks in one chain is answered like one of three.
"""

import heapq
from collections.abc import Mapping, Sequence

from aep.common.plan import PlanTask

__all__ = ["Ancestry", "dependencies", "levels", "topological_order"]


def dependencies(task: PlanTask) -> list[str]:
    """What the task waits for: its `depends_on`, then the producers its bindings name, without repeats."""
    found: list[str] = []
    seen: set[str] = set()
    for ref in (*task.depends_on, *(b.task_id for b in task.input_bindings.values())):
        if ref not in seen:
            seen.add(ref)
            found.append(ref)
    return found


class _Graph:
    def __init__(self, tasks: Sequence[PlanTask]) -> None:
        self.ids: list[str] = []
        self.deps: dict[str, list[str]] = {}
        first: list[PlanTask] = []
        for task in tasks:
            if task.task_id not in self.deps:
                self.ids.append(task.task_id)
                self.deps[task.task_id] = []
                first.append(task)
        for task in first:
            self.deps[task.task_id] = [d for d in dependencies(task) if d in self.deps]
        self.position = {tid: i for i, tid in enumerate(self.ids)}
        self.dependents: dict[str, list[str]] = {tid: [] for tid in self.ids}
        for tid in self.ids:
            for dep in self.deps[tid]:
                self.dependents[dep].append(tid)

    def waiting(self) -> dict[str, int]:
        return {tid: len(self.deps[tid]) for tid in self.ids}


def _on_cycles(graph: _Graph, left: list[str]) -> list[str]:
    """Of the tasks Kahn's algorithm could not place, drop those nothing left depends on, repeatedly: what
    remains lies on a cycle or between two."""
    remaining = set(left)
    needed = dict.fromkeys(left, 0)
    for tid in left:
        for dep in graph.deps[tid]:
            if dep in remaining:
                needed[dep] += 1
    queue = [tid for tid in left if needed[tid] == 0]
    while queue:
        tid = queue.pop()
        remaining.discard(tid)
        for dep in graph.deps[tid]:
            if dep in remaining:
                needed[dep] -= 1
                if needed[dep] == 0:
                    queue.append(dep)
    return [tid for tid in left if tid in remaining]


def levels(tasks: Sequence[PlanTask]) -> tuple[list[list[str]], list[str]]:
    graph = _Graph(tasks)
    waiting = graph.waiting()
    current = [tid for tid in graph.ids if waiting[tid] == 0]
    found: list[list[str]] = []
    while current:
        found.append(current)
        ready: list[str] = []
        for tid in current:
            for child in graph.dependents[tid]:
                waiting[child] -= 1
                if waiting[child] == 0:
                    ready.append(child)
        current = sorted(ready, key=graph.position.__getitem__)
    placed = {tid for level in found for tid in level}
    return found, _on_cycles(graph, [tid for tid in graph.ids if tid not in placed])


def topological_order(tasks: Sequence[PlanTask]) -> list[str]:
    graph = _Graph(tasks)
    waiting = graph.waiting()
    heap = [graph.position[tid] for tid in graph.ids if waiting[tid] == 0]
    heapq.heapify(heap)
    order: list[str] = []
    while heap:
        tid = graph.ids[heapq.heappop(heap)]
        order.append(tid)
        for child in graph.dependents[tid]:
            waiting[child] -= 1
            if waiting[child] == 0:
                heapq.heappush(heap, graph.position[child])
    placed = set(order)
    return order + [tid for tid in graph.ids if tid not in placed]


class Ancestry:
    """Which tasks run before which: one bit per task, so ten thousand tasks cost kilobytes per task, not a
    set of thousands of strings each. Meaningful for tasks outside a cycle; check 7 reports the rest."""

    def __init__(self, tasks: Sequence[PlanTask]) -> None:
        graph = _Graph(tasks)
        self._bit: Mapping[str, int] = {tid: 1 << i for i, tid in enumerate(graph.ids)}
        self._before: dict[str, int] = {}
        for tid in topological_order(tasks):
            mask = 0
            for dep in graph.deps[tid]:
                mask |= self._before.get(dep, 0) | self._bit[dep]
            self._before[tid] = mask

    def runs_before(self, earlier: str, task: str) -> bool:
        bit = self._bit.get(earlier)
        return bit is not None and bool(self._before.get(task, 0) & bit)
