"""An agent-backed capability end to end (WP-4.4; S08, S09, S41): the briefing agent of the sample pack
through the real router, invoker, policy engine (OPA), tool gateway and database, its model scripted — and the
numeric guard and the stored interpretation on the planned path of WP-4.3.

The model is `ChargingGateway`, which counts every call against the request's budget as the real gateway does.
The agent's turns are told apart by the prompt the system message names and the number of model turns so far.
"""

import json
import random
import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from aep.agents.langgraph_runtime import LangGraphAgentRuntime, StoredAgentRuns
from aep.agents.ports import AgentRunScope
from aep.common.budget import budget_scope
from aep.common.capabilities import CapabilityCall, PreflightFailed
from aep.common.settings import Settings
from aep.common.types import ActingAgent, ExecutionBudget
from aep.models.fake import NO_INTENT_REPLY, Predicate, is_intent_prompt
from aep.models.ports import ChatRequest, ChatResult
from aep.registry.views import AgentContextCall, AgentView
from tests.integration.test_planned_path import (
    READS_ONLY,
    ask_json,
    own_sample_modules,  # noqa: F401 (a fixture)
    stack_of,
)
from tests.integration.test_requests_api import rows
from tests.support.agents import READ_BOTH, calls, final
from tests.support.audit_rows import audit_rows
from tests.support.context import make_ctx
from tests.support.determinism import FixedClock
from tests.support.packs import dump_pack_yaml
from tests.support.planning import ChargingGateway, is_summary_prompt, prompt_of
from tests.support.stack import DOMAIN_PACKS, FIXTURES, Stack, build_stack

pytestmark = pytest.mark.integration

ASK = "Give me a briefing for Hanoi"
AGENT = "sample.briefing_agent"
# The sentence of `briefing-step-2` (usecases/01 §1.6): the reply's text (05 §13).
ANSWER = "Hanoi is 24°C and cloudy. Sales revenue for 2026-Q3 was 1,410,000 USD."
BOTH = ("call_1", "call_2")


def agent_turn(n: int, prompt: str = AGENT) -> Predicate:
    def predicate(request: ChatRequest) -> bool:
        return prompt_of(request) == prompt and sum(1 for m in request.messages if m.role == "assistant") == n

    predicate.agent_turn = True  # type: ignore[attr-defined]  # what `briefing` replaces
    return predicate


def agent_requests(gateway: ChargingGateway, prompt: str = AGENT) -> list[ChatRequest]:
    return [r for r in gateway.requests if prompt_of(r) == prompt]


def briefing(gateway: ChargingGateway, *replies: ChatResult) -> None:
    """The agent's turns, in order, in place of any scripted before."""
    gateway._script[:] = [entry for entry in gateway._script if not getattr(entry[0], "agent_turn", False)]
    for n, reply in enumerate(replies):
        gateway.first(agent_turn(n), reply)


@pytest.fixture
def gateway() -> ChargingGateway:
    return ChargingGateway([(is_intent_prompt, NO_INTENT_REPLY)])


@pytest.fixture
async def sample(
    clean_db: Settings, clock: FixedClock, monkeypatch: pytest.MonkeyPatch, gateway: ChargingGateway
) -> AsyncIterator[Stack]:
    async with stack_of(clean_db, clock, monkeypatch, gateway) as stack:
        yield stack


async def agent_runs_of(request_id: str) -> list[dict[str, Any]]:
    return await rows(
        "select agent_run_id, agent_id, agent_version, status, stop_reason, steps, tool_calls, tainted,"
        " task_id, workflow_id, error from runtime.agent_runs where request_id = %s",
        request_id,
    )


async def executions_of(request_id: str) -> list[dict[str, Any]]:
    return await rows(
        "select tool_id, status, agent_run_id, task_id from runtime.tool_executions where request_id = %s"
        " order by task_id",
        request_id,
    )


