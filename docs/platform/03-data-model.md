# 03 — Data Model

**Status:** authoritative. The SQL in this file is the source of truth for the platform database.
Alembic migrations copy these statements verbatim with `op.execute()`; SQLAlchemy models map onto them.
If code and this file disagree, this file wins — change it first, in the same pull request.

Related: [02-contracts.md](./02-contracts.md) (the JSON shapes stored in the `jsonb` columns),
[04-security-governance.md](./04-security-governance.md) §5 (tenant isolation).

---

## 1. Databases and ownership

One PostgreSQL **server** hosts several **databases** locally; in production each may be a separate instance.

| Database | Owner | Contents | Who writes |
|---|---|---|---|
| `platform` | existing | The warehouse: `analytics_raw`, `analytics_staging`, `analytics_marts`, `snapshots`, `platform_ops` | dbt, Airflow, collections API |
| `aep` | **new** | Agentic platform control plane + execution plane (this document) | `aep-api`, `aep-worker` |
| `keycloak` | Keycloak | Identity store | Keycloak only |
| `litellm` | LiteLLM | Virtual keys, teams, spend logs | LiteLLM only |
| `langfuse` | Langfuse | LLM engineering metadata (optional profile) | Langfuse only |

Rules:

1. The platform never reads or writes another subsystem's database. It talks to Keycloak, LiteLLM, Cube, Temporal and Langfuse over their APIs.
2. The platform never connects to the `platform` warehouse database. Agents reach business data only through registered tools (Cube, the collections API).
3. The Postgres image is `pgvector/pgvector:0.8.7-pg16` — PostgreSQL 16 plus the `vector` extension. It is binary-compatible with the existing `postgres:16` data volume, so the existing `pgdata` volume keeps working.

### 1.1 Schemas inside `aep`

| Schema | Purpose | Tenant-scoped? |
|---|---|---|
| `control` | Tenants, role bindings, domain packs, registry, model profiles, policy bundles | Mixed (see each table) |
| `runtime` | Conversations, requests, plans, workflow and task runs, tool executions, approvals, model calls | Yes, all tables |
| `knowledge` | Knowledge sources, documents, chunks with embeddings | Yes, all tables |
| `audit` | Append-only, hash-chained audit events | Yes |
| `evals` | Evaluation suites and runs | No (platform-level) |

### 1.2 Database roles

Created by the `db-init` job (cluster-level objects cannot live in a migration). Passwords come from environment variables; the values below are local-dev defaults only.

| Role | Attributes | Used by | Privileges |
|---|---|---|---|
| `aep_migrator` | LOGIN, owns all objects | Alembic only | DDL |
| `aep_app` | LOGIN, **no** BYPASSRLS | Runtime request path in `aep-api` and `aep-worker` | DML on `runtime`, `knowledge`; SELECT on `control`; INSERT+SELECT on `audit` |
| `aep_control` | LOGIN, **no** BYPASSRLS | Control-plane modules (`registry`, `admin`) | DML on `control`; INSERT+SELECT on `audit`; SELECT on `runtime` |
| `aep_ops` | LOGIN, **BYPASSRLS** | Worker maintenance jobs only (retention sweeps, usage rollups, cross-tenant evaluation) | DML on `runtime`, `knowledge`; SELECT on `control`, `audit` |
| `aep_auditor` | LOGIN | Human auditors, SIEM export | SELECT on `audit`, `runtime.policy_decisions`, `runtime.approval_*` |

Why three application roles: a bug or SQL injection on the request path (`aep_app`) cannot alter the registry, role bindings or policy bundles, because that role has no write privilege on `control`. This is the database half of "the LLM may recommend; only deterministic platform code may authorize".

Connection settings (see 02-contracts §19): `AEP_DB_RUNTIME_URL`, `AEP_DB_CONTROL_URL`, `AEP_DB_OPS_URL`, `AEP_DB_MIGRATIONS_URL`.

---

## 2. Conventions

| Topic | Rule |
|---|---|
| Primary keys | `text`, prefixed ULID generated in the application (`req_01JE…`). Prefix table in 02-contracts §2. |
| Enumerations | `text` + `CHECK` constraint. Never a Postgres `ENUM` type (painful to migrate). |
| Timestamps | `timestamptz`, UTC, default `now()`. The application sets `updated_at` explicitly; there are no triggers. |
| JSON | `jsonb`. Every `jsonb` column's shape is defined in 02-contracts and validated by a Pydantic model before insert. |
| Tenant key | Every tenant-scoped table has `tenant_id text not null` as a real column (never only inherited through a foreign key), an index starting with `tenant_id`, and RLS enabled **and forced**. |
| Deletes | Hard delete for retention. Soft delete (`deleted_at`) only where noted. |
| Money | `numeric(14,6)` in USD. Never `float`. |
| Size limits | A `jsonb` payload larger than 1 MiB is stored by reference (`content_uri`) and the column holds a stub. Enforced in the application. |

### 2.1 Row-level security pattern

Applied to **every** tenant-scoped table. `<t>` is the table name.

```sql
alter table <t> enable row level security;
alter table <t> force  row level security;   -- applies even to the table owner

create policy tenant_isolation on <t>
    for all to aep_app, aep_control
    using      (tenant_id = current_setting('app.tenant_id', true))
    with check (tenant_id = current_setting('app.tenant_id', true));
```

`current_setting('app.tenant_id', true)` returns `NULL` when unset, so a session that forgot to set the tenant sees **zero rows** and cannot insert — the failure mode is closed, not open.

The application sets the tenant at the start of every transaction:

```sql
select set_config('app.tenant_id', :tenant_id, true);   -- true = transaction-local
```

Transaction-local scope is deliberate: it is safe with pooled connections (including PgBouncer transaction mode) because the value cannot leak into the next request that reuses the connection.

