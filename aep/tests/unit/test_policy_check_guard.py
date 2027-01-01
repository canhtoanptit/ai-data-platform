"""`PolicyService.check` is a question, not a decision (02 §12.5): it stores nothing and audits nothing, so it
may only filter a list the caller did not name the items of. Everything that settles whether something happens
is `authorize` / `require`, recorded. This guard fails when a module outside the list below calls `.check(` on
the policy service; a module that needs to is added here with its reason.

`routing/discovery.py` (WP-2.4: the router's look at an intent's candidates, 05 §4.1) and
`orchestration/invoker.py` (WP-4.4: the functions an agent run is offered, 05 §8) have joined them; the access
explanation of WP-7.6 (02 §21.8) will.
"""

import re
from collections.abc import Mapping
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SRC = Path(__file__).resolve().parents[2] / "src" / "aep"

ALLOWED: Mapping[str, str] = {
    "api/routers/capabilities.py": "`GET /v1/capabilities` and `GET /v1/agents` filter a list by checks",
    "routing/discovery.py": "the router's look at an intent's candidates, and the titles a refusal lists",
    "orchestration/invoker.py": (
        "`may_invoke`: the functions an agent is offered (05 §8, WP-4.4) — every call it makes is still "
        "decided and stored at its preflight"
    ),
}

# `policy.check(`, `container.policy.check(`, `self._policy.check(`, `policy_service.check(` …
_CALLS = re.compile(r"\b_?polic\w*\s*\.\s*check\s*\(")


def offenders(root: Path, allowed: Mapping[str, str]) -> list[str]:
    found = []
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        if relative in allowed:
            continue
        if _CALLS.search(path.read_text(encoding="utf-8")):
            found.append(relative)
    return found


def test_only_the_listed_modules_ask_checks() -> None:
    assert offenders(SRC, ALLOWED) == [], (
        "these modules call PolicyService.check but are not on the list: a check stores and audits nothing, "
        "so it may only filter a list; anything that decides is authorize/require (02 §12.5)"
    )


def test_every_listed_module_exists_calls_check_and_has_a_reason() -> None:
    for relative, reason in ALLOWED.items():
        path = SRC / relative
        assert path.is_file(), relative
        assert _CALLS.search(path.read_text(encoding="utf-8")), f"{relative} no longer calls check"
        assert len(reason) > 20, relative


def test_the_guard_catches_a_planted_offender(tmp_path: Path) -> None:
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime" / "invoke.py").write_text(
        "async def go(container, r, ctx):\n    return await container.policy.check('tool.execute', r, ctx)\n",
        encoding="utf-8",
    )
    (tmp_path / "runtime" / "other.py").write_text(
        "async def go(self, r, ctx):\n    return await self._policy.check('capability.invoke', r, ctx)\n",
        encoding="utf-8",
    )
    (tmp_path / "runtime" / "fine.py").write_text(
        "async def go(limiter, guard):\n    await limiter.check(1)\n    guard.check('x')\n", encoding="utf-8"
    )
    assert offenders(tmp_path, {}) == ["runtime/invoke.py", "runtime/other.py"]