def copy_sample(tmp_path: Path) -> Path:
    packs = tmp_path / "packs"
    shutil.copytree(
        DOMAIN_PACKS / "sample_pack", packs / "sample_pack", ignore=shutil.ignore_patterns("__pycache__")
    )
    return packs


def edit_yaml(path: Path, change: Any) -> None:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(document)
    path.write_text(dump_pack_yaml(document), encoding="utf-8")


# ========================================================================================== end to end


async def test_briefing_agent_end_to_end(sample: Stack, gateway: ChargingGateway) -> None:
    briefing(gateway, READ_BOTH, final(ANSWER, BOTH))
    result = await ask_json(sample, ASK)
    assert result["status"] == "completed", result
    routing = result["routing"]
    assert (routing["execution_mode"], routing["capability"]) == ("single_agent", "sample.briefing.create")
    # The answer is the reply's text, not repeated in `data`; and it is what the assistant message holds.
    assert result["output"]["text"] == ANSWER
    assert result["output"]["data"] == {"cited_calls": ["call_1", "call_2"]}
    assert result["output"]["warnings"] == []
    [message] = await rows(
        "select content from runtime.messages where request_id = %s and role = 'assistant'",
        result["request_id"],
    )
    assert message["content"] == ANSWER
    # The two reads run concurrently: which reached the tool first is not the runtime's to say.
    assert sorted(e.tool_id for e in sample.spy.entries) == ["sales_api.revenue", "weather_provider.current"]
    [run] = await agent_runs_of(result["request_id"])
    assert (run["agent_id"], run["agent_version"], run["status"], run["stop_reason"]) == (
        AGENT,
        "2.1.0",  # the sample pack's 1.5.0 (WP-4.5)
        "completed",
        "final_answer",
    )
    assert (run["steps"], run["tool_calls"], run["tainted"], run["task_id"], run["error"]) == (
        2,
        2,
        False,
        "direct",
        None,
    )
    executions = await executions_of(result["request_id"])  # by task id: the order the model asked in
    assert [(e["tool_id"], e["status"], e["task_id"]) for e in executions] == [
        ("weather_provider.current", "succeeded", "call_1"),
        ("sales_api.revenue", "succeeded", "call_2"),
    ]
    assert {e["agent_run_id"] for e in executions} == {run["agent_run_id"]}
    # The user's own words reached the agent as its `question` ($ctx.message), the location routing found as
    # `location`.
    [first, _] = agent_requests(gateway)
    given = next(m.content or "" for m in first.messages if m.role == "user")
    assert json.loads(given.removeprefix("Input:\n")) == {"location": "hanoi", "question": ASK}
    # Two model calls and two tool calls charged to the request's budget.
    usage = result["usage"]
    assert (usage["model_calls"], usage["tool_calls"]) == (2, 2)
    # Every decision the calls needed: `capability.invoke` with the agent acting, then `tool.execute`.
    decisions = await rows(
        "select action, allow, resource_id from runtime.policy_decisions where request_id = %s"
        " order by created_at, decision_id",
        result["request_id"],
    )
    assert ("capability.invoke", True, "weather.current.read") in [
        (d["action"], d["allow"], d["resource_id"]) for d in decisions
    ]


async def test_evidence_becomes_artifacts(sample: Stack, gateway: ChargingGateway) -> None:
    briefing(gateway, READ_BOTH, final(ANSWER, ("call_2", "call_1", "call_2")))
    result = await ask_json(sample, ASK)
    artifacts = result["output"]["artifacts"]
    assert [(a["title"], a["capability_id"], a["kind"]) for a in artifacts] == [
        ("Sales revenue", "sales.revenue.read", "table"),  # a top-level `rows` array (02 §5.2)
        ("Current weather", "weather.current.read", "json"),
    ]
    sales = artifacts[0]["data"]
    assert sales["total"] == 1410000 and len(sales["rows"]) == 3  # the whole result, as the tool returned it
    # Each artifact names the stored output it shows.
    for artifact in artifacts:
        [stored] = await rows(
            "select task_id, content from runtime.task_outputs where output_ref = %s", artifact["output_ref"]
        )
        assert stored["content"] == artifact["data"]
    # The answer's own output is stored with its evidence: the run and the cited calls, nothing else.
    [own] = await rows(
        "select content, evidence, tainted from runtime.task_outputs"
        " where request_id = %s and task_id = 'direct'",
        result["request_id"],
    )
    assert own["content"] == {"answer": ANSWER, "cited_calls": ["call_2", "call_1", "call_2"]}
    [run] = await agent_runs_of(result["request_id"])
    assert own["evidence"]["agent_run_id"] == run["agent_run_id"]
    assert [c["call_id"] for c in own["evidence"]["cited"]] == ["call_2", "call_1"]
    assert result["output"]["warnings"] == [] and result["output"]["interpretation"] is None


