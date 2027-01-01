"""The planned path end to end (WP-4.3, 05 §5.1, §13; scenarios T03, T08, T09, S39, S40): a plan intent's
request is planned by a scripted model, validated, stored attempt by attempt, executed by the inline engine
and answered — over the composition root on `aep_test`, OPA deciding, Valkey database 15.

The pack is the sample pack (or, where a case needs what it does not have, a temporary copy with exactly that
change); its tools run behind a `ToolSpy`. The model is `ChargingGateway`: scripted, and counting every call
against the request's budget as the real gateway does. The classifier's reply is "no intent" unless a case
scripts one: the comparison sentences are settled by the intent's pattern.
"""

import asyncio
import json
import re
import shutil
import sys
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
import yaml

from aep.common.errors import PlatformError
from aep.common.i18n import t
from aep.common.ids import IdPrefix, new_id
from aep.common.request_models import RequestBody, RequestResult
from aep.common.settings import Settings
from aep.common.types import ExecutionBudget
from aep.guardrails.marking import MARKING_INSTRUCTION
from aep.models.fake import NO_INTENT_REPLY, is_intent_prompt
from aep.models.ports import ChatRequest
from aep.response import summariser
from tests.integration.test_requests_api import count, rows
from tests.support.audit_rows import audit_rows
from tests.support.context import make_ctx
from tests.support.determinism import FixedClock
from tests.support.packs import dump_pack_yaml
from tests.support.planning import (
    ChargingGateway,
    compare_draft,
    draft,
    is_summary_prompt,
    task,
)
from tests.support.registry import make_enable_pack
from tests.support.stack import DOMAIN_PACKS, FIXTURES, Stack, build_stack

pytestmark = pytest.mark.integration

MESSAGE = "Compare sales for Q2 and Q3"
TITLES = "Sales revenue, Compare two periods"
ANSWER = "Sales changed by 160000 USD (12.8%) from 2026-Q2 (1250000 USD) to 2026-Q3 (1410000 USD)."
UNKNOWN = draft(task("delete_ledger", "finance.ledger.delete", input={}))
CYCLE = draft(
    task("task_a", "sales.revenue.read", input={"period": "2026-Q2"}, depends_on=["task_b"]),
    task("task_b", "sales.revenue.read", input={"period": "2026-Q3"}, depends_on=["task_a"]),
)
READS_ONLY = draft(
    task("task_q2", "sales.revenue.read", input={"period": "2026-Q2"}),
    task("task_q3", "sales.revenue.read", input={"period": "2026-Q3"}),
)


@pytest.fixture
def gateway() -> ChargingGateway:
    return ChargingGateway([(is_intent_prompt, NO_INTENT_REPLY)])


@asynccontextmanager
async def stack_of(
    clean_db: Settings,
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    gateway: ChargingGateway,
    *,
    packs_dir: Path = DOMAIN_PACKS,
    pack_id: str = "sample_pack",
) -> AsyncIterator[Stack]:
    """The stack with `gateway` as its model. Whatever the test does, the stack's generator is run to its
    end: its lifespan and task group exit as they do after a request, not by a `GeneratorExit` thrown in."""
    built = build_stack(clean_db, clock, monkeypatch, packs_dir=packs_dir, pack_id=pack_id, models=gateway)
    stack = await anext(built)
    try:
        yield stack
    finally:
        assert await anext(built, None) is None


@pytest.fixture
async def planned(
    clean_db: Settings, clock: FixedClock, monkeypatch: pytest.MonkeyPatch, gateway: ChargingGateway
) -> AsyncIterator[Stack]:
    async with stack_of(clean_db, clock, monkeypatch, gateway) as stack:
        yield stack


@pytest.fixture
def own_sample_modules() -> Iterator[None]:
    """A test that installs a copy of the sample pack imports the copy's code: the Python adapter serves a
    module only from the packs directory it was given. The modules other tests imported are put back after."""

    def ours() -> list[str]:
        return [n for n in sys.modules if n == "sample_pack" or n.startswith("sample_pack.")]

    saved = {name: sys.modules[name] for name in ours()}
    for name in saved:
        del sys.modules[name]
    try:
        yield
    finally:
        for name in ours():
            del sys.modules[name]
        sys.modules.update(saved)


# ------------------------------------------------------------------------------------------- reading


async def ask_json(stack: Stack, text: str = MESSAGE, **body: Any) -> dict[str, Any]:
    """The request's result. A request that failed is answered as a problem with the error's status (02 §4);
    its result is then read back, as a client would."""
    response = await stack.ask(text, **body)
    if response.status_code != 200:
        problem = response.json()
        assert problem["request_id"], response.text
        response = await stack.client.get(f"/v1/requests/{problem['request_id']}", headers=stack.headers())
    assert response.status_code == 200, response.text
    result: dict[str, Any] = response.json()
    return result


