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
| `aep_control` | LOGIN, **no** BYPASSRLS | Control-plane modules (`registry`, `admin`) | DML on `control` except DELETE on `control.tenants` (a tenant row is never deleted, §3); INSERT+SELECT on `audit`; SELECT on `runtime` |
| `aep_ops` | LOGIN, **BYPASSRLS** | Worker maintenance jobs only (retention sweeps, usage rollups, cross-tenant evaluation) — and only for statements that must span tenants; a job that works tenant by tenant opens a tenant session for each | DML on `runtime`, `knowledge`; SELECT on `control`, `audit` |
| `aep_purge` | LOGIN, **no** BYPASSRLS | `aep tenants purge` only, from a one-off job (04 §5.2). Every tenant-scoped table has a policy for it (§2.1) that lets it reach the rows of the tenant its session is set to — and only while that tenant is `offboarding`, past its grace period, and carries a purge authorisation the control plane wrote. Holding this role's credential is therefore not enough to delete anything | SELECT and DELETE on the row-secured tables of `TENANT_DATA_MAP` that a purge deletes, `audit.audit_events` among them: the only role that can delete an audit row. SELECT on the columns of `control.tenants` that `purge_allowed` reads (`tenant_id`, `status`, `purge_after`, `purge_authorised`), of its own session's row only — not the tenant's settings. No INSERT, no UPDATE, nothing on a table without a row policy |
| `aep_auditor` | LOGIN | The audit export to a SIEM. It reads every tenant's audit records, so it is an operator's role: a tenant's own auditor uses the audit API, never this | SELECT on `audit`, `runtime.policy_decisions`, `runtime.approval_*`, `runtime.proposed_actions`, `runtime.guard_findings` (§12) |

Why three application roles: a bug or SQL injection on the request path (`aep_app`) cannot alter the registry, role bindings or policy bundles, because that role has no write privilege on `control`. This is the database half of "the LLM may recommend; only deterministic platform code may authorize".

`aep_ops`, `aep_auditor` and `aep_migrator` cross tenants. They exist for jobs; the conditions under which a
person uses one are in 04 §5.3. No request, tool, agent or pack code can obtain any of them: the application
holds their connection strings only in the worker's job runner and the migration job. `aep_purge` does not
cross tenants, and its connection string is held by no running service at all: outside `dev` and `test` it
is supplied to the one-off job that runs an authorised purge, and to nothing else.

Why a role of its own for the purge: someone must be able to delete a departed tenant's audit rows and
control records, and it should not be the worker's standing maintenance role, which runs every night.

Connection settings (see 02-contracts §19): `AEP_DB_RUNTIME_URL`, `AEP_DB_CONTROL_URL`, `AEP_DB_OPS_URL`, `AEP_DB_MIGRATIONS_URL`, `AEP_DB_PURGE_URL`.

---

## 2. Conventions

| Topic | Rule |
|---|---|
| Primary keys | `text`, prefixed ULID generated in the application (`req_01JE…`). Prefix table in 02-contracts §2. |
| Enumerations | `text` + `CHECK` constraint. Never a Postgres `ENUM` type (painful to migrate). |
| Timestamps | `timestamptz`, UTC, default `now()`. The application sets `updated_at` explicitly; there are no triggers. |
| JSON | `jsonb`. Every `jsonb` column's shape is defined in 02-contracts and validated by a Pydantic model before insert. |
| Tenant key | Every tenant-scoped table has `tenant_id text not null` as a real column (never only inherited through a foreign key), an index starting with `tenant_id`, RLS enabled **and forced**, and an entry in `TENANT_DATA_MAP` (02 §21.6) saying what a tenant's purge does with it. `aep isolation audit` reads the catalogue and fails when any of the four is missing (04 §5.4). |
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
    using      (tenant_id = nullif(current_setting('app.tenant_id', true), ''))
    with check (tenant_id = nullif(current_setting('app.tenant_id', true), ''));

-- The purge role: the same tenant, and only when that tenant may be purged.
create policy tenant_purge on <t>
    for all to aep_purge
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '') and control.purge_allowed(tenant_id));
```

```sql
-- Defined once, in migration 0001. Runs with its caller's rights — never SECURITY DEFINER —
-- and the purge role can read only the tenant row of its own session (§3).
create function control.purge_allowed(t text) returns boolean language sql stable as $$
    select exists (
        select 1 from control.tenants
        where tenant_id = t
          and status = 'offboarding'
          and purge_after <= now()
          and (purge_authorised ->> 'at')::timestamptz > now() - interval '7 days')
