"""The independent review's findings on `PlanValidator` (WP-4.1 round 4), one test or more each.

B3 the report names its plan; B4 a string is grounded only by one as long after folding; B5 policy is asked
last; B7 local `$ref`s are followed; B8 what is bound is present wherever the schema asks for it; B9 a
`patternProperties` map at the cap stays fast; B10 the plan's prose is bounded, a path through branches has
no type verdict, a stopped capability is `revoked`.
"""

import time
from pathlib import Path
from typing import Any

import pytest

from aep.common.hashing import canonical_json, sha256_hex
from aep.common.paths import resolve_in_schema
from aep.common.plan import Plan, PlanContent
from aep.common.schemas import MAX_REF_DEPTH, MAX_RESOLVED_NODES, resolve_local_refs
from aep.common.settings import Settings
from aep.common.types import ExecutionBudget
from aep.planning.validator import PlanValidator
from aep.policies.static import PackRules
from tests.support.context import make_ctx
from tests.support.determinism import FixedClock
from tests.support.policy import GrantedPermissions, static_policy
from tests.support.registry import registry_with
from tests.unit.test_plan_validator import (
    GRANTS,
    HOSTS,
    ROUTING,
    TESTING,
    THREE_TASKS,
    Rig,
    bind,
    capability,
    codes,
    copy_of_testing_pack,
    grounding,
    object_schema,
    reasons,
    task,
)

pytestmark = pytest.mark.unit

DRAFT = "https://json-schema.org/draft/2020-12/schema"


def open_object(properties: dict[str, Any], **keywords: Any) -> dict[str, Any]:
    return {
        "$schema": DRAFT,
        "type": "object",
        "properties": properties,
        "additionalProperties": True,
        **keywords,
    }


def rig_with(
    settings: Settings, tmp_path: Path, *caps: tuple[dict[str, Any], dict[str, Any]], **kw: Any
) -> Rig:
    """A `testing_pack` copy holding each capability with its input schema (`schemas/<id>-in.json`)."""
    docs, schemas = [], {}
    for doc, schema in caps:
        name = doc["metadata"]["id"].replace(".", "-") + "-in.json"
        doc["spec"]["inputSchema"] = f"schemas/{name}"
        schemas[name] = schema
        docs.append(doc)
    text_out = object_schema({"text": {"type": "string"}, "s": {"type": "string"}, "n": {"type": "integer"}})
    source = capability("testing.src.run", output_schema="schemas/src-out.json")
    schemas["src-out.json"] = text_out
    return Rig(settings, copy_of_testing_pack(tmp_path, source, *docs, schemas=schemas), ROUTING, **kw)


SRC = task("s", "testing.src.run", input={"text": "x"})


# ============================================================================== B3: the report names its plan


def plan_of(*tasks: dict[str, Any], plan_id: str | None = "p") -> dict[str, Any]:
    plan: dict[str, Any] = {"goal": "g", "execution_mode": "workflow", "tasks": list(tasks)}
    return {"plan_id": plan_id, **plan} if plan_id is not None else plan


async def validate(rig: Rig, plan: Any) -> Any:
    return await rig.validator.validate(plan, make_ctx("alice"), source="workflow_manifest")


async def test_the_report_names_its_plan(settings: Settings) -> None:
    rig = Rig(settings)
    plan = plan_of(*THREE_TASKS)
    report = await validate(rig, plan)
    assert report.plan_hash == sha256_hex(canonical_json(Plan.model_validate(plan).model_dump()))
    # The id is part of what is named; a draft without one is another plan.
    draft = await validate(rig, plan_of(*THREE_TASKS, plan_id=None))
    assert draft.plan_hash == sha256_hex(
        canonical_json(PlanContent.model_validate(plan_of(*THREE_TASKS, plan_id=None)).model_dump())
    )
    assert draft.plan_hash != report.plan_hash
    # A plan that did not parse has no hash; one check 1 refused for another reason still has one.
    assert (await validate(rig, {"plan_id": "p", "tasks": "nope"})).plan_hash == ""
    wrong_mode = await rig.validator.validate(plan, make_ctx("alice"), source="direct")
    assert not wrong_mode.valid and wrong_mode.plan_hash == report.plan_hash