RLS is the **second** line of defence. The first is that every repository method takes `tenant_id` as an explicit argument and puts it in the `WHERE` clause. Both are required; neither is trusted alone (spec §14).

### 2.2 Migration files

| Revision | File | Content (section of this document) | Work package |
|---|---|---|---|
| 0001 | `0001_base.py` | Schemas, §3 tenants + role bindings, §9 audit | WP-0.3 |
| 0002 | `0002_registry.py` | §4 packs, registry, tenant bindings, model profiles, policy bundles | WP-1.3 |
| 0003 | `0003_runtime_core.py` | §5 conversations, messages, requests, model calls | WP-2.1 |
| 0004 | `0004_policy_decisions.py` | §6 `runtime.policy_decisions` | WP-3.1 |
| 0005 | `0005_tool_executions.py` | §6 `runtime.tool_executions`, §7 `runtime.task_outputs` | WP-3.2 |
| 0006 | `0006_orchestration.py` | §7 plans, workflow runs, task runs, agent runs; §11 `runtime.outbox` | WP-4.2 |
| 0007 | `0007_approvals.py` | §8 approvals | WP-5.1 |
| 0008 | `0008_knowledge.py` | §10 knowledge | WP-6.1 |
| 0009 | `0009_preferences.py` | §11 `runtime.user_preferences` | WP-6.3 |
| 0010 | `0010_evals.py` | §11 `evals.evaluation_runs` | WP-7.2 |
| 0011 | `0011_usage.py` | §11 `runtime.usage_daily` | WP-7.3 |
| 0012 | `0012_understanding.py` | §11 `runtime.request_feedback`, `runtime.understanding_reviews`, `runtime.understanding_review_state` | WP-7.5 |

The revision chain is linear and follows this numbering. Work packages that carry a migration therefore merge
in this order; one developed in parallel rebases its revision onto the latest before merging.

Extensions (`vector`, `pg_trgm`) are created by the `db-init` job, not by a migration, because they need a
superuser. Migration 0001 asserts they exist and fails with a clear message otherwise.

Every migration ends by re-running the grant block in §12 (grants are not inherited by tables created later).

---

## 3. Tenancy (`0001`)

```sql
create schema if not exists control;
create schema if not exists runtime;
create schema if not exists knowledge;
create schema if not exists audit;
create schema if not exists evals;

-- One row per tenant. tenant_id equals the Keycloak organization alias, which
-- Keycloak does not allow to change after creation; display_name may change.
-- '_platform' is the one id allowed to start with an underscore (see below).
create table control.tenants (
    tenant_id       text primary key
                    check (tenant_id = '_platform' or tenant_id ~ '^[a-z0-9][a-z0-9_-]{1,62}$'),
    idp_org_id      text unique,                       -- Keycloak organization UUID, informational
    display_name    text        not null,
    status          text        not null default 'active'
                    check (status in ('active', 'suspended', 'offboarding')),
    data_residency  text        not null default 'any', -- 'any' | 'eu' | 'us' | 'apac' ...
    settings        jsonb       not null default '{}',  -- TenantSettings, 02-contracts §3.4
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now()
);

-- The reserved pseudo-tenant for platform-level audit events (registry approvals,
-- kill switch). The tenant resolver rejects it, so no user can ever resolve to it.
insert into control.tenants (tenant_id, display_name) values ('_platform', 'Platform');

alter table control.tenants enable row level security;
alter table control.tenants force  row level security;
-- The runtime role sees only its own tenant row.
create policy tenant_self on control.tenants
    for select to aep_app
    using (tenant_id = current_setting('app.tenant_id', true));
-- The control-plane role administers all tenants.
create policy tenant_admin on control.tenants
    for all to aep_control using (true) with check (true);

-- Maps an identity-provider role or group onto a platform permission, per tenant.
-- principal is 'role:<name>' or 'group:<path>'. permission may end in '.*'.
create table control.role_bindings (
    tenant_id   text not null references control.tenants (tenant_id) on delete cascade,
    principal   text not null check (principal ~ '^(role|group):.+'),
    permission  text not null,
    source      text not null default 'pack' check (source in ('pack', 'tenant_admin', 'platform')),
    pack_id     text,
    created_at  timestamptz not null default now(),
    primary key (tenant_id, principal, permission)
);
create index role_bindings_lookup on control.role_bindings (tenant_id, principal);
-- RLS pattern §2.1, plus: aep_app may only SELECT.
```

`control.role_bindings` gets the §2.1 policy for `aep_control` (all) and a `for select` policy for `aep_app`.

---

## 4. Registry (`0002`)

```sql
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
                                    'knowledge_source','semantic_model','evaluation_suite','mcp_server')),
    item_id         text not null,
    version         text not null,                         -- semver
    release_id      text not null references control.domain_pack_releases (release_id),
    pack_id         text not null references control.domain_packs (pack_id),
    manifest        jsonb not null,                        -- full manifest as validated
    input_schema    jsonb,                                 -- resolved JSON Schema (capability, tool, agent)
    output_schema   jsonb,
    contract_hash   text not null,                         -- sha256(canonical(spec + schemas))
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
    tenant_id   text not null references control.tenants (tenant_id) on delete cascade,
    pack_id     text not null references control.domain_packs (pack_id),
    enabled     boolean not null default true,
    config      jsonb not null default '{}',               -- pack-defined tenant configuration
    enabled_by  text not null,
    enabled_at  timestamptz not null default now(),
    primary key (tenant_id, pack_id)
);

-- Per-tenant switch for a single capability inside an enabled pack.
create table control.tenant_capability_overrides (
    tenant_id     text not null references control.tenants (tenant_id) on delete cascade,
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
```

`tenant_packs` and `tenant_capability_overrides` get the §2.1 RLS pattern (`aep_app` select-only). The other tables in this section are global and have no RLS; `aep_app` may only `SELECT` them.

