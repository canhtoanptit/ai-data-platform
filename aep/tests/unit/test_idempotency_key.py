"""The derived idempotency key (02 §11.5, WP-3.2)."""

import re
from typing import Any

import pytest

from aep.tools.idempotency import derive_idempotency_key

pytestmark = pytest.mark.unit

BASE: dict[str, Any] = {
    "tenant_id": "acme",
    "scope_id": "wf_01JAAAAAAAAAAAAAAAAAAAAAAA",
    "task_id": "t1",
    "capability_id": "testing.write.run",
    "capability_version": "1.0.0",
    "arguments": {"text": "hello", "n": 1, "nested": {"a": [1, 2]}},
}


def test_stable_for_same_inputs() -> None:
    assert derive_idempotency_key(**BASE) == derive_idempotency_key(**dict(BASE))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("tenant_id", "globex"),
        ("scope_id", "req_01JBBBBBBBBBBBBBBBBBBBBBBB"),
        ("task_id", "t2"),
        ("capability_id", "testing.echo.run"),
        ("capability_version", "1.0.1"),
        ("arguments", {"text": "hello", "n": 2, "nested": {"a": [1, 2]}}),
        ("arguments", {"text": "hello", "n": 1, "nested": {"a": [2, 1]}}),
        ("arguments", {"text": "hello", "n": 1, "nested": {"a": [1, 2]}, "extra": None}),
    ],
)
def test_changes_with_any_argument(field: str, value: Any) -> None:
    assert derive_idempotency_key(**{**BASE, field: value}) != derive_idempotency_key(**BASE)


def test_key_order_irrelevant() -> None:
    reordered = {"nested": {"a": [1, 2]}, "n": 1, "text": "hello"}
    assert derive_idempotency_key(**{**BASE, "arguments": reordered}) == derive_idempotency_key(**BASE)


def test_format() -> None:
    assert re.fullmatch(r"idem_[0-9a-f]{32}", derive_idempotency_key(**BASE))


def test_fields_cannot_be_shifted_into_each_other() -> None:
    # The parts are a JSON array, not a joined string: "a" + "bc" and "ab" + "c" are different keys.
    one = derive_idempotency_key(**{**BASE, "scope_id": "a", "task_id": "bc"})
    two = derive_idempotency_key(**{**BASE, "scope_id": "ab", "task_id": "c"})
    assert one != two