async def test_normalise_refuses_another_plans_report(settings: Settings) -> None:
    rig = Rig(settings)
    a = plan_of(
        task("a", "testing.echo.run", input={"text": "x"}),
        task("b", "rt.sales.read", input={"period": "2026-Q2"}),
    )
    report = await validate(rig, a)
    assert report.valid
    b = plan_of(
        task("a", "testing.nope.run", input={"text": "'; drop table users; --"}),
        task("b", "rt.sales.read", input={"period": "select * from users"}),
    )
    with pytest.raises(ValueError, match="does not belong"):
        rig.validator.normalise(Plan.model_validate(b), report)


async def test_normalise_refuses_a_plan_changed_after_it_was_validated(settings: Settings) -> None:
    rig = Rig(settings)
    plan = Plan.model_validate(plan_of(task("a", "testing.echo.run", input={"text": "x"})))
    report = await validate(rig, plan)
    assert rig.validator.normalise(plan, report).tasks
    plan.tasks[0].input["text"] = "'; drop table users; --"
    with pytest.raises(ValueError, match="does not belong"):
        rig.validator.normalise(plan, report)


async def test_normalise_refuses_a_plan_whose_versions_were_changed(settings: Settings) -> None:
    rig = Rig(settings)
    plan = Plan.model_validate(plan_of(*THREE_TASKS))
    report = await validate(rig, plan)
    # Pinning a version after validation changes the plan, even to the version the report resolved.
    pinned = plan.model_copy(
        update={"tasks": [plan.tasks[0].model_copy(update={"capability_version": "1.0.0"}), *plan.tasks[1:]]}
    )
    with pytest.raises(ValueError, match="does not belong"):
        rig.validator.normalise(pinned, report)
    # A report without the hash is not one `validate` made.
    with pytest.raises(ValueError, match="does not belong"):
        rig.validator.normalise(plan, report.model_copy(update={"plan_hash": ""}))


# ============================================================= B4: as long after folding, through the checks


async def test_an_entity_padded_with_marks_or_whitespace_grounds_nothing(
    settings: Settings, tmp_path: Path
) -> None:
    open_cap = capability("testing.g.open")
    rig = rig_with(settings, tmp_path, (open_cap, open_object({"s": {"type": "string"}})))
    offered = grounding("testing.g.open", entities={"c": "Acme Corp"})
    for value in ("Acme Corp" + "́̂̃̄" * 2500, "Acme" + " \t\n　" * 12_500 + "Corp"):
        report = await rig.check(
            task("a", "testing.g.open", input={"s": value}), source="planner", grounding=offered
        )
        assert codes(report) == ["plan.ungrounded_argument"]
    report = await rig.check(
        task("a", "testing.g.open", input={"s": "ACME CORP"}), source="planner", grounding=offered
    )
    assert report.valid


# ================================================================================== B5: policy is asked last

DENY_ABOVE_5000 = {
    "testing_pack": PackRules(
        deny=lambda d: ["big"] if (d["context"]["arguments_summary"].get("amount") or 0) > 5000 else [],
        require_approval=lambda d: (d["context"]["arguments_summary"].get("amount") or 0) > 1000,
    )
}


def pay_rig(settings: Settings, tmp_path: Path) -> Rig:
    pay = capability("testing.pay.run")
    pay["spec"]["authorization"]["policyArguments"] = ["amount"]
    schema = object_schema({"amount": {"type": "number"}, "note": {"type": "string"}}, ["amount"])
    return rig_with(settings, tmp_path, (pay, schema), rules=DENY_ABOVE_5000)


async def test_policy_is_not_asked_of_a_plan_another_check_refuses(
    settings: Settings, tmp_path: Path
) -> None:
    rig = pay_rig(settings, tmp_path)
    report = await rig.check(
        task("big", "testing.pay.run", input={"amount": 1500}),
        task("odd", "testing.pay.run", input={"amount": 2, "note": "select * from users"}),
    )
    assert codes(report) == ["plan.forbidden_content"]
    # No decision was written, and an invalid plan pauses for nothing.
    assert rig.decisions() == [] and report.approvals_required == [] and report.confirmations_required == []


