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
def migration_0003() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "migration_0003", AEP_DIR / "migrations/versions/0003_runtime_core.py"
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


def test_runtime_core_is_section_5_verbatim() -> None:
    (block,) = sql_blocks("## 5. Conversations and requests (`0003`)")
    assert migration_0003().RUNTIME_CORE == block
    assert migration_0003().down_revision == migration_0002().revision


def test_runtime_core_tenant_tables_are_all_four_of_the_section() -> None:
    """03 §5: "All four tables: §2.1 RLS pattern". Each has a `tenant_id` column, a row policy from `rls()`
    (no `auditor_read`: none is granted to the export role, §12) and an entry in `TENANT_DATA_MAP`."""
    (block,) = sql_blocks("## 5. Conversations and requests (`0003`)")
    carriers = set()
    for table, body in re.findall(r"create table (runtime\.\w+) \((.*?)\n\);", block, re.DOTALL):
        if re.search(r"^\s*tenant_id\s", body, re.MULTILINE):
            carriers.add(table)
    assert carriers == set(migration_0003().RLS_TABLES) and len(carriers) == 4
    assert carriers <= {store.table for store in TENANT_DATA_MAP}
    assert not carriers & {table for table in _helpers.AUDITOR_TABLES}
    assert carriers <= set(tables_names())


def test_the_columns_work_packages_depend_on_are_in_the_block() -> None:
    """WP-2.1 names columns a later package reads: they are in 03 §5, which the migration copies."""
    (block,) = sql_blocks("## 5. Conversations and requests (`0003`)")
    requests = re.search(r"create table runtime\.requests \((.*?)\n\);", block, re.DOTALL)
    calls = re.search(r"create table runtime\.model_calls \((.*?)\n\);", block, re.DOTALL)
    assert requests is not None and calls is not None
    for column in ("timezone", "run_deadline_at", "origin", "confirm_requested", "initial_taint"):
        assert re.search(rf"^\s*{column}\s", requests.group(1), re.MULTILINE), column
    for column in ("content_ref", "content_expires_at"):
        assert re.search(rf"^\s*{column}\s", calls.group(1), re.MULTILINE), column
    purposes = re.search(r"purpose\s+text not null check \(purpose in \((.*?)\)\)", calls.group(1))
    assert purposes is not None
    assert sorted(re.findall(r"'(\w+)'", purposes.group(1))) == sorted(
        ["intent", "plan", "agent", "respond", "summarize", "embed", "rerank", "guard", "eval", "query"]
    )


def tables_names() -> list[str]:
    return [f"{t.schema}.{t.name}" for t in tables.metadata.tables.values()]


@cache
def migration_0005() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "migration_0005", AEP_DIR / "migrations/versions/0005_tool_executions.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_tool_executions_are_their_parts_of_sections_6_and_7_verbatim() -> None:
    """0005 is 03 §6 from `runtime.tool_executions` on (0004 has what comes before) and the `task_outputs`
    part of 03 §7 (0006 has the rest), each copied exactly."""
    (section6, *_) = sql_blocks("## 6. Policy decisions and tool executions (`0004`, `0005`)")
    (section7, *_) = sql_blocks("## 7. Orchestration (`0006`; `task_outputs` in `0005`)")
    module = migration_0005()
    assert module.TOOL_EXECUTIONS == section6[section6.index("create table runtime.tool_executions") :]
    start = section7.index("-- Task and tool outputs, stored once")
    end = section7.index("create table runtime.agent_runs")
    assert module.TASK_OUTPUTS == section7[start:end].rstrip("\n") + "\n"
    assert (module.revision, module.down_revision) == ("0005", "0004")


def test_tool_execution_tables_are_tenant_tables_with_the_pattern() -> None:
    """Both tables of 0005 carry a `tenant_id`, get their row policies from `rls()` (no `auditor_read`: 03 §12
    grants neither to the export role), and are in `TENANT_DATA_MAP` — after the decisions they reference."""
    module = migration_0005()
    created = set(re.findall(r"create table (runtime\.\w+)", module.TOOL_EXECUTIONS + module.TASK_OUTPUTS))
    assert set(module.RLS_TABLES) == created == {"runtime.tool_executions", "runtime.task_outputs"}
    assert not created & set(_helpers.AUDITOR_TABLES)
    order = [store.table for store in TENANT_DATA_MAP]
    assert order.index("runtime.policy_decisions") < order.index("runtime.tool_executions")
    assert created <= set(tables_names())


