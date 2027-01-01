"""Schemas, tenancy and audit: 03 §3 and §9, with the purge function of 03 §2.1.

The SQL constants are copied verbatim from docs/platform/03-data-model.md, which is the source of truth;
tests/unit/test_migration_sql.py fails when a constant and its block in the document differ. Row policies of
the tenant tables come from `rls()`, the grants from `apply_grants()` (03 §12), run last.

Revision ID: 0001
Revises: -
"""

import sqlalchemy as sa
from alembic import op

from migrations._helpers import apply_grants, rls

revision = "0001"
down_revision: str | None = None
branch_labels: str | None = None
depends_on: str | None = None

# Created by the db-init job (deploy/postgres/init-aep.sh), not here: creating an extension needs a superuser,
# and the migrator is not one (03 §2.2).
REQUIRED_EXTENSIONS = ("vector", "pg_trgm")
# 16.5 fixed a row-security defect in plans reused across roles; the policies here differ by role (03 §2.1).
MIN_SERVER_VERSION_NUM = 160005

# The tenant tables of this revision that get the policies of 03 §2.1. control.tenants and
# control.service_clients carry their own inside TENANCY — every row readable by the control plane (and, for
# service clients, by the request path, which looks a machine up before it knows the tenant), a row written
# only in the session of the tenant it belongs to — and audit.audit_events has its own variant,
# AUDIT_POLICIES.
RLS_TABLES = ("control.role_bindings", "control.subject_locks", "control.admin_changes", "runtime.subjects")

# 03 §3
TENANCY = """\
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
"""

# 03 §2.1. Before the first policy that uses it; an ordinary function, with its caller's rights.
PURGE_ALLOWED = """\
create function control.purge_allowed(t text) returns boolean language sql stable as $$
    select exists (
        select 1 from control.tenants
        where tenant_id = t
          and status = 'offboarding'
          and purge_after <= now()
          and (purge_authorised ->> 'at')::timestamptz > now() - interval '7 days')
$$;
"""

# 03 §9
AUDIT = """\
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
"""

# 03 §9, the audit table's own policies
AUDIT_POLICIES = """\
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
"""

# 03 §9, append-only at the tail
AUDIT_CHAIN = """\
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
"""


def _assert_prerequisites() -> None:
    bind = op.get_bind()
    for extension in REQUIRED_EXTENSIONS:
        query = sa.text("select 1 from pg_extension where extname = :e")
        found = bind.execute(query, {"e": extension}).scalar()
        if not found:
            raise RuntimeError(
                f"the {extension} extension is missing from this database: it is created by the db-init job "
                "(deploy/postgres/init-aep.sh), which needs a superuser; run it first"
            )
    version = int(bind.execute(sa.text("select current_setting('server_version_num')")).scalar_one())
    if version < MIN_SERVER_VERSION_NUM:
        raise RuntimeError(
            f"PostgreSQL 16.5 or later is required (server_version_num {version} < "
            f"{MIN_SERVER_VERSION_NUM}): earlier releases can apply the wrong row policy to a plan reused "
            "across roles (03 §2.1 rule 4)"
        )


def upgrade() -> None:
    _assert_prerequisites()
    op.execute(TENANCY)
    op.execute(PURGE_ALLOWED)
    for table in RLS_TABLES:
        rls(table)
    op.execute(AUDIT)
    op.execute(AUDIT_POLICIES)
    op.execute(AUDIT_CHAIN)
    apply_grants()


def downgrade() -> None:
    # The functions, the trigger and every policy live in these schemas and go with them.
    op.execute("drop schema if exists control, runtime, knowledge, audit, evals cascade")