**Provider configuration is deliberately not a table.** The spec's `provider_configs` lives in `deploy/litellm/config.yaml` under version control, with secrets referenced as `os.environ/NAME`. The platform stores profile → model-group mappings only (`control.model_profiles`).

### 4.1 Readable views

```sql
create view control.capabilities as
    select item_id as capability_id, version, pack_id, status, manifest, input_schema, output_schema, contract_hash
    from control.registry_item_versions where kind = 'capability';
create view control.tools as
    select item_id as tool_id, version, pack_id, status, manifest, input_schema, output_schema, contract_hash
    from control.registry_item_versions where kind = 'tool';
create view control.agents as
    select item_id as agent_id, version, pack_id, status, manifest, input_schema, output_schema, contract_hash
    from control.registry_item_versions where kind = 'agent';
```

---

## 5. Conversations and requests (`0003`)

```sql
create table runtime.conversations (
    conversation_id text primary key,                      -- conv_<ulid>
    tenant_id       text not null,
    subject_id      text not null,                         -- owner (IdP sub)
    channel         text not null,
    title           text not null default '',
    summary         text not null default '',              -- rolling summary of older turns
    summary_through text,                                  -- message_id the summary covers up to
    pending_clarification jsonb,                           -- PendingClarification or null
    status          text not null default 'open' check (status in ('open', 'closed')),
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now(),
    expires_at      timestamptz not null                   -- retention deadline
);
create index conversations_owner on runtime.conversations (tenant_id, subject_id, updated_at desc);
create index conversations_expiry on runtime.conversations (expires_at);

create table runtime.messages (
    message_id      text primary key,                      -- msg_<ulid>
    conversation_id text not null references runtime.conversations (conversation_id) on delete cascade,
    tenant_id       text not null,
    request_id      text,
    role            text not null check (role in ('user', 'assistant', 'system', 'tool')),
    content         text not null,                         -- already redacted per policy
    content_meta    jsonb not null default '{}',           -- citations, data refs, redaction report,
                                                           -- interpretation (02 §5.2)
    token_count     int,
    created_at      timestamptz not null default now()
);
create index messages_by_conversation on runtime.messages (tenant_id, conversation_id, created_at);

create table runtime.requests (
    request_id      text primary key,                      -- req_<ulid>
    tenant_id       text not null,
    subject_id      text not null,
    conversation_id text references runtime.conversations (conversation_id) on delete set null,
    channel         text not null,
    idempotency_key text,
    input_text      text not null,                         -- redacted
    input_meta      jsonb not null default '{}',           -- attachments, structured invocation, locale
    locale          text not null default 'en',
    status          text not null default 'received'
                    check (status in ('received','running','waiting_input','waiting_approval',
                                      'completed','failed','refused','cancelled','expired')),
    routing         jsonb,                                 -- RoutingDecision
    result          jsonb,                                 -- RequestOutput
    error           jsonb,                                 -- ErrorInfo
    registry_revision bigint not null,
    policy_revision text not null,
    trace_id        text not null,
    workflow_id     text,
    usage           jsonb not null default '{}',           -- UsageSummary
    created_at      timestamptz not null default now(),
    completed_at    timestamptz
);
-- Request-level idempotency: the same caller repeating the same key gets the same request.
create unique index requests_idempotency
    on runtime.requests (tenant_id, subject_id, idempotency_key) where idempotency_key is not null;
create index requests_owner on runtime.requests (tenant_id, subject_id, created_at desc);
create index requests_status on runtime.requests (tenant_id, status) where status in ('running','waiting_input','waiting_approval');

create table runtime.model_calls (
    model_call_id   text primary key,                      -- mdl_<ulid>
    tenant_id       text not null,
    request_id      text,
    workflow_id     text,
    task_id         text,
    agent_run_id    text,
    purpose         text not null check (purpose in ('intent','plan','agent','respond','summarize','embed','rerank','guard','eval')),
    profile         text not null,
    provider_model  text,                                  -- what the gateway actually used
    prompt_id       text,
    prompt_version  text,
    input_tokens    int,
    output_tokens   int,
    cached_tokens   int,
    cost_usd        numeric(14,6),
    latency_ms      int not null,
    status          text not null check (status in ('ok', 'error')),
    error_code      text,
    created_at      timestamptz not null default now()
);
create index model_calls_tenant_time on runtime.model_calls (tenant_id, created_at desc);
create index model_calls_request on runtime.model_calls (request_id);
```

All four tables: §2.1 RLS pattern.

---

## 6. Policy decisions and tool executions (`0004`, `0005`)

```sql
create table runtime.policy_decisions (
    decision_id     text primary key,                      -- pdn_<ulid>
    tenant_id       text not null,
    request_id      text,
    subject_id      text not null,
    action          text not null,
    resource_type   text not null,
    resource_id     text not null,
    allow           boolean not null,
    reasons         text[] not null default '{}',
    obligations     jsonb not null default '{}',
    policy_revision text not null,
    input_hash      text not null,                         -- sha256(canonical(PDP input)), hex
    opa_decision_id text,                                  -- OPA's own id when decision logging is on
    latency_ms      int not null,
    created_at      timestamptz not null default now()
);
create index policy_decisions_request on runtime.policy_decisions (tenant_id, request_id);
create index policy_decisions_denied  on runtime.policy_decisions (tenant_id, created_at desc) where not allow;

create table runtime.tool_executions (
    tool_execution_id text primary key,                    -- tex_<ulid>
    tenant_id       text not null,
    request_id      text,
    workflow_id     text,
    task_id         text,
    agent_run_id    text,
    tool_id         text not null,
    tool_version    text not null,
    capability_id   text not null,
    capability_version text not null,
    idempotency_key text not null,
    attempt         int  not null default 1,
    status          text not null
                    check (status in ('running','succeeded','failed','timeout','denied','deduplicated','cancelled')),
    args_hash       text not null,
    args_redacted   jsonb not null default '{}',
    result_ref      text,                                  -- out_<ulid> in runtime.task_outputs
    error           jsonb,
    policy_decision_id text references runtime.policy_decisions (decision_id),
    approval_id     text,
    duration_ms     int,
    started_at      timestamptz not null default now(),
    finished_at     timestamptz,
    unique (tenant_id, idempotency_key, attempt)
);
-- Fast path for the idempotency check: has this logical action already succeeded?
create unique index tool_executions_succeeded_once
    on runtime.tool_executions (tenant_id, idempotency_key) where status = 'succeeded';
-- ...and at most one attempt in flight, so a redelivered task cannot run the same action twice concurrently.
create unique index tool_executions_running_once
    on runtime.tool_executions (tenant_id, idempotency_key) where status = 'running';
create index tool_executions_request on runtime.tool_executions (tenant_id, request_id);
create index tool_executions_tool_time on runtime.tool_executions (tenant_id, tool_id, started_at desc);
```

