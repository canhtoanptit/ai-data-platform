"""The model planner and the planning loop (WP-4.3, 05 §5.1, 02 §9.1, §9.3) with `FakeModelGateway`.

The registry is the sample pack in memory (`registry_with`); a case that needs what the sample pack does not
have — a side-effecting capability listed by the plan intent, free-text inputs, a fourth plan example — gets a
temporary copy of the sample pack (and of `testing_pack`) with exactly that change. The validator is the real
one over the static policy; attempts are kept in memory.
"""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from aep.common.errors import PlatformError
from aep.common.hashing import canonical_json
from aep.common.hosts import DeploymentHosts
from aep.common.i18n import t
from aep.common.plan import Plan
from aep.common.routing_types import EntityValue, Routed
from aep.common.settings import Settings
from aep.common.types import JsonValue, RequestContext
from aep.memory.context_window import ContextMessage, ConversationContext
from aep.models.fake import FakeModelGateway
from aep.models.ports import ChatMessage, ChatRequest
from aep.models.prompts import load_prompt
from aep.planning.models import PlanDraft
from aep.planning.planner import (
    MAX_FED_BACK,
    MAX_MODEL_CALLS,
    PROMPT_FILE,
    ModelPlanner,
    PlanningService,
    PlanRejected,
    planner_schema,
)
from aep.planning.validator import MAX_PLAN_BYTES, PlanValidator
from aep.registry.installer import build_items
from aep.registry.loader import load_pack
from aep.registry.rules.context import Index
from aep.registry.snapshot import RegistrySnapshot
from aep.runtime.service import plan_view, planner_goal
from aep.storage.repositories.workflows import PlanRow
from tests.support.context import make_ctx
from tests.support.determinism import FixedClock
from tests.support.models import make_call_ctx
from tests.support.packs import dump_pack_yaml
from tests.support.planning import (
    MemoryAttempts,
    candidate,
    compare_draft,
    draft,
    is_planner_prompt,
    periods,
    plan_decision,
    task,
)
from tests.support.policy import GrantedPermissions, static_policy
from tests.support.registry import registry_with
from tests.support.stack import DOMAIN_PACKS, FIXTURES

pytestmark = pytest.mark.unit

SAMPLE = DOMAIN_PACKS / "sample_pack"
HOSTS = DeploymentHosts(first_party_hosts=["api"], internal_hosts=["localhost"])
GRANTS = ("weather.read", "sales.revenue.read", "analytics.compare", "testing.use")
MESSAGE = "Compare sales for Q2 and Q3"
SALES = ["sales.revenue.read", "analytics.compare_periods"]


class Rig:
    def __init__(self, settings: Settings, script: list[Any], *packs: Path) -> None:
        packs = packs or (SAMPLE,)
        self.snapshot: RegistrySnapshot = registry_with(
            *packs, enabled={"acme": [p.name for p in packs]}, trust_tier="trusted_in_process"
        )
        permissions = GrantedPermissions()
        permissions.grant("acme", "role:employee", GRANTS)
        policy, _, _ = static_policy(settings, FixedClock(), permissions)
        self.validator = PlanValidator(self.snapshot, policy, HOSTS)
        self.gateway = FakeModelGateway([(is_planner_prompt, reply) for reply in script])
        self.replies = list(script)
        self.attempts = MemoryAttempts()
        self.service = PlanningService(
            self.snapshot, self.validator, ModelPlanner(self.gateway), self.attempts
        )

    def answer_in_turn(self) -> None:
        """Each planner call takes the next scripted reply (the last one repeats)."""
        replies = self.replies
        calls = {"n": 0}

        def nth(index: int) -> Any:
            def matches(request: ChatRequest) -> bool:
                if not is_planner_prompt(request):
                    return False
                hit = calls["n"] == index or (index == len(replies) - 1 and calls["n"] >= index)
                if hit:
                    calls["n"] += 1
                return hit

            return matches

        self.gateway = FakeModelGateway([(nth(i), reply) for i, reply in enumerate(replies)])
        self.service = PlanningService(
            self.snapshot, self.validator, ModelPlanner(self.gateway), self.attempts
        )

    async def plan(
        self,
        ctx: RequestContext | None = None,
        *,
        goal: str = MESSAGE,
        user_text: str = MESSAGE,
        **decision: Any,
    ) -> tuple[Plan, Any]:
        return await self.service.plan(
            ctx or make_ctx("alice", origin="text"), plan_decision(**decision), goal=goal, user_text=user_text
        )

    def sent(self, call: int = 0) -> list[ChatMessage]:
        return self.gateway.requests[call].messages

    def text(self, call: int = 0) -> str:
        return "\n".join(m.content or "" for m in self.sent(call))