$$;
```

Those two policies per table, and no other. PostgreSQL combines permissive policies with OR, so one more
policy that is true for everyone would undo these without removing them; the isolation audit therefore
fails any policy on a tenant-scoped table whose `using` — and `with check`, where it has one — does not
compare `tenant_id` with the tenant setting in exactly the form above,
`tenant_id = nullif(current_setting('app.tenant_id', true), '')`; a bare `current_setting(…)` comparison
fails it too (why, below). The exceptions are a short list in code (`POLICY_EXCEPTIONS`), each with its
reason: `tenant_control_read` on `control.tenants` and `service_client_lookup` on `control.service_clients`
(§3) — read policies only: the control plane reads the list of tenants and the request path looks a machine
up before it knows its tenant, while writing either table is held to the session's tenant; and
`auditor_read`, `for select to aep_auditor using (true)`, on `audit.audit_events` and on
the runtime tables that role is granted (§12) — the operator's export reads every tenant's records, which
is why that role is governed as it is (04 §5.3).

The second policy is what makes the purge role safe to exist. A session can set any tenant it likes; what
it cannot do is make `purge_allowed` true. That takes a tenant row that says `offboarding`, a grace period
that has passed, and an authorisation written on the row when a second operator confirmed the purge — all
three written by the control plane, none writable by this role.

Migrations do not write these policies by hand. `rls(table, *, auditor_read=False)` in
`aep/migrations/_helpers.py` emits both — and, with `auditor_read=True`, the export role's read policy for a
table §12 grants it. On a table of `control` the first policy still says `for all`: the request-path role's
grants there are read-only (§12), so the policy gives it nothing more than `select`.

**The platform's own rows.** Some records belong to no tenant — a rejected token, a registry transition, a
model call made to build a shared index — and are stored under the reserved tenant `_platform`, by the same
row policy as anything else. Two sessions can write them, and no request can choose either:
`control_session("_platform")`, for a control-plane change, whose audit event commits with the change; and
`platform_session()`, on the request-path role, for what the runtime records on its own account
(`auth.denied`, a system model call). `tenant_session` refuses `_platform`, so a tenant id that came out of
a token can never select it. An event written to a tenant's trail *and* under `_platform` is two rows in
two transactions: the tenant's first, with the change it describes; the platform's copy once that has
committed (`AuditEmitter.emit_platform`). If the second write fails it is logged and counted, and the
tenant's own trail is complete without it.

Why the `nullif`: `current_setting('app.tenant_id', true)` returns `NULL` when the setting was never
defined — but `''` on a pooled connection where an earlier transaction set it, because PostgreSQL keeps the
name defined for the rest of the session. Compared bare, `''` would admit a row whose `tenant_id` is `''`.
`nullif(…, '')` turns both into `NULL`, the comparison is `NULL`, and a session that forgot to set the tenant
sees **zero rows** and can insert **nothing** — the failure mode is closed, not open.

The application sets the tenant at the start of every transaction, through the session functions of
`aep.storage.session` — `tenant_session`, `control_session`, `platform_session` and `purge_session`; the
fifth, `ops_session`, is the bypass role's and sets none. Every session function takes the `Engines` as its
first argument — `tenant_session(engines, tenant_id)` — and the documents write `tenant_session(tenant_id)`
for short; the container of WP-1.1 holds the engines.

```sql
select set_config('app.tenant_id', :tenant_id, true);   -- true = transaction-local
```

Transaction-local scope is deliberate: it is safe with pooled connections (including PgBouncer transaction mode) because the value cannot leak into the next request that reuses the connection.

RLS is the **second** line of defence. The first is that every repository method takes `tenant_id` as an explicit argument and puts it in the `WHERE` clause. Both are required; neither is trusted alone (spec §14).

Four rules keep the second line whole. They are properties of the database, so the isolation audit checks them there:

1. **No role switching inside a session, and nothing to switch to.** The application never issues `SET ROLE` or `SET SESSION AUTHORIZATION`, and `aep_app`, `aep_control` and `aep_purge` are members of no other role — a membership in `aep_ops` would be a bypass one `SET ROLE` away. Row policies here differ by role, and two fixed PostgreSQL defects (2023, 2024) applied the wrong policy when a query planned under one role ran under another.
2. **No function that runs with its owner's rights.** Nothing in the platform's schemas is `SECURITY DEFINER`.
3. **A view over a tenant-scoped table is created `with (security_invoker = true)`**, so it applies the caller's policies and not its owner's. The views of §4.1 read a global table and need nothing.
4. **PostgreSQL 16.5 or later.** Migration 0001 asserts `server_version_num >= 160005`.

What row security does not cover, and what stands in for it: `TRUNCATE` (no application role is granted it); uniqueness and foreign-key checks, which can reveal that a value exists (every primary key is an opaque id, and no unique constraint spans tenants on a value a caller chooses); and the bypass role (§1.2).

### 2.2 Migration files

| Revision | File | Content (section of this document) | Work package |
|---|---|---|---|
| 0001 | `0001_base.py` | Schemas, §3 tenants, role bindings, service clients, subject locks, administrative changes, subject records; §9 audit | WP-0.3 |
| 0002 | `0002_registry.py` | §4 packs, registry, tenant bindings, model profiles, policy bundles | WP-1.3 |
| 0003 | `0003_runtime_core.py` | §5 conversations, messages, requests, model calls | WP-2.1 |
| 0004 | `0004_policy_decisions.py` | §6 `runtime.policy_decisions`, with the stored input; `control.domain_pack_releases.policy_hash` | WP-3.1 |
| 0005 | `0005_tool_executions.py` | §6 `runtime.tool_executions`, §7 `runtime.task_outputs` | WP-3.2 |
| 0006 | `0006_orchestration.py` | §7 plans, workflow runs, task runs, agent runs; §11 `runtime.outbox` | WP-4.2 |
| 0007 | `0007_approvals.py` | §8 approvals, approval views, notifications, proposed actions | WP-5.1 |
| 0008 | `0008_knowledge.py` | §10 knowledge; §11 `runtime.guard_findings` | WP-6.1 |
| 0009 | `0009_preferences.py` | §11 `runtime.user_preferences` | WP-6.3 |
| 0010 | `0010_evals.py` | §11 `evals.evaluation_runs`, `evals.evaluation_cases` | WP-7.2 |
| 0011 | `0011_usage.py` | §11 `runtime.usage_daily` | WP-7.3 |
| 0012 | `0012_understanding.py` | §11 `runtime.request_feedback`, `runtime.understanding_reviews`, `runtime.understanding_review_state` | WP-7.5 |
| 0013 | `0013_quality.py` | §11 `runtime.answer_reviews`, `runtime.answer_review_verdicts`, `runtime.quality_review_state` | WP-7.9 |
| 0014 | `0014_evaluators.py` | §11 `runtime.evaluator_results`, `evals.judge_validations` | WP-7.10 |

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
-- A row is never deleted: a purged tenant stays as a tombstone so that its id
-- is never given to anyone else (04 §5.2).
create table control.tenants (
    tenant_id       text primary key
                    check (tenant_id = '_platform' or tenant_id ~ '^[a-z0-9][a-z0-9_-]{1,62}$'),
    idp_org_id      text unique,                       -- Keycloak organization UUID, informational
    display_name    text        not null,
    status          text        not null default 'provisioning'
                    check (status in ('provisioning', 'active', 'suspended', 'offboarding', 'purged')),
    status_reason   text        not null default '',
    status_changed_by text,
    status_changed_at timestamptz not null default now(),
    purge_after     timestamptz,                       -- set on entering 'offboarding'
    purge_authorised jsonb,                            -- {change_id, requested_by, confirmed_by, at}: written when a
                                                       -- second operator confirms the purge (02 §21.6)
    provisioning    jsonb       not null default '[]', -- the checklist: [{step, ok, detail}] (02 §21.6)
    data_residency  text        not null default 'any', -- 'any' or the region of the cell it lives in (04 §5.1)
    settings        jsonb       not null default '{}',  -- TenantSettings, 02-contracts §3.4
    settings_version int        not null default 1,     -- If-Match for a settings change (02 §21.3)
    bindings_version int        not null default 1,     -- base_version for a binding change (02 §21.2)
    system          boolean     not null default false, -- '_platform', the evaluation and canary tenants
    -- Two people, in the database too: whoever holds the control plane's credential cannot
    -- write an authorisation that one person asked for and confirmed.
    constraint purge_two_people check (
        purge_authorised is null
        or purge_authorised ->> 'requested_by' <> purge_authorised ->> 'confirmed_by'),
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now()
);

-- The reserved pseudo-tenant for platform-level audit events (registry approvals,
-- kill switch, tenant life). The tenant resolver rejects it, so no user can ever resolve to it.
insert into control.tenants (tenant_id, display_name, status, system)
    values ('_platform', 'Platform', 'active', true);

alter table control.tenants enable row level security;
alter table control.tenants force  row level security;
-- The runtime role sees only its own tenant row.
create policy tenant_self on control.tenants
    for select to aep_app
    using (tenant_id = nullif(current_setting('app.tenant_id', true), ''));
-- The control-plane role reads the list of tenants, and writes only the row of the
-- tenant its session names: creating a tenant is done in that tenant's own session.
create policy tenant_control_read on control.tenants
    for select to aep_control using (true);
create policy tenant_control_insert on control.tenants
    for insert to aep_control
    with check (tenant_id = nullif(current_setting('app.tenant_id', true), ''));
create policy tenant_control_update on control.tenants
    for update to aep_control
    using (tenant_id = nullif(current_setting('app.tenant_id', true), ''))
    with check (tenant_id = nullif(current_setting('app.tenant_id', true), ''));
-- The purge role reads the one row of its own session, to learn whether it may delete (§2.1).
create policy tenant_purge_read on control.tenants
    for select to aep_purge
    using (tenant_id = nullif(current_setting('app.tenant_id', true), ''));

-- Maps a principal of the tenant onto a platform permission.
-- principal is 'role:<name>', 'group:<path within the organization>' or
-- 'service:<client id>'. permission may end in '.*'.
-- A row seeded by a pack cannot be deleted by a tenant, only suppressed: it then
-- grants nothing and stays suppressed when the pack is upgraded (02 §21.2).
create table control.role_bindings (
    tenant_id   text not null references control.tenants (tenant_id) on delete restrict,
    principal   text not null check (principal ~ '^(role|group|service):.+'),
    permission  text not null,
    source      text not null default 'pack' check (source in ('pack', 'tenant_admin', 'platform')),
    pack_id     text,
    status      text not null default 'active' check (status in ('active', 'suppressed')),
    changed_by  text not null default 'system:pack',
    changed_at  timestamptz not null default now(),
    created_at  timestamptz not null default now(),
    primary key (tenant_id, principal, permission),
    check (status = 'active' or source in ('pack', 'platform'))   -- a tenant's own row is removed, not suppressed
);
create index role_bindings_lookup on control.role_bindings (tenant_id, principal);
-- RLS pattern §2.1, plus: aep_app may only SELECT.

-- Machine callers. A service token is accepted only for a client registered here,
-- and only for the one tenant it is registered to (04 §3.8). Looked up before a
-- tenant is known, so every row is readable; written only in the session of the
-- tenant it belongs to, so a client never moves to another tenant.
create table control.service_clients (
    client_id   text primary key check (client_id ~ '^[a-z0-9][a-z0-9_-]{1,62}$'),
    tenant_id   text not null references control.tenants (tenant_id) on delete restrict,
    purpose     text not null,
    status      text not null default 'active' check (status in ('active', 'disabled')),
    changed_by  text not null,
    changed_at  timestamptz not null default now(),
    created_at  timestamptz not null default now()
);
create index service_clients_tenant on control.service_clients (tenant_id);
alter table control.service_clients enable row level security;
alter table control.service_clients force  row level security;
create policy service_client_lookup on control.service_clients
    for select to aep_app, aep_control using (true);
create policy service_client_write on control.service_clients
    for insert to aep_control
    with check (tenant_id = nullif(current_setting('app.tenant_id', true), ''));
create policy service_client_update on control.service_clients
    for update to aep_control
    using (tenant_id = nullif(current_setting('app.tenant_id', true), ''))
    with check (tenant_id = nullif(current_setting('app.tenant_id', true), ''));
create policy service_client_delete on control.service_clients
    for delete to aep_control
    using (tenant_id = nullif(current_setting('app.tenant_id', true), ''));

-- An account stopped inside the platform. Checked on every request and before
-- every durable task; needs nothing from the identity provider (04 §3.7).
create table control.subject_locks (
    lock_id     text primary key,                        -- slk_<ulid>
    tenant_id   text not null references control.tenants (tenant_id) on delete restrict,
    subject_id  text not null,
    reason      text not null,
    source      text not null check (source in ('admin', 'operator', 'identity_provider')),
    locked_by   text not null,
    locked_at   timestamptz not null default now(),
    lifted_by   text,
    lifted_at   timestamptz,
    lift_reason text,
    check (lifted_by is null or lifted_by <> locked_by)   -- the locker is not the unlocker
);
create unique index subject_locks_active on control.subject_locks (tenant_id, subject_id)
    where lifted_at is null;
-- RLS pattern §2.1; aep_app may only SELECT.

-- A change to who may do what, or to a security setting, held until a second
-- person confirms it (02 §21.3).
create table control.admin_changes (
    change_id    text primary key,                       -- chg_<ulid>
    tenant_id    text not null references control.tenants (tenant_id) on delete restrict,
    kind         text not null check (kind in ('role_bindings', 'settings', 'pack_enable', 'tenant_purge')),
    change       jsonb not null,                         -- the change as requested; masked when closed (02 §21.3)
    summary      jsonb not null,                         -- what a confirmer is shown, computed by the platform
    payload_hash text not null,
    base_version int  not null,
    status       text not null default 'pending'
                 check (status in ('pending', 'applied', 'rejected', 'cancelled', 'expired', 'superseded')),
    requested_by text not null,
    requested_at timestamptz not null default now(),
    expires_at   timestamptz not null,
    decided_by   text,
    decided_at   timestamptz,
    comment      text not null default '',
    check (decided_by is null or decided_by <> requested_by or status = 'cancelled')
);
create index admin_changes_pending on control.admin_changes (tenant_id, requested_at)
    where status = 'pending';
-- RLS pattern §2.1; aep_app may only SELECT.

-- What the platform has seen of each caller: enough to narrow running work when
-- roles change and to answer "who holds this" (02 §21.4). Not a directory.
create table runtime.subjects (
    tenant_id     text not null,
    subject_id    text not null,
    subject_type  text not null check (subject_type in ('user', 'service')),
    username      text,                                  -- removed with the row by a subject erasure
    roles         text[] not null default '{}',          -- of the most recent token
    groups        text[] not null default '{}',
    attributes    jsonb  not null default '{}',
    first_seen_at timestamptz not null default now(),
    last_seen_at  timestamptz not null default now(),    -- when those roles were last observed
    primary key (tenant_id, subject_id)
);
create index subjects_roles on runtime.subjects using gin (roles);
-- RLS pattern §2.1.
```

