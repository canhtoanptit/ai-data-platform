"""Policy decisions (03 §6), and the release's policy hash (04 §4.2).

`POLICY_DECISIONS` is the part of 03 §6's block that belongs to this revision — everything before
`runtime.tool_executions`, which is 0005's — verbatim; `tests/unit/test_migration_sql.py` fails when it and the
document differ. `runtime.policy_decisions` carries a `tenant_id`: its row policies come from `rls()`, with the
export role's read policy (`auditor_read`), because 03 §12 grants that role the table; it is in
`TENANT_DATA_MAP` (aep.storage.tenant_data), and the grants — including the purge role's on it — come from
`apply_grants()`, run last.

Revision ID: 0004
Revises: 0003
"""

from alembic import op

from migrations._helpers import apply_grants, rls

revision = "0004"
down_revision: str | None = "0003"
branch_labels: str | None = None
depends_on: str | None = None

RLS_TABLES = ("runtime.policy_decisions",)

# 03 §6, up to `runtime.tool_executions` (migration 0005)
POLICY_DECISIONS = """\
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
"""


def upgrade() -> None:
    op.execute(POLICY_DECISIONS)
    for table in RLS_TABLES:
        rls(table, auditor_read=True)
    apply_grants()


def downgrade() -> None:
    # The policies, indexes and grants go with the table.
    op.execute("drop table if exists runtime.policy_decisions")
    op.execute("alter table control.domain_pack_releases drop column if exists policy_hash")