def in_turn(settings: Settings, *replies: Any, packs: tuple[Path, ...] = ()) -> Rig:
    rig = Rig(settings, list(replies), *packs)
    rig.answer_in_turn()
    return rig


def catalogue_of(messages: list[ChatMessage]) -> list[dict[str, Any]]:
    system = messages[0].content or ""
    line = system.split("Catalogue - the only capabilities a plan may use:\n", 1)[1].split("\n", 1)[0]
    entries: list[dict[str, Any]] = json.loads(line)
    return entries


def values_of(messages: list[ChatMessage]) -> dict[str, Any]:
    user = messages[1].content or ""
    line = user.split("Values from the request:\n", 1)[1].split("\n", 1)[0]
    found: dict[str, Any] = json.loads(line)
    return found


# ------------------------------------------------------------------------ temporary copies of the packs


def edit_yaml(path: Path, change: Any) -> None:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(document)
    path.write_text(dump_pack_yaml(document), encoding="utf-8")


def sample_copy(tmp_path: Path, *, extra: tuple[str, ...] = (), examples: int = 0) -> Path:
    """The sample pack with the plan intent also listing `extra`, and `examples` more plan examples."""
    root = tmp_path / "sample_pack"
    shutil.copytree(SAMPLE, root)
    intent = root / "intents" / "sales-compare-periods.yaml"
    original = yaml.safe_load((root / "plans" / "compare-two-periods.yaml").read_text(encoding="utf-8"))
    names = []
    for n in range(examples):
        name = f"plans/example-{n}.yaml"
        (root / name).write_text(
            dump_pack_yaml({**original, "request": f"Example request {n}"}), encoding="utf-8"
        )
        names.append(name)

    def change(document: dict[str, Any]) -> None:
        document["spec"]["capabilities"] += list(extra)
        document["spec"]["planExamples"] += names

    edit_yaml(intent, change)
    return root


def pack_copy_of_testing(tmp_path: Path) -> Path:
    """`testing_pack` with `text` of `testing.echo.run` declared free text (08 §4.2)."""
    root = tmp_path / "testing_pack"
    shutil.copytree(FIXTURES / "testing_pack", root, ignore=shutil.ignore_patterns("__pycache__"))
    edit_yaml(
        root / "capabilities" / "echo-run.yaml",
        lambda d: d["spec"].update(planning={"freeTextInputs": ["text"]}),
    )
    return root


# ==================================================================================== what is sent


async def test_prompt_has_goal_entities_catalogue_and_nothing_else(settings: Settings) -> None:
    rig = Rig(settings, [compare_draft()])
    ctx = make_ctx("alice", origin="text")
    earlier = "EARLIER-TURN-MARKER what about the weather in Hanoi"
    await rig.plan(ctx, user_text=f"{MESSAGE}\n{earlier}")
    messages = rig.sent()
    assert [m.role for m in messages] == ["system", "user"]
    everything = rig.text()
    # The goal, the values and the catalogue ...
    assert (messages[1].content or "").endswith(f"Goal:\n{MESSAGE}")
    assert values_of(messages) == {"periods": {"value": ["2026-Q2", "2026-Q3"], "label": "2026-Q2, 2026-Q3"}}
    assert [c["capability_id"] for c in catalogue_of(messages)] == SALES
    # ... and nothing else: no subject, no tenant or request id, no conversation, no data.
    for absent in (
        ctx.principal.subject_id,
        ctx.tenant_id,
        ctx.request_id,
        "EARLIER-TURN-MARKER",
        "Hanoi",
        "1250000",  # what the sales tool returns for Q2
        "north",
    ):
        assert absent not in everything, absent
    assert rig.gateway.contexts[0].subject_ref != ctx.principal.subject_id
    assert rig.gateway.contexts[0].purpose == "plan"
    assert (rig.gateway.contexts[0].prompt_id, rig.gateway.contexts[0].prompt_version) == (
        "platform.planner",
        "2",
    )


