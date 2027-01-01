"""`call_key` and `CallLedger` (WP-4.4, 05 §8 "Repeated calls"): a call is named by its capability and its
exact canonical arguments, and the ledger answers what the `tools` node asks before it invokes anything."""

import math

import pytest

from aep.agents.calls import CallLedger, call_key

pytestmark = pytest.mark.unit


def test_key_ignores_argument_order_and_whitespace() -> None:
    a = call_key("sales.revenue.read", {"period": "2026-Q3", "region": "north"})
    b = call_key("sales.revenue.read", {"region": "north", "period": "2026-Q3"})
    assert a == b
    # Nested objects too: canonical JSON sorts every level.
    assert call_key("x.y", {"f": {"b": 1, "a": [1, 2]}}) == call_key("x.y", {"f": {"a": [1, 2], "b": 1}})
    assert len(a) == 64


def test_key_differs_by_capability_and_by_value() -> None:
    base = call_key("sales.revenue.read", {"period": "2026-Q3"})
    assert call_key("weather.current.read", {"period": "2026-Q3"}) != base
    # No normalising: another value, another case, a space, a list order — each is another call.
    for other in ({"period": "2026-Q2"}, {"period": "2026-q3"}, {"period": "2026-Q3 "}, {}):
        assert call_key("sales.revenue.read", other) != base
    assert call_key("x.y", {"a": [1, 2]}) != call_key("x.y", {"a": [2, 1]})
    assert call_key("x.y", {"a": 1}) != call_key("x.y", {"a": "1"})
    with pytest.raises(ValueError):
        call_key("x.y", {"a": math.nan})


def test_ledger_reports_duplicates_and_failures() -> None:
    ledger = CallLedger()
    ok = call_key("weather.current.read", {"location": "hanoi"})
    bad = call_key("sales.revenue.read", {"period": "1999-Q9"})
    ledger.record("ctx_1", call_key("semantic.describe", {}), "semantic.describe", "succeeded", context=True)
    ledger.record("call_1", ok, "weather.current.read", "succeeded")
    ledger.record("call_2", bad, "sales.revenue.read", "failed")
    assert ledger.duplicate_of(ok) == "call_1"
    assert ledger.duplicate_of(bad) is None
    assert ledger.duplicate_of(call_key("semantic.describe", {})) == "ctx_1"
    assert ledger.failures(bad) == 1 and ledger.failures(ok) == 0
    assert ledger.duplicates_seen == 0
    ledger.record("call_3", ok, "weather.current.read", "duplicate")
    ledger.record("call_4", bad, "sales.revenue.read", "failed")
    assert ledger.duplicates_seen == 1
    assert ledger.failures(bad) == 2
    assert ledger.duplicate_of(ok) == "call_1"  # the earlier id, never the duplicate's
    # Only a successful call the model asked for may be cited.
    assert ledger.citable("call_1")
    assert not ledger.citable("call_2")
    assert not ledger.citable("call_3")
    assert not ledger.citable("ctx_1")
    assert not ledger.citable("call_99")
    # A same-turn copy of a call that then failed: neither a failure of its own nor a duplicate (05 §8).
    ledger.record("call_5", bad, "sales.revenue.read", "copy")
    assert (ledger.failures(bad), ledger.duplicates_seen) == (2, 1)
    assert not ledger.citable("call_5")
