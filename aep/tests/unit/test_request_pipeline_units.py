"""Small pure parts of the request path: cursors, and a stored request as the API answers it."""

from datetime import UTC, datetime

import pytest

from aep.api.routers.conversations import decode_cursor, encode_cursor
from aep.common.errors import ErrorInfo, PlatformError
from aep.common.request_models import RequestOutput
from aep.common.routing_types import Clarification, RoutingDecision
from aep.common.types import Taint, UsageSummary
from aep.runtime.results import IN_PROGRESS, accepted, to_result
from aep.storage.repositories.requests import StoredRequest

pytestmark = pytest.mark.unit

AT = datetime(2026, 12, 6, 9, 15, 30, 123456, tzinfo=UTC)


def test_a_cursor_round_trips_and_nothing_else_decodes() -> None:
    cursor = encode_cursor((AT, "conv_01"))
    assert "=" not in cursor and decode_cursor(cursor) == (AT, "conv_01")
    assert decode_cursor(None) is None and decode_cursor("") is None
    for bad in ("###", "e30", "W10", "WyIyMDI2LTEyLTA2VDA5OjE1OjMwIiwgImEiXQ", "WzEsIDJd"):
        with pytest.raises(PlatformError) as refused:
            decode_cursor(bad)
        assert refused.value.code == "request.invalid"


def stored(status: str, **fields: object) -> StoredRequest:
    base: dict[str, object] = {
        "request_id": "req_01",
        "tenant_id": "acme",
        "subject_id": "sub",
        "conversation_id": "conv_01",
        "channel": "api",
        "origin": "text",
        "confirm_requested": False,
        "initial_taint": Taint(),
        "idempotency_key": None,
        "input_text": "hello",
        "input_meta": {},
        "locale": "en",
        "timezone": "UTC",
        "status": status,
        "routing": None,
        "result": None,
        "error": None,
        "registry_revision": 1,
        "policy_revision": "p",
        "trace_id": "0" * 32,
        "workflow_id": None,
        "usage": UsageSummary(),
        "created_at": AT,
        "run_deadline_at": None,
        "completed_at": None,
    }
    return StoredRequest.model_validate({**base, **fields})


def decision(**fields: object) -> RoutingDecision:
    base: dict[str, object] = {
        "execution_mode": "clarify",
        "intent": "weather.current_conditions",
        "intent_confidence": 0.7,
        "entities": {},
        "capability": None,
        "capability_version": None,
        "candidates": [],
        "planner_required": False,
        "approval_required": False,
        "reason_codes": ["missing_input"],
        "decision_table_version": "t/1",
    }
    return RoutingDecision.model_validate({**base, **fields})


def test_output_is_shown_only_for_a_completed_request() -> None:
    output = RequestOutput(text="Hanoi is 24C.")
    assert to_result(stored("completed", result=output)).output == output
    # A result stored by an earlier attempt is not shown on a request that did not complete.
    assert to_result(stored("failed", result=output)).output is None


def test_a_waiting_request_shows_its_question_and_the_routing_without_candidates() -> None:
    asked = decision(clarification=Clarification(question="Which city?", missing=["location"]))
    result = to_result(stored("waiting_input", routing=asked))
    assert result.clarification is not None and result.clarification.question == "Which city?"
    assert result.routing is not None and result.routing.execution_mode == "clarify"
    assert "candidates" not in result.routing.model_dump()
    assert to_result(stored("completed", routing=asked)).clarification is None


def test_an_error_is_carried_whole() -> None:
    error = ErrorInfo(code="capability.not_found", message="Nothing matches.", category="not_found")
    assert to_result(stored("refused", error=error)).error == error


def test_what_is_in_progress_is_accepted_not_answered() -> None:
    assert IN_PROGRESS == {"received", "running", "waiting_approval", "waiting_confirmation"}
    pointer = accepted(to_result(stored("running")))
    assert pointer.status_url == "/v1/requests/req_01" and pointer.events_url == "/v1/requests/req_01/events"
