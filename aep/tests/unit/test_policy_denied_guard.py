"""Every `policy.denied` leaves a record (02 §12.5). A refusal with that code is the engine's (a stored
decision behind it), a service's second line behind such a decision, or the registry lifecycle's own refusal,
which writes an audit event for the refused move. This guard fails when the literal `"policy.denied"` appears
in a module that is not on the list below; a module that needs it is added here with its reason, after
showing which of the three it is.
"""

from collections.abc import Mapping
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SRC = Path(__file__).resolve().parents[2] / "src" / "aep"
LITERAL = '"policy.denied"'

ALLOWED: Mapping[str, str] = {
    "policies/service.py": "`denied(decision)`: the engine's refusal, raised after the decision was stored",
    "policies/changes.py": (
        "second lines: `machine_refused` behind the route's stored machine decision (`machine_refusal`); "
        "`change.not_requester` / `change.self` behind the stored `admin_change.cancel` / `.decide`; "
        "the operator-permission refusal behind the stored `tenants.manage`; the operator queue behind the "
        "route's stored `tenants.manage`"
    ),
    "auth/locks.py": (
        "`lock.self`, second line behind the route's stored `subjects.lock` / `subjects.unlock` decision "
        "(the engine's `lock.self`); the database's copy of the rule on a race"
    ),
    "registry/lifecycle.py": (
        "the lifecycle's checks on a move (submitter, separation of duties, 08 §9): `transition` writes a "
        "`registry.transition` event for every refused move, the API's included"
    ),
    "routing/clarification.py": (
        "the words of decision table row 5 (02 §8.4): `RoutingService._decided` calls "
        "`PolicyService.authorize` on the primary candidate before the refusal is answered, so a stored "
        "decision is behind it"
    ),
    "common/errors.py": "the catalogue entry of the code (02 §4.1); not a raise",
    "orchestration/core.py": (
        "reads the code of a refusal that was already raised and recorded elsewhere, to name what blocked a "
        "look again (`details.blocked_by`, 02 §10.2); not a raise"
    ),
    "api/errors.py": "the codes whose `reason` is public (02 §4.1); not a raise",
    "agents/langgraph_runtime.py": (
        "the codes a model is told nothing more about than the code (05 §8: a denial without its reasons); "
        "not a raise"
    ),
}


def offenders(root: Path, allowed: Mapping[str, str]) -> list[str]:
    return [
        path.relative_to(root).as_posix()
        for path in sorted(root.rglob("*.py"))
        if path.relative_to(root).as_posix() not in allowed and LITERAL in path.read_text(encoding="utf-8")
    ]


def test_policy_denied_is_raised_only_where_a_record_is_behind_it() -> None:
    assert offenders(SRC, ALLOWED) == [], (
        "these modules name policy.denied but are not on the list: a refusal with that code needs a stored "
        "decision behind it (ask the engine with PolicyService.require), or an audit event of its own "
        "(02 §12.5)"
    )


def test_every_listed_module_still_names_it() -> None:
    for relative, reason in ALLOWED.items():
        assert LITERAL in (SRC / relative).read_text(encoding="utf-8"), f"{relative}: drop it from the list"
        assert len(reason) > 20, relative


def test_the_guard_catches_a_planted_refusal(tmp_path: Path) -> None:
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime" / "invoke.py").write_text(
        'from aep.common.errors import PlatformError\n\nraise PlatformError(\n    "policy.denied",\n)\n',
        encoding="utf-8",
    )
    (tmp_path / "runtime" / "fine.py").write_text("x = 'policy.unavailable'\n", encoding="utf-8")
    assert offenders(tmp_path, {}) == ["runtime/invoke.py"]