The partial unique index `tool_executions_succeeded_once` is what makes duplicate-action protection a database guarantee rather than an application convention: two workers racing to record success for the same logical action cannot both commit.

Both tables: §2.1 RLS pattern.

---

## 7. Orchestration (`0006`; `task_outputs` in `0005`)

```sql
create table runtime.plans (
    plan_id         text primary key,                      -- plan_<ulid>
    tenant_id       text not null,
    request_id      text not null,
    source          text not null check (source in ('planner', 'workflow_manifest', 'direct', 'compound')),
    source_ref      text,                                  -- workflow id@version when source = workflow_manifest
    plan            jsonb not null,                        -- Plan, 02-contracts §9.2
    plan_hash       text not null,
    validation      jsonb not null default '{}',           -- PlanValidationReport
    revision_count  int  not null default 0,
    status          text not null default 'proposed'
                    check (status in ('proposed', 'validated', 'rejected', 'executed')),
    planner_profile text,
    prompt_version  text,
    created_at      timestamptz not null default now()
);
create index plans_request on runtime.plans (tenant_id, request_id);

create table runtime.workflow_runs (
    workflow_id     text primary key,                      -- wf_<ulid>
    tenant_id       text not null,
    request_id      text not null,
    plan_id         text not null references runtime.plans (plan_id),
    engine          text not null check (engine in ('inline', 'temporal')),
    temporal_run_id text,
    status          text not null default 'created'
                    check (status in ('created','validating','running','waiting_input','waiting_approval',
                                      'completed','failed','cancelled','expired')),
    principal_snapshot jsonb not null,                     -- PrincipalSnapshot, 02-contracts §3.2
    budgets         jsonb not null,
    counters        jsonb not null default '{}',
    parent_workflow_id text,
    depth           int  not null default 0,
    deadline_at     timestamptz not null,
    authz_expires_at timestamptz not null,                 -- after this, tasks fail closed
    started_at      timestamptz,
    finished_at     timestamptz,
    error           jsonb,
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now()
);
create index workflow_runs_request on runtime.workflow_runs (tenant_id, request_id);
create index workflow_runs_active  on runtime.workflow_runs (tenant_id, status)
    where status in ('created','validating','running','waiting_input','waiting_approval');

create table runtime.task_runs (
    workflow_id     text not null references runtime.workflow_runs (workflow_id) on delete cascade,
    task_id         text not null,
    tenant_id       text not null,
    capability_id   text not null,
    capability_version text not null,
    status          text not null default 'pending'
                    check (status in ('pending','ready','running','waiting_approval','succeeded',
                                      'failed','retry_scheduled','cancelled','skipped')),
    attempt         int  not null default 0,
    depends_on      text[] not null default '{}',
    input           jsonb not null default '{}',           -- resolved, redacted input
    output_ref      text,
    error           jsonb,
    approval_id     text,
    idempotency_key text,
    started_at      timestamptz,
    finished_at     timestamptz,
    next_retry_at   timestamptz,
    updated_at      timestamptz not null default now(),
    primary key (workflow_id, task_id)
);
create index task_runs_tenant on runtime.task_runs (tenant_id, workflow_id);

-- Task and tool outputs, stored once and referenced by id.
create table runtime.task_outputs (
    output_ref      text primary key,                      -- out_<ulid>
    tenant_id       text not null,
    workflow_id     text,
    task_id         text,
    content         jsonb,                                 -- null when stored externally
    content_uri     text,                                  -- object-store URI for payloads > 1 MiB
    content_hash    text not null,
    size_bytes      int  not null,
    classification  text not null default 'internal'
                    check (classification in ('public','internal','confidential','restricted')),
    tainted         boolean not null default false,        -- derived from untrusted content
    created_at      timestamptz not null default now(),
    expires_at      timestamptz not null,
    check (content is not null or content_uri is not null)
);
create index task_outputs_expiry on runtime.task_outputs (expires_at);

create table runtime.agent_runs (
    agent_run_id    text primary key,                      -- run_<ulid>
    tenant_id       text not null,
    request_id      text,
    workflow_id     text,
    task_id         text,
    agent_id        text not null,
    agent_version   text not null,
    status          text not null check (status in ('running','completed','failed','limit_exceeded','cancelled')),
    stop_reason     text check (stop_reason in ('final_answer','forced_final','no_progress','max_runtime',
                                                'output_invalid','context_failed','cancelled')),   -- 05 §8
    steps           int  not null default 0,
    tool_calls      int  not null default 0,
    tainted         boolean not null default false,
    usage           jsonb not null default '{}',
    error           jsonb,
    started_at      timestamptz not null default now(),
    finished_at     timestamptz
);
create index agent_runs_request on runtime.agent_runs (tenant_id, request_id);
```