`control.role_bindings`, `control.subject_locks` and `control.admin_changes` get the two policies of §2.1
from `rls()`, exactly as every other tenant table does: `tenant_isolation` is `for all` to `aep_app` and
`aep_control`, and because `aep_app` holds only SELECT on `control` (§12) it can read these rows and not
write them — no separate `for select` policy is created. `runtime.subjects` gets the same policies and is
written from the request path. `control.tenants` and `control.service_clients` carry their own policies
(above): the control role reads every row — and the request path every service client, which it looks up
before it knows the tenant — but writes only the row of the tenant its session names, `insert` and `update`
both, under the same comparison as every tenant policy. Creating a tenant is done in that tenant's own session;
a service client can never be moved to another tenant. The two read policies are the isolation audit's
exceptions (`POLICY_EXCEPTIONS`); `control.service_clients` is deleted at a purge by the control plane, not the
purge role (`PURGED_BY_CONTROL_PLANE`), which is granted nothing on it.

Every foreign key to `control.tenants` says `on delete restrict`, not `cascade` (here and in §4): a tenant
row is never deleted — no role holds DELETE on it (§12) — and a delete by anyone who could bypass that fails
while the tenant still has rows, instead of taking its bindings, locks and held changes with it.

The two `check` constraints on who decided are the database's copy of a rule the application enforces first:
the person who locked does not unlock, and the person who asked does not confirm.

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
```

`tenant_packs` and `tenant_capability_overrides` get the §2.1 RLS pattern (`aep_app` select-only). The other tables in this section are global and have no RLS; `aep_app` may only `SELECT` them.

Which of these carry a tenant: `tenant_packs` and `tenant_capability_overrides`, and only those. They are in `TENANT_DATA_MAP` (a purge deletes their rows) and their writes go through `control_session(tenant_id)`. Every other table here — packs, releases, items, transitions, the revision counter, agent identities, model profiles, policy bundles — belongs to the platform, has no `tenant_id`, and is written through `control_session("_platform")` when its change is audited.

An item version is stored once. `(kind, item_id, version)` is the primary key, and an item carries the status of its release (08 §9), so two releases cannot both hold the same item version: a release whose item is already registered at that version — by any release, of any status — is refused at submission (`409 conflict.state`, reason `item_version_exists`), and a pack author raises the item's version with the release. A refused or rejected release keeps its item versions: they are not reused.

`domain_packs.trust_tier` is the tier of the pack's active release; each release records the tier its review granted in its own `trust_tier` (the value the submission asked for until the review decides).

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
    summary_taint   jsonb not null default '{}',           -- Taint, on once the summary absorbs a tainted turn (02 §20.7)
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
                                                           -- interpretation (02 §5.2); `taint` on an assistant
                                                           -- message a tainted request produced (02 §20.7)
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
    origin          text not null default 'text'           -- who chose the values: 02-contracts §3.3
                    check (origin in ('text', 'invoke', 'proposal', 'service')),
    confirm_requested boolean not null default false,      -- body `options.confirm`
    initial_taint   jsonb not null default '{}',           -- Taint the request started with: a proposal's, or the
                                                           -- conversation's when routing acts on wording a model wrote.
                                                           -- Written with `routing`, before anything runs (05 §2.3)
    idempotency_key text,
    input_text      text not null,                         -- redacted
    input_meta      jsonb not null default '{}',           -- attachments, structured invocation, locale
    locale          text not null default 'en',
    timezone        text not null default 'UTC',           -- IANA name; a worker resuming the request needs it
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
    run_deadline_at timestamptz,                           -- for a request served in the API process: when its run must
                                                           -- have ended (start + its max_runtime_seconds). Null for one
                                                           -- handed to the durable engine. Read by the janitor and by the
                                                           -- per-subject cap (05 §2.2 step 9, §14)
    completed_at    timestamptz
);
-- Request-level idempotency: the same caller repeating the same key gets the same request.
create unique index requests_idempotency
    on runtime.requests (tenant_id, subject_id, idempotency_key) where idempotency_key is not null;
create index requests_owner on runtime.requests (tenant_id, subject_id, created_at desc);
create index requests_status on runtime.requests (tenant_id, status) where status in ('running','waiting_input','waiting_approval');
-- A request's later siblings in its conversation: the "nothing since" test of a typed confirmation, 02 §13.4.
create index requests_conversation on runtime.requests (tenant_id, conversation_id, created_at);

create table runtime.model_calls (
    model_call_id   text primary key,                      -- mdl_<ulid>
    tenant_id       text not null,
    request_id      text,
    workflow_id     text,
    task_id         text,
    agent_run_id    text,
    purpose         text not null check (purpose in ('intent','plan','agent','respond','summarize','embed','rerank','guard','eval','query')),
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
    content_ref     text,                                  -- object key of the captured exchange; set only under
                                                           -- content_capture: reference (02 §15); nulled when the object is deleted
    content_expires_at timestamptz,
    created_at      timestamptz not null default now()
);
create index model_calls_tenant_time on runtime.model_calls (tenant_id, created_at desc);
create index model_calls_request on runtime.model_calls (request_id);
```

