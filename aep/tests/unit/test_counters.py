import pytest

from aep.observability import counters

pytestmark = pytest.mark.unit


def test_counters_by_name_and_labels() -> None:
    counters.reset()
    counters.inc("aep_audit_platform_copy_failed_total")
    counters.inc("aep_audit_platform_copy_failed_total")
    counters.inc("tenant_cache", outcome="miss", tenant="acme")
    counters.inc("tenant_cache", tenant="acme", outcome="miss")  # label order does not matter
    assert counters.value("aep_audit_platform_copy_failed_total") == 2
    assert counters.value("tenant_cache", outcome="miss", tenant="acme") == 2
    assert counters.value("tenant_cache", outcome="hit", tenant="acme") == 0
    assert counters.value("tenant_cache") == 0  # no labels is a different series
    assert counters.value("never_counted") == 0
    counters.reset()
    assert counters.value("aep_audit_platform_copy_failed_total") == 0