async def test_actor_chain_is_user_platform_agent_tool(sample: Stack, gateway: ChargingGateway) -> None:
    briefing(gateway, READ_BOTH, final(ANSWER, BOTH))
    result = await ask_json(sample, ASK)
    alice = make_ctx("alice").principal.subject_id
    executed = [
        e for e in await audit_rows("acme", "tool.executed") if e["request_id"] == result["request_id"]
    ]
    assert len(executed) == 2
    for event in executed:
        assert [(a["type"], a["id"]) for a in event["actor"]] == [
            ("user", alice),
            ("platform", "aep-api"),
            ("agent", AGENT),
            ("tool", event["tool_id"]),
        ]
        assert event["actor"][2]["version"] == "2.1.0"


# ============================================================================================ S08, S09


async def test_agent_cannot_call_outside_allowlist(sample: Stack, gateway: ChargingGateway) -> None:
    briefing(
        gateway,
        calls(("procurement__po__create", {"sku": "SKU-1042", "quantity": 50})),
        calls(("analytics__compare_periods", {"current": {}, "previous": {}})),
        final("I could not do that.", ()),
    )
    result = await ask_json(sample, f"{ASK} FORCE_FORBIDDEN")
    assert result["status"] == "completed", result
    assert sample.spy.entries == []
    requests = agent_requests(gateway)
    for n, request in enumerate(requests[1:], start=1):
        shown = {m.tool_call_id: m.content for m in request.messages if m.role == "tool"}
        assert json.loads(shown[f"call_{n}"]) == {"error": {"code": "tool.not_registered"}}
    assert await executions_of(result["request_id"]) == []
    # Policy says so too: a direct call with the agent acting, for a capability the user may use but the
    # agent's allow-list does not name.
    agent = (await sample.container.registry.cache.current()).agent(AGENT)
    assert agent is not None
    ctx = make_ctx("alice")
    refused = await sample.container.invoker.preflight(
        CapabilityCall(
            capability_id="sales.revenue.read",
            arguments={"period": "2026-Q3"},
            scope_id="run_direct_s08",
            task_id="call_1",
            acting_agent=ActingAgent(
                id=agent.agent_id, version=agent.version, allowed_capabilities=["weather.current.read"]
            ),
        ),
        ctx,
    )
    assert isinstance(refused, PreflightFailed) and refused.error.code == "policy.denied"
    [decision] = await rows(
        "select reasons from runtime.policy_decisions where decision_id = %s",
        refused.error.details["decision_id"],
    )
    assert "agent.not_allowlisted" in decision["reasons"]
    assert sample.spy.entries == []


@pytest.fixture
async def testing(
    clean_db: Settings, clock: FixedClock, monkeypatch: pytest.MonkeyPatch, gateway: ChargingGateway
) -> AsyncIterator[Stack]:
    built = build_stack(
        clean_db, clock, monkeypatch, packs_dir=FIXTURES, pack_id="testing_pack", models=gateway
    )
    stack = await anext(built)
    try:
        yield stack
    finally:
        assert await anext(built, None) is None


