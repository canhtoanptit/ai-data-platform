"""Shared pieces of the validator's rule tests: a tiny way to say "change this one key" in a manifest."""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tests.support.packs import PackBuilder, pack_builder

Step = Callable[[PackBuilder], Any]

# Paths of the fixture packs' files, so a case reads as what it changes.
MIN_CAP = "capabilities/weather-current-read.yaml"
MIN_TOOL = "tools/weather-provider-current.yaml"
MIN_INTENT = "intents/weather-current-conditions.yaml"
MIN_ENTITY = "entities/location.yaml"
MIN_ROUTING = "evaluations/routing.yaml"
KNOW_POL = "knowledge/company-policies.yaml"
KNOW_PUSH = "knowledge/collections-policy.yaml"


class _Delete:
    def __repr__(self) -> str:
        return "DELETE"


DELETE = _Delete()


def _walk(doc: Any, dotted: str) -> tuple[Any, str | int]:
    parts: list[str | int] = [int(p) if p.isdigit() else p for p in dotted.split(".")]
    node = doc
    for part in parts[:-1]:
        node = node[part]
    return node, parts[-1]


def edit(file: str, **changes: Any) -> Step:
    """`edit("a.yaml", **{"spec.risk.tier": "R1", "spec.x": DELETE})`: set or delete dotted paths."""

    def apply(b: PackBuilder) -> None:
        def fn(doc: Any) -> None:
            for dotted, value in changes.items():
                holder, key = _walk(doc, dotted)
                if value is DELETE:
                    del holder[key]
                else:
                    holder[key] = value

        b.mutate(file, fn)

    return apply


def call(file: str, fn: Callable[[Any], Any]) -> Step:
    """Change a file in place; whatever `fn` returns (a `dict.pop` returns what it removed) is ignored."""

    def in_place(doc: Any) -> None:
        fn(doc)

    return lambda b: b.mutate(file, in_place)


def write(rel: str, text: str) -> Step:
    return lambda b: b.write_text(rel, text)


def write_yaml(rel: str, data: Any) -> Step:
    return lambda b: b.write_yaml(rel, data)


def text_replace(rel: str, old: str, new: str) -> Step:
    def apply(b: PackBuilder) -> None:
        text = b.read_text(rel)
        assert old in text, f"{old!r} not in {rel}"
        b.write_text(rel, text.replace(old, new))

    return apply


@dataclass
class Case:
    """One way to break exactly one rule: the pack it starts from, the changes, what else may be reported."""

    name: str
    rule: str
    base: str
    steps: list[Step]
    also: frozenset[str] = field(default_factory=frozenset)
    severity: str = "error"
    kw: dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:
        return f"{self.rule}-{self.name}"


def case(
    name: str,
    rule: str,
    base: str,
    *steps: Step,
    also: tuple[str, ...] = (),
    severity: str = "error",
    **kw: Any,
) -> Case:
    return Case(name, rule, base, list(steps), frozenset(also), severity, kw)


def build(tmp_path: Path, c: Case) -> PackBuilder:
    b = pack_builder(tmp_path, c.base)
    for step in c.steps:
        step(b)
    return b
