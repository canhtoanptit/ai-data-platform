"""What every migration that creates a tenant table uses: `rls()` and `apply_grants()` (03 §2.1, §12).

`rls()` writes the two policies of 03 §2.1, so that no migration types them by hand; `apply_grants()` runs
the grant block of 03 §12 at any revision, skipping a statement whose object does not exist yet.
"""

import re
from dataclasses import dataclass
from typing import Literal

import sqlalchemy as sa
from alembic import op

from aep.storage.tenant_data import TENANT_MATCH, purge_grants

_TABLE = re.compile(r"[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*")


def rls_statements(table: str, *, auditor_read: bool = False) -> list[str]:
    """The statements `rls()` executes, for a schema-qualified table name ('runtime.requests')."""
    if not _TABLE.fullmatch(table):
        raise ValueError(f"rls() needs a schema-qualified table name, got {table!r}")
    statements = [
        f"alter table {table} enable row level security",
        # Without FORCE the table's owner bypasses every policy, and a test run as the owner passes falsely.
        f"alter table {table} force  row level security",
        f"create policy tenant_isolation on {table}\n"
        f"    for all to aep_app, aep_control\n"
        f"    using      ({TENANT_MATCH})\n"
        f"    with check ({TENANT_MATCH})",
        f"create policy tenant_purge on {table}\n"
        f"    for all to aep_purge\n"
        f"    using ({TENANT_MATCH} and control.purge_allowed(tenant_id))",
    ]
    if auditor_read:
        # A listed exception of 03 §2.1 (POLICY_EXCEPTIONS): under forced row security the export role sees
        # nothing without it.
        statements.append(
            f"create policy auditor_read on {table}\n    for select to aep_auditor\n    using (true)"
        )
    return statements


def rls(table: str, *, auditor_read: bool = False) -> None:
    for statement in rls_statements(table, auditor_read=auditor_read):
        op.execute(statement)


# --- 03 §12 -------------------------------------------------------------------------------------------------
#
# The grant block as data. `apply_grants()` executes it; `expected_privileges()` says what it leaves in the
# catalogue, which `test_privileges_match_the_document` compares, as an exact set, with what is there; and a
# unit test compares the statements with the block in 03 §12. One list, three readers.

GrantKind = Literal["schema", "all_tables", "table", "function"]
_TARGET = {"schema": "schema ", "all_tables": "all tables in schema ", "table": "", "function": "function "}
# ON ALL TABLES IN SCHEMA reaches tables, partitioned tables, views, materialized and foreign tables.
_ALL_TABLES_KINDS = frozenset({"r", "p", "v", "m", "f"})


@dataclass(frozen=True)
class Grant:
    action: Literal["grant", "revoke"]
    privileges: tuple[str, ...]  # as written: 'select', 'usage', 'execute'
    kind: GrantKind
    objects: tuple[str, ...]  # schemas, schema-qualified tables, or function signatures
    roles: tuple[str, ...]  # 'public' for PUBLIC
    columns: tuple[str, ...] = ()  # a column-level grant on one table

    def sql(self) -> str:
        privileges = ", ".join(self.privileges)
        if self.columns:
            privileges += f" ({', '.join(self.columns)})"
        preposition = "to" if self.action == "grant" else "from"
        target = _TARGET[self.kind] + ", ".join(self.objects)
        return f"{self.action} {privileges} on {target} {preposition} {', '.join(self.roles)}"

    def needs(self) -> tuple[str, ...]:
        """The objects that must exist for the statement to run: `schema:`, `table:` or `function:`."""
        prefix = {"schema": "schema", "all_tables": "schema", "table": "table", "function": "function"}
        return tuple(f"{prefix[self.kind]}:{name}" for name in self.objects)


def _grant(privileges: str, kind: GrantKind, objects: str, roles: str, *, columns: str = "") -> Grant:
    return Grant("grant", _split(privileges), kind, _split(objects), _split(roles), _split(columns))


def _revoke(privileges: str, kind: GrantKind, objects: str, roles: str) -> Grant:
    return Grant("revoke", _split(privileges), kind, _split(objects), _split(roles))


def _split(names: str) -> tuple[str, ...]:
    return tuple(name.strip() for name in names.split(",") if name.strip())


def _purge_table(statement: str) -> str:
    match = re.fullmatch(r"grant select, delete on (\S+) to aep_purge", statement)
    if match is None:
        raise ValueError(f"unexpected purge grant: {statement!r}")
    return match.group(1)


AUDITOR_TABLES = (
    "audit.audit_events",
    "runtime.policy_decisions",
    "runtime.approval_requests",
    "runtime.approval_decisions",
    "runtime.approval_views",
    "runtime.proposed_actions",
    "runtime.guard_findings",
)
PURGE_COLUMNS = "tenant_id, status, purge_after, purge_authorised"  # what control.purge_allowed reads