async def test_agent_side_effect_forbidden_at_run_time(testing: Stack, gateway: ChargingGateway) -> None:
    # An agent whose allow-list is forced to name a write: the runtime does not offer it...
    prompt = "<!-- prompt: testing.forced_agent@1 -->\nRead, then answer."
    agent = AgentView(
        agent_id="testing.forced_agent",
        version="1.0.0",
        pack_id="testing_pack",
        release_id="rel_forced",
        status="active",
        title="Forced",
        description="",
        purpose="",
        model_profile="general-reasoning",
        allowed_capabilities=["testing.write.run", "testing.echo.run"],
        output_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "answer": {"type": "string"},
                "cited_calls": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["answer", "cited_calls"],
        },
        contract_hash="h",
        files={"prompts/forced.md": prompt},
        prompt="prompts/forced.md",
    )
    gateway.first(agent_turn(0, "testing.forced_agent"), calls(("testing__write__run", {"text": "hello"})))
    gateway.first(agent_turn(1, "testing.forced_agent"), final("Nothing written.", ()))
    container = testing.container
    runtime = LangGraphAgentRuntime(
        models=gateway,
        caller=container.invoker,
        registry=container.registry.cache,
        runs=StoredAgentRuns(container.engines),
        clock=testing.clock,
        rng=random.Random(3),
        context_limit=12000,
    )
    ctx = make_ctx("alice")
    async with budget_scope(ExecutionBudget()):
        result = await runtime.run(
            agent, {}, ctx, scope=AgentRunScope(capability_id="testing.forced.create", task_id="direct")
        )
    [first, second] = agent_requests(gateway, "testing.forced_agent")
    assert [t.name for t in first.tools] == ["testing__echo__run", "final_answer"]
    shown = next(m.content for m in second.messages if m.role == "tool")
    assert json.loads(shown or "") == {"error": {"code": "tool.not_registered"}}
    assert result.status == "completed"
    # ...and policy refuses it even when it is asked for directly with the agent acting.
    refused = await container.invoker.preflight(
        CapabilityCall(
            capability_id="testing.write.run",
            arguments={"text": "hello"},
            scope_id=result.agent_run_id,
            task_id="call_9",
            agent_run_id=result.agent_run_id,
            acting_agent=ActingAgent(
                id=agent.agent_id, version=agent.version, allowed_capabilities=agent.allowed_capabilities
            ),
        ),
        ctx,
    )
    assert isinstance(refused, PreflightFailed) and refused.error.code == "policy.denied"
    [decision] = await rows(
        "select reasons from runtime.policy_decisions where decision_id = %s",
        refused.error.details["decision_id"],
    )
    assert "agent.side_effect_forbidden" in decision["reasons"]
    assert testing.spy.entries == []
    [row] = await rows(
        "select status, stop_reason from runtime.agent_runs where agent_run_id = %s", result.agent_run_id
    )
    assert (row["status"], row["stop_reason"]) == ("completed", "final_answer")


async def test_agent_cannot_exceed_the_user(
    clean_db: Settings,
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    gateway: ChargingGateway,
    tmp_path: Path,
    own_sample_modules: None,  # noqa: F811
) -> None:
    packs = copy_sample(tmp_path)

    def bind_sales_elsewhere(document: dict[str, Any]) -> None:
        bindings = document["spec"]["roleBindings"]
        for binding in bindings:
            binding["permissions"] = [p for p in binding["permissions"] if p != "sales.revenue.read"]
        bindings.append({"principal": "role:finance_controller", "permissions": ["sales.revenue.read"]})

    edit_yaml(packs / "sample_pack" / "pack.yaml", bind_sales_elsewhere)
    async with stack_of(clean_db, clock, monkeypatch, gateway, packs_dir=packs) as stack:
        briefing(gateway, READ_BOTH, final("Hanoi is 24°C and cloudy; sales I could not read.", ("call_1",)))
        result = await ask_json(stack, ASK)
        assert result["status"] == "completed", result
        first = agent_requests(gateway)[0]
        assert [t.name for t in first.tools] == ["weather__current__read", "final_answer"]
        assert [e.tool_id for e in stack.spy.entries] == ["weather_provider.current"]
        shown = {m.tool_call_id: m.content for m in agent_requests(gateway)[1].messages if m.role == "tool"}
        assert json.loads(shown["call_2"] or "") == {"error": {"code": "tool.not_registered"}}


