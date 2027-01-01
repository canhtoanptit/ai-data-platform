import re

import pytest

from aep.common.ids import IdPrefix, is_id, new_id
from tests.support.determinism import SequentialIds

pytestmark = pytest.mark.unit


def test_format_and_prefix() -> None:
    for prefix in IdPrefix:
        value = new_id(prefix.value)
        assert re.fullmatch(rf"{prefix.value}_[0-9A-HJKMNP-TV-Z]{{26}}", value)
        assert is_id(value, prefix.value)
    request_id = new_id("req")
    assert not is_id(request_id, "conv")
    assert not is_id(request_id.lower(), "req")
    assert not is_id(request_id + "0", "req")
    assert not is_id("req_", "req")


def test_unknown_prefix_rejected() -> None:
    with pytest.raises(ValueError):
        new_id("nope")
    with pytest.raises(ValueError):
        is_id("nope_01JE7T2K9Q4M8XW3V5C6B7N8P9", "nope")


def test_ids_sort_by_creation_time() -> None:
    # python-ulid is monotonic within one process, even inside one millisecond, so no sleep is needed.
    ids = [new_id("evt") for _ in range(500)]
    assert ids == sorted(ids)
    assert len(set(ids)) == len(ids)


def test_sequential_ids_are_valid_and_predictable() -> None:
    ids = SequentialIds()
    first, second = ids("req"), ids("req")
    assert first == "req_00000000000000000000000001"
    assert second == "req_00000000000000000000000002"
    assert is_id(first, "req")