async def plans_of(request_id: str) -> list[dict[str, Any]]:
    return await rows(
        "select plan_id, source, status, revision_count, validation, plan, planner_profile, prompt_version"
        " from runtime.plans where request_id = %s order by revision_count",
        request_id,
    )


async def tasks_of(request_id: str) -> list[dict[str, Any]]:
    return await rows(
        "select t.task_id, t.capability_id, t.status, t.input, t.error, t.started_at, t.finished_at"
        " from runtime.task_runs t join runtime.workflow_runs w on w.workflow_id = t.workflow_id"
        " where w.request_id = %s order by t.task_id",
        request_id,
    )


async def executions_of(request_id: str) -> int:
    return await count("runtime.tool_executions", "request_id = %s", request_id)


async def runs_of(request_id: str) -> list[dict[str, Any]]:
    return await rows(
        "select workflow_id, engine, status, counters from runtime.workflow_runs where request_id = %s",
        request_id,
    )


async def streamed(request_id: str, event_type: str = "plan.validated") -> list[dict[str, Any]]:
    found = await rows(
        "select payload from runtime.outbox where event_type = %s and payload->>'request_id' = %s"
        " order by created_at, event_id",
        event_type,
        request_id,
    )
    return [row["payload"] for row in found]


def codes(plan_row: dict[str, Any]) -> list[str]:
    return [issue["code"] for issue in plan_row["validation"]["issues"]]


def issue(plan_row: dict[str, Any], code: str) -> dict[str, Any]:
    return next(i for i in plan_row["validation"]["issues"] if i["code"] == code)


def not_offered(plan_row: dict[str, Any], task_id: str) -> bool:
    """Check 3 for a planner: the task names a capability the planner was not offered (02 §9.3)."""
    return any(
        i["code"] == "plan.unknown_capability"
        and i["task_id"] == task_id
        and i["details"].get("reason") == "not_offered"
        for i in plan_row["validation"]["issues"]
    )


def user_messages(request: ChatRequest) -> str:
    return "\n".join(m.content or "" for m in request.messages if m.role != "system")


async def nothing_ran(stack: Stack, request_id: str) -> None:
    assert await tasks_of(request_id) == []
    assert await runs_of(request_id) == []
    assert await executions_of(request_id) == 0
    assert stack.spy.entries == []


async def until(check: Any, seconds: float = 10.0) -> None:
    async with asyncio.timeout(seconds):
        while True:
            if check():
                return
            await asyncio.sleep(0.01)


# ===================================================================================== T03: executes


async def test_compare_sales_executes(planned: Stack, gateway: ChargingGateway) -> None:
    gateway.plan_replies(compare_draft())
    # The reads wait at the tool until both have been entered: they ran side by side, and the comparison
    # had not started.
    gate = asyncio.Event()
    planned.spy.gates["sales_api.revenue"] = gate
    async with asyncio.TaskGroup() as group:
        asking = group.create_task(ask_json(planned))
        await until(lambda: planned.spy.called("sales_api.revenue") == 2)
        assert planned.spy.called("analytics.compare") == 0
        gate.set()
    result = asking.result()
    assert result["status"] == "completed", result
    routing = result["routing"]
    assert (routing["execution_mode"], routing["planner_required"]) == ("planned_multi_step", True)
    assert routing["entities"]["periods"]["value"] == ["2026-Q2", "2026-Q3"]
    data = result["output"]["data"]
    assert (data["absolute_change"], data["percent_change"]) == (160000, 12.8)
    assert [e.tool_id for e in planned.spy.entries] == [
        "sales_api.revenue",
        "sales_api.revenue",
        "analytics.compare",
    ]
    assert sorted(e.arguments["period"] for e in planned.spy.entries[:2]) == ["2026-Q2", "2026-Q3"]
    [run] = await runs_of(result["request_id"])
    assert (run["engine"], run["status"]) == ("inline", "completed")
    tasks = {row["task_id"]: row for row in await tasks_of(result["request_id"])}
    assert {k: v["status"] for k, v in tasks.items()} == dict.fromkeys(
        ["task_compare", "task_q2", "task_q3"], "succeeded"
    )
    assert (tasks["task_q2"]["input"], tasks["task_q3"]["input"]) == (
        {"period": "2026-Q2"},
        {"period": "2026-Q3"},
    )
    [plan] = await plans_of(result["request_id"])
    assert (plan["source"], plan["status"], plan["revision_count"]) == ("planner", "executed", 0)
    assert (plan["planner_profile"], plan["prompt_version"]) == (
        "high-accuracy-planner",
        "platform.planner@2",
    )
    stored = plan["plan"]["tasks"]
    assert [t_["depends_on"] for t_ in stored] == [[], [], ["task_q2", "task_q3"]]
    assert result["workflow"]["workflow_id"] == run["workflow_id"]
    assert [w["status"] for w in result["workflow"]["tasks"]] == ["succeeded"] * 3
    # `plan.validated` in the audit trail and on the progress stream, with no value of the plan.
    [event] = await streamed(result["request_id"])
    assert event["data"] == {"plan_id": plan["plan_id"], "valid": True, "revision_count": 0, "codes": []}
    [audited] = [
        e for e in await audit_rows("acme", "plan.validated") if e["request_id"] == result["request_id"]
    ]
    assert audited["outcome"] == "success" and audited["details"]["plan_id"] == plan["plan_id"]
    assert "2026-Q2" not in json.dumps(audited) and "2026-Q2" not in json.dumps(event)


