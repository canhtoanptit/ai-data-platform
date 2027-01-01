"""The audit trail in the database (WP-0.3; 03 §9, §9.1, §12; 04 §11; S26)."""

import asyncio
import json
import math
from datetime import UTC, datetime
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pydantic import ValidationError
from sqlalchemy import delete, insert, select, text, update
from sqlalchemy.exc import DBAPIError
from typer.testing import CliRunner

from aep.cli import app as cli
from aep.common.errors import PlatformError
from aep.common.hashing import canonical_json
from aep.common.settings import Settings
from aep.common.types import Actor
from aep.observability.audit import (
    GENESIS_HASH,
    AuditEmitter,
    AuditEvent,
    ChainAnchor,
    compute_event_hash,
    normalise_details,
    verify_chain,
    verify_chain_report,
)
from aep.storage.engine import Engines
from aep.storage.session import control_session, platform_session, tenant_session
from aep.storage.tables import audit_events
from tests.support.db import INSUFFICIENT_PRIVILEGE, admin_conn, count, database_settings, sqlstate
from tests.support.determinism import FixedClock, SequentialIds

pytestmark = pytest.mark.integration


def _event(tenant_id: str = "acme", **details: int | str) -> AuditEvent:
    return AuditEvent(
        tenant_id=tenant_id,
        event_type="tool.executed",
        outcome="success",
        actor=[Actor(type="user", id="sub-user-1"), Actor(type="tool", id="testing.echo", version="1.0.0")],
        tool_id="testing.echo",
        target={"type": "ticket", "id": "T-1"},
        details=dict(details),
    )


def _emitter(engines: Engines) -> AuditEmitter:
    return AuditEmitter(engines, clock=FixedClock(), id_factory=SequentialIds())


async def _seqs(tenant_id: str) -> list[int]:
    async with admin_conn() as admin:
        cursor = await admin.execute(
            "select seq from audit.audit_events where tenant_id = %s order by seq", [tenant_id]
        )
        return [int(str(row[0])) for row in await cursor.fetchall()]


async def test_chain_is_gapless_under_concurrency(engines: Engines) -> None:
    emitter = _emitter(engines)

    async def writer(number: int) -> None:
        for step in range(5):
            # Each event in a transaction of its own, so the writers really interleave on the lock.
            async with tenant_session(engines, "acme") as conn:
                await emitter.emit(conn, _event(writer=number, step=step))

    await asyncio.gather(*(writer(number) for number in range(10)))
    assert await _seqs("acme") == list(range(1, 51))
    async with tenant_session(engines, "acme") as conn:
        report = await verify_chain_report(conn, "acme")
    assert report.events == 50 and report.first_mismatch is None


async def test_chains_are_per_tenant(engines: Engines) -> None:
    emitter = _emitter(engines)
    stored = []
    for tenant_id in ("acme", "globex", "acme"):
        async with tenant_session(engines, tenant_id) as conn:
            stored.append(await emitter.emit(conn, _event(tenant_id)))
    assert [(s.tenant_id, s.seq) for s in stored] == [("acme", 1), ("globex", 1), ("acme", 2)]
    assert stored[0].prev_hash == stored[1].prev_hash == GENESIS_HASH
    assert stored[2].prev_hash == stored[0].event_hash
    for tenant_id in ("acme", "globex"):
        async with tenant_session(engines, tenant_id) as conn:
            assert await verify_chain(conn, tenant_id) is None


async def test_update_and_delete_are_denied(engines: Engines) -> None:
    async with tenant_session(engines, "acme") as conn:
        await _emitter(engines).emit(conn, _event())
    sessions = {
        "aep_app": lambda: tenant_session(engines, "acme"),
        "aep_control": lambda: control_session(engines, "acme"),
    }
    for role, open_session in sessions.items():
        for statement in (update(audit_events).values(outcome="failure"), delete(audit_events)):
            with pytest.raises(DBAPIError) as refused:
                async with open_session() as conn:
                    await conn.execute(statement)
            assert sqlstate(refused.value) == INSUFFICIENT_PRIVILEGE, role
            assert "permission denied" in str(refused.value), role
    assert await _seqs("acme") == [1]


