"""Releases, items, transitions, tenant packs, overrides and the revision counter (03 §4).

Every function takes the connection of a session the caller opened — `control_session("_platform")` for the
platform's own rows, `control_session(tenant_id)` for a tenant's — and writes nothing outside it, so a change,
its transition row, its audit event and its revision bump commit together or not at all. A tenant-scoped query
takes `tenant_id` explicitly as well as running inside that tenant's session (03 §2.1: both lines hold).

The registry's global tables (`domain_packs`, releases, items, transitions, the revision) have no tenant;
`tenant_packs` and `tenant_capability_overrides` and the bindings they seed do, and row security holds them.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Literal

from pydantic import Field
from sqlalchemy import and_, delete, insert, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.errors import PlatformError
from aep.common.types import ContractModel, JsonValue
from aep.registry.contract_hash import Contract
from aep.registry.rules.context import Existing, ExistingItem
from aep.storage import tables as t

ReleaseStatus = Literal[
    "draft",
    "validated",
    "security_review",
    "approved",
    "active",
    "deprecated",
    "retired",
    "rejected",
    "suspended",
]
TrustTier = Literal["trusted_in_process", "isolated_remote"]

# Table `kind` values <-> the `kind:` of a manifest (08 §2). `DomainPack` is the release, not an item.
ITEM_KINDS: Mapping[str, str] = {
    "Capability": "capability",
    "Tool": "tool",
    "Agent": "agent",
    "Workflow": "workflow",
    "Intent": "intent",
    "EntityType": "entity_type",
    "KnowledgeSource": "knowledge_source",
    "SemanticModel": "semantic_model",
    "EvaluationSuite": "evaluation_suite",
    "Evaluator": "evaluator",
    "McpServer": "mcp_server",
}
MANIFEST_KINDS: Mapping[str, str] = {table_kind: kind for kind, table_kind in ITEM_KINDS.items()}


class ReleaseRecord(ContractModel):
    release_id: str
    pack_id: str
    version: str
    content_hash: str
    signature: str | None
    signer: str | None
    platform_compat: str
    trust_tier: TrustTier
    manifest: dict[str, JsonValue]
    status: ReleaseStatus
    validation: dict[str, JsonValue]
    submitted_by: str
    submitted_at: datetime
    reviewed_by: str | None
    reviewed_at: datetime | None
    activated_at: datetime | None
    notes: str
    # "sha256:<hex>" of the release's policies/policy.rego, null when it ships none (03 §6, 04 §4.2)
    policy_hash: str | None = None


class ItemRecord(ContractModel):
    """One row of `control.registry_item_versions`."""

    kind: str  # the table's: 'capability', 'entity_type', …
    item_id: str
    version: str
    release_id: str
    pack_id: str
    manifest: dict[str, JsonValue]
    input_schema: dict[str, JsonValue] | None
    output_schema: dict[str, JsonValue] | None
    contract_hash: str
    # What the request path needs from the files the manifest names, besides schemas and a gazetteer: the text
    # of each template and prompt, by the path the manifest writes (08 §2).
    files: dict[str, str] = Field(default_factory=dict)
    status: ReleaseStatus
    status_changed_at: datetime
    status_changed_by: str


class NewItem(ContractModel):
    kind: str
    item_id: str
    version: str
    manifest: dict[str, JsonValue]
    input_schema: dict[str, JsonValue] | None
    output_schema: dict[str, JsonValue] | None
    contract_hash: str
    files: dict[str, str] = Field(default_factory=dict)


class TransitionRecord(ContractModel):
    transition_id: str
    release_id: str
    item_kind: str | None
    item_id: str | None
    from_status: str
    to_status: str
    actor: str
    comment: str
    created_at: datetime


class TenantPackRecord(ContractModel):
    tenant_id: str
    pack_id: str
    enabled: bool
    config: dict[str, JsonValue] = Field(default_factory=dict)
    enabled_by: str
    enabled_at: datetime


class OverrideRecord(ContractModel):
    tenant_id: str
    capability_id: str
    enabled: bool
    reason: str
    updated_by: str
    updated_at: datetime


class BindingRow(ContractModel):
    principal: str
    permission: str
    source: str
    pack_id: str | None
    status: str


_RELEASE_COLUMNS = [t.domain_pack_releases.c[name] for name in ReleaseRecord.model_fields]
_ITEM_COLUMNS = [t.registry_item_versions.c[name] for name in ItemRecord.model_fields]


def _release(row: Any) -> ReleaseRecord:
    return ReleaseRecord.model_validate(dict(row._mapping))


def _item(row: Any) -> ItemRecord:
    return ItemRecord.model_validate(dict(row._mapping))


class RegistryRepository:
    # ------------------------------------------------------------------------------------------ releases

    async def get_release(
        self, conn: AsyncConnection, release_id: str, *, for_update: bool = False
    ) -> ReleaseRecord | None:
        query = select(*_RELEASE_COLUMNS).where(t.domain_pack_releases.c.release_id == release_id)
        if for_update:
            query = query.with_for_update()
        row = (await conn.execute(query)).one_or_none()
        return None if row is None else _release(row)

    async def find_release(self, conn: AsyncConnection, pack_id: str, version: str) -> ReleaseRecord | None:
        query = select(*_RELEASE_COLUMNS).where(
            t.domain_pack_releases.c.pack_id == pack_id, t.domain_pack_releases.c.version == version
        )
        row = (await conn.execute(query)).one_or_none()
        return None if row is None else _release(row)

    async def releases_of(self, conn: AsyncConnection, pack_id: str) -> list[ReleaseRecord]:
        query = (
            select(*_RELEASE_COLUMNS)
            .where(t.domain_pack_releases.c.pack_id == pack_id)
            .order_by(t.domain_pack_releases.c.submitted_at, t.domain_pack_releases.c.release_id)
        )
        return [_release(row) for row in (await conn.execute(query)).all()]

    async def lock_pack(self, conn: AsyncConnection, pack_id: str) -> bool:
        """Take the pack's row for update: activations of one pack's releases run one at a time. False when
        there is no such pack."""
        query = select(t.domain_packs.c.pack_id).where(t.domain_packs.c.pack_id == pack_id).with_for_update()
        return (await conn.execute(query)).one_or_none() is not None

    async def share_pack(self, conn: AsyncConnection, pack_id: str) -> bool:
        """The pack's row for share: an enable waits for a running activation and holds one back."""
        query = (
            select(t.domain_packs.c.pack_id)
            .where(t.domain_packs.c.pack_id == pack_id)
            .with_for_update(read=True)
        )
        return (await conn.execute(query)).one_or_none() is not None

    async def ensure_pack(
        self,
        conn: AsyncConnection,
        *,
        pack_id: str,
        display_name: str,
        owner: str,
        description: str,
        trust_tier: TrustTier,
        now: datetime,
    ) -> None:
        await conn.execute(
            pg_insert(t.domain_packs)
            .values(
                pack_id=pack_id,
                display_name=display_name,
                owner=owner,
                description=description,
                trust_tier=trust_tier,
                created_at=now,
            )
            .on_conflict_do_nothing(index_elements=[t.domain_packs.c.pack_id])
        )

    async def describe_pack(
        self,
        conn: AsyncConnection,
        *,
        pack_id: str,
        display_name: str,
        owner: str,
        description: str,
        trust_tier: TrustTier,
    ) -> None:
        """What the pack's active release says it is (called at activation)."""
        await conn.execute(
            update(t.domain_packs)
            .where(t.domain_packs.c.pack_id == pack_id)
            .values(display_name=display_name, owner=owner, description=description, trust_tier=trust_tier)
        )

    async def insert_release(self, conn: AsyncConnection, release: ReleaseRecord) -> None:
        await conn.execute(insert(t.domain_pack_releases).values(release.model_dump()))

    async def update_release(self, conn: AsyncConnection, release_id: str, **values: object) -> None:
        await conn.execute(
            update(t.domain_pack_releases)
            .where(t.domain_pack_releases.c.release_id == release_id)
            .values(**values)
        )

    async def delete_draft(self, conn: AsyncConnection, release_id: str) -> bool:
        """Remove a release that never validated. Nothing refers to it: no item, no transition, and its status
        says that no one has reviewed or run it. True when a row went."""
        result = await conn.execute(
            delete(t.domain_pack_releases).where(
                t.domain_pack_releases.c.release_id == release_id, t.domain_pack_releases.c.status == "draft"
            )
        )
        return int(result.rowcount) == 1

    async def active_release(self, conn: AsyncConnection, pack_id: str) -> ReleaseRecord | None:
        query = select(*_RELEASE_COLUMNS).where(
            t.domain_pack_releases.c.pack_id == pack_id, t.domain_pack_releases.c.status == "active"
        )
        rows = (await conn.execute(query)).all()
        if len(rows) > 1:  # cannot happen under the pack lock; if it does, nothing is routable for the pack
            raise PlatformError("internal.error", f"pack {pack_id} has more than one active release")
        return _release(rows[0]) if rows else None

    # ------------------------------------------------------------------------------------------- items

    async def insert_items(
        self,
        conn: AsyncConnection,
        *,
        release: ReleaseRecord,
        items: Sequence[NewItem],
        status: ReleaseStatus,
        actor: str,
        now: datetime,
    ) -> None:
        if not items:
            return
        await conn.execute(
            insert(t.registry_item_versions),
            [
                {
                    **item.model_dump(),
                    "release_id": release.release_id,
                    "pack_id": release.pack_id,
                    "status": status,
                    "status_changed_at": now,
                    "status_changed_by": actor,
                    "created_at": now,
                }
                for item in items
            ],
        )

    async def existing_item_versions(
        self, conn: AsyncConnection, keys: Sequence[tuple[str, str, str]]
    ) -> list[tuple[str, str, str, str]]:
        """Of the (kind, item_id, version) keys, those already stored, with their release ids."""
        if not keys:
            return []
        query = select(
            t.registry_item_versions.c.kind,
            t.registry_item_versions.c.item_id,
            t.registry_item_versions.c.version,
            t.registry_item_versions.c.release_id,
        ).where(
            tuple_(
                t.registry_item_versions.c.kind,
                t.registry_item_versions.c.item_id,
                t.registry_item_versions.c.version,
            ).in_(list(keys))
        )
        return [(r.kind, r.item_id, r.version, r.release_id) for r in (await conn.execute(query)).all()]

    async def items_of_release(self, conn: AsyncConnection, release_id: str) -> list[ItemRecord]:
        query = (
            select(*_ITEM_COLUMNS)
            .where(t.registry_item_versions.c.release_id == release_id)
            .order_by(t.registry_item_versions.c.kind, t.registry_item_versions.c.item_id)
        )
        return [_item(row) for row in (await conn.execute(query)).all()]

    async def ensure_identities(
        self, conn: AsyncConnection, identities: Sequence[tuple[str, str, str]]
    ) -> int:
        """A `control.agent_identities` row for each `(agent_identity_id, kind, ref_id)` whose `(kind,
        ref_id)` has none (03 §4, 04 §3.3). One that has a row keeps it — its id, and its status: an identity
        an operator disabled is not enabled again by a release. Returns how many rows were added."""
        if not identities:
            return 0
        rows = [{"agent_identity_id": i, "kind": k, "ref_id": r} for i, k, r in identities]
        statement = (
            pg_insert(t.agent_identities)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["kind", "ref_id"])
        )
        result = await conn.execute(statement)
        return int(result.rowcount or 0)

    async def set_items_status(
        self,
        conn: AsyncConnection,
        release_id: str,
        *,
        to: ReleaseStatus,
        actor: str,
        now: datetime,
        only_from: Sequence[str] | None = None,
    ) -> int:
        statement = (
            update(t.registry_item_versions)
            .where(t.registry_item_versions.c.release_id == release_id)
            .values(status=to, status_changed_at=now, status_changed_by=actor)
        )
        if only_from is not None:
            statement = statement.where(t.registry_item_versions.c.status.in_(list(only_from)))
        return int((await conn.execute(statement)).rowcount)

    async def foreign_active_items(
        self, conn: AsyncConnection, pack_id: str, keys: Sequence[tuple[str, str]]
    ) -> list[tuple[str, str, str]]:
        """Items of the release that another pack's active release already owns: (kind, id, owner pack)."""
        if not keys:
            return []
        query = select(
            t.registry_item_versions.c.kind,
            t.registry_item_versions.c.item_id,
            t.registry_item_versions.c.pack_id,
        ).where(
            t.registry_item_versions.c.status == "active",
            t.registry_item_versions.c.pack_id != pack_id,
            tuple_(t.registry_item_versions.c.kind, t.registry_item_versions.c.item_id).in_(list(keys)),
        )
        return [(r.kind, r.item_id, r.pack_id) for r in (await conn.execute(query)).all()]

    async def existing_for_validation(self, conn: AsyncConnection) -> Existing:
        """The items the validator compares a submission with (R4, V2): every active item, keyed by the
        manifest's kind. A deprecated or suspended item collides with nothing and breaks nothing new."""
        query = select(
            t.registry_item_versions.c.kind,
            t.registry_item_versions.c.item_id,
            t.registry_item_versions.c.version,
            t.registry_item_versions.c.pack_id,
            t.registry_item_versions.c.manifest,
            t.registry_item_versions.c.input_schema,
            t.registry_item_versions.c.output_schema,
        ).where(t.registry_item_versions.c.status == "active")
        found: dict[tuple[str, str], ExistingItem] = {}
        for row in (await conn.execute(query)).all():
            spec = row.manifest.get("spec", {}) if isinstance(row.manifest, dict) else {}
            found[(MANIFEST_KINDS[row.kind], row.item_id)] = ExistingItem(
                pack_id=row.pack_id,
                version=row.version,
                contract=Contract(spec, row.input_schema, row.output_schema),
            )
        return found

    async def load_items(self, conn: AsyncConnection) -> list[ItemRecord]:
        """What the snapshot is built from: every item whose status is `active` or `deprecated`."""
        query = select(*_ITEM_COLUMNS).where(t.registry_item_versions.c.status.in_(["active", "deprecated"]))
        return [_item(row) for row in (await conn.execute(query)).all()]

    async def revoked_keys(self, conn: AsyncConnection) -> list[tuple[str, str, str]]:
        """(kind, item_id, version) of every suspended or retired item: not served, but known, so that a
        pinned look-up says `capability.revoked` and not "never heard of it" (02 §4.2)."""
        query = select(
            t.registry_item_versions.c.kind,
            t.registry_item_versions.c.item_id,
            t.registry_item_versions.c.version,
        ).where(t.registry_item_versions.c.status.in_(["suspended", "retired"]))
        return [(r.kind, r.item_id, r.version) for r in (await conn.execute(query)).all()]

    async def load_releases(self, conn: AsyncConnection) -> list[ReleaseRecord]:
        """The releases the snapshot knows packs by: the active ones (their manifest says what a pack
        grants)."""
        query = select(*_RELEASE_COLUMNS).where(t.domain_pack_releases.c.status.in_(["active", "deprecated"]))
        return [_release(row) for row in (await conn.execute(query)).all()]

    # ----------------------------------------------------------------------------------- transitions

    async def insert_transition(
        self,
        conn: AsyncConnection,
        *,
        transition_id: str,
        release_id: str,
        from_status: str,
        to_status: str,
        actor: str,
        comment: str,
        now: datetime,
        item_kind: str | None = None,
        item_id: str | None = None,
    ) -> None:
        await conn.execute(
            insert(t.registry_transitions).values(
                transition_id=transition_id,
                release_id=release_id,
                item_kind=item_kind,
                item_id=item_id,
                from_status=from_status,
                to_status=to_status,
                actor=actor,
                comment=comment,
                created_at=now,
            )
        )

    async def transitions_of(self, conn: AsyncConnection, release_id: str) -> list[TransitionRecord]:
        query = (
            select(*[t.registry_transitions.c[name] for name in TransitionRecord.model_fields])
            .where(t.registry_transitions.c.release_id == release_id)
            .order_by(t.registry_transitions.c.created_at, t.registry_transitions.c.transition_id)
        )
        return [
            TransitionRecord.model_validate(dict(row._mapping)) for row in (await conn.execute(query)).all()
        ]

    async def last_actor_into(self, conn: AsyncConnection, release_id: str, status: str) -> str | None:
        """Who moved the release into `status` most recently (the suspender, for the re-activation rule)."""
        query = (
            select(t.registry_transitions.c.actor)
            .where(
                t.registry_transitions.c.release_id == release_id,
                t.registry_transitions.c.to_status == status,
                t.registry_transitions.c.item_id.is_(None),
            )
            .order_by(
                t.registry_transitions.c.created_at.desc(), t.registry_transitions.c.transition_id.desc()
            )
            .limit(1)
        )
        return (await conn.execute(query)).scalar_one_or_none()

    # -------------------------------------------------------------------------------------- revision

    async def revision(self, conn: AsyncConnection) -> int:
        value = (
            await conn.execute(select(t.registry_revision.c.revision).where(t.registry_revision.c.id == 1))
        ).scalar_one()
        return int(value)

    async def bump_revision(self, conn: AsyncConnection, now: datetime) -> int:
        """Every change to what is routable bumps this in the transaction that makes it (03 §4)."""
        result = await conn.execute(
            update(t.registry_revision)
            .where(t.registry_revision.c.id == 1)
            .values(revision=t.registry_revision.c.revision + 1, updated_at=now)
            .returning(t.registry_revision.c.revision)
        )
        return int(result.scalar_one())

    # ---------------------------------------------------------------------------------- tenant packs

    async def tenant_ids(self, conn: AsyncConnection) -> list[str]:
        """Every tenant but `_platform`, as `control_session()` sees them (the list of tenants is the one
        thing the control role reads across tenants)."""
        query = (
            select(t.tenants.c.tenant_id)
            .where(t.tenants.c.tenant_id != "_platform")
            .order_by(t.tenants.c.tenant_id)
        )
        return [str(r) for r in (await conn.execute(query)).scalars().all()]

    async def tenant_packs(self, conn: AsyncConnection, tenant_id: str) -> list[TenantPackRecord]:
        query = select(*[t.tenant_packs.c[name] for name in TenantPackRecord.model_fields]).where(
            t.tenant_packs.c.tenant_id == tenant_id
        )
        return [
            TenantPackRecord.model_validate(dict(row._mapping)) for row in (await conn.execute(query)).all()
        ]

    async def tenant_overrides(self, conn: AsyncConnection, tenant_id: str) -> list[OverrideRecord]:
        query = select(
            *[t.tenant_capability_overrides.c[name] for name in OverrideRecord.model_fields]
        ).where(t.tenant_capability_overrides.c.tenant_id == tenant_id)
        return [
            OverrideRecord.model_validate(dict(row._mapping)) for row in (await conn.execute(query)).all()
        ]

    async def upsert_tenant_pack(
        self,
        conn: AsyncConnection,
        *,
        tenant_id: str,
        pack_id: str,
        enabled: bool,
        config: Mapping[str, JsonValue] | None,
        actor: str,
        now: datetime,
    ) -> None:
        values: dict[str, Any] = {
            "tenant_id": tenant_id,
            "pack_id": pack_id,
            "enabled": enabled,
            "enabled_by": actor,
            "enabled_at": now,
        }
        updates: dict[str, Any] = {"enabled": enabled, "enabled_by": actor, "enabled_at": now}
        if config is not None:
            values["config"] = dict(config)
            updates["config"] = dict(config)
        await conn.execute(
            pg_insert(t.tenant_packs)
            .values(**values)
            .on_conflict_do_update(
                index_elements=[t.tenant_packs.c.tenant_id, t.tenant_packs.c.pack_id], set_=updates
            )
        )

    async def set_override(
        self,
        conn: AsyncConnection,
        *,
        tenant_id: str,
        capability_id: str,
        enabled: bool,
        reason: str,
        actor: str,
        now: datetime,
    ) -> None:
        values = {
            "tenant_id": tenant_id,
            "capability_id": capability_id,
            "enabled": enabled,
            "reason": reason,
            "updated_by": actor,
            "updated_at": now,
        }
        await conn.execute(
            pg_insert(t.tenant_capability_overrides)
            .values(**values)
            .on_conflict_do_update(
                index_elements=[
                    t.tenant_capability_overrides.c.tenant_id,
                    t.tenant_capability_overrides.c.capability_id,
                ],
                set_={k: v for k, v in values.items() if k not in ("tenant_id", "capability_id")},
            )
        )

    async def seed_default_bindings(
        self,
        conn: AsyncConnection,
        *,
        tenant_id: str,
        pack_id: str,
        defaults: Sequence[tuple[str, str]],
        actor: str,
        now: datetime,
    ) -> list[tuple[str, str]]:
        """Insert the pack's default bindings the tenant does not already have, and return those it added.

        A row that exists keeps everything it has — above all its `status`: a default the tenant suppressed
        stays suppressed when the pack is enabled again or upgraded (02 §21.2).
        """
        added: list[tuple[str, str]] = []
        for principal, permission in defaults:
            result = await conn.execute(
                pg_insert(t.role_bindings)
                .values(
                    tenant_id=tenant_id,
                    principal=principal,
                    permission=permission,
                    source="pack",
                    pack_id=pack_id,
                    status="active",
                    changed_by=actor,
                    changed_at=now,
                    created_at=now,
                )
                .on_conflict_do_nothing(
                    index_elements=[
                        t.role_bindings.c.tenant_id,
                        t.role_bindings.c.principal,
                        t.role_bindings.c.permission,
                    ]
                )
                .returning(t.role_bindings.c.permission)
            )
            if result.first() is not None:
                added.append((principal, permission))
        return added

    async def bump_bindings_version(self, conn: AsyncConnection, tenant_id: str, now: datetime) -> None:
        await conn.execute(
            update(t.tenants)
            .where(t.tenants.c.tenant_id == tenant_id)
            .values(bindings_version=t.tenants.c.bindings_version + 1, updated_at=now)
        )

    async def tenant_settings(self, conn: AsyncConnection, tenant_id: str) -> dict[str, Any]:
        query = select(t.tenants.c.settings).where(t.tenants.c.tenant_id == tenant_id)
        value = (await conn.execute(query)).scalar_one_or_none()
        return dict(value) if isinstance(value, dict) else {}

    async def active_bindings(self, conn: AsyncConnection, tenant_id: str) -> list[BindingRow]:
        query = select(
            t.role_bindings.c.principal,
            t.role_bindings.c.permission,
            t.role_bindings.c.source,
            t.role_bindings.c.pack_id,
            t.role_bindings.c.status,
        ).where(and_(t.role_bindings.c.tenant_id == tenant_id, t.role_bindings.c.status == "active"))
        return [BindingRow.model_validate(dict(row._mapping)) for row in (await conn.execute(query)).all()]

    async def tenant_exists(self, conn: AsyncConnection, tenant_id: str) -> bool:
        query = select(t.tenants.c.status).where(t.tenants.c.tenant_id == tenant_id)
        return (await conn.execute(query)).one_or_none() is not None
