"""Canonical JSON and hashing — one implementation for payload hashes, contract hashes,
idempotency keys and the audit chain (02 §3.10)."""

import hashlib
import json
from collections.abc import Set as AbstractSet
from datetime import datetime
from decimal import Decimal

from aep.common.clock import format_timestamp


def _encode(value: object) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
        default=_default,
    )


def _default(value: object) -> object:
    # Only types json cannot encode reach here, so the four rules of 02 §3.10 live in one place.
    if isinstance(value, Decimal):
        return str(value)  # never a float: 12.50 and 12.5 must not hash alike by accident of rounding
    if isinstance(value, datetime):
        return format_timestamp(value)
    if isinstance(value, AbstractSet):
        # Sorted by encoding, so a set of mixed types still has one order in every process.
        return sorted(value, key=_encode)
    raise TypeError(f"{type(value).__name__} is not canonically encodable")


def canonical_json(value: object) -> bytes:
    """Deterministic UTF-8 encoding: keys sorted, no insignificant whitespace, non-ASCII kept.

    Annotated `object` rather than `JsonValue`: the contract also asks that Decimals, datetimes and sets be
    encoded here, and a caller passing one should not need a cast. `NaN` and infinities raise `ValueError`.
    """
    return _encode(value).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