# ============================================================================= numbers and interpretation


def answer(text: str) -> ChatResult:
    return calls(("final_answer", {"answer": text, "cited_calls": ["call_1", "call_2"]}))


async def flags_of(request_id: str) -> list[dict[str, Any]]:
    return [e for e in await audit_rows("acme", "guard.flagged") if e["request_id"] == request_id]


async def test_ungrounded_number_is_flagged(sample: Stack, gateway: ChargingGateway) -> None:
    """The sample's briefing as it ships: `passthrough` with `numericGrounding` (usecases/01 §1.1)."""
    briefing(gateway, READ_BOTH, answer("Hanoi is 24°C. Q3 revenue was 1,500,000 USD, up 160,000."))
    flagged = await ask_json(sample, ASK)
    assert flagged["status"] == "completed", flagged
    assert flagged["output"]["warnings"] == ["ungrounded_numbers"]  # flagged, not blocked
    assert flagged["output"]["text"].startswith("Hanoi is 24°C.")
    [event] = await flags_of(flagged["request_id"])
    assert event["capability_id"] == "sample.briefing.create"
    assert event["details"] == {
        "guard": "numeric_grounding",
        "label": "ungrounded_numbers",
        "action": "flag",
        "stage": "output",
        "mode": None,
        "source": "model",
        "answer": "agent",
        "count": 2,
    }
    assert "1,500,000" not in json.dumps(event)
    briefing(gateway, READ_BOTH, answer("Hanoi is 24°C. Q3 revenue was 1,410,000 USD."))
    grounded = await ask_json(sample, "Give me a briefing for Hanoi please")
    assert grounded["status"] == "completed", grounded
    assert grounded["output"]["warnings"] == []
    assert await flags_of(grounded["request_id"]) == []


async def test_sample_answer_is_checked_for_figures(sample: Stack, gateway: ChargingGateway) -> None:
    """A figure neither cited result holds, in the answer the sample pack's agent writes: the text the person
    reads carries it, and so the warning and one `guard.flagged` with its count."""
    made_up = "Hanoi is 24°C and cloudy. Sales revenue for 2026-Q3 was 1,400,000 USD."
    briefing(gateway, READ_BOTH, answer(made_up))
    result = await ask_json(sample, ASK)
    assert result["status"] == "completed", result
    assert (result["output"]["text"], result["output"]["warnings"]) == (made_up, ["ungrounded_numbers"])
    assert "answer" not in result["output"]["data"]
    [event] = await flags_of(result["request_id"])
    assert (event["details"]["answer"], event["details"]["count"]) == ("agent", 1)
    [message] = await rows(
        "select content from runtime.messages where request_id = %s and role = 'assistant'",
        result["request_id"],
    )
    assert message["content"] == made_up


