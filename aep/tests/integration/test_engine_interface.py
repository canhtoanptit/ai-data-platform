"""The policy engine's own interface is closed (04 §4.5), on the engine this suite uses (`AEP_OPA_URL`): run
with `--authorization=basic` and the bundle's `system.authz`, it answers a decision, the bundle's description,
health and metrics, and `401` to every write, deletion, list, other read and ad-hoc query. An engine that
cannot be reached fails this test (plan rule 21)."""

import pytest

from aep.common.settings import Settings
from tests.support.engine_interface import REFUSED, SERVED, answers

pytestmark = pytest.mark.integration


def test_the_engine_refuses_writes(settings: Settings) -> None:
    refused, served = answers(settings.opa_url)
    assert refused == {str(call): 401 for call in REFUSED}
    assert served == {str(call): 200 for call in SERVED}