All four tables: §2.1 RLS pattern.

---

## 6. Policy decisions and tool executions (`0004`, `0005`)

```sql
-- The hash of the policy file a release ships, compared at activation with the running bundle's
-- `pack_policies` (04 §4.2); null when the release ships none. Added by 0004: a release is immutable and
-- this is a fact of its content, like `content_hash`.
alter table control.domain_pack_releases add column policy_hash text;  -- 'sha256:<hex>' of policies/policy.rego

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
    input           jsonb,                                 -- the input itself, for replay (02 §21.8); set to
                                                           -- null after AEP_POLICY_INPUT_RETENTION_DAYS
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
                    check (status in ('running','succeeded','failed','timeout','denied','deduplicated','cancelled',
                                      'unknown')),         -- unknown: sent, not answered — 02-contracts §11.7
    args_hash       text not null,
    args_redacted   jsonb not null default '{}',
    result_ref      text,                                  -- out_<ulid> in runtime.task_outputs
    error           jsonb,
    policy_decision_id text references runtime.policy_decisions (decision_id),
    approval_id     text,
    duration_ms     int,
    started_at      timestamptz not null default now(),
    finished_at     timestamptz,
    resolution      text check (resolution in ('replayed','reconciled_done','reconciled_absent',
                                               'manual_done','manual_not_done')),
    resolved_by     text,                                  -- subject_id, for a manual resolution
    resolved_at     timestamptz,
    resolution_note text,
    unique (tenant_id, idempotency_key, attempt)
);
-- The rows a person may have to settle; also what the open-outcomes gauge counts.
create index tool_executions_unknown on runtime.tool_executions (tenant_id, started_at) where status = 'unknown';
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

An `unknown` row is the only one whose status changes after `finished_at`, when its outcome is settled
(02 §11.7): to `succeeded` (`reconciled_done`, `manual_done`) or `failed` (`reconciled_absent`,
`manual_not_done`); and to `timeout` with `resolution = 'replayed'` when a later attempt with the same key got
a definite answer — that attempt has its own row, so at most one row per key is ever `succeeded`.

Both tables: §2.1 RLS pattern. `policy_decisions` also has the export role's read policy (`auditor_read`,
§12). A decision is stored in the **subject's** tenant — the row holds who asked, and that tenant's people are
that tenant's data — whatever tenant the resource belongs to: an operator's decision about another tenant is in
the operator tenant, with the resource's tenant in `input`. `input` holds what 02 §12.1 lists and nothing more.

`control.domain_pack_releases.policy_hash` (the `alter table` above, migration 0004) is part of the release
row of §4: written at submission from the release's `policies/policy.rego`, never changed.

---

## 7. Orchestration (`0006`; `task_outputs` in `0005`)

```sql
create table runtime.plans (
    plan_id         text primary key,                      -- plan_<ulid>
    tenant_id       text not null,
    request_id      text not null,
    source          text not null check (source in ('planner', 'workflow_manifest', 'direct', 'compound')),
    source_ref      text,                                  -- workflow id@version when source = workflow_manifest
    plan            jsonb not null,                        -- Plan, 02-contracts §9.2: the normalised plan when
                                                           -- valid (what runs), else the plan as it was written
    plan_hash       text not null,                         -- SHA-256 of the canonical JSON of `plan` as stored
    validation      jsonb not null default '{}',           -- PlanValidationReport; its own `plan_hash` is of the
                                                           -- plan as validated, before normalising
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
    state_seq       bigint not null default 0,             -- the fence: the orchestration core counts its steps
                                                           -- (`ExecutionState.seq`), and a state is written only when its
                                                           -- count is above this one. An older snapshot — a second writer,
                                                           -- a retried save that lands late — writes nothing (02 §10.6)
    cancel_requested_at timestamptz,                       -- set by the cancel endpoint; the inline engine polls it (05 §6.3)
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
    input           jsonb not null default '{}',           -- resolved, redacted input: for display, never read back as arguments.
                                                           -- Redacted by the capability's `data.redactInputFields`, its tool's
                                                           -- `redaction.inputFields` and the platform's patterns (04 §9.2)
    defaults_at     timestamptz,                           -- the instant $ctx.today and $ctx.now are taken from, set at the
                                                           -- first preflight and reused by every later one (05 §7)
    output_ref      text,
    error           jsonb,
    approval_id     text,
    idempotency_key text,
    reconcile_attempts int not null default 0,             -- look-ups made for an unanswered write, 02 §11.7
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
    request_id      text,                                  -- the request the output was produced for; set by
                                                           -- the invoker on every call, so an output of a
                                                           -- request served directly (no run, no task) can
                                                           -- be found. Indexed with tenant_id
    evidence        jsonb,                                 -- what an executor returned beside its output and
                                                           -- no caller is given: a retrieval answer's trace
                                                           -- (02-contracts §14.3). Read only by the request record
    tainted         boolean not null default false,        -- derived from untrusted content
    contained       boolean not null default false,        -- a bounded output of a step that read untrusted
                                                           -- content, or the output of a step that was
                                                           -- given one: untainted inside, tainted for an
                                                           -- external step that binds it (02 §20.7)
    created_at      timestamptz not null default now(),
    expires_at      timestamptz not null,
    check (content is not null or content_uri is not null),
    check (not (tainted and contained))
);
create index task_outputs_expiry on runtime.task_outputs (expires_at);
create index task_outputs_request on runtime.task_outputs (tenant_id, request_id);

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

One `approval_requests` row is the authorization record of one side-effecting step (02 §13.2): it carries the
requester's confirmation, the approval of others, or both.