All five tables: §2.1 RLS pattern.

---

## 8. Approvals (`0007`)

```sql
create table runtime.approval_requests (
    approval_id     text primary key,                      -- apr_<ulid>
    tenant_id       text not null,
    request_id      text not null,
    workflow_id     text not null,
    task_id         text not null,
    capability_id   text not null,
    capability_version text not null,
    action_summary  text not null,                         -- one human-readable sentence
    justification   text not null default '',
    payload         jsonb not null,                        -- the exact arguments, display-redacted
    payload_hash    text not null,                         -- 02-contracts §13.1
    consequences    jsonb not null default '[]',           -- material consequences shown to the approver
    requested_by    text not null,                         -- subject_id
    acting_agent    text,
    policy_rule     text not null,                         -- reason code that demanded approval
    approver_principals text[] not null,                   -- e.g. {role:approver}
    min_approvals   int  not null default 1 check (min_approvals between 1 and 3),
    status          text not null default 'pending'
                    check (status in ('pending','approved','rejected','expired','cancelled')),
    expires_at      timestamptz not null,
    created_at      timestamptz not null default now(),
    decided_at      timestamptz
);
create index approvals_pending on runtime.approval_requests (tenant_id, status, expires_at) where status = 'pending';
create index approvals_workflow on runtime.approval_requests (tenant_id, workflow_id, task_id);

create table runtime.approval_decisions (
    approval_decision_id text primary key,                 -- apd_<ulid>
    approval_id     text not null references runtime.approval_requests (approval_id) on delete cascade,
    tenant_id       text not null,
    approver_id     text not null,
    decision        text not null check (decision in ('approve', 'reject')),
    comment         text not null default '',
    payload_hash    text not null,                         -- the hash the approver was shown
    evidence        jsonb not null default '{}',           -- auth_time, acr, ip hash, user agent
    created_at      timestamptz not null default now(),
    unique (approval_id, approver_id)                      -- one decision per approver
);
```

Both tables: §2.1 RLS pattern. `payload` and `payload_hash` on `approval_requests` are immutable after insert — the repository exposes no update method for them, and a `BEFORE UPDATE` trigger is **not** used; the guarantee is the absent method plus a test (`test_approval_payload_is_immutable`).

---

## 9. Audit (`0001`)

```sql
create table audit.audit_events (
    event_id        text primary key,                      -- aud_<ulid>
    tenant_id       text not null,
    seq             bigint not null,                       -- per-tenant, gapless, starts at 1
    occurred_at     timestamptz not null default now(),
    event_type      text not null,                         -- catalogue in 02-contracts §16.2
    outcome         text not null check (outcome in ('success', 'failure', 'denied')),
    actor           jsonb not null,                        -- ActorChain
    subject_id      text,
    agent_id        text,
    tool_id         text,
    capability_id   text,
    target          jsonb not null default '{}',           -- {type, id}
    request_id      text,
    workflow_id     text,
    trace_id        text,
    policy_decision_id text,
    approval_id     text,
    details         jsonb not null default '{}',           -- redacted
    prev_hash       text not null,                         -- event_hash of seq-1; 64 zeros for seq 1
    event_hash      text not null,
    unique (tenant_id, seq)
);
create index audit_events_time on audit.audit_events (tenant_id, occurred_at desc);
create index audit_events_type on audit.audit_events (tenant_id, event_type, occurred_at desc);
create index audit_events_request on audit.audit_events (tenant_id, request_id);
```

RLS: §2.1 pattern for `aep_app` and `aep_control`, restricted to `for select` and `for insert` (two policies, no update or delete policy exists, so both are denied). `aep_auditor` gets a `for select using (true)` policy.

### 9.1 Hash chain

```
event_hash = sha256( prev_hash || canonical_json(event without event_hash) )   -- hex, lowercase
```

Insertion algorithm, inside one transaction:

1. `select pg_advisory_xact_lock(hashtextextended('audit:' || :tenant_id, 0));`
2. `select seq, event_hash from audit.audit_events where tenant_id = :t order by seq desc limit 1;`
3. Compute `seq = previous + 1`, `prev_hash`, `event_hash`; insert.

The advisory lock serialises writers per tenant so `seq` is gapless and the chain is linear. `aep audit verify --tenant <id>` recomputes the chain and exits non-zero at the first mismatch. The scaling path beyond one lock per event is recorded in ADR-013.

---

## 10. Knowledge (`0008`)