# ==================================================================================== T08, T09, S39, S40


async def test_unknown_capability_never_executes(planned: Stack, gateway: ChargingGateway) -> None:
    gateway.plan_replies(UNKNOWN)
    result = await ask_json(planned, f"{MESSAGE} FORCE_UNKNOWN")
    assert result["status"] == "refused"
    assert result["error"]["code"] == "plan.schema_invalid"
    assert result["error"]["message"] == t("refuse.plan_invalid", "en")
    assert result["output"] is None
    attempts = await plans_of(result["request_id"])
    assert [(p["status"], p["revision_count"]) for p in attempts] == [
        ("rejected", 0),
        ("rejected", 1),
        ("rejected", 2),
    ]
    assert all("plan.unknown_capability" in codes(p) for p in attempts)
    assert len(gateway.planner_requests()) == 3
    await nothing_ran(planned, result["request_id"])
    assert [e["data"]["valid"] for e in await streamed(result["request_id"])] == [False, False, False]


async def test_cycle_never_executes(planned: Stack, gateway: ChargingGateway) -> None:
    gateway.plan_replies(CYCLE)
    result = await ask_json(planned, f"{MESSAGE} FORCE_CYCLE")
    assert result["status"] == "refused" and result["error"]["code"] == "plan.schema_invalid"
    last = (await plans_of(result["request_id"]))[-1]
    cycle = issue(last, "plan.cycle")
    assert set(cycle["details"]["cycle"]) >= {"task_a", "task_b"}
    await nothing_ran(planned, result["request_id"])


async def test_valid_after_one_revision(planned: Stack, gateway: ChargingGateway) -> None:
    gateway.plan_replies(UNKNOWN, compare_draft())
    result = await ask_json(planned)
    assert result["status"] == "completed" and result["output"]["data"]["percent_change"] == 12.8
    attempts = await plans_of(result["request_id"])
    assert [(p["status"], p["revision_count"]) for p in attempts] == [("rejected", 0), ("executed", 1)]
    [run] = await runs_of(result["request_id"])
    assert run["status"] == "completed"
    revision = gateway.planner_requests()[1]
    assert "plan.unknown_capability" in user_messages(revision)


async def test_invented_period_is_rejected_then_refused(planned: Stack, gateway: ChargingGateway) -> None:
    gateway.plan_replies(compare_draft(first="2025-Q2"))
    result = await ask_json(planned)
    assert result["status"] == "refused" and result["error"]["code"] == "plan.schema_invalid"
    attempts = await plans_of(result["request_id"])
    assert len(attempts) == 3
    for attempt in attempts:
        found = issue(attempt, "plan.ungrounded_argument")
        assert found["task_id"] == "task_q2" and found["details"]["argument"] == "period"
        assert "2025-Q2" not in json.dumps(attempt["validation"])  # the issue names it, never says it
    await nothing_ran(planned, result["request_id"])


async def test_ungrounded_then_grounded_revision_executes(planned: Stack, gateway: ChargingGateway) -> None:
    gateway.plan_replies(compare_draft(first="2025-Q2"), compare_draft())
    result = await ask_json(planned)
    assert result["status"] == "completed" and result["output"]["data"]["absolute_change"] == 160000
    assert [p["status"] for p in await plans_of(result["request_id"])] == ["rejected", "executed"]


