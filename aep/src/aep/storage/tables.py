"""SQLAlchemy Core tables matching the DDL of 03-data-model.md. The DDL is the source of truth; these are the
names the code queries by. `tests/integration/test_migrations.py` reflects the migrated database and fails
when a table, column, type or nullability here differs from it.

Each work package whose migration adds a table adds it here. Core only: no ORM, and no SQLAlchemy object
leaves `aep.storage` (repositories return Pydantic models).
"""

from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    ForeignKey,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    Table,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TIMESTAMP

metadata = MetaData()

_NOW = text("now()")


def _timestamp(name: str, *, nullable: bool = False, default_now: bool = True) -> Column[Any]:
    return Column(
        name,
        TIMESTAMP(timezone=True),
        nullable=nullable,
        server_default=_NOW if default_now else None,
    )


def _tenant_fk() -> Column[Any]:
    return Column(
        "tenant_id", Text, ForeignKey("control.tenants.tenant_id", ondelete="RESTRICT"), nullable=False
    )


# --- 03 §3, migration 0001 ------------------------------------------------------------------------------

tenants = Table(
    "tenants",
    metadata,
    Column("tenant_id", Text, primary_key=True),
    Column("idp_org_id", Text, unique=True),
    Column("display_name", Text, nullable=False),
    Column("status", Text, nullable=False, server_default=text("'provisioning'")),
    Column("status_reason", Text, nullable=False, server_default=text("''")),
    Column("status_changed_by", Text),
    _timestamp("status_changed_at"),
    _timestamp("purge_after", nullable=True, default_now=False),
    # None must be SQL NULL here, not the JSON value null: purge_allowed() and the two-people check read it.
    Column("purge_authorised", JSONB(none_as_null=True)),
    Column("provisioning", JSONB, nullable=False, server_default=text("'[]'")),
    Column("data_residency", Text, nullable=False, server_default=text("'any'")),
    Column("settings", JSONB, nullable=False, server_default=text("'{}'")),
    Column("settings_version", Integer, nullable=False, server_default=text("1")),
    Column("bindings_version", Integer, nullable=False, server_default=text("1")),
    Column("system", Boolean, nullable=False, server_default=text("false")),
    _timestamp("created_at"),
    _timestamp("updated_at"),
    schema="control",
)

role_bindings = Table(
    "role_bindings",
    metadata,
    _tenant_fk(),
    Column("principal", Text, nullable=False),
    Column("permission", Text, nullable=False),
    Column("source", Text, nullable=False, server_default=text("'pack'")),
    Column("pack_id", Text),
    Column("status", Text, nullable=False, server_default=text("'active'")),
    Column("changed_by", Text, nullable=False, server_default=text("'system:pack'")),
    _timestamp("changed_at"),
    _timestamp("created_at"),
    PrimaryKeyConstraint("tenant_id", "principal", "permission"),
    schema="control",
)

service_clients = Table(
    "service_clients",
    metadata,
    Column("client_id", Text, primary_key=True),
    _tenant_fk(),
    Column("purpose", Text, nullable=False),
    Column("status", Text, nullable=False, server_default=text("'active'")),
    Column("changed_by", Text, nullable=False),
    _timestamp("changed_at"),
    _timestamp("created_at"),
    schema="control",
)

subject_locks = Table(
    "subject_locks",
    metadata,
    Column("lock_id", Text, primary_key=True),
    _tenant_fk(),
    Column("subject_id", Text, nullable=False),
    Column("reason", Text, nullable=False),
    Column("source", Text, nullable=False),
    Column("locked_by", Text, nullable=False),
    _timestamp("locked_at"),
    Column("lifted_by", Text),
    _timestamp("lifted_at", nullable=True, default_now=False),
    Column("lift_reason", Text),
    schema="control",
)

admin_changes = Table(
    "admin_changes",
    metadata,
    Column("change_id", Text, primary_key=True),
    _tenant_fk(),
    Column("kind", Text, nullable=False),
    Column("change", JSONB, nullable=False),
    Column("summary", JSONB, nullable=False),
    Column("payload_hash", Text, nullable=False),
    Column("base_version", Integer, nullable=False),
    Column("status", Text, nullable=False, server_default=text("'pending'")),
    Column("requested_by", Text, nullable=False),
    _timestamp("requested_at"),
    _timestamp("expires_at", default_now=False),
    Column("decided_by", Text),
    _timestamp("decided_at", nullable=True, default_now=False),
    Column("comment", Text, nullable=False, server_default=text("''")),
    schema="control",
)

subjects = Table(
    "subjects",
    metadata,
    Column("tenant_id", Text, primary_key=True),
    Column("subject_id", Text, primary_key=True),
    Column("subject_type", Text, nullable=False),
    Column("username", Text),
    Column("roles", ARRAY(Text), nullable=False, server_default=text("'{}'")),
    Column("groups", ARRAY(Text), nullable=False, server_default=text("'{}'")),
    Column("attributes", JSONB, nullable=False, server_default=text("'{}'")),
    _timestamp("first_seen_at"),
    _timestamp("last_seen_at"),
    schema="runtime",
)

# --- 03 §9, migration 0001 ------------------------------------------------------------------------------

audit_events = Table(
    "audit_events",
    metadata,
    Column("event_id", Text, primary_key=True),
    Column("tenant_id", Text, nullable=False),
    Column("seq", BigInteger, nullable=False),
    _timestamp("occurred_at"),
    Column("event_type", Text, nullable=False),
    Column("outcome", Text, nullable=False),
    Column("actor", JSONB, nullable=False),
    Column("subject_id", Text),
    Column("agent_id", Text),
    Column("tool_id", Text),
    Column("capability_id", Text),
    Column("target", JSONB, nullable=False, server_default=text("'{}'")),
    Column("request_id", Text),
    Column("workflow_id", Text),
    Column("trace_id", Text),
    Column("policy_decision_id", Text),
    Column("approval_id", Text),
    Column("details", JSONB, nullable=False, server_default=text("'{}'")),
    Column("prev_hash", Text, nullable=False),
    Column("event_hash", Text, nullable=False),
    schema="audit",
)
