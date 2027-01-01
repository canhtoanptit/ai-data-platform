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
    Date,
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

# --- 03 §4, migration 0002 ------------------------------------------------------------------------------

domain_packs = Table(
    "domain_packs",
    metadata,
    Column("pack_id", Text, primary_key=True),
    Column("display_name", Text, nullable=False),
    Column("owner", Text, nullable=False),
    Column("description", Text, nullable=False, server_default=text("''")),
    Column("trust_tier", Text, nullable=False, server_default=text("'isolated_remote'")),
    _timestamp("created_at"),
    schema="control",
)

domain_pack_releases = Table(
    "domain_pack_releases",
    metadata,
    Column("release_id", Text, primary_key=True),
    Column("pack_id", Text, ForeignKey("control.domain_packs.pack_id"), nullable=False),
    Column("version", Text, nullable=False),
    Column("content_hash", Text, nullable=False),
    Column("signature", Text),
    Column("signer", Text),
    Column("platform_compat", Text, nullable=False),
    Column("trust_tier", Text, nullable=False, server_default=text("'isolated_remote'")),
    Column("manifest", JSONB, nullable=False),
    Column("status", Text, nullable=False, server_default=text("'draft'")),
    Column("validation", JSONB, nullable=False, server_default=text("'{}'")),
    Column("submitted_by", Text, nullable=False),
    _timestamp("submitted_at"),
    Column("reviewed_by", Text),
    _timestamp("reviewed_at", nullable=True, default_now=False),
    _timestamp("activated_at", nullable=True, default_now=False),
    Column("notes", Text, nullable=False, server_default=text("''")),
    schema="control",
)

registry_item_versions = Table(
    "registry_item_versions",
    metadata,
    Column("kind", Text, primary_key=True),
    Column("item_id", Text, primary_key=True),
    Column("version", Text, primary_key=True),
    Column("release_id", Text, ForeignKey("control.domain_pack_releases.release_id"), nullable=False),
    Column("pack_id", Text, ForeignKey("control.domain_packs.pack_id"), nullable=False),
    Column("manifest", JSONB, nullable=False),
    Column("input_schema", JSONB),
    Column("output_schema", JSONB),
    Column("contract_hash", Text, nullable=False),
    Column("status", Text, nullable=False, server_default=text("'draft'")),
    _timestamp("status_changed_at"),
    Column("status_changed_by", Text, nullable=False),
    _timestamp("created_at"),
    schema="control",
)

registry_transitions = Table(
    "registry_transitions",
    metadata,
    Column("transition_id", Text, primary_key=True),
    Column("release_id", Text, ForeignKey("control.domain_pack_releases.release_id"), nullable=False),
    Column("item_kind", Text),
    Column("item_id", Text),
    Column("from_status", Text, nullable=False),
    Column("to_status", Text, nullable=False),
    Column("actor", Text, nullable=False),
    Column("comment", Text, nullable=False, server_default=text("''")),
    _timestamp("created_at"),
    schema="control",
)

registry_revision = Table(
    "registry_revision",
    metadata,
    Column("id", Integer, primary_key=True, server_default=text("1")),
    Column("revision", BigInteger, nullable=False, server_default=text("0")),
    _timestamp("updated_at"),
    schema="control",
)

tenant_packs = Table(
    "tenant_packs",
    metadata,
    _tenant_fk(),
    Column("pack_id", Text, ForeignKey("control.domain_packs.pack_id"), nullable=False),
    Column("enabled", Boolean, nullable=False, server_default=text("true")),
    Column("config", JSONB, nullable=False, server_default=text("'{}'")),
    Column("enabled_by", Text, nullable=False),
    _timestamp("enabled_at"),
    PrimaryKeyConstraint("tenant_id", "pack_id"),
    schema="control",
)

tenant_capability_overrides = Table(
    "tenant_capability_overrides",
    metadata,
    _tenant_fk(),
    Column("capability_id", Text, nullable=False),
    Column("enabled", Boolean, nullable=False),
    Column("reason", Text, nullable=False, server_default=text("''")),
    Column("updated_by", Text, nullable=False),
    _timestamp("updated_at"),
    PrimaryKeyConstraint("tenant_id", "capability_id"),
    schema="control",
)

agent_identities = Table(
    "agent_identities",
    metadata,
    Column("agent_identity_id", Text, primary_key=True),
    Column("kind", Text, nullable=False),
    Column("ref_id", Text, nullable=False),
    Column("idp_client_id", Text),
    Column("status", Text, nullable=False, server_default=text("'active'")),
    _timestamp("created_at"),
    schema="control",
)

model_profiles = Table(
    "model_profiles",
    metadata,
    Column("name", Text, primary_key=True),
    Column("gateway_model", Text, nullable=False),
    Column("purpose", Text, nullable=False),
    Column(
        "allowed_classifications", ARRAY(Text), nullable=False, server_default=text("'{public,internal}'")
    ),
    Column("allowed_residencies", ARRAY(Text), nullable=False, server_default=text("'{any}'")),
    Column("default_params", JSONB, nullable=False, server_default=text("'{}'")),
    Column("fallback_profile", Text, ForeignKey("control.model_profiles.name")),
    Column("provider_model", Text),
    Column("retires_on", Date),
    Column("version", Integer, nullable=False, server_default=text("1")),
    Column("status", Text, nullable=False, server_default=text("'active'")),
    _timestamp("updated_at"),
    schema="control",
)

policy_bundles = Table(
    "policy_bundles",
    metadata,
    Column("revision", Text, primary_key=True),
    Column("content_hash", Text, nullable=False),
    Column("sources", JSONB, nullable=False),
    _timestamp("activated_at"),
    Column("activated_by", Text, nullable=False),
    schema="control",
)