async def test_tampering_is_detected(engines: Engines, monkeypatch: pytest.MonkeyPatch) -> None:
    emitter = _emitter(engines)
    for step in range(5):
        async with tenant_session(engines, "acme") as conn:
            await emitter.emit(conn, _event(step=step))
    # No application role can change a row, and under forced row security neither can the owner: only a
    # superuser can, which is what this stands for.
    async with admin_conn() as admin:
        await admin.execute(
            "update audit.audit_events set details = '{\"step\": 99}' where tenant_id = 'acme' and seq = 3"
        )
    async with tenant_session(engines, "acme") as conn:
        assert await verify_chain(conn, "acme") == 3

    # `aep audit verify` says so and exits non-zero (S26).
    settings = database_settings()
    monkeypatch.setenv("AEP_DB_RUNTIME_URL", settings.db_runtime_url)
    result = await asyncio.to_thread(CliRunner().invoke, cli, ["audit", "verify", "--tenant", "acme"])
    assert result.exit_code == 1
    assert "chain broken at seq 3" in result.output


async def test_removed_row_is_detected(engines: Engines) -> None:
    emitter = _emitter(engines)
    for step in range(4):
        async with tenant_session(engines, "acme") as conn:
            await emitter.emit(conn, _event(step=step))
    async with admin_conn() as admin:
        await admin.execute("delete from audit.audit_events where tenant_id = 'acme' and seq = 2")
    async with tenant_session(engines, "acme") as conn:
        assert await verify_chain(conn, "acme") == 3  # the row after the gap


async def test_unknown_event_type_rejected(engines: Engines) -> None:
    with pytest.raises(ValidationError, match="audit event catalogue"):
        AuditEvent(
            tenant_id="acme",
            event_type="tool.exploded",
            outcome="success",
            actor=[Actor(type="user", id="u")],
        )
    async with admin_conn() as admin:
        assert await count(admin, "select count(*) from audit.audit_events") == 0


async def test_rollback_removes_event(engines: Engines) -> None:
    class ChangeFailed(Exception):
        pass

    emitter = _emitter(engines)
    with pytest.raises(ChangeFailed):
        async with tenant_session(engines, "acme") as conn:
            await emitter.emit(conn, _event())
            raise ChangeFailed
    assert await _seqs("acme") == []
    # and the next event still starts the chain: a rolled-back event leaves no gap
    async with tenant_session(engines, "acme") as conn:
        stored = await emitter.emit(conn, _event())
    assert stored.seq == 1 and stored.prev_hash == GENESIS_HASH


async def test_event_is_written_only_in_its_tenants_session(engines: Engines) -> None:
    with pytest.raises(PlatformError):
        async with tenant_session(engines, "acme") as conn:
            await _emitter(engines).emit(conn, _event("globex"))
    with pytest.raises(PlatformError):
        async with engines.runtime.begin() as conn:  # no tenant at all
            await _emitter(engines).emit(conn, _event())
    assert await _seqs("acme") == [] and await _seqs("globex") == []


async def test_stored_event_reads_back_as_written(engines: Engines) -> None:
    async with tenant_session(engines, "acme") as conn:
        stored = await _emitter(engines).emit(conn, _event(count=3, code="ok"))
    async with tenant_session(engines, "acme") as conn:
        row = (await conn.execute(select(audit_events))).mappings().one()
    assert dict(row) == stored.model_dump(mode="python") | {"actor": [a.model_dump() for a in stored.actor]}


# --- the database keeps the chain's tail (03 §9) ---------------------------------------------------------

INTEGRITY_CONSTRAINT_VIOLATION = "23000"


async def test_forged_sequence_is_rejected(engines: Engines) -> None:
    emitter = _emitter(engines)
    sessions = {
        "acme": lambda: tenant_session(engines, "acme"),  # aep_app, with the tenant set
        "_platform/control": lambda: control_session(engines, "_platform"),
        "_platform/runtime": lambda: platform_session(engines),
    }
    for name, open_session in sessions.items():
        tenant_id = "acme" if name == "acme" else "_platform"
        async with open_session() as conn:
            last = await emitter.emit(conn, _event(tenant_id))
        forgeries = {
            "a seq beyond the end": {"seq": 50, "prev_hash": last.event_hash},
            "a wrong prev_hash": {"seq": last.seq + 1, "prev_hash": "1" * 64},
            "a replayed seq": {"seq": last.seq, "prev_hash": last.prev_hash},
        }
        for forgery, values in forgeries.items():
            row = (
                last.model_dump(mode="python")
                | {"event_id": f"aud_{'F' * 26}", "event_hash": "2" * 64}
                | values
            )
            row["actor"] = [a.model_dump() for a in last.actor]
            with pytest.raises(DBAPIError) as refused:
                async with open_session() as conn:
                    await conn.execute(insert(audit_events).values(row))
            assert sqlstate(refused.value) == INTEGRITY_CONSTRAINT_VIOLATION, (name, forgery)
            # Fixed text: nothing of the row is repeated in the message.
            assert "audit event does not extend its chain" in str(refused.value), (name, forgery)
    assert await _seqs("acme") == [1] and await _seqs("_platform") == [1, 2]
    async with platform_session(engines) as conn:
        assert await verify_chain(conn, "_platform") is None