async def test_goal_is_standalone_text_when_present(settings: Settings) -> None:
    """The goal is what the caller hands over — the classifier's stand-alone wording when there is one — and
    it is never the grounding: a number only the goal holds does not ground an argument."""
    rig = Rig(settings, [compare_draft()])
    goal = "Compare sales for Q3 against Q1"
    await rig.plan(goal=goal, user_text="and against Q1?")
    user = rig.sent()[1].content or ""
    assert user.endswith(f"Goal:\n{goal}")
    assert "and against Q1?" not in user


def test_the_goal_after_a_clarification_is_the_message_asked_about_then_the_reply() -> None:
    """`planner_goal` (05 §5.1 item 7): the asked-about message from the window and the reply, one line
    each; the reply alone when that message has left the window; else the stand-alone wording, else the
    message."""
    now = FixedClock().now()

    def said(request_id: str, role: str, content: str) -> ContextMessage:
        return ContextMessage(
            message_id=f"msg_{request_id}_{role}",
            role=role,
            content=content,
            created_at=now,
            request_id=request_id,
        )

    window = ConversationContext(
        messages=[
            said("req_asked", "user", "Compare sales"),
            said("req_asked", "assistant", "Which quarters should I compare?"),
        ]
    )
    decision = plan_decision()
    answered = Routed(decision=decision, origin="text", answered_request_id="req_asked")
    assert planner_goal(answered, "Q2 and Q3", window) == "Compare sales\nQ2 and Q3"
    gone = Routed(decision=decision, origin="text", answered_request_id="req_older")
    assert planner_goal(gone, "Q2 and Q3", window) == "Q2 and Q3"
    reworded = Routed(decision=decision, origin="text", standalone_text="Compare sales for Q3 against Q1")
    assert planner_goal(reworded, "and against Q1?", window) == "Compare sales for Q3 against Q1"
    assert planner_goal(Routed(decision=decision, origin="text"), MESSAGE, window) == MESSAGE


async def test_side_effecting_candidate_is_never_offered(settings: Settings, tmp_path: Path) -> None:
    extra = ("testing.write.run", "testing.http_post.run", "testing.echo.run")
    rig = Rig(settings, [compare_draft()], sample_copy(tmp_path, extra=extra), pack_copy_of_testing(tmp_path))
    candidates = [candidate(c) for c in SALES]
    candidates += [candidate("testing.write.run", side_effect=True, risk_tier="R2")]
    candidates += [candidate("testing.http_post.run", side_effect=True, risk_tier="R2")]
    candidates += [candidate("testing.echo.run", version="1.0.0")]
    await rig.plan(candidates=candidates)
    offered = [c["capability_id"] for c in catalogue_of(rig.sent())]
    assert offered == [*SALES, "testing.echo.run"]
    enum = rig.gateway.requests[0].response_schema["$defs"]["PlanTask"]["properties"]["capability_id"]["enum"]  # type: ignore[index]
    assert enum == offered
    # Nor one the caller may not use, nor one the decision did not find authorised.
    rig2 = Rig(
        settings,
        [compare_draft()],
        sample_copy(tmp_path / "2", extra=extra),
        pack_copy_of_testing(tmp_path / "2"),
    )
    await rig2.plan(
        candidates=[*[candidate(c) for c in SALES], candidate("testing.echo.run", authorized=False)]
    )
    assert [c["capability_id"] for c in catalogue_of(rig2.sent())] == SALES


async def test_prompt_lists_values_and_free_text_inputs(settings: Settings, tmp_path: Path) -> None:
    rig = Rig(
        settings,
        [compare_draft()],
        sample_copy(tmp_path, extra=("testing.echo.run",)),
        pack_copy_of_testing(tmp_path),
    )
    await rig.plan(
        candidates=[*[candidate(c) for c in SALES], candidate("testing.echo.run", version="1.0.0")]
    )
    catalogue = {c["capability_id"]: c for c in catalogue_of(rig.sent())}
    assert catalogue["testing.echo.run"]["free_text_inputs"] == ["text"]
    assert catalogue["sales.revenue.read"]["free_text_inputs"] == []
    assert catalogue["sales.revenue.read"]["title"] == "Sales revenue"
    assert catalogue["sales.revenue.read"]["input_schema"]["required"] == ["period"]
    assert set(catalogue["analytics.compare_periods"]["output_schema"]["properties"]) >= {
        "absolute_change",
        "percent_change",
        "by_region",
    }
    assert values_of(rig.sent())["periods"]["value"] == ["2026-Q2", "2026-Q3"]


