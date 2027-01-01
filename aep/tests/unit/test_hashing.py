from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from aep.common.hashing import canonical_json, sha256_hex

pytestmark = pytest.mark.unit

_json = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(),
    lambda children: st.lists(children, max_size=4) | st.dictionaries(st.text(), children, max_size=4),
    max_leaves=12,
)


def test_key_order_does_not_matter() -> None:
    assert canonical_json({"b": 1, "a": {"y": 2, "x": 3}}) == canonical_json({"a": {"x": 3, "y": 2}, "b": 1})
    assert canonical_json({"b": 1, "a": 2}) == b'{"a":2,"b":1}'


@given(st.dictionaries(st.text(), _json, max_size=6))
def test_key_order_does_not_matter_for_any_object(value: dict[str, object]) -> None:
    reversed_value = dict(reversed(list(value.items())))
    assert canonical_json(value) == canonical_json(reversed_value)


def test_unicode_preserved() -> None:
    assert canonical_json({"name": "Zoë Müller ✓"}) == '{"name":"Zoë Müller ✓"}'.encode()


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_nan_rejected(bad: float) -> None:
    with pytest.raises(ValueError):
        canonical_json({"x": bad})


def test_known_answer() -> None:
    payload = {"tenant": "acme", "amount": Decimal("12.50"), "items": ["b", "a"], "note": "café"}
    assert (
        canonical_json(payload)
        == b'{"amount":"12.50","items":["b","a"],"note":"caf\xc3\xa9","tenant":"acme"}'
    )
    assert (
        sha256_hex(canonical_json(payload))
        == "863160ca4efde38dcfba90bf00c5876426b1fd0dd131cc887f10d61b3d7a64ed"
    )
    assert sha256_hex(b"") == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def test_contract_types_are_encoded_as_the_contract_says() -> None:
    stamp = datetime(2026, 12, 6, 9, 15, 30, 123456, tzinfo=timezone(timedelta(hours=7)))
    assert canonical_json({"at": stamp}) == b'{"at":"2026-12-06T02:15:30.123Z"}'
    assert canonical_json({"s": {"b", "a"}}) == b'{"s":["a","b"]}'
    assert canonical_json({"s": {2, 10, 1}}) == b'{"s":[1,10,2]}'  # ordered by encoding, not by value
    assert canonical_json(Decimal("1E+2")) == b'"1E+2"'


def test_naive_datetime_and_unknown_types_rejected() -> None:
    with pytest.raises(ValueError):
        canonical_json(datetime(2026, 12, 6))  # noqa: DTZ001  (the point of the test)
    with pytest.raises(TypeError):
        canonical_json(object())
    assert canonical_json(datetime(2026, 12, 6, tzinfo=UTC)) == b'"2026-12-06T00:00:00.000Z"'


def test_unsupported_type_rejected() -> None:
    with pytest.raises(TypeError):
        canonical_json({"x": object()})
    with pytest.raises(TypeError):
        canonical_json(b"bytes are not JSON")
