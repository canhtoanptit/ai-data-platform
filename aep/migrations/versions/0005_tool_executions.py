"""Tool executions (03 §6) and task outputs (03 §7).

`TOOL_EXECUTIONS` is the part of 03 §6's block that belongs to this revision — from `runtime.tool_executions`
to the end; 0004 took what comes before — and `TASK_OUTPUTS` is the `runtime.task_outputs` part of 03 §7's
block (0006 takes the rest of that block). Both verbatim: `tests/unit/test_migration_sql.py` fails when either
and the document differ. `task_outputs` already carries what later work packages fill: `request_id` and its
index (the invoker sets it, WP-3.3), `evidence` (WP-3.3 stores it, WP-6.2 first returns one) and `contained`
with its check (WP-6.9). Its `workflow_id` and `task_id` reference nothing: the run tables are 0006's.

Both tables carry a `tenant_id`: their row policies come from `rls()` — neither is granted to the export role
(03 §12), so no `auditor_read` — both are in `TENANT_DATA_MAP` (aep.storage.tenant_data), and the grants,
the purge role's included, come from `apply_grants()`, run last.

Revision ID: 0005
Revises: 0004
"""

from alembic import op

from migrations._helpers import apply_grants, rls

revision = "0005"
down_revision: str | None = "0004"
branch_labels: str | None = None
depends_on: str | None = None

RLS_TABLES = ("runtime.tool_executions", "runtime.task_outputs")

# 03 §6, from `runtime.tool_executions` to the end of the block (the part before it is 0004's)
TOOL_EXECUTIONS = """\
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
"""

# 03 §7, the `runtime.task_outputs` part of its block (the rest of the block is 0006's)
TASK_OUTPUTS = """\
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
"""


def upgrade() -> None:
    op.execute(TOOL_EXECUTIONS)
    op.execute(TASK_OUTPUTS)
    for table in RLS_TABLES:
        rls(table)
    apply_grants()


def downgrade() -> None:
    # The policies, indexes and grants go with the tables.
    op.execute("drop table if exists runtime.task_outputs, runtime.tool_executions")