```sql
create table knowledge.sources (
    tenant_id       text not null,
    source_id       text not null,                         -- knowledge source manifest id
    source_version  text not null,
    loader          text not null default 'local_files' check (loader in ('local_files', 'push')),
    status          text not null default 'active' check (status in ('active', 'indexing', 'disabled')),
    index_version   int  not null default 1,
    embedding_profile text not null,
    document_count  int  not null default 0,
    quarantined_count int not null default 0,
    last_indexed_at timestamptz,
    acl_max_age_hours int,                                 -- push sources: aclSync.maxAgeHours (08 §8.3); null = permissions declared in the pack
    acl_synced_at   timestamptz,                           -- push sources: when the last complete synchronisation finished
    primary key (tenant_id, source_id),
    check (loader <> 'push' or acl_max_age_hours is not null)
);

create table knowledge.documents (
    document_id     text primary key,                      -- doc_<ulid>
    tenant_id       text not null,
    source_id       text not null,
    external_id     text not null,                         -- stable id in the source (path, URL, record id)
    kind            text not null default 'document' check (kind in ('document', 'approved_answer')),
    title           text not null,
    uri             text,
    version         text not null,                         -- source version label or content hash prefix
    content_hash    text not null,
    classification  text not null default 'internal'
                    check (classification in ('public','internal','confidential','restricted')),
    acl_principals  text[] not null,                       -- who may read; never empty
    questions       text[] not null default '{}',          -- approved answers: the questions it answers
    verified_by     text,                                  -- approved answers
    verified_at     date,                                  -- approved answers
    valid_until     date,                                  -- not retrieved after this date
    source_updated_at timestamptz,                         -- last change in the source system, shown in citations
    metadata        jsonb not null default '{}',
    status          text not null default 'active' check (status in ('active', 'quarantined', 'deleted')),
    status_reason   text,                                  -- for quarantined: 'broad_acl', 'no_text', 'parse_failed'
    last_seen_at    timestamptz not null default now(),    -- last upsert or ACL update; drives the sync sweep
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now(),
    unique (tenant_id, source_id, external_id),
    check (cardinality(acl_principals) > 0),
    check (kind <> 'approved_answer' or (verified_by is not null and verified_at is not null
           and valid_until is not null and cardinality(questions) between 1 and 10))
);
create index documents_seen on knowledge.documents (tenant_id, source_id, last_seen_at);

create table knowledge.chunks (
    chunk_id        text primary key,                      -- chk_<ulid>
    document_id     text not null references knowledge.documents (document_id) on delete cascade,
    tenant_id       text not null,
    source_id       text not null,
    ordinal         int  not null,
    heading_path    text not null default '',              -- 'Leave policy > Annual leave'
    content         text not null,                         -- the passage; a document's chunks partition its text
    page            int,                                   -- first page of the passage, when the parser knows
    token_count     int  not null,
    embedding       vector(1024) not null,
    tsv             tsvector not null,                     -- written by the provider with the 'english' configuration, see notes
    acl_principals  text[] not null,                       -- copied from the document for index-time filtering
    classification  text not null,
    index_version   int  not null default 1,
    suspected_injection boolean not null default false,
    created_at      timestamptz not null default now(),
    unique (document_id, ordinal, index_version)
);
create index chunks_embedding on knowledge.chunks using hnsw (embedding vector_cosine_ops);
create index chunks_tsv       on knowledge.chunks using gin (tsv);
create index chunks_acl       on knowledge.chunks using gin (acl_principals);
create index chunks_scope     on knowledge.chunks (tenant_id, source_id, index_version);

-- Binary documents accepted by the ingestion API and waiting for the worker's parser (02 §14.6).
create table knowledge.pending_documents (
    tenant_id       text not null,
    source_id       text not null,
    external_id     text not null,
    object_key      text not null,                         -- {tenant_id}/knowledge/{source_id}/{sha256}
    media_type      text not null,
    envelope        jsonb not null,                        -- the request body without the content
    status          text not null default 'accepted' check (status in ('accepted', 'failed')),
    reason          text,
    created_at      timestamptz not null default now(),
    primary key (tenant_id, source_id, external_id)
);

-- Thresholds of the relevance gate, per deployment (02 §14.7).
create table knowledge.calibrations (
    tenant_id         text not null,
    capability_id     text not null,
    embedding_profile text not null,                       -- '<profile name>@<version>'
    rerank_profile    text not null default '',            -- '' when the capability does not rerank
    min_similarity    real,
    min_relevance     real,
    answerable_cases  int  not null,
    unanswerable_cases int not null,
    kept_answerable   real not null,                       -- share of answerable cases at or above the threshold
    stopped_unanswerable real not null,                    -- share of unanswerable cases below it
    suite_versions    jsonb not null,                      -- { "<suite id>": "<version>" }
    calibrated_by     text not null,
    calibrated_at     timestamptz not null default now(),
    primary key (tenant_id, capability_id, embedding_profile, rerank_profile)
);
```

All five tables: §2.1 RLS pattern.

Notes for implementers:

- **One text-search configuration, on both sides.** The platform's documents and questions are English, so
  the index and the query both use PostgreSQL's built-in `english` configuration: stemming (`eligible` finds
  `eligibility`) and stop-word removal. The provider writes `tsv` as
  `setweight(to_tsvector('english', :keyword_head), 'B') || setweight(to_tsvector('english', :keyword_body), 'D')`
  — it is not a generated column because the head and body texts are not stored — and builds the query in SQL
  from the raw search text with the same configuration (05 §10.3). The application never tokenises, folds or
  stems search text itself: the first design folded the query in Python against an index PostgreSQL had
  tokenised differently, and the two could silently disagree.
- **`content` is a partition.** Chunks of a document do not overlap in `content`; the overlap that helps
  retrieval is part of the embedded and keyword-indexed text only. Joining neighbouring chunks in `ordinal`
  order therefore reproduces the document without repeats (05 §10.4).
- **Filtered vector search.** An HNSW index applies `WHERE` filters *after* the approximate scan, so a strict ACL filter can return fewer than the requested rows. Every retrieval transaction therefore runs `set local hnsw.iterative_scan = 'relaxed_order';` (pgvector ≥ 0.8), which keeps scanning until enough rows pass the filter.
- **Dimension is fixed at 1024.** Changing it is a re-index: add `index_version = n+1` rows with a new column or table, switch `knowledge.sources.index_version`, then drop the old rows (ADR-007). A new embedding profile version also needs a new calibration row (02 §14.7).
- **`acl_principals` is copied onto chunks** so the filter is a single-table predicate on the same row as the vector. `update_acl` rewrites a document's row and its chunks' copies in one transaction, without touching `embedding` or `tsv`.
- **Freshness is a predicate, not a job.** Retrieval joins `knowledge.sources` and requires
  `acl_max_age_hours is null or acl_synced_at >= now() - make_interval(hours => acl_max_age_hours)`; a pushed
  source that has stopped synchronising returns nothing from the moment it is too old, with no sweep to wait
  for. `valid_until` is checked the same way against `current_date`.
