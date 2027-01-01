"""A compound request against the running stack (WP-4.5, usecases/01 §1.6): a real Keycloak token, the real
policy engine, the inline engine, the agent runtime and the mock model behind LiteLLM. The classifier's split
is the sample pack's fixture `classify-weather-briefing-and-compare`; each part is then settled by the pack's
rules as a message of its own — the weather a direct read, the briefing the agent (`briefing-step-1`,
`briefing-step-2`), the comparison a plan, deferred as a request of its own. Sent back, the comparison is a
`proposal` and runs the plan of T03 (`plan-compare-sales`).

Needs `make aep-up`."""

from typing import Any

import pytest

from tests.e2e.conftest import _rows, ask, plans, task_runs

pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("stack_is_up")]

MESSAGE = (
    "What's the weather in Hanoi today, give me a briefing for Hanoi, and compare sales for Q2 and Q3 2026"
)
COMPARE = "Compare sales for Q2 and Q3 2026"
ANSWER = "Hanoi is 24°C and cloudy. Sales revenue for 2026-Q3 was 1,410,000 USD."  # `briefing-step-2`


def request_row(request_id: str) -> dict[str, Any]:
    [row] = _rows(
        "acme",
        "select origin, status, routing from runtime.requests where tenant_id = :t and request_id = :r",
        t="acme",
        r=request_id,
    )
    return row


def assistant_meta(request_id: str) -> dict[str, Any]:
    [row] = _rows(
        "acme",
        "select content_meta from runtime.messages where tenant_id = :t and request_id = :r"
        " and role = 'assistant'",
        t="acme",
        r=request_id,
    )
    meta: dict[str, Any] = row["content_meta"]
    return meta


def test_compound_with_mock_llm() -> None:
    response = ask("alice", MESSAGE)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "completed", result
    assert result["routing"]["execution_mode"] == "compound"
    assert result["routing"]["reason_codes"] == ["compound_request"]
    output = result["output"]
    parts = output["parts"]
    assert [(p["index"], p["status"], p["reason"]) for p in parts] == [
        (1, "answered", None),
        (2, "answered", None),
        (3, "deferred", "own_request"),
    ]
    assert [(p["intent"], p["capability"]) for p in parts] == [
        ("weather.current_conditions", "weather.current.read"),
        ("sample.briefing_request", "sample.briefing.create"),
        ("sales.compare_periods", None),  # a plan intent: no capability until the planner has written one
    ]
    weather, briefing, compare = parts
    assert weather["output"]["data"]["location"] == "hanoi"
    assert briefing["output"]["text"] == ANSWER
    assert [a["capability_id"] for a in briefing["output"]["artifacts"]] == [
        "weather.current.read",
        "sales.revenue.read",
    ]
    assert compare["text"] == COMPARE and compare["output"] is None
    assert output["warnings"] == ["compound_answer"]
    assert output["artifacts"] == [] and output["interpretation"] is None  # nothing lifted out of a part
    stored = request_row(result["request_id"])
    assert stored["origin"] == "text" and stored["routing"]["execution_mode"] == "compound"
    [plan] = plans("acme", result["request_id"])
    assert [t["task_id"] for t in plan["plan"]["tasks"]] == ["part_1", "part_2"]
    runs = task_runs("acme", result["request_id"])
    assert {(r["task_id"], r["status"], r["engine"]) for r in runs} == {
        ("part_1", "succeeded", "inline"),
        ("part_2", "succeeded", "inline"),
    }
    assert assistant_meta(result["request_id"])["offered"] == [COMPARE.lower()]

    # The deferred part's wording, sent back: the classifier worded it, so it is a proposal (02 §3.3).
    again = ask("alice", COMPARE, conversation_id=result["conversation_id"])
    assert again.status_code == 200, again.text
    planned = again.json()
    assert planned["status"] == "completed", planned
    assert planned["routing"]["execution_mode"] == "planned_multi_step"
    assert "offered_wording" in planned["routing"]["reason_codes"]
    assert planned["routing"]["entities"]["periods"]["value"] == ["2026-Q2", "2026-Q3"]
    assert request_row(planned["request_id"])["origin"] == "proposal"
    [compared] = plans("acme", planned["request_id"])
    assert {t["task_id"] for t in compared["plan"]["tasks"]} == {"task_q2", "task_q3", "task_compare"}
    assert planned["output"]["data"]["absolute_change"] == 160000