```sql
create table runtime.approval_requests (
    approval_id     text primary key,                      -- apr_<ulid>
    tenant_id       text not null,
    request_id      text not null,
    conversation_id text,                                  -- for the one-per-conversation rule, 02 §13.4
    workflow_id     text not null,
    task_id         text not null,
    capability_id   text not null,
    capability_version text not null,
    origin          text not null check (origin in ('text', 'invoke', 'proposal', 'service')),
    action_summary  text not null,                         -- one human-readable sentence
    justification   text not null default '',
    payload         jsonb not null,                        -- the exact arguments, display-redacted
    payload_hash    text not null,                         -- 02-contracts §13.1
    consequences    jsonb not null default '[]',           -- material consequences shown to the approver
    evidence        jsonb not null default '[]',           -- [{label, value, untrusted}], 02 §13.5
    acknowledgements jsonb not null default '[]',          -- statements an approver must tick
    reversible      boolean not null default true,
    undo_title      text,                                  -- title of the step's compensation capability
    later_steps     jsonb not null default '[]',
    taint_sources   jsonb not null default '[]',
    requested_by    text not null,                         -- subject_id
    acting_agent    text,
    policy_rule     text not null,                         -- why it was asked: the approval obligation's `rule`
                                                           -- (`risk.approval_required` | `taint.requires_approval`), or
                                                           -- `confirmation.required` for a record that needs confirmation only
    route           int,                                   -- 1-based position in approval.routes; null = none declared
    approver_principals text[] not null,                   -- e.g. {role:approver}
    min_approvals   int  not null default 1 check (min_approvals between 0 and 3),
    step_up         boolean not null default false,        -- a decision needs a recent sign-in
    confirmation_required boolean not null default false,
    confirmed_at    timestamptz,
    confirmed_via   text check (confirmed_via in ('api', 'reply')),
    confirmation_evidence jsonb not null default '{}',     -- auth_time, acr, ip hash, user agent
    approval_lifetime_seconds int not null,                -- starts when the record becomes pending
    pending_at      timestamptz,
    escalation      jsonb,                                 -- {after_seconds, principals} or null
    escalated_at    timestamptz,
    reminded_at     timestamptz,
    status          text not null default 'pending'
                    check (status in ('awaiting_confirmation','pending','approved','rejected','expired','cancelled')),
    expires_at      timestamptz not null,                  -- when the current stage lapses
    created_at      timestamptz not null default now(),
    decided_at      timestamptz,
    check (min_approvals > 0 or confirmation_required)     -- a record always asks somebody
);
create index approvals_open on runtime.approval_requests (tenant_id, status, expires_at)
    where status in ('awaiting_confirmation', 'pending');
create index approvals_workflow on runtime.approval_requests (tenant_id, workflow_id, task_id);
create index approvals_conversation on runtime.approval_requests (tenant_id, conversation_id, requested_by)
    where status = 'awaiting_confirmation';

create table runtime.approval_decisions (
    approval_decision_id text primary key,                 -- apd_<ulid>
    approval_id     text not null references runtime.approval_requests (approval_id) on delete cascade,
    tenant_id       text not null,
    approver_id     text not null,
    decision        text not null check (decision in ('approve', 'reject')),
    comment         text not null default '',
    payload_hash    text not null,                         -- the hash the approver was shown
    acknowledged    int[] not null default '{}',           -- positions of the acknowledgements ticked
    review_ms       bigint not null default 0,             -- first read of the record to this decision; 0 = never read
    evidence        jsonb not null default '{}',           -- auth_time, acr, ip hash, user agent
    created_at      timestamptz not null default now(),
    unique (approval_id, approver_id)                      -- one decision per approver
);

-- First read of a record by each eligible approver (02 §13.5).
create table runtime.approval_views (
    approval_id     text not null references runtime.approval_requests (approval_id) on delete cascade,
    tenant_id       text not null,
    viewer_id       text not null,
    first_viewed_at timestamptz not null default now(),
    primary key (approval_id, viewer_id)
);

-- Outbox of messages to people (02 §13.6): about an approval, a held change, a document held by screening,
-- or the daily digest of answers to review. Inserted in the transaction of the change that caused them.
create table runtime.notifications (
    notification_id text primary key,                      -- ntf_<ulid>
    tenant_id       text not null,
    approval_id     text references runtime.approval_requests (approval_id) on delete cascade,
                                                           -- set for the approval kinds, null for the others
    ref             text,                                  -- the id the link ends in: approval id, change id, source
                                                           -- id; null for a digest
    kind            text not null check (kind in ('approval.requested','approval.reminder','approval.escalated',
                                                  'approval.decided','approval.expired',
                                                  'change.waiting','screening.waiting','review.digest')),
    body            jsonb not null,                        -- the Notification; never a payload or arguments
    status          text not null default 'pending' check (status in ('pending','sent','failed','skipped')),
    attempts        int  not null default 0,
    next_attempt_at timestamptz not null default now(),
    created_at      timestamptz not null default now(),
    sent_at         timestamptz,
    check (kind not like 'approval.%' or approval_id is not null)
);
create index notifications_due on runtime.notifications (next_attempt_at) where status = 'pending';

-- Actions an agent proposed and its user may start (02 §13.7).
create table runtime.proposed_actions (
    proposal_id     text primary key,                      -- pa_<ulid>
    tenant_id       text not null,
    request_id      text not null,                         -- the request whose answer carried it
    agent_run_id    text not null,
    subject_id      text not null,                         -- only this user may start it
    capability_id   text not null,
    capability_version text not null,
    arguments       jsonb not null,
    arguments_hash  text not null,                         -- sha256 of the canonical arguments
    summary         text not null,                         -- rendered when stored
    tainted         boolean not null default false,
    taint_sources   jsonb not null default '[]',
    status          text not null default 'offered' check (status in ('offered', 'used', 'expired')),
    used_request_id text,
    expires_at      timestamptz not null,
    created_at      timestamptz not null default now()
);
create index proposed_actions_owner on runtime.proposed_actions (tenant_id, subject_id, created_at desc);
```

All five tables: §2.1 RLS pattern. `payload` and `payload_hash` on `approval_requests` are immutable after insert — the repository exposes no update method for them, and a `BEFORE UPDATE` trigger is **not** used; the guarantee is the absent method plus a test (`test_approval_payload_is_immutable`). `arguments` and `arguments_hash` on `proposed_actions` are immutable in the same way for as long as the proposal can be started, and the request that starts one recomputes the hash before using it; the only later change is the retention sweep blanking the arguments of a row that can no longer be used (§13).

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

RLS: §2.1 pattern for `aep_app` and `aep_control`, restricted to `for select` and `for insert` (two policies, no update or delete policy exists, so both are denied). `aep_auditor` gets a `for select using (true)` policy (`auditor_read`, a listed exception of §2.1). `aep_purge` gets the purge policy of §2.1 as two — `tenant_purge_select` and `tenant_purge_delete`, one command each, the same expression: it reads a departing tenant's trail for the final export and deletes it afterwards, and can do neither for a tenant that may not be purged. Written out in migration 0001 rather than by `rls()`:

```sql
alter table audit.audit_events enable row level security;
alter table audit.audit_events force  row level security;

create policy tenant_isolation_select on audit.audit_events
    for select to aep_app, aep_control
    using (tenant_id = nullif(current_setting('app.tenant_id', true), ''));
create policy tenant_isolation_insert on audit.audit_events
    for insert to aep_app, aep_control
    with check (tenant_id = nullif(current_setting('app.tenant_id', true), ''));

create policy auditor_read on audit.audit_events
    for select to aep_auditor
    using (true);

create policy tenant_purge_select on audit.audit_events
    for select to aep_purge
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '') and control.purge_allowed(tenant_id));
create policy tenant_purge_delete on audit.audit_events
    for delete to aep_purge
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '') and control.purge_allowed(tenant_id));
```