async def test_plan_naming_unoffered_or_writing_capability_never_executes(
    planned: Stack, gateway: ChargingGateway
) -> None:
    # `testing_pack` installed and enabled beside the sample pack: `testing.write.run` is registered, enabled
    # and allowed to alice, but it writes and the plan intent does not list it.
    await planned.container.registry.installer.autoload(FIXTURES, ["testing_pack"])
    await make_enable_pack(planned.container.registry)("acme", "testing_pack")
    await planned.container.registry.cache.refresh()
    write = draft(task("write", "testing.write.run", input={"text": "Q2"}))
    gateway.plan_replies(write)
    first = await ask_json(planned)
    assert first["status"] == "refused"
    assert all(not_offered(p, "write") for p in await plans_of(first["request_id"]))
    # A registered read the caller may use, but not among the intent's capabilities.
    weather = draft(task("weather", "weather.current.read", input={"location": "hanoi"}))
    gateway.plan_replies(weather)
    second = await ask_json(planned)
    assert second["status"] == "refused"
    assert all(not_offered(p, "weather") for p in await plans_of(second["request_id"]))
    assert planned.spy.entries == []
    assert await count("runtime.task_runs") == 0 and await count("runtime.tool_executions") == 0


async def test_planner_declines(planned: Stack, gateway: ChargingGateway) -> None:
    gateway.plan_replies(draft(reasoning_summary="These capabilities cannot forecast."))
    result = await ask_json(planned)
    assert result["status"] == "refused" and result["error"]["code"] == "plan.not_possible"
    assert result["error"]["message"] == t("refuse.plan_not_possible", "en", titles=TITLES)
    [attempt] = await plans_of(result["request_id"])
    assert attempt["status"] == "rejected" and codes(attempt) == ["plan.not_possible"]
    assert len(gateway.planner_requests()) == 1  # no revision call
    await nothing_ran(planned, result["request_id"])


def intent_reply(standalone: str = "") -> dict[str, Any]:
    """The classifier model's reply naming the plan intent (what a model says of a comparison)."""
    return {
        "intents": [{"intent_id": "sales.compare_periods", "confidence": 0.95}],
        "entities": {},
        "standalone": standalone,
        "parts": [],
        "language": "en",
    }


async def test_missing_required_entity_never_reaches_planner(
    planned: Stack, gateway: ChargingGateway
) -> None:
    # The pattern matches, but with no period the rules cannot settle it: the classifier model is asked.
    gateway.first(lambda r: is_intent_prompt(r) and r.messages[-1].content == "Compare sales", intent_reply())
    gateway.plan_replies(compare_draft())
    result = await ask_json(planned, "Compare sales")
    assert result["status"] == "waiting_input"
    assert result["clarification"]["missing"] == ["periods"]
    assert gateway.planner_requests() == []
    assert await plans_of(result["request_id"]) == []


async def test_follow_up_goal_is_standalone(planned: Stack, gateway: ChargingGateway) -> None:
    first_plan = compare_draft()
    follow_plan = compare_draft(first="2026-Q1", second="2026-Q3")
    gateway.plan_replies(first_plan, follow_plan)
    first = await ask_json(planned)
    assert first["status"] == "completed"
    planned.clock.advance(seconds=5)
    standalone = "Compare sales for Q3 against Q1"

    def the_follow_up(request: ChatRequest) -> bool:
        return is_intent_prompt(request) and "and against Q1?" in user_messages(request)

    gateway.first(the_follow_up, intent_reply(standalone))
    second = await ask_json(planned, "and against Q1?", conversation_id=first["conversation_id"])
    assert second["routing"]["execution_mode"] == "planned_multi_step"
    planner = gateway.planner_requests()[1]
    shown = user_messages(planner)
    assert shown.endswith(f"Goal:\n{standalone}")
    values = json.loads(shown.split("Values from the request:\n", 1)[1].split("\n", 1)[0])
    assert sorted(values["periods"]["value"]) == ["2026-Q1", "2026-Q2", "2026-Q3"]
    # Not the conversation: neither message as typed, nor the answer the assistant gave.
    everything = "\n".join(m.content or "" for m in planner.messages)
    assert "and against Q1?" not in everything and ANSWER not in everything
    assert MESSAGE not in shown  # (the plan example in the system message quotes a sentence of its own)
    # The plan validates and runs: the reads are entered with the periods the user gave. The sample table has
    # figures for 2026-Q2 and 2026-Q3 only (usecases/01 §1.3), so the 2026-Q1 read fails and names itself.
    [plan] = await plans_of(second["request_id"])
    assert plan["status"] == "executed" and plan["validation"]["valid"] is True
    assert {"2026-Q1", "2026-Q3"} <= {
        row["input"]["period"] for row in await tasks_of(second["request_id"]) if row["input"]
    }
    assert second["status"] == "failed"
    assert second["error"]["message"] == t("fail.plan_step", "en", step="Sales revenue")


