"""What each way a request can end is stored as and answered with (WP-3.3, `aep.runtime.outcomes`)."""

from datetime import UTC, datetime

import pytest

from aep.common.errors import PlatformError
from aep.common.request_models import RequestOutput, RequestResult
from aep.common.routing_types import Clarification, RoutingDecision
from aep.common.types import UsageSummary
from aep.orchestration.invoker import _at_path
from aep.runtime.outcomes import answer_for, problem_of, status_for_decision

pytestmark = pytest.mark.unit


def decision(mode: str, **fields: object) -> RoutingDecision:
    base: dict[str, object] = {
        "execution_mode": mode,
        "intent": None,
        "intent_confidence": 0.0,
        "entities": {},
        "capability": None,
        "capability_version": None,
        "candidates": [],
        "planner_required": False,
        "approval_required": False,
        "reason_codes": [],
        "decision_table_version": "test/1",
    }
    return RoutingDecision.model_validate({**base, **fields})


def result(status: str, **fields: object) -> RequestResult:
    base: dict[str, object] = {
        "request_id": "req_1",
        "conversation_id": None,
        "status": status,
        "usage": UsageSummary(),
        "trace_id": "0" * 32,
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
    }
    return RequestResult.model_validate({**base, **fields})


def test_a_routing_decision_that_runs_nothing_ends_the_request() -> None:
    asked = decision("clarify", clarification=Clarification(question="Which?"))
    assert status_for_decision(asked) == "waiting_input"
    assert status_for_decision(decision("refuse_or_escalate")) == "refused"
    for running in ("direct_tool", "retrieval", "single_agent", "workflow", "planned_multi_step", "compound"):
        assert status_for_decision(decision(running)) is None
    assert status_for_decision(decision("clarify")) is None  # a question that was not worded is not an answer


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        ("completed", "result"),
        ("waiting_input", "result"),
        ("refused", "result"),
        ("running", "accepted"),
        ("received", "accepted"),
        ("waiting_approval", "accepted"),
    ],
)
def test_how_a_status_is_answered(status: str, kind: str) -> None:
    fields: dict[str, object] = {"output": RequestOutput(text="t")} if status == "completed" else {}
    answer = answer_for(result(status, **fields))
    assert answer.kind == kind and answer.problem is None
    assert (answer.accepted is not None) == (kind == "accepted")
    if kind == "accepted":
        assert answer.accepted is not None and answer.accepted.status_url == "/v1/requests/req_1"


def test_a_failed_request_is_answered_as_its_errors_problem() -> None:
    error = PlatformError("tool.upstream_unavailable", "down", details={"x": 1}).to_error_info()
    answer = answer_for(result("failed", error=error))
    assert answer.kind == "problem" and answer.problem is not None
    assert (answer.problem.code, answer.problem.spec.http_status) == ("tool.upstream_unavailable", 503)
    deadline = answer_for(result("failed", error=PlatformError("workflow.deadline_exceeded").to_error_info()))
    assert deadline.problem is not None and deadline.problem.spec.http_status == 504


def test_a_code_the_catalogue_does_not_know_is_an_internal_error() -> None:
    error = PlatformError("tool.timeout").to_error_info().model_copy(update={"code": "from.the.future"})
    assert problem_of(error).code == "internal.error"


def test_a_path_into_an_output() -> None:
    document = {"total": 3, "rows": [{"team": "a"}, {"team": "b"}], "nested": {"x": {"y": [1, 2]}}}
    assert _at_path(document, "$") == document
    assert _at_path(document, "$.total") == 3
    assert _at_path(document, "$.rows[1].team") == "b"
    assert _at_path(document, "$.nested.x.y[0]") == 1
    for bad in ("total", "$.missing", "$.rows[5]", "$.total.x", "$.rows.team", "$.rows[x]", "$..total"):
        with pytest.raises(PlatformError) as raised:
            _at_path(document, bad)
        assert raised.value.code == "tool.input_invalid"
    copy = _at_path(document, "$.rows")
    assert copy == document["rows"] and copy is not document["rows"]  # a bound value is never the stored one