- **`pending_documents.envelope` holds the ACL as received**, not yet mapped; mapping happens when the worker
  ingests the document, with the source manifest then in force.

---

## 11. Memory, events, usage, evaluation, feedback (`0006`, `0009`–`0012`)

```sql
-- Explicit, user-visible preferences only. Nothing is written here implicitly.
create table runtime.user_preferences (
    tenant_id   text not null,
    subject_id  text not null,
    key         text not null check (key ~ '^[a-z][a-z0-9_.]{1,60}$'),
    value       jsonb not null,
    updated_at  timestamptz not null default now(),
    primary key (tenant_id, subject_id, key)
);

-- Transactional outbox. Rows are inserted in the same transaction as the state
-- change they describe and published afterwards by the worker's relay loop.
create table runtime.outbox (
    event_id     text primary key,                         -- evt_<ulid>
    tenant_id    text not null,
    event_type   text not null,
    payload      jsonb not null,                           -- EventEnvelope, 02-contracts §16.1
    created_at   timestamptz not null default now(),
    published_at timestamptz
);
create index outbox_unpublished on runtime.outbox (created_at) where published_at is null;
-- The progress stream (02-contracts §5.4) reads one request's events in order.
create index outbox_request on runtime.outbox (tenant_id, (payload->>'request_id'), created_at, event_id);

-- Daily rollup for cost dashboards and tenant budget checks.
create table runtime.usage_daily (
    tenant_id     text not null,
    day           date not null,
    capability_id text not null default '',
    profile       text not null default '',
    requests      int  not null default 0,
    model_calls   int  not null default 0,
    tool_calls    int  not null default 0,
    input_tokens  bigint not null default 0,
    output_tokens bigint not null default 0,
    cost_usd      numeric(14,6) not null default 0,
    primary key (tenant_id, day, capability_id, profile)
);

create table evals.evaluation_runs (
    run_id          text primary key,                      -- evr_<ulid>
    suite_id        text not null,
    suite_version   text not null,
    suite_type      text not null,
    release_id      text,                                  -- set when the run evaluated a candidate pack release
    mode            text not null check (mode in ('mock', 'live')),
    registry_revision bigint not null,
    git_sha         text not null,
    model_profiles  jsonb not null default '{}',           -- {profile: provider_model}
    prompt_versions jsonb not null default '{}',           -- {prompt_id: version}
    metrics         jsonb not null,                        -- {metric: value}
    gates           jsonb not null,                        -- [{metric, op, threshold, actual, passed}]
    passed          boolean not null,
    baseline_run_id text references evals.evaluation_runs (run_id),
    case_count      int not null,
    report_uri      text,
    started_at      timestamptz not null,
    finished_at     timestamptz not null
);
create index evaluation_runs_suite on evals.evaluation_runs (suite_id, finished_at desc);
create index evaluation_runs_release on evals.evaluation_runs (release_id) where release_id is not null;
```

```sql
-- One rating per request, by its owner (02-contracts §5.9).
create table runtime.request_feedback (
    tenant_id   text not null,
    request_id  text not null references runtime.requests (request_id) on delete cascade,
    subject_id  text not null,
    rating      text not null check (rating in ('up', 'down')),
    reason      text check (reason in ('wrong_understanding', 'wrong_answer', 'incomplete', 'too_slow', 'other')),
    comment     text check (char_length(comment) <= 500),       -- redacted before insert
    created_at  timestamptz not null default now(),
    updated_at  timestamptz not null default now(),
    primary key (tenant_id, request_id)
);

-- The review queue (06 §6.5). One row per distinct question per tenant. No message text is stored:
-- the text is read from requests.input_text through sample_request_id while it still exists.
create table runtime.understanding_reviews (
    review_id         text primary key,                    -- urv_<ulid>
    tenant_id         text not null,
    text_hash         text not null,                       -- sha256 of the folded request text
    locale            text not null,
    sample_request_id text not null,                       -- the most recent request with this text
    reasons           text[] not null,                     -- unknown_intent, ambiguous_intent, fallback_intent,
                                                           -- degraded, not_answered, feedback_down, sampled,
                                                           -- compound, plan_rejected
    occurrences       int  not null default 1,
    routed_intent     text,                                -- what the platform chose, if anything
    nearest_intent    text,                                -- nearest example's intent at collection time
    nearest_similarity real,
    pack_id           text,                                -- pack of nearest_intent; null when none
    status            text not null default 'open' check (status in ('open', 'labelled', 'dismissed')),
    expected_intent   text,                                -- the reviewer's label: an intent id or 'none'
    note              text check (char_length(note) <= 500),
    labelled_by       text,
    labelled_at       timestamptz,
    exported_at       timestamptz,
    first_seen_at     timestamptz not null default now(),
    last_seen_at      timestamptz not null default now(),
    unique (tenant_id, text_hash)
);
create index understanding_reviews_queue on runtime.understanding_reviews (tenant_id, status, occurrences desc);

-- How far the hourly collector has read each tenant's requests.
create table runtime.understanding_review_state (
    tenant_id         text primary key,
    collected_through timestamptz not null
);
```

`user_preferences`, `outbox`, `usage_daily`, `request_feedback`, `understanding_reviews`,
`understanding_review_state`: §2.1 RLS pattern. `evals.evaluation_runs` is platform-level, no RLS; evaluation suite *definitions* live in `control.registry_item_versions` with `kind = 'evaluation_suite'`.

---

## 12. Grants

Run at the end of every migration (idempotent):