async def test_truncation_is_detected_with_an_anchor(
    engines: Engines, monkeypatch: pytest.MonkeyPatch
) -> None:
    emitter = _emitter(engines)
    for step in range(4):
        async with tenant_session(engines, "acme") as conn:
            newest = await emitter.emit(conn, _event(step=step))
    anchor = ChainAnchor(seq=newest.seq, event_hash=newest.event_hash)
    async with admin_conn() as admin:  # someone who bypasses the grants removes the newest row
        await admin.execute("delete from audit.audit_events where tenant_id = 'acme' and seq = 4")
    async with tenant_session(engines, "acme") as conn:
        # The documented limit (03 §9.1): the chain alone cannot see that its end is gone.
        assert await verify_chain(conn, "acme") is None
        assert await verify_chain(conn, "acme", anchor=anchor) == 4
    monkeypatch.setenv("AEP_DB_RUNTIME_URL", database_settings().db_runtime_url)
    command = ["audit", "verify", "--tenant", "acme", "--anchor-seq", "4", "--anchor-hash", anchor.event_hash]
    result = await asyncio.to_thread(CliRunner().invoke, cli, command)
    assert result.exit_code == 1 and "chain broken at seq 4" in result.output
    plain = await asyncio.to_thread(CliRunner().invoke, cli, ["audit", "verify", "--tenant", "acme"])
    assert plain.exit_code == 0 and "chain ok: 3 events" in plain.output


async def test_rewrite_is_detected_with_an_anchor(engines: Engines) -> None:
    emitter = _emitter(engines)
    for step in range(3):
        async with tenant_session(engines, "acme") as conn:
            newest = await emitter.emit(conn, _event(step=step))
    anchor = ChainAnchor(seq=newest.seq, event_hash=newest.event_hash)
    async with tenant_session(engines, "acme") as conn:
        rows = [
            dict(r)
            for r in (await conn.execute(select(audit_events).order_by(audit_events.c.seq))).mappings()
        ]
    # A consistent rewrite: every row changed and every hash recomputed, as only a superuser could store it.
    previous = GENESIS_HASH
    async with admin_conn() as admin:
        for row in rows:
            row["details"] = {"step": 100 + int(row["seq"])}
            row["prev_hash"] = previous
            row["event_hash"] = previous = compute_event_hash(row)
            await admin.execute(
                "update audit.audit_events set details = %s, prev_hash = %s, event_hash = %s"
                " where tenant_id = 'acme' and seq = %s",
                [json.dumps(row["details"]), row["prev_hash"], row["event_hash"], row["seq"]],
            )
    async with tenant_session(engines, "acme") as conn:
        assert await verify_chain(conn, "acme") is None  # consistent in itself
        assert await verify_chain(conn, "acme", anchor=anchor) == 3


async def test_sub_millisecond_change_is_detected(engines: Engines) -> None:
    emitter = _emitter(engines)
    async with tenant_session(engines, "acme") as conn:
        first = await emitter.emit(
            conn,
            _event().model_copy(update={"occurred_at": datetime(2026, 12, 6, 9, 15, 30, 123987, tzinfo=UTC)}),
        )
        await emitter.emit(conn, _event())
    assert first.occurred_at.microsecond == 123000  # stored as hashed: whole milliseconds
    async with admin_conn() as admin:
        await admin.execute(
            "update audit.audit_events set occurred_at = occurred_at + interval '0.5 milliseconds'"
            " where tenant_id = 'acme' and seq = 1"
        )
    async with tenant_session(engines, "acme") as conn:
        assert await verify_chain(conn, "acme") == 1