async def test_policy_is_asked_last_of_a_plan_the_others_accept(settings: Settings, tmp_path: Path) -> None:
    rig = pay_rig(settings, tmp_path)
    report = await rig.check(
        task("big", "testing.pay.run", input={"amount": 1500}),
        task("huge", "testing.pay.run", input={"amount": 9000}),
    )
    assert [(i.code, i.task_id, i.details["reason"]) for i in report.issues] == [
        ("plan.unauthorized_task", "huge", "denied")
    ]
    assert len(rig.decisions()) == 2  # one per distinct (capability, summary)
    assert report.approvals_required == []  # the plan is invalid: `big` would have paused, nothing will run
    valid = await rig.check(task("big", "testing.pay.run", input={"amount": 1500}))
    assert valid.valid and valid.approvals_required == ["big"]


async def test_a_plan_past_max_tasks_writes_no_decision(settings: Settings, tmp_path: Path) -> None:
    rig = pay_rig(settings, tmp_path)
    ctx = make_ctx("alice").model_copy(update={"budget": ExecutionBudget(max_tasks=2)})
    tasks = [task(f"t{i}", "testing.pay.run", input={"amount": i}) for i in range(3)]
    report = await rig.check(*tasks, ctx=ctx)
    assert codes(report) == ["plan.budget_exceeded"] and rig.decisions() == []


# ============================================================================ B7: local references followed


def test_local_references_are_followed_where_finite() -> None:
    schema = {
        "type": "object",
        "$defs": {"x": {"enum": ["q"]}, "both": {"type": "string", "maxLength": 5}},
        "properties": {
            "t": {"$ref": "#/$defs/x"},
            "u": {"$ref": "#/$defs/both", "description": "beside"},
            "v": {"$ref": "#/$defs/both", "maxLength": 3},
            "w": {"$ref": "#/$defs/missing"},
            "e": {"enum": [{"$ref": "#/$defs/x"}]},  # data, never followed
        },
    }
    resolved = resolve_local_refs(schema)
    props = resolved["properties"]
    assert props["t"] == {"enum": ["q"]}
    assert props["u"] == {"type": "string", "maxLength": 5, "description": "beside"}
    assert props["v"] == {"maxLength": 3, "allOf": [{"type": "string", "maxLength": 5}]}
    assert props["w"] == {"$ref": "#/$defs/missing"}
    assert props["e"] == {"enum": [{"$ref": "#/$defs/x"}]}
    assert schema["properties"]["t"] == {"$ref": "#/$defs/x"}  # the input is not changed


def test_a_recursive_schema_terminates_and_keeps_its_reference() -> None:
    tree = {"type": "object", "properties": {"child": {"$ref": "#"}, "name": {"type": "string"}}}
    resolved = resolve_local_refs(tree)
    assert resolved["properties"]["child"]["properties"]["child"] == {"$ref": "#"}
    mutual = {
        "$defs": {
            "a": {"properties": {"b": {"$ref": "#/$defs/b"}}},
            "b": {"properties": {"a": {"$ref": "#/$defs/a"}}},
        },
        "properties": {"x": {"$ref": "#/$defs/a"}},
    }
    started = time.perf_counter()
    resolved = resolve_local_refs(mutual)
    assert time.perf_counter() - started < 1
    assert resolved["properties"]["x"]["properties"]["b"]["properties"]["a"] == {"$ref": "#/$defs/a"}


def test_following_references_is_bounded() -> None:
    # Each level refers to the next twice: 2**30 nodes if followed blindly.
    defs = {
        f"d{i}": {
            "type": "object",
            "properties": {"l": {"$ref": f"#/$defs/d{i + 1}"}, "r": {"$ref": f"#/$defs/d{i + 1}"}},
        }
        for i in range(30)
    }
    defs["d30"] = {"type": "string"}
    schema = {"$defs": defs, "properties": {"x": {"$ref": "#/$defs/d0"}}}
    started = time.perf_counter()
    resolved = resolve_local_refs(schema)
    assert time.perf_counter() - started < 2
    assert MAX_REF_DEPTH == 16 and MAX_RESOLVED_NODES == 20_000
    node = resolved["properties"]["x"]
    depth = 0
    while "$ref" not in node and depth < 40:
        node = node["properties"]["l"]
        depth += 1
    assert "$ref" in node and depth <= MAX_REF_DEPTH


