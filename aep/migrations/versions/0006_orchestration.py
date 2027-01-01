"""Orchestration (03 §7) and the outbox (03 §11): plans, workflow runs, task runs, agent runs, events.

`RUNS` is 03 §7's block up to `runtime.task_outputs` (0005 created that table), `AGENT_RUNS` the rest of the
block after it, and `OUTBOX` the `runtime.outbox` part of 03 §11's block with both its indexes — each
verbatim: `tests/unit/test_migration_sql.py` fails when one and the document differ. The columns later work
packages fill are already here: `plans.source` with `compound` (WP-4.5), `workflow_runs.cancel_requested_at`
(the cancel endpoint sets it and the inline engine polls it, 05 §6.3), `task_runs.defaults_at` (set at a
task's first preflight and reused by every later one, 05 §7) and `reconcile_attempts` (WP-5.6), and
`agent_runs.stop_reason` (WP-4.4); and `workflow_runs.state_seq`, the fence a snapshot must pass to be written
(02 §10.6).

All five tables carry a `tenant_id`: their row policies come from `rls()` — none is granted to the export role
(03 §12), so no `auditor_read` — each is in `TENANT_DATA_MAP` (aep.storage.tenant_data), and the grants, the
purge role's included, come from `apply_grants()`, run last. Nothing earlier is edited (00-plan rule 7a).

Revision ID: 0006
Revises: 0005
"""

from alembic import op

from migrations._helpers import apply_grants, rls

revision = "0006"
down_revision: str | None = "0005"
branch_labels: str | None = None
depends_on: str | None = None

RLS_TABLES = (
    "runtime.plans",
    "runtime.workflow_runs",
    "runtime.task_runs",
    "runtime.agent_runs",
    "runtime.outbox",
)

# 03 §7, from the start of the block to `runtime.task_outputs` (that table is 0005's)
RUNS = """\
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
"""

# 03 §7, from `runtime.agent_runs` to the end of the block
AGENT_RUNS = """\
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
"""

# 03 §11, the `runtime.outbox` part of the block with both its indexes (the rest is 0008-0012's)
OUTBOX = """\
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
"""


def upgrade() -> None:
    op.execute(RUNS)
    op.execute(AGENT_RUNS)
    op.execute(OUTBOX)
    for table in RLS_TABLES:
        rls(table)
    apply_grants()


def downgrade() -> None:
    # Children first. The policies, indexes and grants go with the tables.
    op.execute(
        "drop table if exists runtime.outbox, runtime.agent_runs, runtime.task_runs, runtime.workflow_runs,"
        " runtime.plans"
    )