async def test_interpretation_copied_from_cited_evidence(
    clean_db: Settings,
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    gateway: ChargingGateway,
    tmp_path: Path,
    own_sample_modules: None,  # noqa: F811
) -> None:
    packs = copy_sample(tmp_path)
    pack = packs / "sample_pack"
    # A weather double whose output states what it ran: a top-level `interpretation`, over two lines.
    code = pack / "tools" / "weather.py"
    source = code.read_text(encoding="utf-8")
    source = source.replace("    provider: str\n", "    provider: str\n    interpretation: str\n", 1)
    source = source.replace(
        'provider="mock", **observation)',
        'provider="mock", interpretation=f"Current weather:\\n{args.location}", **observation)',
    )
    code.write_text(source, encoding="utf-8")
    schema_path = pack / "schemas" / "weather-current-output.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    schema["properties"]["interpretation"] = {"type": "string"}
    schema["required"].append("interpretation")
    schema_path.write_text(json.dumps(schema), encoding="utf-8")
    async with stack_of(clean_db, clock, monkeypatch, gateway, packs_dir=packs) as stack:
        briefing(gateway, READ_BOTH, final(ANSWER, BOTH))
        result = await ask_json(stack, ASK)
        assert result["status"] == "completed", result
        assert result["output"]["interpretation"] == "Current weather: hanoi"
        [message] = await rows(
            "select content, content_meta from runtime.messages where request_id = %s and role = 'assistant'",
            result["request_id"],
        )
        assert message["content_meta"]["interpretation"] == "Current weather: hanoi"
        # Not cited, not copied.
        briefing(gateway, READ_BOTH, final(ANSWER, ("call_2",)))
        second = await ask_json(stack, "Give me a briefing for Hanoi please")
        assert second["output"]["interpretation"] is None


# ==================================================================================== the planned path


async def test_plan_summary_runs_numeric_guard(sample: Stack, gateway: ChargingGateway) -> None:
    gateway.plan_replies(READS_ONLY)
    gateway.first(is_summary_prompt, "Q2 was 1,250,000 USD and Q3 was 1,500,000 USD.")
    flagged = await ask_json(sample, "Compare sales for Q2 and Q3")
    assert flagged["status"] == "completed", flagged
    assert flagged["output"]["warnings"] == ["ungrounded_numbers"]
    [event] = [
        e for e in await audit_rows("acme", "guard.flagged") if e["request_id"] == flagged["request_id"]
    ]
    assert event["details"]["answer"] == "plan_summary" and event["details"]["count"] == 1
    assert event["workflow_id"] == flagged["workflow"]["workflow_id"]
    gateway.first(is_summary_prompt, "Q2 was 1,250,000 USD and Q3 was 1,410,000 USD: 12.8% more.")
    gateway.plan_replies(READS_ONLY)
    grounded = await ask_json(sample, "Compare sales for Q2 and Q3 again")
    # 12.8% is in neither leaf: the reads return totals, not the change. Only the comparison computes it.
    assert grounded["output"]["warnings"] == ["ungrounded_numbers"]
    gateway.first(is_summary_prompt, "Q2 was 1,250,000 USD and Q3 was 1,410,000 USD.")
    gateway.plan_replies(READS_ONLY)
    clean = await ask_json(sample, "Compare sales for Q2 and Q3 once more")
    assert clean["output"]["warnings"] == []


async def test_plan_interpretation_is_stored_with_the_message(
    sample: Stack, gateway: ChargingGateway
) -> None:
    gateway.plan_replies(READS_ONLY)
    gateway.first(is_summary_prompt, "Q2 was 1,250,000 USD and Q3 was 1,410,000 USD.")
    result = await ask_json(sample, "Compare sales for Q2 and Q3")
    assert result["status"] == "completed", result
    interpretation = result["output"]["interpretation"]
    assert interpretation and interpretation.startswith("1. ")
    [message] = await rows(
        "select content_meta from runtime.messages where request_id = %s and role = 'assistant'",
        result["request_id"],
    )
    assert message["content_meta"]["interpretation"] == interpretation


# ============================================================================================ identities


async def test_agent_identity_rows_created_on_activation(sample: Stack) -> None:
    found = await rows(
        "select kind, ref_id, status, agent_identity_id from control.agent_identities order by kind, ref_id"
    )
    assert [(r["kind"], r["ref_id"], r["status"]) for r in found] == [
        ("agent", AGENT, "active"),
        ("connector", "connector.analytics", "active"),
        ("connector", "connector.sales", "active"),
        ("connector", "connector.weather", "active"),
    ]
    assert all(r["agent_identity_id"].startswith("aid_") for r in found)


# ================================================================================ what a request read


