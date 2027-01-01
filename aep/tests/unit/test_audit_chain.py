"""The audit event and its hash chain without a database (WP-0.3; 02 §16.2, 03 §9.1)."""

import re
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from aep.common.hashing import canonical_json, sha256_hex
from aep.common.types import Actor
from aep.observability import audit, counters
from aep.observability.audit import (
    AUDIT_EVENT_TYPES,
    GENESIS_HASH,
    HASHED_COLUMNS,
    AuditEmitter,
    AuditEvent,
    ChainAnchor,
    compute_event_hash,
    normalise_details,
    truncate_to_millisecond,
    verify_rows,
)
from aep.storage.tables import audit_events
from tests.support.determinism import FixedClock, SequentialIds

pytestmark = pytest.mark.unit

CONTRACTS = Path(__file__).resolve().parents[3] / "docs" / "platform" / "02-contracts.md"
AT = datetime(2026, 12, 6, 9, 15, 30, 123000, tzinfo=UTC)


def _event(**overrides: Any) -> AuditEvent:
    fields: dict[str, Any] = {
        "tenant_id": "acme",
        "event_type": "tool.executed",
        "outcome": "success",
        "actor": [Actor(type="user", id="sub-1")],
    }
    return AuditEvent(**(fields | overrides))


def test_catalogue_is_the_contracts_table() -> None:
    text = CONTRACTS.read_text()
    section = text[text.index("### 16.2 Audit event catalogue") : text.index("## 17. Telemetry names")]
    documented: set[str] = set()
    for line in section.splitlines():
        if line.startswith("| `"):
            first_cell = line.split("|")[1]
            documented.update(re.findall(r"`([a-z_]+\.[a-z_]+)`", first_cell))
    assert documented == AUDIT_EVENT_TYPES


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"event_type": "tool.exploded"}, "audit event catalogue"),
        ({"tenant_id": "Acme"}, "not a tenant id"),
        ({"tenant_id": ""}, "not a tenant id"),
        ({"event_id": "req_01JE0000000000000000000000"}, "aud_<ULID>"),
        ({"occurred_at": datetime(2026, 12, 6, 9, 0)}, "timezone-aware"),  # noqa: DTZ001 - the point of the test
        ({"actor": []}, "at least 1"),
        ({"outcome": "maybe"}, "outcome"),
        ({"details": {"rate": float("nan")}}, "not finite"),
        ({"details": {"nested": [{"big": 1e20}]}}, "1e16 or larger"),
        ({"unknown_field": 1}, "Extra inputs"),
    ],
)
def test_event_validation(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        _event(**overrides)


def test_event_accepts_the_platform_tenant_and_small_floats() -> None:
    event = _event(
        tenant_id="_platform", details={"rate": 0.95, "tiny": 1e-05, "n": 3, "ok": True, "none": None}
    )
    assert event.tenant_id == "_platform"


def test_hashed_columns_are_the_table_but_the_hash() -> None:
    assert list(HASHED_COLUMNS) == [c.name for c in audit_events.columns if c.name != "event_hash"]


def _row(seq: int, prev_hash: str, **changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "event_id": f"aud_{seq:026d}",
        "tenant_id": "acme",
        "seq": seq,
        "occurred_at": AT,
        "event_type": "tool.executed",
        "outcome": "success",
        "actor": [{"type": "user", "id": "sub-1", "version": None}],
        "subject_id": None,
        "agent_id": None,
        "tool_id": "testing.echo",
        "capability_id": None,
        "target": {"type": "ticket", "id": "T-1"},
        "request_id": None,
        "workflow_id": None,
        "trace_id": None,
        "policy_decision_id": None,
        "approval_id": None,
        "details": {"n": seq},
        "prev_hash": prev_hash,
    } | changes
    row["event_hash"] = compute_event_hash(row)
    return row


def _chain(length: int) -> list[dict[str, Any]]:
    rows, previous = [], GENESIS_HASH
    for seq in range(1, length + 1):
        rows.append(_row(seq, previous))
        previous = rows[-1]["event_hash"]
    return rows


async def _iterate(rows: list[dict[str, Any]]) -> AsyncIterator[Mapping[str, Any]]:
    for row in rows:
        yield row


def test_hash_is_prev_hash_then_canonical_json() -> None:
    row = _row(1, GENESIS_HASH)
    payload = {name: row[name] for name in HASHED_COLUMNS}
    assert row["event_hash"] == sha256_hex(GENESIS_HASH.encode() + canonical_json(payload))
    assert re.fullmatch(r"[0-9a-f]{64}", row["event_hash"])
    # Timestamps are hashed at millisecond precision, as they are formatted everywhere (02 §1).
    assert canonical_json(payload).count(b'"2026-12-06T09:15:30.123Z"') == 1


async def test_an_intact_chain_verifies() -> None:
    result = await verify_rows(_iterate(_chain(4)))
    assert result.events == 4 and result.first_mismatch is None
    assert (await verify_rows(_iterate([]))).first_mismatch is None


async def test_altered_contents_are_found() -> None:
    rows = _chain(4)
    rows[2]["details"] = {"n": 99}  # the stored hash no longer matches
    assert (await verify_rows(_iterate(rows))).first_mismatch == 3


async def test_a_rehashed_alteration_is_found_at_the_next_row() -> None:
    rows = _chain(4)
    rows[1] = _row(2, rows[0]["event_hash"], details={"n": 99})  # consistent in itself
    assert (await verify_rows(_iterate(rows))).first_mismatch == 3


async def test_a_missing_row_is_found() -> None:
    rows = _chain(4)
    del rows[1]
    result = await verify_rows(_iterate(rows))
    assert result.first_mismatch == 3 and result.events == 2


async def test_a_chain_that_does_not_start_at_genesis_is_found() -> None:
    rows = [_row(1, "1" * 64)]
    assert (await verify_rows(_iterate(rows))).first_mismatch == 1


async def test_emit_platform_failure_is_logged_counted_and_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    counters.reset()

    def broken_session(_engines: object) -> object:
        raise ConnectionRefusedError("database down")

    monkeypatch.setattr(audit, "platform_session", broken_session)
    emitter = AuditEmitter(object(), clock=FixedClock(), id_factory=SequentialIds())  # type: ignore[arg-type]
    assert await emitter.emit_platform(_event()) is None
    assert counters.value("aep_audit_platform_copy_failed_total") == 1
    counters.reset()


def test_normalise_details_makes_what_jsonb_gives_back() -> None:
    assert normalise_details({"h": -0.0, "z": 0.0, "f": 1.5, "i": -3, "b": True, "n": None}) == {
        "h": 0.0,
        "z": 0.0,
        "f": 1.5,
        "i": -3,
        "b": True,
        "n": None,
    }
    assert str(normalise_details({"h": -0.0})["h"]) == "0.0"
    nul = normalise_details({"a\x00b": ["x\x00", {"k\x00": "\ud800"}]})
    assert nul == {"a\ufffdb": ["x\ufffd", {"k\ufffd": "\ufffd"}]}
    assert normalise_details(nul) == nul  # idempotent
    assert normalise_details({"astral": "\U0001f600"}) == {"astral": "\U0001f600"}


@pytest.mark.parametrize(
    "value", [float("inf"), float("-inf"), float("nan"), 1e16, -1e17, 1.7976931348623157e308]
)
def test_normalise_details_refuses_floats_jsonb_cannot_give_back(value: float) -> None:
    with pytest.raises(ValueError, match="1e16"):
        normalise_details({"x": [value]})


def test_normalise_details_refuses_keys_that_collide() -> None:
    with pytest.raises(ValueError, match="same once normalised"):
        normalise_details({"a\x00": 1, "a\ufffd": 2})


def test_the_event_carries_normalised_details() -> None:
    assert _event(details={"h": -0.0, "s": "a\x00"}).details == {"h": 0.0, "s": "a\ufffd"}


def test_time_is_kept_to_the_millisecond() -> None:
    assert truncate_to_millisecond(datetime(2026, 1, 2, 3, 4, 5, 123987, tzinfo=UTC)).microsecond == 123000


async def test_a_sub_millisecond_time_is_found() -> None:
    rows = _chain(3)
    rows[1]["occurred_at"] = AT.replace(microsecond=123500)  # the hash, at milliseconds, does not see it
    rows[1]["event_hash"] = compute_event_hash(rows[1])
    assert rows[1]["event_hash"] == _chain(3)[1]["event_hash"]
    assert (await verify_rows(_iterate(rows))).first_mismatch == 2


async def test_an_anchor_finds_what_the_chain_alone_cannot() -> None:
    rows = _chain(4)
    anchor = ChainAnchor(seq=4, event_hash=rows[3]["event_hash"])
    assert (await verify_rows(_iterate(rows), anchor=anchor)).first_mismatch is None
    # The newest row removed: the chain alone still verifies; the anchor does not.
    assert (await verify_rows(_iterate(rows[:3]))).first_mismatch is None
    assert (await verify_rows(_iterate(rows[:3]), anchor=anchor)).first_mismatch == 4
    # A consistent rewrite: every hash recomputed, so only the anchor sees it.
    rewritten, previous = [], GENESIS_HASH
    for seq in range(1, 5):
        rewritten.append(_row(seq, previous, details={"n": seq * 10}))
        previous = rewritten[-1]["event_hash"]
    assert (await verify_rows(_iterate(rewritten))).first_mismatch is None
    assert (await verify_rows(_iterate(rewritten), anchor=anchor)).first_mismatch == 4


def test_anchor_shape() -> None:
    with pytest.raises(ValidationError):
        ChainAnchor(seq=0, event_hash="0" * 64)
    with pytest.raises(ValidationError):
        ChainAnchor(seq=1, event_hash="ABC")
