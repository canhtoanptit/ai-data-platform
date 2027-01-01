"""T01, T04 and T06 against the running stack (WP-3.3, usecases/01 §2): real Keycloak tokens, the real policy
engine, the tool gateway, the direct path and the renderer, the sample pack the development stack installs.
The model is the mock behind LiteLLM; nothing here needs it — the weather sentences are settled by a pattern,
and what is refused or asked about is answered by a template.

Needs `make aep-up`. Each scenario also asserts that a trace id is present (it becomes a real trace id with
WP-7.1) and that `request.received` and `request.completed` are in the tenant's audit trail."""

from typing import Any

import pytest

from tests.e2e.conftest import ask, audit_events, tool_executions

pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("stack_is_up")]


def audited(request_id: str) -> list[str]:
    return [e["event_type"] for e in audit_events("acme", request_id=request_id)]


def assert_traced_and_audited(result: dict[str, Any]) -> None:
    assert result["trace_id"], "a trace id is present on every result"
    events = audited(result["request_id"])
    assert "request.received" in events and "request.completed" in events


def test_t01_simple_read() -> None:
    response = ask("alice", "What is the weather in Hanoi today?")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "completed"
    routing = result["routing"]
    assert routing["intent"] == "weather.current_conditions"
    assert routing["entities"]["location"]["value"] == "hanoi"
    assert routing["capability"] == "weather.current.read"
    assert routing["execution_mode"] == "direct_tool"
    assert routing["planner_required"] is False and routing["approval_required"] is False
    assert result["usage"]["model_calls"] == 0  # the planner and every other model were not called
    [run] = tool_executions("acme", result["request_id"])
    assert (run["tool_id"], run["status"]) == ("weather_provider.current", "succeeded")
    text = result["output"]["text"]
    assert text and "24" in text  # the templated sentence
    assert_traced_and_audited(result)
    assert "tool.executed" in audited(result["request_id"])
    # The same routing and the same sentence, for another wording. The tool stamps the time it observed, and
    # that is the only part of the sentence that differs between two asks.
    again = ask("alice", "current temperature hanoi").json()
    assert again["status"] == "completed"
    assert again["routing"]["capability"] == routing["capability"]
    assert again["routing"]["execution_mode"] == "direct_tool"
    assert again["routing"]["entities"]["location"]["value"] == "hanoi"
    assert again["output"]["text"].split(" Observed")[0] == text.split(" Observed")[0]
    assert_traced_and_audited(again)


def test_t04_unsupported_domain() -> None:
    response = ask("alice", "Find why production yield decreased and recommend next steps")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "refused"
    assert result["routing"]["execution_mode"] == "refuse_or_escalate"
    assert result["error"]["code"] == "capability.not_found"
    assert result["output"] is None
    message = result["error"]["message"]
    # A template over the caller's own catalogue: it names what exists, and nothing about manufacturing.
    assert message.endswith("Here is what I can do for you: Current weather.")
    assert "production" not in message.lower() and "yield" not in message.lower()
    assert tool_executions("acme", result["request_id"]) == []
    # The classifier may have been asked what the sentence means (a model call); nothing was asked to explain
    # the refusal, which is a template, and no tool ran.
    assert result["usage"]["tool_calls"] == 0
    assert_traced_and_audited(result)


def test_t06_unresolved_entity() -> None:
    response = ask("alice", "What is the weather in Atlantis?")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "waiting_input"
    clarification = result["clarification"]
    assert "Atlantis" in clarification["question"]
    assert clarification["options"], "the supported locations are offered"
    assert "Atlantis" not in clarification["options"]
    assert "location" not in result["routing"]["entities"]  # no invented location
    assert tool_executions("acme", result["request_id"]) == []
    assert_traced_and_audited(result)