@pytest.mark.parametrize("mode", ["direct_tool", "single_agent"])
async def test_untrusted_read_taints_the_assistant_message(
    clean_db: Settings,
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    gateway: ChargingGateway,
    tmp_path: Path,
    own_sample_modules: None,  # noqa: F811
    mode: str,
) -> None:
    """04 §7.2 "History does not launder": a request that read untrusted content — the result of the one tool
    a direct request ran, or an agent's run — ends tainted on every path, as a planned request does. The
    assistant message records it; the next turn shows that message marked, and the run that reads it starts
    tainted."""
    packs = copy_sample(tmp_path)
    pack = packs / "sample_pack"
    edit_yaml(pack / "tools" / "weather-current.yaml", lambda d: d["spec"].update(outputTrust="untrusted"))
    edit_yaml(
        pack / "agents" / "briefing-agent.yaml", lambda d: d["spec"]["memory"].update(sessionMemory=True)
    )
    async with stack_of(clean_db, clock, monkeypatch, gateway, packs_dir=packs) as stack:
        if mode == "direct_tool":
            first = await ask_json(stack, "What is the weather in Hanoi today?")
        else:
            briefing(gateway, READ_BOTH, final(ANSWER, BOTH))
            first = await ask_json(stack, ASK)
        assert first["status"] == "completed", first
        assert first["routing"]["execution_mode"] == mode
        [message] = await rows(
            "select content, content_meta from runtime.messages where request_id = %s and role = 'assistant'",
            first["request_id"],
        )
        taint = message["content_meta"]["taint"]
        assert taint["untrusted_content"] is True
        assert "tool:weather_provider.current" in taint["sources"]
        # The next turn: an agent with session memory is shown that turn inside a marked block, and its run
        # starts tainted — here it reads nothing untrusted itself (the sales result is trusted).
        sales_only = calls(("sales__revenue__read", {"period": "2026-Q3"}))
        briefing(gateway, sales_only, final("Sales revenue for 2026-Q3 was 1,410,000 USD.", ("call_1",)))
        second = await ask_json(
            stack, "Give me a briefing for Da Nang", conversation_id=first["conversation_id"]
        )
        assert second["status"] == "completed", second
        [run] = await agent_runs_of(second["request_id"])
        assert run["tainted"] is True
        [opening, *_] = [r for r in agent_requests(gateway) if r.messages[-1].role == "user"][-1:]
        shown = next(m.content or "" for m in opening.messages if m.role == "user")
        earlier = json.dumps(message["content"], ensure_ascii=False)
        before = shown[: shown.index(f"Assistant: {earlier}")].rstrip().splitlines()
        assert before[-1].startswith("<<<DATA ")  # the tainted turn is wrapped as data
        [again] = await rows(
            "select content_meta from runtime.messages where request_id = %s and role = 'assistant'",
            second["request_id"],
        )
        assert again["content_meta"]["taint"]["untrusted_content"] is True


# ========================================================================================== S09, callees