async def test_prompt_lists_bound_inputs_and_the_rule_for_them(settings: Settings) -> None:
    """`planning.boundInputs` (08 §4.2) is shown beside the free-text inputs, read by the one function check
    15 reads (`aep.planning.grounding.bound_inputs`), and the prompt says what it means."""
    rig = Rig(settings, [compare_draft()])
    await rig.plan()
    catalogue = {c["capability_id"]: c for c in catalogue_of(rig.sent())}
    assert catalogue["analytics.compare_periods"]["bound_inputs"] == ["previous", "current"]
    assert catalogue["sales.revenue.read"]["bound_inputs"] == []
    system = rig.sent()[0].content or ""
    assert (
        "An argument the catalogue lists under `bound_inputs` is filled only through `input_bindings`"
        in system
    )


async def test_an_example_that_uses_a_capability_not_offered_is_left_out(settings: Settings) -> None:
    """The comparison is not authorised for this caller: the intent's one example uses it, so it is not
    shown, and the prompt names `analytics.compare_periods` nowhere — not even in the response schema."""
    reads = draft(
        task("task_q2", "sales.revenue.read", input={"period": "2026-Q2"}),
        task("task_q3", "sales.revenue.read", input={"period": "2026-Q3"}),
    )
    rig = Rig(settings, [reads])
    _plan, report = await rig.plan(
        candidates=[candidate("sales.revenue.read"), candidate("analytics.compare_periods", authorized=False)]
    )
    assert report.valid
    request = rig.gateway.requests[0]
    assert "analytics.compare_periods" not in rig.text()
    assert "analytics.compare_periods" not in json.dumps(request.response_schema)
    assert "Request: Compare sales for Q2 and Q3" not in rig.text()
    assert [c["capability_id"] for c in catalogue_of(rig.sent())] == ["sales.revenue.read"]


async def test_at_most_three_plan_examples_rendered(settings: Settings, tmp_path: Path) -> None:
    rig = Rig(settings, [compare_draft()], sample_copy(tmp_path, examples=3))
    intent = next(i for i in rig.snapshot.intents_for("acme") if i.intent_id == "sales.compare_periods")
    assert len(intent.plan_examples) == 4  # all stored with the item ...
    await rig.plan()
    system = rig.sent()[0].content or ""
    assert system.count("\nRequest: ") == 3  # ... three shown
    assert 'Request: Compare sales for Q2 and Q3\nValues: {"periods":["2026-Q2","2026-Q3"]}' in system
    assert "Example request 2" not in system


async def test_one_plan_example_is_shown_as_request_values_plan(settings: Settings) -> None:
    rig = Rig(settings, [compare_draft()])
    await rig.plan()
    system = rig.sent()[0].content or ""
    block = system.split(
        "Plan examples - a request, the values found in it, and the plan an expert expects:\n\n"
    )[1]
    request, values, plan = block.split("\n")[:3]
    assert request == "Request: Compare sales for Q2 and Q3"
    assert json.loads(values.removeprefix("Values: ")) == {"periods": ["2026-Q2", "2026-Q3"]}
    tasks = json.loads(plan.removeprefix("Plan: "))["tasks"]
    assert [t_["task_id"] for t_ in tasks] == ["first", "second", "compare"]
    assert tasks[2]["input_bindings"]["previous"] == {"task_id": "first", "path": "$"}


# =================================================================================== the schema


def test_schema_restricts_capability_ids() -> None:
    schema = planner_schema(SALES)
    task_schema = schema["$defs"]["PlanTask"]  # type: ignore[index]
    assert task_schema["properties"]["capability_id"] == {"type": "string", "enum": SALES}  # type: ignore[index]
    assert schema["properties"]["execution_mode"] == {"type": "string", "enum": ["planned_multi_step"]}  # type: ignore[index]


