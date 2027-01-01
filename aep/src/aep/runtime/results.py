"""A stored request, as the API answers it (02 §5.2)."""

from aep.common.request_models import (
    AcceptedResponse,
    ClarificationView,
    RequestResult,
    RequestStatus,
    RoutingSummary,
)
from aep.common.routing_types import RoutingDecision
from aep.storage.repositories.requests import StoredRequest

# Statuses an HTTP call answers with `202 Accepted` and the URLs to follow, not a result (02 §5.1).
IN_PROGRESS: frozenset[str] = frozenset({"received", "running", "waiting_approval", "waiting_confirmation"})


# A refusal because nothing the request leads to may be used by this caller, or is switched on for them: the
# intent that matched, and what was taken from the message for it, would say what exists behind the refusal.
_CONCEALING = frozenset({"unauthorized", "no_capability"})


def routing_summary(decision: RoutingDecision, *, intent_title: str | None = None) -> RoutingSummary:
    """The decision as a result shows it: without the candidate list, which is the platform's own, and — for a
    refusal that must not say what it is about (02 §12.4) — without the intent either. The stored decision
    keeps all of it."""
    if decision.execution_mode == "refuse_or_escalate" and _CONCEALING.intersection(decision.reason_codes):
        return RoutingSummary(
            intent_confidence=decision.intent_confidence,
            execution_mode=decision.execution_mode,
            reason_codes=decision.reason_codes,
        )
    return RoutingSummary(
        intent=decision.intent,
        intent_title=intent_title or decision.intent_title,
        intent_confidence=decision.intent_confidence,
        entities=decision.entities,
        capability=decision.capability,
        capability_version=decision.capability_version,
        execution_mode=decision.execution_mode,
        planner_required=decision.planner_required,
        approval_required=decision.approval_required,
        reason_codes=decision.reason_codes,
    )


def to_result(stored: StoredRequest) -> RequestResult:
    routing = stored.routing
    clarification = None
    if stored.status == "waiting_input" and routing is not None and routing.clarification is not None:
        clarification = ClarificationView.model_validate(routing.clarification.model_dump())
    status: RequestStatus = stored.status
    return RequestResult(
        request_id=stored.request_id,
        conversation_id=stored.conversation_id,
        status=status,
        routing=None if routing is None else routing_summary(routing),
        output=stored.result if status == "completed" else None,
        clarification=clarification,
        error=stored.error,
        usage=stored.usage,
        trace_id=stored.trace_id,
        created_at=stored.created_at,
        completed_at=stored.completed_at,
    )


def accepted(result: RequestResult) -> AcceptedResponse:
    base = f"/v1/requests/{result.request_id}"
    return AcceptedResponse(
        request_id=result.request_id, status=result.status, status_url=base, events_url=f"{base}/events"
    )