def grants() -> list[Grant]:
    """03 §12, in order."""
    purge_tables = [_grant("select, delete", "table", _purge_table(s), "aep_purge") for s in purge_grants()]
    assert [g.sql() for g in purge_tables] == purge_grants()
    return [
        _grant(
            "usage",
            "schema",
            "control, runtime, knowledge, audit, evals",
            "aep_app, aep_control, aep_ops, aep_auditor",
        ),
        # runtime request path
        _grant("select, insert, update, delete", "all_tables", "runtime, knowledge", "aep_app"),
        _grant("select", "all_tables", "control", "aep_app"),
        _grant("select, insert", "table", "audit.audit_events", "aep_app"),
        # control plane; a tenant row is never deleted
        _grant("select, insert, update, delete", "all_tables", "control", "aep_control"),
        _revoke("delete", "table", "control.tenants", "aep_control"),
        _grant("select", "all_tables", "runtime", "aep_control"),
        _grant("select, insert", "table", "audit.audit_events", "aep_control"),
        _grant("select, insert", "all_tables", "evals", "aep_control"),
        # maintenance
        _grant("select, insert, update, delete", "all_tables", "runtime, knowledge", "aep_ops"),
        _grant("select", "all_tables", "control, audit", "aep_ops"),
        _grant("select, insert", "all_tables", "evals", "aep_ops"),
        # auditors: one statement per table, so that each applies from the migration that creates its table
        *(_grant("select", "table", table, "aep_auditor") for table in AUDITOR_TABLES),
        # a tenant's purge (04 §5.2): table by table from TENANT_DATA_MAP, never "on all tables"
        _grant("usage", "schema", "control, runtime, knowledge, audit", "aep_purge"),
        *purge_tables,
        _grant("select", "table", "control.tenants", "aep_purge", columns=PURGE_COLUMNS),
        # functions: nobody by default; a trigger needs no grant to fire
        _revoke("execute", "function", "control.purge_allowed(text)", "public"),
        _grant("execute", "function", "control.purge_allowed(text)", "aep_purge"),
        _revoke("execute", "function", "audit.check_chain_append()", "public"),
        # Nobody rewrites audit history; only the purge role deletes it, and row security holds it to the
        # tenant being removed.
        _revoke(
            "update, truncate",
            "table",
            "audit.audit_events",
            "aep_app, aep_control, aep_ops, aep_auditor, aep_purge",
        ),
        _revoke("delete", "table", "audit.audit_events", "aep_app, aep_control, aep_ops, aep_auditor"),
    ]


def grant_statements() -> list[tuple[str, tuple[str, ...]]]:
    """Each statement of 03 §12 with the objects that must exist for it to run."""
    return [(grant.sql(), grant.needs()) for grant in grants()]


@dataclass(frozen=True)
class Catalogue:
    """What exists in the database, for `expected_privileges`."""

    schemas: frozenset[str]
    relations: dict[str, str]  # 'schema.name' -> relkind
    columns: dict[str, tuple[str, ...]]  # 'schema.name' -> its column names
    functions: frozenset[str]  # signatures as regprocedure writes them: 'control.purge_allowed(text)'

    def has(self, need: str) -> bool:
        kind, _, name = need.partition(":")
        if kind == "schema":
            return name in self.schemas
        if kind == "table":
            return name in self.relations
        return name in self.functions


Privilege = tuple[
    str, str, str, str
]  # (grantee or 'public', 'schema'|'table'|'column'|'function', object, PRIVILEGE)


def expected_privileges(catalogue: Catalogue) -> set[Privilege]:
    """Every privilege 03 §12 leaves on the platform's objects, besides their owner's.

    Starts from PostgreSQL's defaults — nothing on a schema or a table; EXECUTE to PUBLIC on a function — and
    applies the grant block in order, skipping a statement whose object does not exist, as `apply_grants()`
    does.
    """
    acl: set[Privilege] = {("public", "function", f, "EXECUTE") for f in catalogue.functions}
    for grant in grants():
        if not all(catalogue.has(need) for need in grant.needs()):
            continue
        entries: set[Privilege] = set()
        for obj in grant.objects:
            if grant.kind == "all_tables":
                targets = [
                    r
                    for r, kind in catalogue.relations.items()
                    if r.split(".")[0] == obj and kind in _ALL_TABLES_KINDS
                ]
                kind = "table"
            else:
                targets, kind = [obj], "table" if grant.kind == "table" else grant.kind
            for target in targets:
                for role in grant.roles:
                    for privilege in grant.privileges:
                        if grant.columns:
                            entries |= {
                                (role, "column", f"{target}.{c}", privilege.upper()) for c in grant.columns
                            }
                        else:
                            entries.add((role, kind, target, privilege.upper()))
        if grant.action == "grant":
            acl |= entries
        else:
            acl -= entries
    return acl


_EXISTS = {
    "schema": "select to_regnamespace(:name) is not null",
    "table": "select to_regclass(:name) is not null",
    "function": "select to_regprocedure(:name) is not null",
}


def _exists(bind: sa.Connection, obj: str) -> bool:
    kind, _, name = obj.partition(":")
    return bool(bind.execute(sa.text(_EXISTS[kind]), {"name": name}).scalar())


def apply_grants() -> None:
    """Run 03 §12. Idempotent, and safe at any revision: a statement whose object is missing is skipped.

    Grants are not inherited by tables created later, so every migration ends with this call.
    """
    bind = op.get_bind()
    for grant in grants():
        if all(_exists(bind, obj) for obj in grant.needs()):
            op.execute(grant.sql())