async def test_the_checks_see_through_a_reference(settings: Settings, tmp_path: Path) -> None:
    """The rows of the review's script: an enum behind a `$ref`, or in an `allOf`, is a closed list for check
    15; check 8 still refuses a value outside it."""
    cap = capability("testing.g.allof")
    schema = open_object(
        {"s": {"allOf": [{"enum": ["a", "b"]}]}, "t": {"$ref": "#/$defs/x"}},
        **{"$defs": {"x": {"enum": ["q"]}}},
    )
    rig = rig_with(settings, tmp_path, (cap, schema))
    offered = grounding("testing.g.allof")
    for value in ({"s": "a"}, {"t": "q"}):
        report = await rig.check(
            task("a", "testing.g.allof", input=value), source="planner", grounding=offered
        )
        assert report.valid, value
    for value in ({"s": "zz"}, {"t": "qq"}):
        report = await rig.check(
            task("a", "testing.g.allof", input=value), source="planner", grounding=offered
        )
        # A closed list grounds its members; check 8 is what refuses the rest.
        assert codes(report) == ["plan.input_invalid"], value


# ============================================================================== B8: bound arguments present


B8_CAPS = {
    "testing.r.anyreq": open_object(
        {"a": {"type": "string"}, "b": {"type": "string"}}, anyOf=[{"required": ["a"]}, {"required": ["b"]}]
    ),
    "testing.r.minprops": open_object({"a": {"type": "string"}}, minProperties=1),
    "testing.r.depreq": open_object(
        {"a": {"type": "string"}, "b": {"type": "string"}}, dependentRequired={"a": ["b"]}
    ),
    "testing.r.ifthen": open_object(
        {"a": {"type": "string"}, "b": {"type": "string"}},
        **{"if": {"properties": {"a": {"const": "x"}}, "required": ["a"]}, "then": {"required": ["b"]}},
    ),
}


@pytest.fixture
def b8_rig(settings: Settings, tmp_path: Path) -> Rig:
    return rig_with(settings, tmp_path, *((capability(cid), schema) for cid, schema in B8_CAPS.items()))


@pytest.mark.parametrize(
    ("capability_id", "literal", "bound"),
    [
        ("testing.r.anyreq", {}, {"a": "$.s"}),
        ("testing.r.minprops", {}, {"a": "$.s"}),
        ("testing.r.depreq", {"a": "x"}, {"b": "$.s"}),
        ("testing.r.ifthen", {"a": "x"}, {"b": "$.s"}),
    ],
)
async def test_what_is_bound_is_present_wherever_the_schema_asks(
    b8_rig: Rig, capability_id: str, literal: dict[str, Any], bound: dict[str, str]
) -> None:
    bindings = {name: bind("s", path) for name, path in bound.items()}
    report = await b8_rig.check(SRC, task("a", capability_id, input=literal, input_bindings=bindings))
    assert report.valid, report.issues
    # Its literal twin: the same names written as values.
    twin = {**literal, **{name: "y" for name in bound}}
    assert (await b8_rig.check(task("a", capability_id, input=twin))).valid
    # And with neither, the schema's demand stands.
    if capability_id != "testing.r.ifthen":
        report = await b8_rig.check(task("a", capability_id, input=literal))
        assert reasons(report, "plan.input_invalid") == ["schema"]
    else:
        report = await b8_rig.check(task("a", capability_id, input={"a": "x"}))
        assert reasons(report, "plan.input_invalid") == ["schema"]


async def test_a_wrong_literal_beside_a_bound_argument_is_still_refused(b8_rig: Rig) -> None:
    report = await b8_rig.check(
        SRC, task("a", "testing.r.depreq", input={"a": 5}, input_bindings={"b": bind("s", "$.s")})
    )
    assert reasons(report, "plan.input_invalid") == ["schema"]
    assert report.issues[0].details["violations"] == [{"path": "/a", "message": "does not satisfy `type`"}]


async def test_a_verdict_that_turns_on_a_bound_value_is_not_given(b8_rig: Rig) -> None:
    # `if a == "x" then b is required`: with `a` bound, whether `then` applies is not known here.
    report = await b8_rig.check(
        SRC, task("a", "testing.r.ifthen", input={}, input_bindings={"a": bind("s", "$.s")})
    )
    assert report.valid, report.issues


# ========================================================================== B9: patternProperties at the cap