# --- what is hashed is what jsonb gives back (03 §9.1) ---------------------------------------------------


async def _read_details(engines: Engines, event_id: str) -> Any:
    async with tenant_session(engines, "acme") as conn:
        query = select(audit_events.c.details).where(audit_events.c.event_id == event_id)
        return (await conn.execute(query)).scalar_one()


async def test_negative_zero_does_not_break_the_chain(engines: Engines) -> None:
    emitter = _emitter(engines)
    raw = _event().model_copy(update={"details": {"h": -0.0, "nested": [-0.0, {"z": -0.0}]}})
    async with tenant_session(engines, "acme") as conn:
        through_validation = await emitter.emit(conn, _event(h=0))
        stored = await emitter.emit(conn, raw)  # past the model's validator: the emitter normalises too
    assert await _read_details(engines, stored.event_id) == {"h": 0.0, "nested": [0.0, {"z": 0.0}]}
    assert through_validation.seq == 1
    async with tenant_session(engines, "acme") as conn:
        assert await verify_chain(conn, "acme") is None


async def test_nul_character_does_not_abort_the_transaction(engines: Engines) -> None:
    emitter = _emitter(engines)
    event = _event(note="a\x00b").model_copy(update={"tool_id": "testing.\x00echo"})
    raw = event.model_copy(update={"details": {"s": "a\x00b", "k\x00": ["\x00"]}})
    async with tenant_session(engines, "acme") as conn:
        stored = await emitter.emit(conn, raw)
        # The caller's transaction is still usable: the state change it records commits with it.
        await conn.execute(
            text(
                "insert into runtime.subjects (tenant_id, subject_id, subject_type)"
                " values ('acme', 's', 'user')"
            )
        )
    assert await _read_details(engines, stored.event_id) == {"s": "a\ufffdb", "k\ufffd": ["\ufffd"]}
    assert stored.tool_id == "testing.\ufffdecho"
    async with tenant_session(engines, "acme") as conn:
        assert await verify_chain(conn, "acme") is None
    async with admin_conn() as admin:
        assert await count(admin, "select count(*) from runtime.subjects where subject_id = 's'") == 1


_TEXT = st.text(alphabet=st.characters(exclude_categories=("Cs",)), max_size=12)  # NUL and astral included
_JSON = st.recursive(
    # Floats over the full range (most of which are refused), and finite ones below 1e16, which must survive.
    st.none()
    | st.booleans()
    | st.integers()
    | st.floats()
    | st.floats(min_value=-9.99e15, max_value=9.99e15)
    | _TEXT,
    lambda children: st.lists(children, max_size=4) | st.dictionaries(_TEXT, children, max_size=4),
    max_leaves=16,
)


def _refused(value: Any) -> bool:
    """Whether `normalise_details` may refuse it: a float jsonb cannot give back, or keys that collide."""
    if isinstance(value, float):
        return not math.isfinite(value) or abs(value) >= 1e16
    if isinstance(value, list):
        return any(_refused(item) for item in value)
    if isinstance(value, dict):
        keys = [key.replace("\x00", "\ufffd") for key in value]
        return len(set(keys)) < len(keys) or any(_refused(item) for item in value.values())
    return False


async def _round_trip(settings_: Settings, details: dict[str, Any]) -> tuple[Any, int | None]:
    engines = Engines(settings_)
    try:
        event = _event().model_copy(update={"details": details})
        async with tenant_session(engines, "acme") as conn:
            stored = await AuditEmitter(engines).emit(conn, event)
        read_back = await _read_details(engines, stored.event_id)
        async with tenant_session(engines, "acme") as conn:
            return read_back, await verify_chain(conn, "acme")
    finally:
        await engines.dispose()


def test_details_survive_the_jsonb_round_trip(clean_db: Settings) -> None:
    """For any JSON value, normalised details read back from audit.audit_events hash the same (03 §9.1)."""

    @settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(details=st.dictionaries(_TEXT, _JSON, max_size=5))
    def check(details: dict[str, Any]) -> None:
        try:
            normalised = normalise_details(details)
        except ValueError:
            assert _refused(details), details
            return
        read_back, mismatch = asyncio.run(_round_trip(clean_db, details))
        assert canonical_json(read_back) == canonical_json(normalised)
        assert mismatch is None

    check()
