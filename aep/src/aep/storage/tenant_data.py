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
    Store(table="control.subject_locks", on_purge="delete"),
    Store(table="control.admin_changes", on_purge="delete"),
    Store(table="runtime.subjects", on_purge="delete"),
    Store(table="audit.audit_events", on_purge="export_then_delete"),
)

# Tables with a `tenant_id` column and no tenant policy. Each needs its reason; do not add one without.
RLS_EXEMPT_REASONS: dict[str, str] = {
    "control.service_clients": (
        "looked up by client id before a tenant is known, to learn which tenant a machine caller belongs "
        "to (04 §3.8); the purge role is granted nothing on it"
    ),
}
RLS_EXEMPT: frozenset[str] = frozenset(RLS_EXEMPT_REASONS)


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
        policy="tenant_admin",
        command="ALL",
        roles=frozenset({"aep_control"}),
        reason="the control plane administers the list of tenants itself (03 §3)",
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
    return [s.table for s in reversed(TENANT_DATA_MAP) if s.on_purge != "keep" and s.table not in RLS_EXEMPT]


def purge_grants() -> list[str]:
    """The purge role's table grants (03 §12): table by table from the map, never "on all tables".

    A table without a row policy has nothing to hold this role to one tenant, so it gets nothing.
    """
    return [f"grant select, delete on {table} to aep_purge" for table in reversed(purge_order())]