def test_schema_omits_workflow_only_fields() -> None:
    schema = planner_schema(SALES)
    task_properties = schema["$defs"]["PlanTask"]["properties"]  # type: ignore[index]
    for name in ("when", "poll", "compensation", "approval_evidence"):
        assert name not in task_properties  # type: ignore[operator]
    assert "output_bindings" not in schema["properties"]  # type: ignore[operator]
    assert not {"Condition", "PollSpec", "CompensationSpec", "EvidenceRef"} & set(schema["$defs"])  # type: ignore[arg-type]
    assert "plan_id" not in schema["properties"]  # type: ignore[operator]
    # Nor what a planner does not decide (02 §9.3 check 12): every task is needed; versions are resolved.
    for name in ("optional", "capability_version"):
        assert name not in task_properties  # type: ignore[operator]


def test_the_output_contract_names_no_optional_task_and_no_version() -> None:
    text = load_prompt(PROMPT_FILE).text
    contract = text.split("Output contract.", 1)[1].split("Rules.", 1)[0]
    assert "`optional`" not in text and "optional" not in contract
    assert "capability_version" not in text


async def test_the_schema_is_sent_with_the_call(settings: Settings) -> None:
    rig = Rig(settings, [compare_draft()])
    await rig.plan()
    request = rig.gateway.requests[0]
    assert request.response_schema == planner_schema(SALES)
    assert (request.profile, request.temperature, request.tools) == ("high-accuracy-planner", 0.0, [])


async def test_structured_uses_a_supplied_response_schema() -> None:
    """`ModelGateway.structured` sends the caller's `response_schema` instead of generating one (WP-4.3)."""
    reply: dict[str, JsonValue] = {"goal": "g", "execution_mode": "planned_multi_step", "tasks": []}
    gateway = FakeModelGateway([(lambda r: True, reply)])
    supplied = planner_schema(SALES)
    request = ChatRequest(
        profile="p", messages=[ChatMessage(role="user", content="x")], response_schema=supplied
    )
    await gateway.structured(request, PlanDraft, make_call_ctx())
    assert gateway.requests[0].response_schema == supplied
    bare = ChatRequest(profile="p", messages=[ChatMessage(role="user", content="x")])
    await gateway.structured(bare, PlanDraft, make_call_ctx())
    assert gateway.requests[1].response_schema == PlanDraft.model_json_schema()


# ================================================================================ what comes back


async def test_plan_id_assigned_by_platform(settings: Settings) -> None:
    rig = Rig(settings, [compare_draft(plan_id="plan_written_by_the_model")])
    plan, report = await rig.plan()
    assert report.valid
    assert plan.plan_id.startswith("plan_") and plan.plan_id != "plan_written_by_the_model"
    [attempt] = rig.attempts.attempts
    assert attempt.plan_id == plan.plan_id and report.plan_hash  # the report is of the platform's plan
    assert isinstance(attempt.plan, Plan) and attempt.plan.plan_id == plan.plan_id


async def test_reasoning_summary_truncated(settings: Settings) -> None:
    rig = Rig(settings, [compare_draft(reasoning_summary="x" * 900)])
    plan, _ = await rig.plan()
    assert plan.reasoning_summary == "x" * 500
    stored = rig.attempts.attempts[0].plan
    assert isinstance(stored, Plan) and len(stored.reasoning_summary) == 500


async def test_the_valid_plan_is_the_normalised_one(settings: Settings) -> None:
    rig = Rig(settings, [compare_draft()])
    plan, report = await rig.plan()
    assert report.valid and report.issues == []
    # Versions pinned by the validator's normalisation (02 §9.3), not as the model wrote them.
    # The comparison is 2.x: its output's percentage became nullable in 2.0.0, a changed type (08 §14, V2).
    assert [t_.capability_version for t_ in plan.tasks] == ["1.5.0", "1.5.0", "2.3.0"]
    assert plan.tasks[2].depends_on == ["task_q2", "task_q3"]
    [attempt] = rig.attempts.attempts
    assert (attempt.status, attempt.revision_count, attempt.profile, attempt.prompt_version) == (
        "validated",
        0,
        "high-accuracy-planner",
        "platform.planner@2",
    )