async def test_goal_after_a_clarification_is_the_message_asked_about_and_the_reply(
    planned: Stack, gateway: ChargingGateway
) -> None:
    """ "Compare sales" — "Which quarters?" — "Q2 and Q3": the reply alone says with what, not what to do. The
    planner's goal is the user message of the request the clarification belongs to, a line break, then the
    reply (05 §5.1); the values are the ones the reply completed; nothing of the goal is stored."""
    gateway.first(lambda r: is_intent_prompt(r) and r.messages[-1].content == "Compare sales", intent_reply())
    gateway.plan_replies(compare_draft())
    first = await ask_json(planned, "Compare sales")
    assert first["status"] == "waiting_input" and first["clarification"]["missing"] == ["periods"]
    planned.clock.advance(seconds=5)
    second = await ask_json(planned, "Q2 and Q3", conversation_id=first["conversation_id"])
    assert second["routing"]["execution_mode"] == "planned_multi_step"
    [planner] = gateway.planner_requests()
    shown = user_messages(planner)
    assert shown.endswith("Goal:\nCompare sales\nQ2 and Q3")
    values = json.loads(shown.split("Values from the request:\n", 1)[1].split("\n", 1)[0])
    assert values["periods"]["value"] == ["2026-Q2", "2026-Q3"]
    assert second["status"] == "completed" and second["output"]["text"] == ANSWER
    stored = await rows(
        "select routing::text as routing from runtime.requests where request_id = %s", second["request_id"]
    )
    plans = await plans_of(second["request_id"])
    assert "Compare sales\\nQ2 and Q3" not in stored[0]["routing"]
    assert all("Compare sales\nQ2 and Q3" not in json.dumps(p["plan"]) for p in plans)


async def test_async_without_a_durable_engine_is_refused_before_planning(
    planned: Stack, gateway: ChargingGateway
) -> None:
    """`mode: "async"` needs the durable engine (02 §5.1); without one a planned request is refused before
    the planner is called: no model call spent on a plan that could not start, and no plan row (05 §5.1)."""
    gateway.plan_replies(compare_draft())
    result = await ask_json(planned, MESSAGE, mode="async")
    assert result["status"] == "failed"
    assert result["error"]["code"] == "workflow.durable_engine_unavailable"
    assert gateway.planner_requests() == []
    assert await plans_of(result["request_id"]) == []
    await nothing_ran(planned, result["request_id"])


async def test_reworded_goal_cannot_ground_a_number(
    clean_db: Settings,
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    gateway: ChargingGateway,
    tmp_path: Path,
) -> None:
    """`valid_plan`'s revenue read with a `limit` argument: a number only the classifier's wording holds does
    not ground it; the same number in the user's own words does."""
    packs = tmp_path / "packs"
    shutil.copytree(FIXTURES / "packs" / "valid_plan", packs / "valid_plan")
    schema_path = packs / "valid_plan" / "schemas" / "revenue-in.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    schema["properties"]["limit"] = {"type": "integer", "minimum": 1}
    schema_path.write_text(json.dumps(schema, indent=2), encoding="utf-8")
    for name in ("revenue-read.yaml", "compare-periods.yaml"):  # routing offers a plan intent routable reads
        path = packs / "valid_plan" / "capabilities" / name
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        document["spec"]["routable"] = True
        path.write_text(dump_pack_yaml(document), encoding="utf-8")

    gateway.first(
        lambda r: is_intent_prompt(r) and "top 7" not in user_messages(r),
        intent_reply("Compare the top 7 regions for Q2 and Q3"),
    )
    gateway.first(lambda r: is_intent_prompt(r) and "top 7" in user_messages(r), intent_reply())
    limited = draft(task("first", "sales.revenue.read", input={"period": "2026-Q2", "limit": 7}))
    async with stack_of(
        clean_db, clock, monkeypatch, gateway, packs_dir=packs, pack_id="valid_plan"
    ) as stack:
        gateway.plan_replies(limited)
        # Not one of the intent's examples, so the classifier model is asked and words it again.
        reworded = await ask_json(stack, "Please compare revenue of Q2 and Q3")
        assert reworded["routing"]["execution_mode"] == "planned_multi_step"
        assert (
            gateway.planner_requests()[0]
            .messages[1]
            .content.endswith(  # type: ignore[union-attr]
                "Goal:\nCompare the top 7 regions for Q2 and Q3"
            )
        )
        attempts = await plans_of(reworded["request_id"])
        assert attempts and all(
            ("plan.ungrounded_argument", "limit")
            in {(i["code"], i["details"].get("argument")) for i in p["validation"]["issues"]}
            for p in attempts
        )
        assert reworded["status"] == "refused" and stack.spy.entries == []
        # The user's own words: `limit` is grounded.
        stack.clock.advance(seconds=5)
        gateway.plan_replies(limited)
        own = await ask_json(stack, "Compare the top 7 regions by sales for Q2 and Q3")
        first_attempt = (await plans_of(own["request_id"]))[0]
        assert ("plan.ungrounded_argument", "limit") not in {
            (i["code"], i["details"].get("argument")) for i in first_attempt["validation"]["issues"]
        }


