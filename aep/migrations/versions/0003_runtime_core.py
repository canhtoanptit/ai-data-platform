"""The runtime core: conversations, messages, requests and model calls (03 §5).

`RUNTIME_CORE` is the block of 03 §5 verbatim — `tests/unit/test_migration_sql.py` fails when it and the
document differ. It already holds everything WP-2.1 names: `requests.timezone`, `requests.run_deadline_at`,
`requests.origin`, `requests.confirm_requested`, `requests.initial_taint`, `model_calls.purpose` with its ten
values (`query` included) and `model_calls.content_ref` and `content_expires_at`, which nothing writes until
WP-7.1. All four tables carry a `tenant_id` and get their row policies from `rls()`; none is granted to the
export role (03 §12), so no `auditor_read`. Each is in `TENANT_DATA_MAP` (aep.storage.tenant_data), and the
grants come from `apply_grants()`, run last.

Revision ID: 0003
Revises: 0002
"""

from alembic import op

from migrations._helpers import apply_grants, rls

revision = "0003"
down_revision: str | None = "0002"
branch_labels: str | None = None
depends_on: str | None = None

# The tenant tables of this revision (03 §5): all four of the section.
RLS_TABLES = (
    "runtime.conversations",
    "runtime.messages",
    "runtime.requests",
    "runtime.model_calls",
)

# 03 §5
RUNTIME_CORE = """\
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
"""


def upgrade() -> None:
    op.execute(RUNTIME_CORE)
    for table in RLS_TABLES:
        rls(table)
    apply_grants()


def downgrade() -> None:
    # Children first. The policies, indexes and grants go with the tables.
    op.execute(
        "drop table if exists runtime.model_calls, runtime.requests, runtime.messages, runtime.conversations"
    )