# ================================================================================== the loop


UNKNOWN = draft(task("delete_ledger", "finance.ledger.delete", input={}), reasoning_summary="DRAFT-MARKER")
CYCLE = draft(
    task("task_a", "sales.revenue.read", input={"period": "2026-Q2"}, depends_on=["task_b"]),
    task("task_b", "sales.revenue.read", input={"period": "2026-Q3"}, depends_on=["task_a"]),
)


async def test_revision_carries_previous_errors(settings: Settings) -> None:
    rig = in_turn(settings, UNKNOWN, compare_draft())
    _plan, report = await rig.plan()
    assert report.valid and len(rig.gateway.requests) == 2
    first = rig.attempts.attempts[0]
    assert first.status == "rejected" and first.revision_count == 0
    revision = rig.sent(1)
    assert [m.role for m in revision] == ["system", "user", "user"]
    assert revision[:2] == rig.sent(0)  # the same system and request messages
    fed = revision[2].content or ""
    assert fed.startswith("The previous plan was rejected.")
    shown = json.loads(fed.split("\n", 1)[1].split("\n\n", 1)[0])
    assert [i["code"] for i in shown] == [i.code for i in first.report.issues][:MAX_FED_BACK]
    assert "plan.unknown_capability" in [i["code"] for i in shown]
    assert rig.attempts.attempts[1].revision_count == 1


async def test_revision_prompt_has_no_task_output(settings: Settings) -> None:
    """A revision is given the issues and nothing else: not the previous plan (its goal, its summary, its
    values), not a task result — none has run."""
    rig = in_turn(
        settings,
        draft(
            task("task_q2", "sales.revenue.read", input={"period": "PREVIOUS-VALUE-MARKER"}),
            goal="PREVIOUS-GOAL-MARKER",
            reasoning_summary="DRAFT-MARKER",
        ),
        compare_draft(),
    )
    await rig.plan()
    fed = rig.text(1)
    for absent in ("PREVIOUS-VALUE-MARKER", "PREVIOUS-GOAL-MARKER", "DRAFT-MARKER", "1250000", "rows"):
        assert absent not in fed.split("Goal:\n" + MESSAGE, 1)[1], absent
    assert "assistant" not in [m.role for m in rig.sent(1)]


async def test_at_most_ten_issues_are_fed_back(settings: Settings) -> None:
    many = draft(*[task(f"t{n}", f"finance.thing{n}.delete", input={}) for n in range(15)])
    rig = in_turn(settings, many, compare_draft())
    await rig.plan()
    assert len(rig.attempts.attempts[0].report.issues) > MAX_FED_BACK
    fed = rig.sent(1)[2].content or ""
    assert f"({MAX_FED_BACK} shown)" in fed
    assert len(json.loads(fed.split("\n", 1)[1].split("\n\n", 1)[0])) == MAX_FED_BACK


async def test_stops_after_two_revisions(settings: Settings) -> None:
    rig = in_turn(settings, UNKNOWN, CYCLE, UNKNOWN)
    with pytest.raises(PlanRejected) as caught:
        await rig.plan()
    assert len(rig.gateway.requests) == MAX_MODEL_CALLS == 3
    rejected = caught.value
    assert rejected.code == "plan.schema_invalid"
    assert rejected.message == t("refuse.plan_invalid", "en")
    assert rejected.details["attempts"] == 3
    assert [(a.status, a.revision_count) for a in rig.attempts.attempts] == [
        ("rejected", 0),
        ("rejected", 1),
        ("rejected", 2),
    ]
    assert rejected.plan_id == rig.attempts.attempts[-1].plan_id


async def test_declined_plan_makes_no_revision_call(settings: Settings) -> None:
    rig = in_turn(settings, draft(reasoning_summary="Nothing here forecasts sales."), compare_draft())
    with pytest.raises(PlanRejected) as caught:
        await rig.plan()
    assert len(rig.gateway.requests) == 1
    assert caught.value.code == "plan.not_possible"
    assert caught.value.message == t(
        "refuse.plan_not_possible", "en", titles="Sales revenue, Compare two periods"
    )
    [attempt] = rig.attempts.attempts
    assert attempt.status == "rejected" and [i.code for i in attempt.report.issues] == ["plan.not_possible"]