```sql
grant usage on schema control, runtime, knowledge, audit, evals
    to aep_app, aep_control, aep_ops, aep_auditor;

-- runtime request path
grant select, insert, update, delete on all tables in schema runtime, knowledge to aep_app;
grant select on all tables in schema control to aep_app;
grant select, insert on audit.audit_events to aep_app;

-- control plane
grant select, insert, update, delete on all tables in schema control to aep_control;
grant select on all tables in schema runtime to aep_control;
grant select, insert on audit.audit_events to aep_control;
grant select, insert on all tables in schema evals to aep_control;

-- maintenance
grant select, insert, update, delete on all tables in schema runtime, knowledge to aep_ops;
grant select on all tables in schema control, audit to aep_ops;
grant select, insert on all tables in schema evals to aep_ops;

-- auditors
grant select on audit.audit_events, runtime.policy_decisions,
                runtime.approval_requests, runtime.approval_decisions to aep_auditor;

-- Nobody but the migrator may change audit history.
revoke update, delete, truncate on audit.audit_events from aep_app, aep_control, aep_ops, aep_auditor;
```

---

## 13. Retention

Enforced by the worker's daily `retention_sweep` job (role `aep_ops`), configurable per tenant in `tenants.settings.retention`. Decision record: ADR-009.

| Data | Default | Mechanism |
|---|---|---|
| `runtime.conversations`, `runtime.messages` | 30 days after last update | Delete where `expires_at < now()`; messages cascade |
| `runtime.requests` (`input_text`, `result`) | 90 days | Null out `input_text`, `result`; keep the row for metrics |
| `runtime.task_outputs` | 30 days | Delete where `expires_at < now()` and delete the object at `content_uri` |
| `runtime.tool_executions.args_redacted` | 90 days | Set to `'{}'` |
| `runtime.model_calls` | 400 days | Delete |
| `runtime.policy_decisions` | 400 days | Delete |
| `runtime.approval_*` | 7 years | Never swept automatically |
| `audit.audit_events` | 7 years | Never swept by the platform; export to WORM storage, then archive by partition |
| `knowledge.documents`, `knowledge.chunks` | Until the source deletes the document | Deletion propagates within one ingestion cycle, or at the `sync` call that closes a pushed pass (02 §14.6) |
| `knowledge.pending_documents` and their stored objects | Until parsed | Row and object deleted on success; a `failed` row is deleted after 7 days |
| `knowledge.calibrations` | Until replaced | Overwritten by the next `aep knowledge calibrate --apply` for the same key |
| `runtime.user_preferences` | Until the user deletes them | `DELETE /v1/me/preferences` |
| `runtime.request_feedback` | 90 days | Null out `comment` (user text); keep the rating and reason for metrics |
| `runtime.understanding_reviews` | 180 days after `last_seen_at` | Delete. Holds no message text; an item whose sample request has expired shows no text. |

User deletion request (`DELETE /v1/conversations/{id}` or a full subject erasure): conversations, messages, preferences and the subject's feedback rows are deleted immediately, and review items whose sample request belonged to the subject lose their sample (the text can no longer be shown); audit events keep the pseudonymous `subject_id` and are not erased (legal-obligation basis), which is why audit `details` must never contain message content.

Production hardening, out of scope for the first release: monthly range partitioning of `audit.audit_events`, `runtime.messages`, `runtime.tool_executions` and `runtime.model_calls` so retention becomes `DROP PARTITION`.

---

## 14. Entity overview

```mermaid
erDiagram
    TENANTS ||--o{ ROLE_BINDINGS : grants
    TENANTS ||--o{ TENANT_PACKS : enables
    DOMAIN_PACKS ||--o{ DOMAIN_PACK_RELEASES : has
    DOMAIN_PACK_RELEASES ||--o{ REGISTRY_ITEM_VERSIONS : contains
    TENANTS ||--o{ CONVERSATIONS : owns
    CONVERSATIONS ||--o{ MESSAGES : contains
    CONVERSATIONS ||--o{ REQUESTS : receives
    REQUESTS ||--o{ PLANS : produces
    PLANS ||--|| WORKFLOW_RUNS : executes_as
    WORKFLOW_RUNS ||--o{ TASK_RUNS : schedules
    TASK_RUNS ||--o{ TOOL_EXECUTIONS : invokes
    TASK_RUNS ||--o| APPROVAL_REQUESTS : may_wait_on
    APPROVAL_REQUESTS ||--o{ APPROVAL_DECISIONS : receives
    TOOL_EXECUTIONS }o--|| POLICY_DECISIONS : authorized_by
    TASK_RUNS ||--o| TASK_OUTPUTS : yields
    REQUESTS ||--o{ MODEL_CALLS : costs
    KNOWLEDGE_SOURCES ||--o{ DOCUMENTS : indexes
    DOCUMENTS ||--o{ CHUNKS : split_into
```

Mapping to the minimum entity list in the specification (§14):

| Spec entity | Here |
|---|---|
| `tenants` | `control.tenants` |
| `users`, `groups`, `roles` | Owned by Keycloak. The platform stores only `subject_id` references and `control.role_bindings`. |
| `agent_identities` | `control.agent_identities` |
| `capabilities` / `capability_versions`, `agents` / `agent_versions`, `tools` / `tool_versions` | `control.registry_item_versions` (one polymorphic table) + the views in §4.1 |
| `domain_packs`, `domain_pack_releases` | same names |
| `model_profiles` | `control.model_profiles` |
| `provider_configs` | `deploy/litellm/config.yaml` (version-controlled, secret references only) |
| `policies`, `policy_decisions` | `control.policy_bundles` (+ Rego files in git), `runtime.policy_decisions` |
| `conversations`, `messages` | same names |
| `workflow_runs`, `task_runs`, `plans`, `tool_executions` | same names |
| `approval_requests`, `approval_decisions` | same names |
| `knowledge_sources`, `knowledge_documents` | `knowledge.sources`, `knowledge.documents`, `knowledge.chunks` |
| `evaluation_suites`, `evaluation_runs` | registry item of kind `evaluation_suite`, `evals.evaluation_runs` |
| `audit_events` | `audit.audit_events` |
