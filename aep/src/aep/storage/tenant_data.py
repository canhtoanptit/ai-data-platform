"""Every table with a `tenant_id` column, and what a tenant's purge does with it (02 §21.6, 03 §2.1, §12).

A work package that adds a tenant-scoped table adds its entry here in the same change; `apply_grants()` at
the end of its migration then grants the purge role that table, and the isolation tests fail until both are
done (04 §5 rule 4).
"""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, model_validator

# The one way a row policy compares a row with the session's tenant (03 §2.1). `nullif` because PostgreSQL
# answers '' rather than NULL for the setting on a pooled connection where an earlier transaction set it;
# bare, that would admit a row whose tenant_id is ''. The isolation audit accepts this form and no other.
TENANT_MATCH = "tenant_id = nullif(current_setting('app.tenant_id', true), '')"


class Store(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    table: str  # 'runtime.requests'
    on_purge: Literal["delete", "keep", "export_then_delete"]
    reason: str = ""  # required for 'keep'

    @model_validator(mode="after")
    def _keep_says_why(self) -> Self:
        if self.on_purge == "keep" and not self.reason:
            raise ValueError(f"{self.table}: a store the purge keeps must say why")
        return self


# Listed so that a table comes after every table it references: `purge_order()` is the reverse, which
# deletes a referencing row before the row it points at.
TENANT_DATA_MAP: tuple[Store, ...] = (
    Store(
        table="control.tenants",
        on_purge="keep",
        reason="tombstone: a purged tenant's id is never given to anyone else (04 §5.2)",
    ),
    # Deleted by the control plane in the step that marks the tenant purged, not by the purge role
    # (02 §21.6).
    Store(table="control.service_clients", on_purge="delete"),
    Store(table="control.role_bindings", on_purge="delete"),
    Store(table="control.tenant_packs", on_purge="delete"),
    Store(table="control.tenant_capability_overrides", on_purge="delete"),
    Store(table="control.subject_locks", on_purge="delete"),
    Store(table="control.admin_changes", on_purge="delete"),
    Store(table="runtime.subjects", on_purge="delete"),
    # Conversations before what references them: `messages` and `requests` point at `conversations`.
    Store(table="runtime.conversations", on_purge="delete"),
    Store(table="runtime.messages", on_purge="delete"),
    Store(table="runtime.requests", on_purge="delete"),
    Store(table="runtime.model_calls", on_purge="delete"),
    # Exported with the audit trail at offboarding (04 §5.2: "approval and decision records"); referenced by
    # `runtime.tool_executions` (0005), which therefore comes after it.
    Store(table="runtime.policy_decisions", on_purge="export_then_delete"),
    # 0005. An execution points at the decision that allowed or refused it, so it comes after it; its
    # `result_ref` names an output by id, not by a foreign key.
    Store(table="runtime.tool_executions", on_purge="delete"),
    Store(table="runtime.task_outputs", on_purge="delete"),
    # 0006. A run points at its plan and a task row at its run, so each comes after what it references; an
    # agent run and an outbox event name theirs by id, not by a foreign key.
    Store(table="runtime.plans", on_purge="delete"),
    Store(table="runtime.workflow_runs", on_purge="delete"),
    Store(table="runtime.task_runs", on_purge="delete"),
    Store(table="runtime.agent_runs", on_purge="delete"),
    Store(table="runtime.outbox", on_purge="delete"),
    Store(table="audit.audit_events", on_purge="export_then_delete"),
)

# Tables with a `tenant_id` column and no tenant policy. Each needs its reason; do not add one without.
RLS_EXEMPT_REASONS: dict[str, str] = {}
RLS_EXEMPT: frozenset[str] = frozenset(RLS_EXEMPT_REASONS)

# Row-secured tables whose rows a purge does not delete through the purge role: the control plane deletes
# them in the step that marks the tenant purged. Each needs its reason.
PURGED_BY_CONTROL_PLANE_REASONS: dict[str, str] = {
    "control.service_clients": (
        "every row is readable — a machine caller is looked up by client id before its tenant is known "
        "(04 §3.8) — so the purge role, which must be held to one tenant by every policy it meets, is "
        "granted nothing on it; the control plane deletes a purged tenant's clients in its own session "
        "(02 §21.6)"
    ),
}
PURGED_BY_CONTROL_PLANE: frozenset[str] = frozenset(PURGED_BY_CONTROL_PLANE_REASONS)


class PolicyException(BaseModel):
    """A policy on a tenant-scoped table that is not a comparison with the tenant setting (03 §2.1).

    `command` and `roles` are what the policy must be, so that an exception cannot be widened by reusing its
    name for a policy that applies to someone else.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    table: str
    policy: str
    command: Literal["ALL", "SELECT"]
    roles: frozenset[str]
    reason: str


_AUDITOR_READ_REASON = (
    "the operator's export to a SIEM reads every tenant's records; the role is governed as an operator's "
    "(03 §1.2, 04 §5.3)"
)

POLICY_EXCEPTIONS: tuple[PolicyException, ...] = (
    PolicyException(
        table="control.tenants",
        policy="tenant_control_read",
        command="SELECT",
        roles=frozenset({"aep_control"}),
        reason="the control plane reads the list of tenants; it writes only its session's row (03 §3)",
    ),
    PolicyException(
        table="control.service_clients",
        policy="service_client_lookup",
        command="SELECT",
        roles=frozenset({"aep_app", "aep_control"}),
        reason=(
            "a machine caller is looked up by client id before its tenant is known (04 §3.8); a row is "
            "written only in its own tenant's session (03 §3)"
        ),
    ),
    *(
        PolicyException(
            table=table,
            policy="auditor_read",
            command="SELECT",
            roles=frozenset({"aep_auditor"}),
            reason=_AUDITOR_READ_REASON,
        )
        # The tables 03 §12 grants to aep_auditor; each later migration creates its own with
        # `rls(..., auditor_read=True)`.
        for table in (
            "audit.audit_events",
            "runtime.policy_decisions",
            "runtime.approval_requests",
            "runtime.approval_decisions",
            "runtime.approval_views",
            "runtime.proposed_actions",
            "runtime.guard_findings",
        )
    ),
)


def policy_exception(table: str, policy: str) -> PolicyException | None:
    return next((e for e in POLICY_EXCEPTIONS if e.table == table and e.policy == policy), None)


def store(table: str) -> Store | None:
    return next((s for s in TENANT_DATA_MAP if s.table == table), None)


def purge_order() -> list[str]:
    """The tables a purge deletes from, referencing tables first: each row-secured entry not marked `keep`."""
    return [
        s.table
        for s in reversed(TENANT_DATA_MAP)
        if s.on_purge != "keep" and s.table not in RLS_EXEMPT | PURGED_BY_CONTROL_PLANE
    ]


def purge_grants() -> list[str]:
    """The purge role's table grants (03 §12): table by table from the map, never "on all tables".

    A table without a row policy has nothing to hold this role to one tenant, so it gets nothing.
    """
    return [f"grant select, delete on {table} to aep_purge" for table in reversed(purge_order())]