Append-only at the tail, in the database: a row is accepted only as the next link of its tenant's chain. The
function is an ordinary one, run with the inserting role's rights — it reads that role's own tenant rows,
which row security lets it see — and its message carries no row data. Nobody but its owner can call it
directly (§12); a trigger needs no EXECUTE grant to fire.

```sql
create function audit.check_chain_append() returns trigger language plpgsql as $$
declare
    last_seq  bigint;
    last_hash text;
begin
    select seq, event_hash into last_seq, last_hash
      from audit.audit_events
     where tenant_id = new.tenant_id
     order by seq desc
     limit 1;
    if not found then
        last_seq  := 0;
        last_hash := repeat('0', 64);
    end if;
    if new.seq is distinct from last_seq + 1 or new.prev_hash is distinct from last_hash then
        raise exception 'audit event does not extend its chain'
            using errcode = 'integrity_constraint_violation';
    end if;
    return new;
end
$$;

create trigger audit_events_append_only
    before insert on audit.audit_events
    for each row execute function audit.check_chain_append();
```

### 9.1 Hash chain

```
event_hash = sha256( prev_hash || canonical_json(event without event_hash) )   -- hex, lowercase
```

Insertion algorithm, inside one transaction:

1. `select pg_advisory_xact_lock(hashtextextended('audit:' || :tenant_id, 0));`
2. `select seq, event_hash from audit.audit_events where tenant_id = :t order by seq desc limit 1;`
3. Compute `seq = previous + 1`, `prev_hash`, `event_hash`; insert. The trigger of §9 checks the same two
   values again and refuses a row that does not extend the chain.

Before hashing, the emitter makes the event what the database will give back, so that what is hashed is what
is stored: `details` goes through `aep.observability.audit.normalise_details` — in strings and in object keys
a NUL character (which `text` and `jsonb` cannot store) becomes U+FFFD, visibly, and so does a lone
surrogate; `-0.0` becomes `0.0` (`jsonb` has no negative zero); a float that is not finite, or whose
magnitude is 1e16 or more (`jsonb` would give it back as an integer), is refused. The text columns get the
same replacement. `occurred_at` is truncated to whole milliseconds, the precision the hash covers (02 §1), so
the stored value is the hashed one; `verify_chain` reports a row whose stored `occurred_at` has a part below
the millisecond.

The advisory lock serialises writers per tenant so `seq` is gapless and the chain is linear. `aep audit verify --tenant <id> [--anchor-seq <n> --anchor-hash <hash>]` recomputes the chain and exits non-zero at the first mismatch; with an anchor — `(seq, event_hash)` of a row kept outside the database — it also fails when the chain holds no row with that `seq` and that hash. The scaling path beyond one lock per event is recorded in ADR-013.

#### What the chain proves and what it does not

- **It proves** the order of a tenant's events, and that no stored row was altered or removed from the
  middle: either changes a hash that a later row repeats.
- **The tail is append-only for every application role**: none can update an audit row, only the purge role
  can delete one (for a tenant it may purge), and the trigger refuses a row that is not the next link.
- **It does not prove origin.** The chain is unkeyed: it shows integrity, not who wrote a row. An event
  written by a holder of the request-path credentials is indistinguishable from a real one.
- **The newest rows removed, or the whole chain rewritten** consistently, by someone who can bypass the
  grants — a superuser, the table's owner — is detected only against an anchor kept outside the database:
  the hourly export writes, per tenant, the `(seq, event_hash)` of the last event it exported, and the daily
  verification passes the latest one to `verify_chain`. The newest events are therefore unanchored for at
  most one hour. In production the export and its anchors are written to object storage with object lock
  (write once).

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
    status_reason   text,                                  -- for quarantined: 'broad_acl', 'no_text', 'parse_failed',
                                                           -- 'hidden_text', 'manual'
    screening_decision text check (screening_decision in ('release', 'quarantine')),   -- a source owner's, 02 §14.6
    screening_by    text,
    screening_at    timestamptz,
    screening_reason text,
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
    screening_released boolean not null default false,     -- a source owner read it and released it (02 §14.6);
                                                           -- new chunks of a changed document start false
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

## 11. Memory, events, usage, evaluation, feedback, guard findings (`0006`, `0008`–`0012`)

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
    status          text not null default 'completed' check (status in ('queued', 'running', 'completed', 'failed')),
                                                           -- a run started through the interface (02 §6) is written `queued`; a job of the job loop claims it (`for update skip locked`)
    started_by      text,                                  -- `sub:<subject id>` through the interface, `cli:<name>` by the command
    start_id        text,                                  -- `chk_<ulid>`: the rows of one start (one per suite) share it
    registry_revision bigint,                              -- null until the run has begun
    git_sha         text,
    model_profiles  jsonb not null default '{}',           -- {profile: provider_model}
    prompt_versions jsonb not null default '{}',           -- {prompt_id: version}
    metrics         jsonb not null default '{}',           -- {metric: value}
    gates           jsonb not null default '[]',           -- [{metric, op, threshold, actual, passed}]
    passed          boolean,                               -- null until the run has completed
    baseline_run_id text references evals.evaluation_runs (run_id),   -- the run this one was compared with
    baseline_approved_at timestamptz,                      -- set when a person approves the run through the interface
    baseline_approved_by text,                             -- or by `aep eval approve-baseline`: from then on this
    baseline_counts jsonb,                                 -- run is what `--baseline latest-approved` selects for
                                                           -- its suite and mode. by: `sub:<subject id>` through the
                                                           -- interface (02 §6), `cli:<name>` by the command; counts:
                                                           -- {"removed": n, "turned_to_fail": n} against the
                                                           -- baseline it replaced
    case_count      int not null default 0,
    report_uri      text,
    started_at      timestamptz not null,                  -- the time of the start (when queued)
    finished_at     timestamptz,
    check (status <> 'completed' or (passed is not null and finished_at is not null and registry_revision is not null and git_sha is not null))
);
create index evaluation_runs_suite on evals.evaluation_runs (suite_id, finished_at desc);
create index evaluation_runs_release on evals.evaluation_runs (release_id) where release_id is not null;
-- one containment run in flight in the whole deployment (it uses one tenant); one evaluation start in flight per release is kept by the service under the release row's lock
create unique index evaluation_runs_one_containment on evals.evaluation_runs ((true)) where suite_id = 'platform.containment' and status in ('queued', 'running');
create index evaluation_runs_baseline on evals.evaluation_runs (suite_id, mode, baseline_approved_at desc)
    where baseline_approved_at is not null;
-- Every reader of this table that means "a result" — the gate, the baseline selection, activation, the quality figure — reads only `status = 'completed'` rows; a queued, running or failed row says nothing about a suite.

-- One row per case and trial of a run (06 §6.3). It is what a baseline comparison is made from.
-- No input or output text: a case is named by its id in the dataset.
create table evals.evaluation_cases (
    run_id      text not null references evals.evaluation_runs (run_id) on delete cascade,
    case_id     text not null,                             -- the dataset line's `id`, else the first 12 hex digits
                                                           -- of the sha256 of its canonical JSON
    trial       smallint not null default 1,
    passed      boolean not null,
    outcome     text,                                      -- by suite type: 'ok', 'declined', 'wrong_result', 'not_retrieved', …
    critical    boolean not null default false,
    details     jsonb not null default '{}',               -- per-case metric values and attribution; never content
    primary key (run_id, case_id, trial)
);

