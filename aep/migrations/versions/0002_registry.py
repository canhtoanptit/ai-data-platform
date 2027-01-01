"""The registry: 03 §4 (packs, releases, items, transitions, the revision counter, tenant switches, agent
identities, model profiles, policy bundles) and the readable views of §4.1.

The SQL constants are copied verbatim from docs/platform/03-data-model.md, which is the source of truth;
tests/unit/test_migration_sql.py fails when a constant and its block in the document differ. The two tables
that carry a `tenant_id` — `tenant_packs` and `tenant_capability_overrides` — get their row policies from
`rls()`; every other table of the section belongs to the platform and has none. The grants come from
`apply_grants()` (03 §12), run last.

Revision ID: 0002
Revises: 0001
"""

from alembic import op

from migrations._helpers import apply_grants, rls

revision = "0002"
down_revision: str | None = "0001"
branch_labels: str | None = None
depends_on: str | None = None

# The tenant tables of this revision (03 §4). Both are in TENANT_DATA_MAP (aep.storage.tenant_data).
RLS_TABLES = ("control.tenant_packs", "control.tenant_capability_overrides")

# 03 §4
REGISTRY = """\
create table control.domain_packs (
    pack_id      text primary key check (pack_id ~ '^[a-z][a-z0-9_]{2,40}$'),
    display_name text not null,
    owner        text not null,
    description  text not null default '',
    trust_tier   text not null default 'isolated_remote'
                 check (trust_tier in ('trusted_in_process', 'isolated_remote')),
    created_at   timestamptz not null default now()
);

-- Immutable once created. A changed pack is a new release with a new version.
create table control.domain_pack_releases (
    release_id      text primary key,                      -- rel_<ulid>
    pack_id         text not null references control.domain_packs (pack_id),
    version         text not null,                         -- semver
    content_hash    text not null,                         -- sha256 over the canonical bundle, hex
    signature       text,                                  -- cosign signature, base64; null in dev
    signer          text,                                  -- certificate identity of the signer
    platform_compat text not null,                         -- semver range, e.g. '>=1.0,<2.0'
    trust_tier      text not null default 'isolated_remote'
                    check (trust_tier in ('trusted_in_process', 'isolated_remote')),  -- the tier the review granted (08 §9, §10)
    manifest        jsonb not null,                        -- parsed pack.yaml
    status          text not null default 'draft'
                    check (status in ('draft','validated','security_review','approved',
                                      'active','deprecated','retired','rejected','suspended')),
    validation      jsonb not null default '{}',           -- ValidationReport
    submitted_by    text not null,
    submitted_at    timestamptz not null default now(),
    reviewed_by     text,
    reviewed_at     timestamptz,
    activated_at    timestamptz,
    notes           text not null default '',
    unique (pack_id, version)
);

-- Every manifest of every kind, one row per (kind, id, version).
create table control.registry_item_versions (
    kind            text not null
                    check (kind in ('capability','tool','agent','workflow','intent','entity_type',
                                    'knowledge_source','semantic_model','evaluation_suite','evaluator',
                                    'mcp_server')),
    item_id         text not null,
    version         text not null,                         -- semver
    release_id      text not null references control.domain_pack_releases (release_id),
    pack_id         text not null references control.domain_packs (pack_id),
    manifest        jsonb not null,                        -- full manifest as validated
    input_schema    jsonb,                                 -- resolved JSON Schema (capability, tool, agent)
    output_schema   jsonb,
    contract_hash   text not null,                         -- sha256(canonical(spec + schemas))
    files           jsonb not null default '{}',           -- text of each template and prompt the manifest names, by the path it
                                                           -- writes: a request never opens a pack's files (08 §2)
    status          text not null default 'draft'
                    check (status in ('draft','validated','security_review','approved',
                                      'active','deprecated','retired','rejected','suspended')),
    status_changed_at timestamptz not null default now(),
    status_changed_by text not null,
    created_at      timestamptz not null default now(),
    primary key (kind, item_id, version)
);
-- At most one ACTIVE version of an item. Deprecated versions stay executable for
-- in-flight plans that pinned them; retired and suspended versions do not.
create unique index registry_one_active
    on control.registry_item_versions (kind, item_id) where status = 'active';
create index registry_by_release on control.registry_item_versions (release_id);
create index registry_by_pack    on control.registry_item_versions (pack_id, kind);

-- Lifecycle history: who moved what, when, and why. Append-only.
create table control.registry_transitions (
    transition_id text primary key,                        -- rtr_<ulid>
    release_id    text not null references control.domain_pack_releases (release_id),
    item_kind     text,                                    -- set, with item_id, when one item was stopped or
    item_id       text,                                    -- released on its own (the emergency stop, 04 §6.3)
    from_status   text not null,
    to_status     text not null,
    actor         text not null,
    comment       text not null default '',
    created_at    timestamptz not null default now()
);

-- A single-row counter bumped inside the same transaction as any change that
-- alters what is routable. The in-memory registry cache reloads when it moves.
create table control.registry_revision (
    id        int primary key default 1 check (id = 1),
    revision  bigint not null default 0,
    updated_at timestamptz not null default now()
);
insert into control.registry_revision (id) values (1);

-- Which packs a tenant has turned on.
create table control.tenant_packs (
    tenant_id   text not null references control.tenants (tenant_id) on delete restrict,
    pack_id     text not null references control.domain_packs (pack_id),
    enabled     boolean not null default true,
    config      jsonb not null default '{}',               -- pack-defined tenant configuration
    enabled_by  text not null,
    enabled_at  timestamptz not null default now(),
    primary key (tenant_id, pack_id)
);

-- Per-tenant switch for a single capability inside an enabled pack.
create table control.tenant_capability_overrides (
    tenant_id     text not null references control.tenants (tenant_id) on delete restrict,
    capability_id text not null,
    enabled       boolean not null,
    reason        text not null default '',
    updated_by    text not null,
    updated_at    timestamptz not null default now(),
    primary key (tenant_id, capability_id)
);

-- Distinct identity for each agent and connector (spec §11.1).
create table control.agent_identities (
    agent_identity_id text primary key,                    -- aid_<ulid>
    kind          text not null check (kind in ('agent', 'connector', 'platform_component')),
    ref_id        text not null,                           -- agent id or connector id from the manifest
    idp_client_id text,                                    -- Keycloak client, when one exists
    status        text not null default 'active' check (status in ('active', 'disabled')),
    created_at    timestamptz not null default now(),
    unique (kind, ref_id)
);

-- Named model profiles (spec §9.2). gateway_model is the LiteLLM model group name.
create table control.model_profiles (
    name            text primary key,
    gateway_model   text not null,
    purpose         text not null check (purpose in ('chat', 'embedding', 'rerank', 'vision')),
    allowed_classifications text[] not null default '{public,internal}',
    allowed_residencies     text[] not null default '{any}',
    default_params  jsonb not null default '{}',           -- temperature, max_tokens, timeout_s
    fallback_profile text references control.model_profiles (name),
    provider_model  text,                                  -- the provider's id of the exact model the gateway is pinned to (02 §15)
    retires_on      date,                                  -- the provider's published retirement date; null when none is known
    version         int  not null default 1,
    status          text not null default 'active' check (status in ('active', 'disabled')),
    updated_at      timestamptz not null default now()
);

-- Which policy bundle revisions have been active, for audit reconstruction.
create table control.policy_bundles (
    revision      text primary key,                        -- bundle revision string
    content_hash  text not null,
    sources       jsonb not null,                          -- [{source:'platform'|pack_id, hash}]
    activated_at  timestamptz not null default now(),
    activated_by  text not null
);
"""

# 03 §4.1
VIEWS = """\
create view control.capabilities as
    select item_id as capability_id, version, pack_id, status, manifest, input_schema, output_schema, contract_hash
    from control.registry_item_versions where kind = 'capability';
create view control.tools as
    select item_id as tool_id, version, pack_id, status, manifest, input_schema, output_schema, contract_hash
    from control.registry_item_versions where kind = 'tool';
create view control.agents as
    select item_id as agent_id, version, pack_id, status, manifest, input_schema, output_schema, contract_hash
    from control.registry_item_versions where kind = 'agent';
"""


def upgrade() -> None:
    op.execute(REGISTRY)
    op.execute(VIEWS)
    for table in RLS_TABLES:
        rls(table)
    apply_grants()


def downgrade() -> None:
    # Views first, then the tables in the order their foreign keys allow. The policies go with the tables.
    op.execute(
        "drop view if exists control.agents, control.tools, control.capabilities;"
        " drop table if exists control.policy_bundles, control.model_profiles, control.agent_identities,"
        " control.tenant_capability_overrides, control.tenant_packs, control.registry_revision,"
        " control.registry_transitions, control.registry_item_versions, control.domain_pack_releases,"
        " control.domain_packs"
    )
