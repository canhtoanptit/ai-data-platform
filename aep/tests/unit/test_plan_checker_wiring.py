"""Rule C10 runs in full wherever a pack is validated (WP-4.1): every composition root that builds the pack
validator — `aep registry validate`, the registry services behind `POST /v1/registry/validate`, submission and
the autoload, the development seed — hands it the plan validator's `ExampleChecker`. That `aep.registry`
imports nothing from `aep.planning` is the layers contract's (`make aep-lint`)."""

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SRC = Path(__file__).resolve().parents[2] / "src" / "aep"
# The calls that build a pack validator, and the keyword that carries the checker into it.
BUILDERS = {"validate_pack", "build_registry", "Installer"}


def calls_without_the_checker(root: Path) -> list[str]:
    missing = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)
            if name in BUILDERS and "plan_checker" not in {k.arg for k in node.keywords}:
                missing.append(f"{path.relative_to(root)}:{node.lineno} {name}")
    return missing


def test_every_composition_root_passes_the_plan_checker() -> None:
    assert calls_without_the_checker(SRC) == []


def test_the_guard_finds_a_call_without_it(tmp_path: Path) -> None:
    (tmp_path / "root.py").write_text("build_registry(engines, settings, clock, audit)\n", encoding="utf-8")
    (tmp_path / "ok.py").write_text("validate_pack(b, plan_checker=checker)\n", encoding="utf-8")
    assert calls_without_the_checker(tmp_path) == ["root.py:1 build_registry"]