-- A judge measured against an expert's labels (06 §6.8). The key a judge is valid for is its version, its
-- prompt version and the provider model that served it.
create table evals.judge_validations (
    validation_id     text primary key,                    -- jv_<ulid>
    evaluator_id      text not null,
    evaluator_version text not null,
    prompt_id         text not null,
    prompt_version    text not null,
    profile           text not null,
    provider_model    text not null,
    mode              text not null check (mode in ('mock', 'live')),   -- a mock row validates only in dev and test
    n_pass            int  not null,                       -- held-out cases the expert passed
    n_fail            int  not null,
    tpr               numeric(5,4),                        -- share of the expert's passes the judge passed
    tnr               numeric(5,4),                        -- share of the expert's fails the judge failed
    min_tpr           numeric(5,4) not null,
    min_tnr           numeric(5,4) not null,
    passed            boolean not null,                    -- false also when there were fewer than 30 of either label
    dataset_hash      text not null,
    git_sha           text not null,
    created_at        timestamptz not null default now()
);
create index judge_validations_latest on evals.judge_validations
    (evaluator_id, evaluator_version, prompt_version, provider_model, created_at desc);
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

-- What the guards found (02-contracts §20.6). Created by migration 0008 so ingestion can write to it.
-- No content is stored unless the tenant has enabled review; then a short redacted excerpt.
create table runtime.guard_findings (
    finding_id   text primary key,                         -- gf_<ulid>
    tenant_id    text not null,
    stage        text not null check (stage in ('input', 'ingest', 'tool_output', 'output')),
    guard        text not null,                            -- 'sanitize','secrets','injection','markup','values'
    label        text not null,                            -- 'hidden_text','injection','unscreened','link',
                                                           -- 'image','html','ungrounded_value','secret',
                                                           -- 'payment_card'
    action       text not null check (action in ('flag', 'redact', 'block', 'quarantine', 'withhold')),
    mode         text not null default 'enforce' check (mode in ('observe', 'enforce')),
    score        numeric(4,3),                             -- detectors only
    detector     text,                                     -- 'heuristic', or the external detector's name@version
    source       text not null,                            -- 'user','model','template','tool:<id>','knowledge:<id>'
    request_id   text,                                     -- null at ingestion
    document_id  text,                                     -- set at ingestion
    subject_id   text,                                     -- whose request it was; null at ingestion
    excerpt      text,                                     -- <= 300 characters, redacted; null unless review is enabled
    verdict      text check (verdict in ('correct', 'false_positive')),
    verdict_by   text,
    verdict_at   timestamptz,
    verdict_note text,
    created_at   timestamptz not null default now()
);
create index guard_findings_recent on runtime.guard_findings (tenant_id, created_at desc);
create index guard_findings_source on runtime.guard_findings (tenant_id, source, created_at desc);

-- Answers chosen for an expert's review (02-contracts §5.11). One row per request and capability — a
-- compound or planned request has a capability per top-level task. No text is stored: the reviewer reads
-- the request record, which expires with the rows it is assembled from.
create table runtime.answer_reviews (
    review_id         text primary key,                    -- arv_<ulid>
    tenant_id         text not null,
    request_id        text not null references runtime.requests (request_id) on delete cascade,
    capability_id     text not null,
    pack_id           text not null,
    stratum           text not null check (stratum in ('random', 'flagged')),
    reasons           text[] not null default '{}',        -- feedback_down, evaluator_failed, statements_removed,
                                                           -- write_rejected, reasked
    required_permissions text[] not null default '{}',     -- of every capability the request ran, at the
                                                           -- versions it ran
    used_tools        boolean not null default false,      -- the request executed a tool: review then needs
                                                           -- the pack's quality.reviewPermission
    reviews_needed    smallint not null default 1 check (reviews_needed in (1, 2)),
    status            text not null default 'open' check (status in ('open', 'reviewed', 'dismissed', 'expired')),
    dismiss_reason    text,                                -- 'over_cap', or 'reviewer'
    iso_week          text not null,                       -- of the request's creation, UTC: '2027-W03'
    created_at        timestamptz not null default now(),
    expires_at        timestamptz not null,
    unique (tenant_id, request_id, capability_id)
);
create index answer_reviews_queue on runtime.answer_reviews (tenant_id, status, stratum, created_at);
create index answer_reviews_week on runtime.answer_reviews (tenant_id, capability_id, iso_week);

-- One row per reviewer per item, created at the reviewer's first read.
create table runtime.answer_review_verdicts (
    review_id       text not null references runtime.answer_reviews (review_id) on delete cascade,
    tenant_id       text not null,
    reviewer_id     text not null,
    first_read_at   timestamptz not null,
    verdict         text check (verdict in ('pass', 'fail', 'unsure')),    -- null until given
    failure_mode    text,                                  -- an id from the pack's quality.failureModes, or 'other'
    modes_version   text,                                  -- the pack version whose list the mode came from
    note            text check (char_length(note) <= 500), -- the reviewer's words; redacted before insert
    expected        text check (char_length(expected) <= 2000),   -- what the right answer would have been; redacted
    decided_at      timestamptz,
    revealed_at     timestamptz,                           -- set when the reviewer asked to see why the item was chosen
                                                           -- (?reveal=true); from then the verdict is final, no replacement
    primary key (review_id, reviewer_id),
    check (verdict is distinct from 'fail' or failure_mode is not null),
    check (failure_mode is distinct from 'other' or note is not null)
);

-- The sampler's memory: this week's rate per capability and how far it has read.
create table runtime.quality_review_state (
    tenant_id         text not null,
    capability_id     text not null,
    rate              real not null check (rate >= 0 and rate <= 1),
    rate_set_at       timestamptz not null,
    target_used       int  not null,                       -- the review_target_per_week the rate was computed
                                                           -- with; a different setting recomputes at once
    collected_through timestamptz not null,
    primary key (tenant_id, capability_id)
);

-- What a judge said about a live request (06 §6.8). No explanation text is kept.
create table runtime.evaluator_results (
    result_id         text primary key,                    -- evl_<ulid>
    tenant_id         text not null,
    request_id        text not null references runtime.requests (request_id) on delete cascade,
    evaluator_id      text not null,
    evaluator_version text not null,
    prompt_version    text not null,
    provider_model    text,
    result            text not null check (result in ('pass', 'fail', 'unknown')),
    validated         boolean not null,                    -- whether the judge was validated when it ran
    cost_usd          numeric(14,6),
    created_at        timestamptz not null default now(),
    unique (tenant_id, request_id, evaluator_id)
);
create index evaluator_results_recent on runtime.evaluator_results (tenant_id, evaluator_id, created_at desc);
```

`user_preferences`, `outbox`, `usage_daily`, `request_feedback`, `understanding_reviews`,
`understanding_review_state`, `guard_findings`, `answer_reviews`, `answer_review_verdicts`,
`quality_review_state`, `evaluator_results`: §2.1 RLS pattern. `evals.evaluation_runs`, `evals.evaluation_cases` and `evals.judge_validations` are platform-level, no RLS; evaluation suite *definitions* live in `control.registry_item_versions` with `kind = 'evaluation_suite'`.

---

## 12. Grants

Run at the end of every migration, by one call: `apply_grants()` in `aep/migrations/_helpers.py`. It is
idempotent, and it works at any revision: a statement that names a table is skipped while that table does
not exist (`to_regclass('<schema>.<table>') is null`), so the first migration does not fail on a table the
seventh creates. The statements:

```sql
grant usage on schema control, runtime, knowledge, audit, evals
    to aep_app, aep_control, aep_ops, aep_auditor;

-- runtime request path
grant select, insert, update, delete on all tables in schema runtime, knowledge to aep_app;
grant select on all tables in schema control to aep_app;
grant select, insert on audit.audit_events to aep_app;