def test_the_indexes_the_gateway_relies_on_are_in_the_block() -> None:
    """The partial unique indexes are the guarantee (02 §11.4): one `succeeded` and one `running` per key."""
    module = migration_0005()
    text = " ".join(module.TOOL_EXECUTIONS.split())
    assert (
        "create unique index tool_executions_succeeded_once on runtime.tool_executions "
        "(tenant_id, idempotency_key) where status = 'succeeded'" in text
    )
    assert (
        "create unique index tool_executions_running_once on runtime.tool_executions "
        "(tenant_id, idempotency_key) where status = 'running'" in text
    )
    assert "create index task_outputs_request on runtime.task_outputs (tenant_id, request_id)" in (
        " ".join(module.TASK_OUTPUTS.split())
    )


@cache
def migration_0006() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "migration_0006", AEP_DIR / "migrations/versions/0006_orchestration.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_orchestration_is_its_parts_of_sections_7_and_11_verbatim() -> None:
    """0006 is 03 §7 without `task_outputs` (0005's) and the `runtime.outbox` part of 03 §11, each copied
    exactly — the two indexes of the outbox included."""
    (section7, *_) = sql_blocks("## 7. Orchestration (`0006`; `task_outputs` in `0005`)")
    (section11, *_) = sql_blocks(
        "## 11. Memory, events, usage, evaluation, feedback, guard findings (`0006`, `0008`–`0012`)"  # noqa: RUF001 - the heading as written
    )
    module = migration_0006()
    assert (
        module.RUNS == section7[: section7.index("-- Task and tool outputs, stored once")].rstrip("\n") + "\n"
    )
    assert module.AGENT_RUNS == section7[section7.index("create table runtime.agent_runs") :]
    start = section11.index("-- Transactional outbox.")
    end = section11.index("-- Daily rollup")
    assert module.OUTBOX == section11[start:end].rstrip("\n") + "\n"
    assert (
        "create index outbox_unpublished" in module.OUTBOX and "create index outbox_request" in module.OUTBOX
    )
    assert (module.revision, module.down_revision) == ("0006", "0005")


def test_orchestration_tables_are_tenant_tables_with_the_pattern() -> None:
    """The five tables of 0006 carry a `tenant_id`, get their row policies from `rls()` (no `auditor_read`:
    03 §12 grants none to the export role), are in `TENANT_DATA_MAP` after what they reference, and have a
    core definition."""
    module = migration_0006()
    sql = module.RUNS + module.AGENT_RUNS + module.OUTBOX
    created = set(re.findall(r"create table (runtime\.\w+)", sql))
    assert (
        set(module.RLS_TABLES)
        == created
        == {
            "runtime.plans",
            "runtime.workflow_runs",
            "runtime.task_runs",
            "runtime.agent_runs",
            "runtime.outbox",
        }
    )
    for table, body in re.findall(r"create table (runtime\.\w+) \((.*?)\n\);", sql, re.DOTALL):
        assert re.search(r"^\s*tenant_id\s+text not null", body, re.MULTILINE), table
    assert not created & set(_helpers.AUDITOR_TABLES)
    order = [store.table for store in TENANT_DATA_MAP]
    assert (
        order.index("runtime.plans") < order.index("runtime.workflow_runs") < order.index("runtime.task_runs")
    )
    assert created <= set(tables_names())


def test_the_columns_later_work_packages_depend_on_are_in_0006() -> None:
    module = migration_0006()
    text = " ".join((module.RUNS + module.AGENT_RUNS).split())
    assert "'planner', 'workflow_manifest', 'direct', 'compound'" in text
    for column in ("cancel_requested_at timestamptz", "defaults_at timestamptz", "reconcile_attempts int"):
        assert column in text, column
    assert "stop_reason text check" in text