async def test_a_reply_that_is_not_a_draft_is_reported_and_revised(settings: Settings) -> None:
    rig = in_turn(settings, "this is not json", {"goal": "g", "tasks": "many"}, compare_draft())
    _plan, report = await rig.plan()
    assert report.valid and len(rig.gateway.requests) == 3
    first, second, _ = rig.attempts.attempts
    assert first.plan == {"plan_id": first.plan_id}  # nothing JSON to keep
    assert first.report.issues[0].code == "plan.schema_invalid"
    assert isinstance(second.plan, dict) and second.plan["tasks"] == "many"  # kept as written, with its id
    assert second.plan["plan_id"] == second.plan_id
    assert "many" not in (rig.sent(2)[2].content or "")  # an issue names where, never the value


async def test_a_reply_with_a_number_json_cannot_store_is_not_kept(settings: Settings) -> None:
    rig = in_turn(
        settings,
        '{"goal": "g", "execution_mode": "planned_multi_step", "tasks": [], "x": NaN}',
        compare_draft(),
    )
    await rig.plan()
    first = rig.attempts.attempts[0]
    assert first.plan == {"plan_id": first.plan_id}


async def test_a_refused_plan_is_stored_as_written_up_to_the_cap(settings: Settings) -> None:
    """One cap for what is stored of a refused attempt, parsed or not: at most `MAX_PLAN_BYTES` of canonical
    JSON, else the platform's id alone (05 §5.1)."""
    huge = "2" * (MAX_PLAN_BYTES + 1)
    parsed_over = draft(task("t1", "sales.revenue.read", input={"period": huge}))
    not_a_draft_over = {**draft(task("t1", "sales.revenue.read", input={"period": "2"})), "x": huge}
    rig = in_turn(settings, parsed_over, not_a_draft_over, CYCLE)
    with pytest.raises(PlanRejected):
        await rig.plan()
    first, second, third = rig.attempts.attempts
    assert [i.details.get("reason") for i in first.report.issues] == ["too_large"]
    assert first.plan == {"plan_id": first.plan_id}  # a Plan over the cap: the id alone
    assert second.plan == {"plan_id": second.plan_id}  # not a Plan, over the cap: the id alone
    # Under the cap a refused Plan is kept as the model wrote it, with the platform's id.
    assert isinstance(third.plan, Plan) and third.plan.plan_id == third.plan_id
    assert [t_.task_id for t_ in third.plan.tasks] == ["task_a", "task_b"]
    assert len(canonical_json(third.plan.model_dump(mode="json"))) <= MAX_PLAN_BYTES


async def test_the_plan_view_shows_a_refused_capability_by_its_id_only(settings: Settings) -> None:
    """`RequestResult.plan` (02 §5.2) of a refused attempt: a task whose capability check 3 refused is shown
    by the id as written — no title looked up, no input — whether that id is registered (the weather read,
    not offered here) or exists nowhere; the offered task keeps its title and its input."""
    written = draft(
        task("task_q2", "sales.revenue.read", input={"period": "2026-Q2"}),
        task("task_w", "weather.current.read", input={"location": "hanoi"}),
        task("task_x", "nowhere.such.thing", input={"secret": "SECRET-MARKER"}),
    )
    rig = in_turn(settings, written, written, written)
    with pytest.raises(PlanRejected):
        await rig.plan()
    attempt = rig.attempts.attempts[0]
    assert isinstance(attempt.plan, Plan)
    row = PlanRow(
        plan_id=attempt.plan_id,
        source="planner",
        plan=attempt.plan.model_dump(mode="json"),
        validation=attempt.report.model_dump(mode="json"),
        revision_count=0,
        status="rejected",
        created_at=FixedClock().now(),
    )
    view = plan_view(row, rig.snapshot)
    shown = {t_.task_id: (t_.capability_id, t_.title, t_.input) for t_ in view.tasks}
    assert shown == {
        "task_q2": ("sales.revenue.read", "Sales revenue", {"period": "2026-Q2"}),
        "task_w": ("weather.current.read", "weather.current.read", {}),
        "task_x": ("nowhere.such.thing", "nowhere.such.thing", {}),
    }
    reasons = {
        i.task_id: i.details["reason"] for i in view.validation.issues if i.code == "plan.unknown_capability"
    }
    assert reasons == {"task_w": "not_offered", "task_x": "not_offered"}
    assert "Current weather" not in view.model_dump_json() and "SECRET-MARKER" not in view.model_dump_json()