-- control plane
grant select, insert, update, delete on all tables in schema control to aep_control;
revoke delete on control.tenants from aep_control;        -- a tenant row is never deleted (§3)
grant select on all tables in schema runtime to aep_control;
grant select, insert on audit.audit_events to aep_control;
grant select, insert on all tables in schema evals to aep_control;

-- maintenance
grant select, insert, update, delete on all tables in schema runtime, knowledge to aep_ops;
grant select on all tables in schema control, audit to aep_ops;
grant select, insert on all tables in schema evals to aep_ops;

-- auditors: one statement per table, so that each is applied from the migration that creates its table
grant select on audit.audit_events to aep_auditor;
grant select on runtime.policy_decisions to aep_auditor;
grant select on runtime.approval_requests to aep_auditor;
grant select on runtime.approval_decisions to aep_auditor;
grant select on runtime.approval_views to aep_auditor;
grant select on runtime.proposed_actions to aep_auditor;
grant select on runtime.guard_findings to aep_auditor;

-- a tenant's purge (04 §5.2). Granted table by table from TENANT_DATA_MAP — every entry that is not marked
-- 'keep' and is not in RLS_EXEMPT — and never "on all tables": the registry's global tables have no tenant,
-- and a table without a row policy has nothing to hold this role to one tenant.
grant usage on schema control, runtime, knowledge, audit to aep_purge;
grant select, delete on <each such table> to aep_purge;
-- what purge_allowed reads, of its own session's row only (policy tenant_purge_read); never the settings
grant select (tenant_id, status, purge_after, purge_authorised) on control.tenants to aep_purge;

-- Functions: nobody by default. purge_allowed is called by the purge role's policies only; the chain
-- trigger's function is called by its trigger, which needs no grant.
revoke execute on function control.purge_allowed(text) from public;
grant execute on function control.purge_allowed(text) to aep_purge;
revoke execute on function audit.check_chain_append() from public;

-- Nobody rewrites audit history. Only the purge role deletes it — for a tenant being
-- removed, after its final export has been verified — and row security holds it to that tenant.
revoke update, truncate on audit.audit_events from aep_app, aep_control, aep_ops, aep_auditor, aep_purge;
revoke delete on audit.audit_events from aep_app, aep_control, aep_ops, aep_auditor;
```

These statements are the whole of what the platform grants: `test_privileges_match_the_document` reads every
privilege in the catalogue — tables, columns, schemas, functions, sequences, default privileges, grants to
`PUBLIC` — and compares it, as an exact set, with what this block grants, read from the same list
`apply_grants()` executes.

`aep.storage.tenant_data.purge_grants() -> list[str]` produces the purge role's grant statements from the
map; `apply_grants()` executes those whose table exists, so a new tenant-scoped table is purgeable from the
migration that creates it, and a test compares the role's actual privileges with the map (WP-0.3). The same
holds for the export role: its grant on a table arrives with the migration that creates the table.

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
| `runtime.policy_decisions` | 400 days; the stored `input` 30 days (`AEP_POLICY_INPUT_RETENTION_DAYS`) | Delete; `input` is set to null first. It holds a subject id, roles, attributes and declared policy arguments — never content |
| `runtime.subjects` | 400 days after `last_seen_at` | Delete. A subject erasure deletes the row at once |
| `control.subject_locks` | Kept while active; 7 years once lifted | Never swept automatically: a lock is a control record. Deleted by the tenant's purge |
| `control.admin_changes` | 7 years | Never swept automatically; a job only marks `pending` rows past `expires_at` as `expired`. Deleted by the tenant's purge |
| `runtime.approval_*` | 7 years | Never swept automatically. Exported, then deleted, by the tenant's purge |
| `runtime.notifications` | 90 days | Delete |
| `runtime.proposed_actions` | 90 days | Set `arguments` to `'{}'` and `summary` to `''`; keep the row. The sweep also marks `offered` rows past `expires_at` as `expired` |
| `audit.audit_events` | 7 years | Never swept by the platform; export to WORM storage, then archive by partition. A tenant's purge deletes its live rows after the final export verifies; the exported copy is kept for the period the contract states |
| `knowledge.documents`, `knowledge.chunks` | Until the source deletes the document | Deletion propagates within one ingestion cycle, or at the `sync` call that closes a pushed pass (02 §14.6) |
| `knowledge.pending_documents` and their stored objects | Until parsed | Row and object deleted on success; a `failed` row is deleted after 7 days |
| `knowledge.calibrations` | Until replaced | Overwritten by the next `aep knowledge calibrate --apply` for the same key |
| `runtime.user_preferences` | Until the user deletes them | `DELETE /v1/me/preferences` |
| `runtime.guard_findings` | 90 days (`AEP_GUARD_FINDING_RETENTION_DAYS`) | Delete. A subject erasure nulls `excerpt` and `subject_id` on that subject's rows at once |
| `runtime.request_feedback` | 90 days | Null out `comment` (user text); keep the rating and reason for metrics |
| `runtime.understanding_reviews` | 180 days after `last_seen_at` | Delete. Holds no message text; an item whose sample request has expired shows no text. |
| `runtime.answer_reviews`, `runtime.answer_review_verdicts` | 400 days; `note` and `expected` 180 days | Null out the reviewer's `note` and `expected` first; then delete. An item holds no request text. The sweep also marks `open` items past `expires_at` as `expired` |
| `runtime.evaluator_results` | 400 days | Delete |
| Captured model exchanges (`model_calls.content_ref`) | `retention.captured_content_days`, 14 by default, at most 30 | Delete the object, null `content_ref` and `content_expires_at`. A subject erasure deletes that subject's captured exchanges at once |
| `runtime.quality_review_state` | Until the tenant is removed | — |

A tenant's removal is a different procedure from retention, and overrides the periods above for that tenant: 04 §5.2 and 02 §21.6 — export, a grace period, two operators, a purge of every table in `TENANT_DATA_MAP` as the role `aep_purge`, and a report of what the platform could not delete.

User deletion request (`DELETE /v1/conversations/{id}` or a full subject erasure): conversations, messages, preferences, the subject record and the subject's feedback rows are deleted immediately, stored policy inputs of the subject are set to null, and review items whose sample request belonged to the subject lose their sample (the text can no longer be shown). A full subject erasure also sets `input_text` and `result` to null on the subject's requests, deletes their task outputs and captured exchanges, marks that subject's open answer-review items `expired` — nobody is offered them again — and sets `note` and `expected` to null on the verdicts already given on that subject's items, since a reviewer's words may repeat the asker's; audit events keep the pseudonymous `subject_id` and are not erased (legal-obligation basis), which is why audit `details` must never contain message content.

Production hardening, out of scope for the first release: monthly range partitioning of `audit.audit_events`, `runtime.messages`, `runtime.tool_executions` and `runtime.model_calls` so retention becomes `DROP PARTITION`.

---

## 14. Entity overview

```mermaid
erDiagram
    TENANTS ||--o{ ROLE_BINDINGS : grants
    TENANTS ||--o{ SERVICE_CLIENTS : registers
    TENANTS ||--o{ SUBJECT_LOCKS : stops
    TENANTS ||--o{ ADMIN_CHANGES : holds
    TENANTS ||--o{ SUBJECTS : has_seen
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
    APPROVAL_REQUESTS ||--o{ NOTIFICATIONS : announces
    REQUESTS ||--o{ PROPOSED_ACTIONS : offers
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
| `users`, `groups`, `roles` | Owned by Keycloak. The platform stores `subject_id` references, `control.role_bindings`, a record of the subjects it has seen with their roles (`runtime.subjects`), locks (`control.subject_locks`) and the registration of machine callers (`control.service_clients`). |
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