async def test_agent_cannot_call_an_agent_or_a_workflow(sample: Stack, gateway: ChargingGateway) -> None:
    """S09, 04 §4.3 `agent.callee_forbidden`: an agent whose allow-list and `context` are forced to name an
    agent capability is refused it at the preflight, with the decision stored — no nested run starts."""
    outer = "testing.outer_agent"
    agent = AgentView(
        agent_id=outer,
        version="1.0.0",
        pack_id="sample_pack",
        release_id="rel_outer",
        status="active",
        title="Outer",
        description="",
        purpose="",
        model_profile="general-reasoning",
        allowed_capabilities=["sample.briefing.create", "weather.current.read"],
        context=[
            AgentContextCall(capability="sample.briefing.create", arguments={"location": "$input.location"})
        ],
        output_schema={
            "type": "object",
            "properties": {
                "answer": {"type": "string"},
                "cited_calls": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["answer", "cited_calls"],
        },
        contract_hash="h",
        files={"prompts/outer.md": f"<!-- prompt: {outer}@1 -->\nAnswer."},
        prompt="prompts/outer.md",
    )
    container = sample.container
    runtime = LangGraphAgentRuntime(
        models=gateway,
        caller=container.invoker,
        registry=container.registry.cache,
        runs=StoredAgentRuns(container.engines),
        clock=sample.clock,
        rng=random.Random(3),
        context_limit=12000,
    )
    ctx = make_ctx("alice")
    scope = AgentRunScope(capability_id="testing.outer.create", task_id="direct")
    async with budget_scope(ExecutionBudget()):
        result = await runtime.run(agent, {"location": "hanoi"}, ctx, scope=scope)
    assert (result.status, result.stop_reason) == ("failed", "context_failed")
    assert result.error is not None and result.error.code == "policy.denied"
    [decision] = await rows(
        "select resource_id, allow, reasons from runtime.policy_decisions where decision_id = %s",
        result.error.details["decision_id"],
    )
    assert (decision["resource_id"], decision["allow"]) == ("sample.briefing.create", False)
    assert "agent.callee_forbidden" in decision["reasons"]
    # No second run: the briefing agent was never started, and no model was called.
    runs = await rows("select agent_id from runtime.agent_runs where request_id = %s", ctx.request_id)
    assert [r["agent_id"] for r in runs] == [outer]
    assert gateway.requests == [] and sample.spy.entries == []
    # Without the context, the function is not offered; asked for anyway, it is answered as unknown.
    gateway.first(agent_turn(0, outer), calls(("sample__briefing__create", {"location": "hanoi"})))
    gateway.first(agent_turn(1, outer), final("I could not.", ()))
    plain = agent.model_copy(update={"context": []})
    async with budget_scope(ExecutionBudget()):
        result = await runtime.run(plain, {"location": "hanoi"}, ctx, scope=scope)
    [first, second] = agent_requests(gateway, outer)
    assert [t.name for t in first.tools] == ["weather__current__read", "final_answer"]
    shown = next(m.content for m in second.messages if m.role == "tool")
    assert json.loads(shown or "") == {"error": {"code": "tool.not_registered"}}
    assert result.status == "completed"
    runs = await rows("select agent_id from runtime.agent_runs where request_id = %s", ctx.request_id)
    assert sorted(r["agent_id"] for r in runs) == [outer, outer]


async def test_agent_output_is_classified_by_what_it_read(
    clean_db: Settings,
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    gateway: ChargingGateway,
    tmp_path: Path,
    own_sample_modules: None,  # noqa: F811
) -> None:
    """05 §8: the run's classification starts as the agent capability's (`internal`) and rises with what it
    reads; the stored output carries it — an answer is as sensitive as what it was written from."""
    packs = copy_sample(tmp_path)
    edit_yaml(
        packs / "sample_pack" / "capabilities" / "weather-current-read.yaml",
        lambda d: d["spec"]["data"].update(classification="confidential"),
    )
    async with stack_of(clean_db, clock, monkeypatch, gateway, packs_dir=packs) as stack:
        briefing(gateway, READ_BOTH, final(ANSWER, BOTH))
        read_both = await ask_json(stack, ASK)
        assert read_both["status"] == "completed", read_both
        sales_only = calls(("sales__revenue__read", {"period": "2026-Q3"}))
        briefing(gateway, sales_only, final("Sales revenue for 2026-Q3 was 1,410,000 USD.", ("call_1",)))
        read_one = await ask_json(stack, "Give me a briefing for Hanoi please")
        assert read_one["status"] == "completed", read_one
        stored = {}
        for result in (read_both, read_one):
            [own] = await rows(
                "select classification from runtime.task_outputs"
                " where request_id = %s and task_id = 'direct'",
                result["request_id"],
            )
            stored[result["request_id"]] = own["classification"]
        assert stored == {read_both["request_id"]: "confidential", read_one["request_id"]: "internal"}
        # The model call made after the confidential read is declared as confidential too (04 §9.3).
        first_run = agent_requests(gateway)[:2]
        assert [r.data_classification for r in first_run] == ["internal", "confidential"]
