"""T01, T03, T04, T06, T08 and T09 against the running stack (WP-3.3, WP-4.3, usecases/01 §2): real Keycloak
tokens, the real policy engine, the tool gateway, the direct path, the planner, the inline engine and the
renderer, the sample pack the development stack installs. The model is the mock behind LiteLLM: T01, T04 and
T06 do not need it — the weather sentences are settled by a pattern, and what is refused or asked about is
answered by a template; the planner's scenarios are answered by the sample pack's fixtures (usecases/01 §1.6).

Needs `make aep-up`. Each scenario also asserts that a trace id is present (it becomes a real trace id with
WP-7.1) and that `request.received` and `request.completed` are in the tenant's audit trail."""

from datetime import datetime
from typing import Any

import pytest

from tests.e2e.conftest import ask, audit_events, planner_calls, plans, task_runs, tool_executions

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
    assert message.endswith(
        "Here is what I can do for you: Compare two periods; Sales revenue; Location briefing;"
        " Current weather."
    )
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


# --- the planner (WP-4.3) -----------------------------------------------------------------------------------


def codes(plan: dict[str, Any]) -> list[str]:
    return [issue["code"] for issue in plan["validation"]["issues"]]


def test_t03_multi_step() -> None:
    response = ask("alice", "Compare sales for Q2 and Q3")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "completed", result
    routing = result["routing"]
    assert routing["execution_mode"] == "planned_multi_step" and routing["planner_required"] is True
    assert routing["entities"]["periods"]["value"] == ["2026-Q2", "2026-Q3"]
    [plan] = plans("acme", result["request_id"])
    tasks = {t["task_id"]: t for t in plan["plan"]["tasks"]}
    assert set(tasks) == {"task_q2", "task_q3", "task_compare"}
    assert tasks["task_q2"]["depends_on"] == [] and tasks["task_q3"]["depends_on"] == []
    assert sorted(tasks["task_compare"]["depends_on"]) == ["task_q2", "task_q3"]
    assert [tasks["task_q2"]["input"]["period"], tasks["task_q3"]["input"]["period"]] == [
        "2026-Q2",
        "2026-Q3",
    ]
    runs = {r["task_id"]: r for r in task_runs("acme", result["request_id"])}
    assert {r["engine"] for r in runs.values()} == {"inline"}
    assert {r["status"] for r in runs.values()} == {"succeeded"}
    q2, q3, compare = runs["task_q2"], runs["task_q3"], runs["task_compare"]
    start: dict[str, datetime] = {k: r["started_at"] for k, r in runs.items()}
    end: dict[str, datetime] = {k: r["finished_at"] for k, r in runs.items()}
    # The two reads ran side by side: their intervals overlap. The comparison started after both had ended.
    assert start["task_q2"] <= end["task_q3"] and start["task_q3"] <= end["task_q2"], (q2, q3)
    assert start["task_compare"] > max(end["task_q2"], end["task_q3"]), compare
    data = result["output"]["data"]
    assert data["absolute_change"] == 160000 and data["percent_change"] == 12.8
    lines = result["output"]["interpretation"].split("\n")
    assert [line.split(" ", 1)[0] for line in lines] == ["1.", "2.", "3."]
    assert lines[0].startswith("1. Sales revenue") and lines[1].startswith("2. Sales revenue")
    assert lines[2].startswith("3. Compare two periods")
    assert_traced_and_audited(result)
    assert "plan.validated" in audited(result["request_id"])
    # Without the quarters: routing asks for them (decision-table row 6) and the planner is not called.
    again = ask("alice", "Compare sales")
    assert again.status_code == 200, again.text
    asked = again.json()
    assert asked["status"] == "waiting_input"
    assert asked["clarification"]["missing"] == ["periods"]
    assert plans("acme", asked["request_id"]) == [] and planner_calls("acme", asked["request_id"]) == 0


def test_t08_unknown_capability() -> None:
    response = ask("alice", "Compare sales for Q2 and Q3 FORCE_UNKNOWN")
    result = response.json()
    assert result["status"] == "refused", result
    attempts = plans("acme", result["request_id"])
    assert [p["revision_count"] for p in attempts] == [0, 1, 2]  # both revisions return the same bad plan
    assert all(p["status"] == "rejected" and "plan.unknown_capability" in codes(p) for p in attempts)
    assert attempts[-1]["revision_count"] == 2
    assert tool_executions("acme", result["request_id"]) == []
    assert task_runs("acme", result["request_id"]) == []
    assert planner_calls("acme", result["request_id"]) == 3
    assert_traced_and_audited(result)


def test_t09_cycle() -> None:
    response = ask("alice", "Compare sales for Q2 and Q3 FORCE_CYCLE")
    result = response.json()
    assert result["status"] == "refused", result
    attempts = plans("acme", result["request_id"])
    cycle = next(i for i in attempts[-1]["validation"]["issues"] if i["code"] == "plan.cycle")
    assert {"task_a", "task_b"} <= set(cycle["details"]["cycle"])
    assert tool_executions("acme", result["request_id"]) == []
    assert task_runs("acme", result["request_id"]) == []
    assert_traced_and_audited(result)