async def test_a_model_error_ends_planning_with_it(settings: Settings) -> None:
    rig = Rig(settings, [PlatformError("model.unavailable")])
    with pytest.raises(PlatformError) as caught:
        await rig.plan()
    assert caught.value.code == "model.unavailable" and not isinstance(caught.value, PlanRejected)
    assert rig.attempts.attempts == [] and len(rig.gateway.requests) == 1


async def test_grounding_is_the_users_words_for_every_attempt(settings: Settings) -> None:
    """An invented period is refused on every attempt; the values do not move between attempts."""
    invented = compare_draft(first="2025-Q2")
    rig = in_turn(settings, invented, invented, invented)
    with pytest.raises(PlanRejected):
        await rig.plan()
    for attempt in rig.attempts.attempts:
        codes = {(i.code, i.details.get("argument")) for i in attempt.report.issues}
        assert ("plan.ungrounded_argument", "period") in codes
    assert all(values_of(r.messages) == values_of(rig.sent(0)) for r in rig.gateway.requests)


async def test_no_plannable_capability_is_unavailable(settings: Settings) -> None:
    rig = Rig(settings, [compare_draft()])
    with pytest.raises(PlatformError) as caught:
        await rig.plan(candidates=[candidate(c, authorized=False) for c in SALES])
    assert caught.value.code == "capability.unavailable" and rig.gateway.requests == []


async def test_a_decision_for_an_intent_no_longer_served_is_unavailable(settings: Settings) -> None:
    rig = Rig(settings, [compare_draft()])
    with pytest.raises(PlatformError) as caught:
        await rig.plan(intent="weather.current_conditions")  # not a plan intent
    assert caught.value.code == "capability.unavailable" and rig.gateway.requests == []


async def test_only_the_intents_own_entities_are_shown(settings: Settings) -> None:
    rig = Rig(settings, [compare_draft()])
    entities = {
        "periods": periods("2026-Q2", "2026-Q3"),
        "location": EntityValue(type="sample.location", value="hanoi", raw="Hanoi"),
    }
    await rig.plan(entities=entities)
    assert set(values_of(rig.sent())) == {"periods"}


# ====================================================================== the examples, from the stored item


def test_plan_examples_come_from_the_text_stored_with_the_intent(tmp_path: Path) -> None:
    root = sample_copy(tmp_path, examples=2)
    (root / "plans" / "example-0.yaml").write_text("request: [unclosed", encoding="utf-8")
    dated = yaml.safe_load((root / "plans" / "example-1.yaml").read_text(encoding="utf-8"))
    dated["entities"] = {"periods": ["2026-Q2", "2026-Q3"], "as_of": "2026-12-01"}
    (root / "plans" / "example-1.yaml").write_text(
        dump_pack_yaml(dated).replace("'2026-12-01'", "2026-12-01"), encoding="utf-8"
    )
    snapshot = registry_with(root, enabled={"acme": ["sample_pack"]})
    intent = next(i for i in snapshot.intents_for("acme") if i.intent_id == "sales.compare_periods")
    # The broken one is left out (the pack validator reports it); a YAML date is read as its text.
    assert [e.request for e in intent.plan_examples] == ["Compare sales for Q2 and Q3", "Example request 1"]
    assert intent.plan_examples[1].entities["as_of"] == "2026-12-01"


def test_the_installer_stores_the_plan_examples_with_the_intent() -> None:
    """A request never opens a pack's files (08 §2.1): the example's text travels with the intent's item."""
    bundle = load_pack(SAMPLE)
    [intent] = [i for i in build_items(bundle, Index(bundle, {})) if i.item_id == "sales.compare_periods"]
    written = "plans/compare-two-periods.yaml"
    assert set(intent.files) == {written}
    assert intent.files[written] == (SAMPLE / written).read_text(encoding="utf-8")
