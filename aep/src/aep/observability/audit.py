"""The audit trail: append-only, hash-chained, per tenant (03 §9, 04 §11).

`AuditEmitter.emit(conn, event)` writes inside the caller's transaction, so an event commits or rolls back
with the change it describes. Per tenant, a transaction-scoped advisory lock serialises writers, which keeps
`seq` gapless and the chain linear (03 §9.1):

    event_hash = sha256( prev_hash || canonical_json(event without event_hash) )   -- hex, lowercase

No application role can update an audit row and only the purge role can delete one (03 §12); a trigger
accepts a row only as the next link of its tenant's chain (03 §9). An altered row, or one removed from the
middle, is found by `verify_chain`; the newest rows removed, or a wholesale rewrite, only against an anchor
kept outside the database (03 §9.1 "What the chain proves and what it does not").
"""

import math
import re
from collections.abc import AsyncIterable, Callable, Mapping
from datetime import datetime
from typing import Any, Literal

import structlog
from pydantic import Field, JsonValue, field_validator
from sqlalchemy import insert, select, text
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.clock import Clock, SystemClock
from aep.common.errors import PlatformError
from aep.common.hashing import canonical_json, sha256_hex
from aep.common.ids import is_id, new_id
from aep.common.types import Actor, ContractModel
from aep.observability import counters
from aep.storage.engine import Engines
from aep.storage.session import PLATFORM_TENANT, is_tenant_id, platform_session
from aep.storage.tables import audit_events

_log = structlog.get_logger(__name__)

GENESIS_HASH = "0" * 64  # the prev_hash of seq 1

# 02 §16.2, exactly. Adding a type means adding it there and here; a unit test compares the two.
AUDIT_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "request.received",
        "request.completed",
        "routing.decided",
        "policy.evaluated",
        "plan.validated",
        "workflow.started",
        "workflow.completed",
        "workflow.cancelled",
        "tool.executed",
        "approval.requested",
        "approval.decided",
        "approval.expired",
        "confirmation.requested",
        "confirmation.decided",
        "approval.escalated",
        "tool.outcome_unknown",
        "tool.outcome_resolved",
        "proposal.offered",
        "proposal.used",
        "notification.failed",
        "knowledge.searched",
        "knowledge.answered",
        "knowledge.ingested",
        "knowledge.acl_changed",
        "knowledge.synced",
        "knowledge.calibrated",
        "conversation.deleted",
        "preferences.changed",
        "request.feedback",
        "understanding.review_read",
        "understanding.review_labelled",
        "quality.review_read",
        "quality.review_labelled",
        "evaluation.baseline_approved",
        "quality.exported",
        "request.record_read",
        "requests.searched",
        "audit.exported",
        "evaluator.validated",
        "model.profile_pinned",
        "registry.release_submitted",
        "registry.transition",
        "evaluation.started",
        "guards.containment_started",
        "tenant.pack_changed",
        "tenant.role_bindings_changed",
        "tenant.settings_changed",
        "tenant.capability_switched",
        "admin.change_requested",
        "admin.change_decided",
        "subject.locked",
        "subject.unlocked",
        "service_client.changed",
        "tenant.provisioned",
        "tenant.status_changed",
        "tenant.exported",
        "tenant.purged",
        "access.report_read",
        "access.explained",
        "access.review_attested",
        "access.binding_became_sensitive",
        "operator.access",
        "isolation.check_failed",
        "killswitch.activated",
        "auth.denied",
        "guard.flagged",
        "guard.findings_read",
        "guard.verdict_recorded",
        "knowledge.screening_decided",
        "taint.contained",
    }
)

# Every column of audit.audit_events but event_hash, in the order of 03 §9: what the hash covers. Fixed here
# rather than read from the table, so that adding a column cannot silently change the hash of old rows.
HASHED_COLUMNS: tuple[str, ...] = (
    "event_id",
    "tenant_id",
    "seq",
    "occurred_at",
    "event_type",
    "outcome",
    "actor",
    "subject_id",
    "agent_id",
    "tool_id",
    "capability_id",
    "target",
    "request_id",
    "workflow_id",
    "trace_id",
    "policy_decision_id",
    "approval_id",
    "details",
    "prev_hash",
)

