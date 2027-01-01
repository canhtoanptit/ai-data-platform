"""The migrations say what 03-data-model.md says (WP-0.3): its SQL is the source of truth, copied verbatim.

Reads the migration modules and the document as text; no database.
"""

import importlib.util
import re
from functools import cache
from pathlib import Path
from types import ModuleType

import pytest

from aep.storage import tables
from aep.storage.tenant_data import TENANT_DATA_MAP, purge_grants
from migrations import _helpers

pytestmark = pytest.mark.unit

AEP_DIR = Path(__file__).resolve().parents[2]
DATA_MODEL = AEP_DIR.parent / "docs" / "platform" / "03-data-model.md"


@cache
def migration_0001() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "migration_0001", AEP_DIR / "migrations/versions/0001_base.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@cache
def migration_0002() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "migration_0002", AEP_DIR / "migrations/versions/0002_registry.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sql_blocks(heading: str) -> list[str]:
    """The ```sql blocks of one section of 03, up to the next heading of level 2 or 3."""
    text = DATA_MODEL.read_text()
    start = text.index(heading + "\n") + len(heading)
    following = re.search(r"\n#{2,3} ", text[start:])
    section = text[start : start + following.start()] if following else text[start:]
    return re.findall(r"```sql\n(.*?)```", section, re.DOTALL)


def statements(sql: str) -> list[str]:
    """Statements without comments, whitespace collapsed — to compare a block with code that builds it."""
    without_comments = re.sub(r"--[^\n]*", "", sql)
    return [" ".join(part.split()) for part in without_comments.split(";") if part.strip()]


def test_tenancy_is_section_3_verbatim() -> None:
    (block,) = sql_blocks("## 3. Tenancy (`0001`)")
    assert migration_0001().TENANCY == block


def test_audit_is_section_9_verbatim() -> None:
    table, policies, chain = sql_blocks("## 9. Audit (`0001`)")
    assert migration_0001().AUDIT == table
    assert migration_0001().AUDIT_POLICIES == policies
    assert migration_0001().AUDIT_CHAIN == chain


def test_expected_privileges_follow_the_grant_block() -> None:
    catalogue = _helpers.Catalogue(
        schemas=frozenset({"control", "runtime", "knowledge", "audit", "evals"}),
        relations={
            "control.tenants": "r",
            "runtime.subjects": "r",
            "audit.audit_events": "r",
            "control.v": "v",
        },
        columns={},
        functions=frozenset({"control.purge_allowed(text)", "audit.check_chain_append()"}),
    )
    expected = _helpers.expected_privileges(catalogue)
    assert ("aep_control", "table", "control.tenants", "DELETE") not in expected  # granted, then revoked
    assert ("aep_control", "table", "control.v", "DELETE") in expected  # "all tables" reaches views
    assert ("aep_purge", "table", "control.tenants", "SELECT") not in expected
    assert ("aep_purge", "column", "control.tenants.status", "SELECT") in expected
    assert ("public", "function", "control.purge_allowed(text)", "EXECUTE") not in expected
    assert ("aep_purge", "function", "control.purge_allowed(text)", "EXECUTE") in expected
    assert not any(p[2] == "audit.check_chain_append()" for p in expected)
    assert not any(role == "aep_auditor" and obj.startswith("runtime.policy") for role, _, obj, _ in expected)


def test_purge_function_is_section_2_1_verbatim() -> None:
    function = sql_blocks("### 2.1 Row-level security pattern")[1]
    # The block opens with two comment lines; the migration carries the statement.
    assert migration_0001().PURGE_ALLOWED == function[function.index("create function") :]


def test_rls_emits_the_pattern_of_section_2_1() -> None:
    pattern = sql_blocks("### 2.1 Row-level security pattern")[0]
    expected = statements(pattern.replace("<t>", "runtime.requests"))
    assert statements(";".join(_helpers.rls_statements("runtime.requests"))) == expected
    with_auditor = statements(";".join(_helpers.rls_statements("runtime.requests", auditor_read=True)))
    assert with_auditor == [
        *expected,
        "create policy auditor_read on runtime.requests for select to aep_auditor using (true)",
    ]


@pytest.mark.parametrize("table", ["requests", "runtime.Requests", "runtime.requests; drop table x", ""])
def test_rls_refuses_anything_but_a_qualified_name(table: str) -> None:
    with pytest.raises(ValueError, match="schema-qualified"):
        _helpers.rls_statements(table)


def test_rls_tables_of_0001_are_its_tenant_tables_with_the_pattern() -> None:
    assert migration_0001().RLS_TABLES == (
        "control.role_bindings",
        "control.subject_locks",
        "control.admin_changes",
        "runtime.subjects",
    )


def test_grant_block_is_section_12() -> None:
    (block,) = sql_blocks("## 12. Grants")
    documented = []
    for statement in statements(block):
        if "<each such table>" in statement:
            documented.extend(statements(";".join(purge_grants())))
        else:
            documented.append(statement)
    assert [" ".join(s.split()) for s, _ in _helpers.grant_statements()] == documented


def test_every_grant_names_what_it_needs() -> None:
    for statement, needs in _helpers.grant_statements():
        assert needs, statement
        for obj in needs:
            kind, _, name = obj.partition(":")
            assert kind in {"schema", "table", "function"}, obj
            if kind == "table":
                assert f" {name} " in f" {statement} ", (statement, obj)


def test_purge_grant_parser_refuses_anything_else() -> None:
    with pytest.raises(ValueError, match="unexpected purge grant"):
        _helpers._purge_table("grant all on runtime.subjects to aep_purge")


def test_registry_is_section_4_verbatim() -> None:
    (block,) = sql_blocks("## 4. Registry (`0002`)")
    (views,) = sql_blocks("### 4.1 Readable views")
    assert migration_0002().REGISTRY == block
    assert migration_0002().VIEWS == views


def test_registry_tenant_tables_are_the_two_the_document_names() -> None:
    """03 §4: `tenant_packs` and `tenant_capability_overrides` carry a tenant and get the row policies; every
    other table of the section is the platform's. A table of the block with a `tenant_id` column is in
    `RLS_TABLES`, and no other is."""
    (block,) = sql_blocks("## 4. Registry (`0002`)")
    carriers = set()
    for table, body in re.findall(r"create table (control\.\w+) \((.*?)\n\);", block, re.DOTALL):
        if re.search(r"^\s*tenant_id\s", body, re.MULTILINE):
            carriers.add(table)
    assert carriers == set(migration_0002().RLS_TABLES)
    assert migration_0002().down_revision == migration_0001().revision
    mapped = {store.table for store in TENANT_DATA_MAP}
    assert set(migration_0002().RLS_TABLES) <= mapped


def test_every_table_of_the_registry_block_has_a_core_definition() -> None:
    (block,) = sql_blocks("## 4. Registry (`0002`)")
    created = set(re.findall(r"create table (control\.\w+)", block))
    assert created <= set(tables.metadata.tables)