# ====================================================================================== failure


async def test_failed_step_fails_request_and_names_the_step(planned: Stack, gateway: ChargingGateway) -> None:
    gateway.plan_replies(compare_draft(first="2026-Q1", second="2026-Q2"))
    result = await ask_json(planned, "Compare sales for Q1 and Q2")
    assert result["status"] == "failed", result
    assert result["error"]["code"] == "tool.entity_not_found"
    assert result["error"]["message"] == t("fail.plan_step", "en", step="Sales revenue")
    assert result["output"] is None
    assert len(gateway.planner_requests()) == 1  # no replanning after a task ran
    tasks = {row["task_id"]: row["status"] for row in await tasks_of(result["request_id"])}
    assert tasks == {"task_q2": "failed", "task_q3": "succeeded", "task_compare": "skipped"}
    [message] = await rows(
        "select content from runtime.messages where request_id = %s and role = 'assistant'",
        result["request_id"],
    )
    assert message["content"] == t("fail.plan_step", "en", step="Sales revenue")


async def test_planner_unavailable_fails_cleanly(planned: Stack, gateway: ChargingGateway) -> None:
    gateway.plan_replies(PlatformError("model.unavailable"))
    result = await ask_json(planned)
    assert result["status"] == "failed" and result["error"]["code"] == "model.unavailable"
    assert await count("runtime.plans", "request_id = %s and status = 'executed'", result["request_id"]) == 0
    await nothing_ran(planned, result["request_id"])


async def test_planning_disabled_for_tenant_refuses(planned: Stack, gateway: ChargingGateway) -> None:
    gateway.plan_replies(compare_draft())
    container = planned.container
    settings = await container.tenants.get("acme")
    off = settings.model_copy(update={"planning": settings.planning.model_copy(update={"enabled": False})})
    result = await container.requests.submit(
        make_ctx("alice").principal,
        RequestBody.model_validate({"input": {"text": MESSAGE}}),
        tenant_settings=off,
        request_id=new_id(IdPrefix.REQUEST),
        trace_id="0" * 32,
        registry_revision=container.registry.cache.revision,
        policy_revision="p1",
    )
    assert result.status == "refused" and result.routing is not None
    assert "planning_disabled" in result.routing.reason_codes
    assert result.error is not None and result.error.message == t("refuse.planning_disabled", "en")
    assert gateway.planner_requests() == []


# ================================================================================== plan_only


async def test_plan_only_returns_plan_and_runs_nothing(planned: Stack, gateway: ChargingGateway) -> None:
    gateway.plan_replies(compare_draft())
    result = await ask_json(planned, options={"plan_only": True})
    assert result["status"] == "completed" and result["output"] is None
    plan = result["plan"]
    assert plan["source"] == "planner" and plan["validation"]["valid"] is True
    assert [(t_["task_id"], t_["title"]) for t_ in plan["tasks"]] == [
        ("task_q2", "Sales revenue"),
        ("task_q3", "Sales revenue"),
        ("task_compare", "Compare two periods"),
    ]
    assert plan["tasks"][0]["input"] == {"period": "2026-Q2"}
    assert plan["tasks"][2]["input_bindings"]["previous"] == {"task_id": "task_q2", "path": "$"}
    await nothing_ran(planned, result["request_id"])
    [row] = await plans_of(result["request_id"])
    assert row["status"] == "validated" and row["plan_id"] == plan["plan_id"]
    again = await planned.client.get(f"/v1/requests/{result['request_id']}", headers=planned.headers())
    assert again.status_code == 200 and again.json()["plan"] == plan


async def test_plan_only_shows_a_refused_plan_with_its_issues(
    planned: Stack, gateway: ChargingGateway
) -> None:
    gateway.plan_replies(CYCLE)
    result = await ask_json(planned, options={"plan_only": True})
    assert result["status"] == "completed" and result["output"] is None
    validation = result["plan"]["validation"]
    assert validation["valid"] is False
    assert "plan.cycle" in [i["code"] for i in validation["issues"]]
    await nothing_ran(planned, result["request_id"])


# ===================================================================================== the answer


async def test_interpretation_lists_executed_steps(planned: Stack, gateway: ChargingGateway) -> None:
    gateway.plan_replies(compare_draft())
    result = await ask_json(planned)
    lines = result["output"]["interpretation"].split("\n")
    assert lines == [
        "1. Sales revenue (period: 2026-Q2)",
        "2. Sales revenue (period: 2026-Q3)",
        "3. Compare two periods: 2026-Q3 compared with 2026-Q2",
    ]


