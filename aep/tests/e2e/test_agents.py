"""The briefing agent against the running stack (WP-4.4, usecases/01 §1.6): a real Keycloak token, the real
policy engine, the tool gateway, the agent runtime over the model gateway and the mock model behind LiteLLM,
answered by the sample pack's fixtures `briefing-step-1` (two reads) and `briefing-step-2` (a final answer
citing both).

Needs `make aep-up`."""

from typing import Any

import pytest

from tests.e2e.conftest import _rows, ask, audit_events, tool_executions

pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("stack_is_up")]

ANSWER = "Hanoi is 24°C and cloudy. Sales revenue for 2026-Q3 was 1,410,000 USD."  # `briefing-step-2`


def agent_runs(tenant_id: str, request_id: str) -> list[dict[str, Any]]:
    return _rows(
        tenant_id,
        "select agent_run_id, agent_id, status, stop_reason, steps, tool_calls from runtime.agent_runs"
        " where tenant_id = :t and request_id = :r",
        t=tenant_id,
        r=request_id,
    )


def model_calls(tenant_id: str, request_id: str) -> list[dict[str, Any]]:
    return _rows(
        tenant_id,
        "select purpose, agent_run_id, prompt_id from runtime.model_calls"
        " where tenant_id = :t and request_id = :r order by created_at",
        t=tenant_id,
        r=request_id,
    )


def test_briefing_with_mock_llm() -> None:
    response = ask("alice", "Give me a briefing for Hanoi")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "completed", result
    routing = result["routing"]
    assert (routing["execution_mode"], routing["capability"]) == ("single_agent", "sample.briefing.create")
    assert routing["entities"]["location"]["value"] == "hanoi"
    # Two tool executions, each by the agent, each succeeded.
    runs = tool_executions("acme", result["request_id"])
    assert sorted((r["tool_id"], r["status"]) for r in runs) == [
        ("sales_api.revenue", "succeeded"),
        ("weather_provider.current", "succeeded"),
    ]
    # The answer as the reply's text (05 §13), not repeated in `data`; two artifacts: the results it cites,
    # as the tools returned them; and no warning — its figures are in those results (`numericGrounding`).
    output = result["output"]
    assert output["text"] == ANSWER
    assert output["data"] == {"cited_calls": ["call_1", "call_2"]}
    artifacts = output["artifacts"]
    assert [(a["capability_id"], a["kind"]) for a in artifacts] == [
        ("weather.current.read", "json"),
        ("sales.revenue.read", "table"),
    ]
    assert artifacts[0]["data"]["temperature_c"] == 24.0 and artifacts[1]["data"]["total"] == 1410000
    assert output["warnings"] == []
    [run] = agent_runs("acme", result["request_id"])
    assert (run["agent_id"], run["status"], run["stop_reason"], run["steps"], run["tool_calls"]) == (
        "sample.briefing_agent",
        "completed",
        "final_answer",
        2,
        2,
    )
    # Both model calls are recorded under the run, with the agent's own prompt.
    calls = model_calls("acme", result["request_id"])
    agent_calls = [c for c in calls if c["purpose"] == "agent"]
    assert len(agent_calls) == 2
    assert {(c["agent_run_id"], c["prompt_id"]) for c in agent_calls} == {
        (run["agent_run_id"], "sample.briefing_agent")
    }
    assert result["usage"]["tool_calls"] == 2 and result["usage"]["model_calls"] >= 2
    events = [e["event_type"] for e in audit_events("acme", request_id=result["request_id"])]
    assert "request.completed" in events and events.count("tool.executed") == 2
