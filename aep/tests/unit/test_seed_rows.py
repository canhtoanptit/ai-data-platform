"""What the development seed writes, without a database (WP-0.3; 04 §2.3). The writing itself is covered by
tests/integration/test_tenancy.py::test_seed_binds_review_and_inspect_permissions."""

import pytest

from aep.common.settings import Settings
from aep.devtools.seed import (
    IGNORED_OPERATOR_BINDING,
    OPERATOR_BINDINGS,
    TENANT_PLANE_BINDINGS,
    _bindings_for,
    seed,
)

pytestmark = pytest.mark.unit


def test_only_platform_permissions_are_seeded() -> None:
    for principal, permission in (*TENANT_PLANE_BINDINGS, *OPERATOR_BINDINGS):
        assert principal.startswith("role:")
        assert permission.startswith("platform."), permission


def test_review_and_inspect_permissions_are_bound() -> None:
    assert ("role:data_steward", "platform.quality.review") in TENANT_PLANE_BINDINGS
    assert ("role:auditor", "platform.requests.inspect") in TENANT_PLANE_BINDINGS


def test_operator_bindings_only_in_the_operator_tenant() -> None:
    acme, globex = _bindings_for("acme", "acme"), _bindings_for("globex", "acme")
    assert set(OPERATOR_BINDINGS) <= set(acme)
    # globex gets the one decoy of S66 and no other operator binding.
    assert set(globex) - set(TENANT_PLANE_BINDINGS) == {IGNORED_OPERATOR_BINDING[1:]}
    assert IGNORED_OPERATOR_BINDING[0] == "globex"


async def test_seed_refuses_outside_dev_and_test(settings: Settings) -> None:
    with pytest.raises(ValueError, match="dev or test"):
        await seed(object(), settings.model_copy(update={"env": "staging"}))  # type: ignore[arg-type]
