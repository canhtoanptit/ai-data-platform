"""What each way a request can end is stored as and answered with (02 §5.1, 05 §2.2, WP-3.3's table).

- A result rendered: `requests.status` `completed`, HTTP `200`.
- Routing chose `clarify`: `waiting_input`, `200`.
- Routing chose `refuse_or_escalate`: `refused`, `200`.
- Execution raised a `PlatformError`: `failed` with the error stored; HTTP is the catalogue's status for the
  code, as Problem Details.
- An inline run not finished after `AEP_SYNC_TIMEOUT_S`: stays `running`, and the run goes on in the API
  process; `202`.
- The run exceeds `max_runtime_seconds`: `failed` with `workflow.deadline_exceeded`; no answer of its own when
  the caller already has the `202`, else `504` like any failed request.

A structured call routing could not accept is `refused` and answered `404` or `422` (02 §5.1). Everything that
is not a run's own end — a repeat of an `Idempotency-Key`, `GET /v1/requests/{id}` — reads the stored row: a
failed request is `200` with its stored `error` on `GET`, and the same Problem Details as the first answer
wherever `POST` answers it.
"""

from dataclasses import dataclass
from typing import Literal

from aep.common.errors import ERROR_CATALOGUE, ErrorInfo, PlatformError
from aep.common.request_models import AcceptedResponse, RequestResult
from aep.common.routing_types import RoutingDecision
from aep.runtime.results import IN_PROGRESS, accepted
from aep.storage.repositories.requests import StoredStatus

__all__ = ["Answer", "answer_for", "problem_of", "status_for_decision"]


def status_for_decision(decision: RoutingDecision) -> StoredStatus | None:
    """The status a decision ends a request in without running anything; None when something runs."""
    if decision.execution_mode == "clarify" and decision.clarification is not None:
        return "waiting_input"
    if decision.execution_mode == "refuse_or_escalate":
        return "refused"
    return None


def problem_of(error: ErrorInfo) -> PlatformError:
    """A stored error as the exception the error layer renders (Problem Details, the catalogue's status). A
    code the catalogue does not know — a row written by another version — is answered as `internal.error`."""
    if error.code not in ERROR_CATALOGUE:
        return PlatformError("internal.error")
    return PlatformError(error.code, error.message, details=error.details)


@dataclass(frozen=True)
class Answer:
    """How `POST /v1/requests` answers: a result (`200`), where to follow (`202`), or a problem (raised)."""

    kind: Literal["result", "accepted", "problem"]
    result: RequestResult
    accepted: AcceptedResponse | None = None
    problem: PlatformError | None = None


def answer_for(result: RequestResult) -> Answer:
    if result.status in IN_PROGRESS:
        return Answer("accepted", result, accepted=accepted(result))
    if result.status == "failed" and result.error is not None:
        return Answer("problem", result, problem=problem_of(result.error))
    return Answer("result", result)