async def test_template_used_when_final_capability_has_one(planned: Stack, gateway: ChargingGateway) -> None:
    gateway.plan_replies(compare_draft())
    result = await ask_json(planned)
    assert result["output"]["text"] == ANSWER
    assert gateway.summary_requests() == []
    assert result["output"]["artifacts"] == []
    [message] = await rows(
        "select content from runtime.messages where request_id = %s and role = 'assistant'",
        result["request_id"],
    )
    assert message["content"] == ANSWER


def sample_with_summary(tmp_path: Path) -> Path:
    """The sample pack with `sales.revenue.read` answered by `llm_summary` instead of its template."""
    packs = tmp_path / "packs"
    shutil.copytree(
        DOMAIN_PACKS / "sample_pack", packs / "sample_pack", ignore=shutil.ignore_patterns("__pycache__")
    )
    path = packs / "sample_pack" / "capabilities" / "sales-revenue-read.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["spec"]["response"] = {"mode": "llm_summary"}
    path.write_text(dump_pack_yaml(document), encoding="utf-8")
    return packs


async def test_summary_shortens_by_rows_and_attaches_artifacts(
    clean_db: Settings,
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    gateway: ChargingGateway,
    tmp_path: Path,
    own_sample_modules: None,
) -> None:
    monkeypatch.setattr(summariser, "SUMMARY_LIMIT", 120)  # three rows do not fit; one does
    gateway.first(is_summary_prompt, "Sales revenue for 2026-Q3 was 1410000 USD, partial by region.")
    one_read = draft(task("task_q3", "sales.revenue.read", input={"period": "2026-Q3"}))
    async with stack_of(
        clean_db, clock, monkeypatch, gateway, packs_dir=sample_with_summary(tmp_path)
    ) as stack:
        gateway.plan_replies(one_read)
        result = await ask_json(stack, "Compare sales for Q3 versus nothing")
        assert result["status"] == "completed", result
        [summary] = gateway.summary_requests()
        data = user_messages(summary)
        block = re.search(r"<<<DATA ([0-9a-f]{16})>>>\n(.*)\n<<<END \1>>>", data, re.S)
        assert block is not None
        shortened = json.loads(block.group(2))
        assert len(block.group(2)) <= 120
        assert len(shortened["rows"]) < 3 and shortened["rows_omitted"] == 3 - len(shortened["rows"])
        assert result["output"]["text"] == "Sales revenue for 2026-Q3 was 1410000 USD, partial by region."
        # The artifact is the whole output, as returned.
        [artifact] = result["output"]["artifacts"]
        assert (artifact["kind"], artifact["title"], artifact["capability_id"]) == (
            "table",
            "Sales revenue",
            "sales.revenue.read",
        )
        assert len(artifact["data"]["rows"]) == 3 and artifact["output_ref"]


def sample_with_many_regions(tmp_path: Path, regions: int) -> Path:
    """The sample pack with `regions` regions in each quarter's revenue table."""
    packs = tmp_path / "packs"
    shutil.copytree(
        DOMAIN_PACKS / "sample_pack", packs / "sample_pack", ignore=shutil.ignore_patterns("__pycache__")
    )
    path = packs / "sample_pack" / "tools" / "sales.py"
    source = path.read_text(encoding="utf-8")
    table = re.search(r"_REVENUE: dict\[str, dict\[str, int\]\] = \{.*?\n\}\n", source, re.S)
    assert table is not None
    many = (
        "_REVENUE: dict[str, dict[str, int]] = {\n"
        f'    period: {{f"region-{{n:03d}}": 100_000 + n for n in range({regions})}}\n'
        '    for period in ("2026-Q2", "2026-Q3")\n'
        "}\n"
    )
    path.write_text(source.replace(table.group(0), many), encoding="utf-8")
    return packs


async def test_a_two_read_plan_of_120_rows_each_is_shortened_leaf_by_leaf(
    clean_db: Settings,
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    gateway: ChargingGateway,
    tmp_path: Path,
    own_sample_modules: None,
) -> None:
    """The plan's result is `{task id: output}`: each leaf's table loses rows from its end, and each says how
    many (05 §8). The data block the summary reads is valid JSON within the limit, with a count per leaf."""
    gateway.first(is_summary_prompt, "Q2 and Q3 revenue by region, partial.")
    async with stack_of(
        clean_db, clock, monkeypatch, gateway, packs_dir=sample_with_many_regions(tmp_path, 120)
    ) as stack:
        gateway.plan_replies(READS_ONLY)
        result = await ask_json(stack)
        assert result["status"] == "completed", result
        [summary] = gateway.summary_requests()
        block = re.search(r"<<<DATA ([0-9a-f]{16})>>>\n(.*)\n<<<END \1>>>", user_messages(summary), re.S)
        assert block is not None and len(block.group(2)) <= summary_module_limit()
        shortened = json.loads(block.group(2))  # valid JSON: not cut mid-structure
        assert set(shortened) == {"task_q2", "task_q3"}
        for leaf in ("task_q2", "task_q3"):
            kept = shortened[leaf]["rows"]
            assert 1 <= len(kept) < 120
            assert shortened[leaf]["rows_omitted"] == 120 - len(kept)
            assert kept == result["output"]["data"][leaf]["rows"][: len(kept)]
        # The artifacts are the whole outputs.
        assert [len(a["data"]["rows"]) for a in result["output"]["artifacts"]] == [120, 120]