async def test_pattern_properties_at_the_cap_stay_fast(settings: Settings, tmp_path: Path) -> None:
    patterns = {f"^zz{i}_[0-9]+$": {"type": "string"} for i in range(64)}
    cap = capability("testing.c.pp", free_text=("m",))
    schema = open_object(
        {"m": {"type": "object", "patternProperties": patterns, "additionalProperties": True}}
    )
    rig = rig_with(settings, tmp_path, (cap, schema))
    keys = {f"k{i}": "v" for i in range(5000)}
    timings = []
    for _ in range(2):
        started = time.perf_counter()
        report = await rig.check(task("a", "testing.c.pp", input={"m": keys}))
        timings.append(time.perf_counter() - started)
    assert report.valid and min(timings) < 1, timings


# ================================================================================== B10: the smaller ones


@pytest.mark.parametrize(
    ("fields", "valid"),
    [
        ({"goal": "g" * 2000}, True),
        ({"goal": "g" * 2001}, False),
        ({"completion_criteria": ["c" * 500] * 10}, True),
        ({"completion_criteria": ["c"] * 11}, False),
        ({"completion_criteria": ["c" * 501]}, False),
        ({"goal": "select * from users; drop table users"}, True),  # prose: check 13 does not read it
    ],
)
async def test_the_plans_prose_is_bounded(settings: Settings, fields: dict[str, Any], valid: bool) -> None:
    report = await Rig(settings).check(task("a", "testing.echo.run", input={"text": "x"}), **fields)
    assert report.valid is valid
    if not valid:
        assert reasons(report) == ["not_a_plan"]


def test_a_path_through_branches_is_flagged() -> None:
    schema = {
        "type": "object",
        "properties": {
            "anyobj": {
                "anyOf": [
                    {"type": "object", "properties": {"k": {"type": "string"}}},
                    {"type": "object", "properties": {"k": {"type": "integer"}}},
                ]
            },
            "plain": {"type": "object", "properties": {"k": {"type": "string"}}},
        },
    }
    assert resolve_in_schema(schema, "$.anyobj.k").branched
    assert not resolve_in_schema(schema, "$.plain.k").branched


async def test_no_type_verdict_through_branches(settings: Settings, tmp_path: Path) -> None:
    producer = capability("testing.b.out", output_schema="schemas/b-out.json")
    consumer = capability("testing.b.in", input_schema="schemas/b-in.json")
    out = object_schema(
        {
            "anyobj": {
                "anyOf": [
                    {"type": "object", "properties": {"k": {"type": "string"}}},
                    {"type": "object", "properties": {"k": {"type": "integer"}}},
                ]
            },
            "plain": {"type": "object", "properties": {"k": {"type": "string"}}},
        }
    )
    schemas = {"b-out.json": out, "b-in.json": object_schema({"i": {"type": "integer"}})}
    rig = Rig(settings, copy_of_testing_pack(tmp_path, producer, consumer, schemas=schemas), ROUTING)
    make = task("o", "testing.b.out", input={"text": "x"})
    report = await rig.check(make, task("u", "testing.b.in", input_bindings={"i": bind("o", "$.anyobj.k")}))
    assert report.valid, report.issues
    report = await rig.check(make, task("u", "testing.b.in", input_bindings={"i": bind("o", "$.plain.k")}))
    assert reasons(report, "plan.binding_invalid") == ["type_mismatch"]


@pytest.mark.parametrize("status", ["suspended", "retired"])
async def test_a_stopped_capability_is_revoked(settings: Settings, status: str) -> None:
    snapshot = registry_with(
        TESTING, ROUTING, enabled={"acme": ["testing_pack", "routing_pack"]}, status=status
    )
    permissions = GrantedPermissions()
    permissions.grant("acme", "role:employee", GRANTS)
    policy, _, _ = static_policy(settings, FixedClock(), permissions)
    validator = PlanValidator(snapshot, policy, HOSTS)
    for written in (
        task("a", "testing.echo.run", input={"text": "x"}),
        task("a", "testing.echo.run", capability_version="1.0.0", input={"text": "x"}),
        task(
            "a",
            "testing.write.run",
            input={"text": "x"},
            compensation={"capability_id": "testing.echo.run", "input": {"text": "x"}},
        ),
    ):
        report = await validator.validate(plan_of(written), make_ctx("alice"), source="workflow_manifest")
        assert {(i.code, i.details["reason"]) for i in report.issues} == {
            ("plan.capability_not_available", "revoked")
        }