Outcome = Literal["success", "failure", "denied"]


# PostgreSQL's text and jsonb cannot hold NUL, and a lone surrogate is not UTF-8: either would make the insert
# fail inside the caller's transaction. Each becomes U+FFFD, visibly.
_SURROGATE = re.compile("[\ud800-\udfff]")
_REPLACEMENT = "\ufffd"


def _normalise_text(value: str) -> str:
    return _SURROGATE.sub(_REPLACEMENT, value.replace("\x00", _REPLACEMENT))


def _normalise(value: JsonValue) -> JsonValue:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return _normalise_text(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        # jsonb keeps numbers as decimals: it has no -0.0, and it writes 1e20 back as 100000000000000000000,
        # which reads as an int. Finite floats below 1e16 come back as the same float.
        if not math.isfinite(value) or abs(value) >= 1e16:
            raise ValueError("audit details may not hold a float that is not finite or is 1e16 or larger")
        return 0.0 if value == 0 else value
    if isinstance(value, list):
        return [_normalise(item) for item in value]
    if isinstance(value, dict):
        normalised: dict[str, JsonValue] = {}
        for key, item in value.items():
            new_key = _normalise_text(key)
            if new_key in normalised:
                raise ValueError("two keys of the audit details are the same once normalised")
            normalised[new_key] = _normalise(item)
        return normalised
    raise TypeError(f"{type(value).__name__} is not a JSON value")


def normalise_details(details: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """`details` as jsonb will give it back, so that what is hashed is what is stored (03 §9.1).

    In strings and in object keys, NUL (and a lone surrogate) becomes U+FFFD; `-0.0` becomes `0.0`. A float
    that is not finite, or whose magnitude is 1e16 or more, is refused with `ValueError`. Pure and idempotent.
    """
    normalised = _normalise(dict(details))
    assert isinstance(normalised, dict)
    return normalised


def truncate_to_millisecond(value: datetime) -> datetime:
    """The hash covers milliseconds (02 §1); storing no more than that makes stored equal hashed."""
    return value.replace(microsecond=value.microsecond - value.microsecond % 1000)


class AuditEvent(ContractModel):
    """One audit record before it is chained: the columns of `audit.audit_events` but `seq`, `prev_hash` and
    `event_hash`. The emitter fills `event_id` and `occurred_at` when they are not given."""

    event_id: str | None = None
    tenant_id: str
    occurred_at: datetime | None = None
    event_type: str
    outcome: Outcome
    actor: list[Actor] = Field(min_length=1)  # the actor chain, 02 §3.6
    subject_id: str | None = None
    agent_id: str | None = None
    tool_id: str | None = None
    capability_id: str | None = None
    target: dict[str, str] = Field(default_factory=dict)  # {type, id}
    request_id: str | None = None
    workflow_id: str | None = None
    trace_id: str | None = None
    policy_decision_id: str | None = None
    approval_id: str | None = None
    details: dict[str, JsonValue] = Field(default_factory=dict)  # identifiers, hashes, counts, codes only

    @field_validator("event_type")
    @classmethod
    def _known_type(cls, value: str) -> str:
        if value not in AUDIT_EVENT_TYPES:
            raise ValueError(f"{value!r} is not in the audit event catalogue (02 §16.2)")
        return value

    @field_validator("tenant_id")
    @classmethod
    def _tenant(cls, value: str) -> str:
        if value != PLATFORM_TENANT and not is_tenant_id(value):
            raise ValueError(f"{value!r} is not a tenant id")
        return value

    @field_validator("event_id")
    @classmethod
    def _event_id(cls, value: str | None) -> str | None:
        if value is not None and not is_id(value, "aud"):
            raise ValueError("event_id must be an aud_<ULID> id")
        return value

    @field_validator("occurred_at")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("occurred_at must be timezone-aware")
        return value

    @field_validator("details")
    @classmethod
    def _round_trips(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        return normalise_details(value)


class StoredAuditEvent(ContractModel):
    """A chained audit row, as stored."""

    event_id: str
    tenant_id: str
    seq: int
    occurred_at: datetime
    event_type: str
    outcome: Outcome
    actor: list[Actor]
    subject_id: str | None
    agent_id: str | None
    tool_id: str | None
    capability_id: str | None
    target: dict[str, str]
    request_id: str | None
    workflow_id: str | None
    trace_id: str | None
    policy_decision_id: str | None
    approval_id: str | None
    details: dict[str, JsonValue]
    prev_hash: str
    event_hash: str


class ChainAnchor(ContractModel):
    """The last row of an export, kept outside the database: (seq, event_hash) of one tenant's chain."""

    seq: int = Field(ge=1)
    event_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class ChainVerification(ContractModel):
    events: int  # rows read, up to and including the first mismatch
    first_mismatch: int | None  # its seq; None when the whole chain verifies


def compute_event_hash(row: Mapping[str, Any]) -> str:
    """The hash of a row from its stored values (03 §9.1).

    `occurred_at` is hashed at the millisecond precision of the platform's timestamp format (02 §1), which is
    the same before and after storage.
    """
    payload = {name: row[name] for name in HASHED_COLUMNS}
    return sha256_hex(str(row["prev_hash"]).encode("ascii") + canonical_json(payload))


def _sub_millisecond(value: object) -> bool:
    return isinstance(value, datetime) and value.microsecond % 1000 != 0


async def verify_rows(
    rows: AsyncIterable[Mapping[str, Any]], *, anchor: ChainAnchor | None = None
) -> ChainVerification:
    """Walk one tenant's rows in `seq` order; stop at the first row whose place or hash is wrong.

    A row is wrong if its `seq` is not the next number (a row before it is missing), if its `prev_hash` is not
    the previous row's hash, if its own hash does not match its contents, or if its `occurred_at` has a part
    below the millisecond, which the emitter never writes and the hash does not cover. With an `anchor`, the
    chain must also hold a row with the anchor's `seq` and hash; otherwise the anchor's `seq` is the mismatch.
    """
    expected_seq, previous, count, anchored = 1, GENESIS_HASH, 0, anchor is None
    async for row in rows:
        count += 1
        if (
            row["seq"] != expected_seq
            or row["prev_hash"] != previous
            or _sub_millisecond(row["occurred_at"])
            or compute_event_hash(row) != row["event_hash"]
        ):
            return ChainVerification(events=count, first_mismatch=int(row["seq"]))
        if anchor is not None and row["seq"] == anchor.seq:
            if row["event_hash"] != anchor.event_hash:
                return ChainVerification(events=count, first_mismatch=anchor.seq)
            anchored = True
        expected_seq, previous = expected_seq + 1, str(row["event_hash"])
    if not anchored:
        # The chain ends before the anchor: its newest rows are gone, or it was rebuilt shorter.
        assert anchor is not None
        return ChainVerification(events=count, first_mismatch=anchor.seq)
    return ChainVerification(events=count, first_mismatch=None)


async def _stream(conn: AsyncConnection, tenant_id: str) -> AsyncIterable[Mapping[str, Any]]:
    # A server-side cursor: a long trail is read row by row, not loaded whole.
    query = select(audit_events).where(audit_events.c.tenant_id == tenant_id).order_by(audit_events.c.seq)
    result = await conn.stream(query)
    async for row in result.mappings():
        yield dict(row)


async def verify_chain_report(
    conn: AsyncConnection, tenant_id: str, *, anchor: ChainAnchor | None = None
) -> ChainVerification:
    return await verify_rows(_stream(conn, tenant_id), anchor=anchor)


async def verify_chain(
    conn: AsyncConnection, tenant_id: str, *, anchor: ChainAnchor | None = None
) -> int | None:
    """The first `seq` whose row does not verify, or None. Run it in a session of that tenant.

    Without an anchor, removing the newest rows or rewriting the whole chain goes unnoticed: pass the anchor
    of the latest export (03 §9.1).
    """
    return (await verify_chain_report(conn, tenant_id, anchor=anchor)).first_mismatch


_LOCK_AND_TENANT = text(
    "select pg_advisory_xact_lock(hashtextextended('audit:' || :tenant_id, 0)),"
    " current_setting('app.tenant_id', true) as session_tenant"
)


class AuditEmitter:
    def __init__(
        self,
        engines: Engines,
        *,
        clock: Clock | None = None,
        id_factory: Callable[[str], str] = new_id,
    ) -> None:
        self._engines = engines
        self._clock: Clock = clock or SystemClock()
        self._new_id = id_factory

    async def emit(self, conn: AsyncConnection, event: AuditEvent) -> StoredAuditEvent:
        """Chain and insert `event` in the caller's transaction, which must be a session of its tenant.

        The transaction must be READ COMMITTED (every session's is): each statement then sees what the
        previous holder of the lock committed.
        """
        tenant_id = event.tenant_id
        # hashtextextended gives the bigint the lock takes; hashtext's int4 would collide more often.
        lock = await conn.execute(_LOCK_AND_TENANT, {"tenant_id": tenant_id})
        session_tenant = lock.mappings().one()["session_tenant"]
        if session_tenant != tenant_id:
            # Row security would reject the insert anyway; failing here says why.
            raise PlatformError("internal.error", "An audit event must be written in its tenant's session.")
        last = (
            await conn.execute(
                select(audit_events.c.seq, audit_events.c.event_hash)
                .where(audit_events.c.tenant_id == tenant_id)
                .order_by(audit_events.c.seq.desc())
                .limit(1)
            )
        ).one_or_none()
        seq, prev_hash = (1, GENESIS_HASH) if last is None else (int(last.seq) + 1, str(last.event_hash))
        fields: dict[str, Any] = {
            **event.model_dump(mode="python", exclude={"occurred_at"}),
            "event_id": event.event_id or self._new_id("aud"),
            "actor": [actor.model_dump(mode="json") for actor in event.actor],
        }
        # What is hashed must be what the database gives back: text and JSON as jsonb and text store them,
        # the time to the millisecond the hash covers.
        row: dict[str, Any] = {name: _normalise(value) for name, value in fields.items()}
        row["details"] = normalise_details(event.details)
        row["occurred_at"] = truncate_to_millisecond(event.occurred_at or self._clock.now())
        row["seq"], row["prev_hash"] = seq, prev_hash
        row["event_hash"] = compute_event_hash(row)
        await conn.execute(insert(audit_events).values(row))
        return StoredAuditEvent.model_validate(row)

    async def emit_platform(self, event: AuditEvent) -> StoredAuditEvent | None:
        """Write `event` under `_platform`, in a transaction of its own.

        For an event that belongs in a tenant's trail and the platform's: call this after the tenant's
        transaction has committed — one transaction cannot hold two tenants. A copy gets an id of its own. If
        this write fails it is logged and counted, and the tenant's trail is complete without it (03 §2.1).
        """
        copy = event.model_copy(
            update={
                "tenant_id": PLATFORM_TENANT,
                "event_id": event.event_id if event.tenant_id == PLATFORM_TENANT else None,
            }
        )
        try:
            async with platform_session(self._engines) as conn:
                return await self.emit(conn, copy)
        except Exception as exc:
            _log.warning(
                "audit.platform_copy_failed",
                event_type=event.event_type,
                tenant_id=event.tenant_id,
                error=type(exc).__name__,
            )
            counters.inc("aep_audit_platform_copy_failed_total")
            return None