def summary_module_limit() -> int:
    return summariser.SUMMARY_LIMIT


async def test_llm_summary_marks_data_and_counts_usage(planned: Stack, gateway: ChargingGateway) -> None:
    gateway.first(is_summary_prompt, "Q2 revenue was 1250000 USD and Q3 revenue was 1410000 USD.")
    gateway.plan_replies(READS_ONLY)
    result = await ask_json(planned)
    assert result["status"] == "completed", result
    [summary] = gateway.summary_requests()
    system = summary.messages[0].content or ""
    assert system.startswith("<!-- prompt: platform.respond.summary@1 -->") and MARKING_INSTRUCTION in system
    user = summary.messages[1].content or ""
    assert user.startswith("Answer in the language of the locale en.")
    assert re.search(r"<<<DATA [0-9a-f]{16}>>>\n\{.*\}\n<<<END [0-9a-f]{16}>>>", user, re.S)
    assert (summary.profile, summary.tools, summary.data_classification) == (
        "general-reasoning",
        [],
        "internal",
    )
    context = gateway.contexts[gateway.requests.index(summary)]
    assert (context.purpose, context.prompt_id, context.prompt_version) == (
        "respond",
        "platform.respond.summary",
        "1",
    )
    assert context.workflow_id is not None
    assert result["output"]["text"] == "Q2 revenue was 1250000 USD and Q3 revenue was 1410000 USD."
    assert [a["kind"] for a in result["output"]["artifacts"]] == ["table", "table"]
    assert set(result["output"]["data"]) == {"task_q2", "task_q3"}
    # Every model call of the request is in its usage: the classifier's, the planner's and the summary's.
    assert result["usage"]["model_calls"] == len(gateway.requests)
    assert result["usage"]["model_calls"] >= 2
    assert result["usage"]["tool_calls"] == 2


async def test_an_answer_that_cannot_be_written_fails_the_request(
    planned: Stack, gateway: ChargingGateway
) -> None:
    """The plan ran; the summary's model is unavailable (05 §14): the request fails with that error, never
    stays open for the janitor, and no text is made up."""
    gateway.first(is_summary_prompt, PlatformError("model.unavailable"))
    gateway.plan_replies(READS_ONLY)
    result = await ask_json(planned)
    assert result["status"] == "failed" and result["error"]["code"] == "model.unavailable"
    assert result["output"] is None
    [run] = await runs_of(result["request_id"])
    assert run["status"] == "completed"  # the run itself ended well; its answer could not be written
    assert [e["outcome"] for e in await audit_rows("acme", "request.completed")][-1:] == ["failure"]


async def test_planner_calls_count_against_budget(planned: Stack, gateway: ChargingGateway) -> None:
    gateway.plan_replies(UNKNOWN, compare_draft())
    done = await ask_json(planned)
    assert done["status"] == "completed"
    calls = len(gateway.requests)
    assert done["usage"]["model_calls"] == calls  # classifier (if asked) and both planner calls
    [run] = await runs_of(done["request_id"])
    assert run["counters"]["model_calls"] == calls  # the run's counters start from what was spent before it
    # A budget that holds the first planner call and not the revision: the revision is never made.
    gateway.requests.clear()
    gateway.contexts.clear()
    gateway.plan_replies(UNKNOWN, compare_draft())
    container = planned.container
    planned.clock.advance(seconds=5)
    classifier_calls = calls - 2
    refused: RequestResult = await container.requests.submit(
        make_ctx("alice").principal,
        RequestBody.model_validate({"input": {"text": MESSAGE}}),
        tenant_settings=await container.tenants.get("acme"),
        request_id=new_id(IdPrefix.REQUEST),
        trace_id="0" * 32,
        registry_revision=container.registry.cache.revision,
        policy_revision="p1",
        platform_budget=ExecutionBudget(max_model_calls=classifier_calls + 1),
    )
    assert refused.status == "failed", refused
    assert refused.error is not None and refused.error.code == "budget.exhausted"
    assert len(gateway.planner_requests()) == 1
    assert refused.usage.model_calls == classifier_calls + 1
    assert await tasks_of(refused.request_id) == []
