"""`OpaPolicyDecisionPoint`: Open Policy Agent over HTTP (02 §12, ADR-006), fail closed.

One request per decision — `POST {AEP_OPA_URL}/v1/data/aep/authz/decision` with `{"input": …}` — on one
shared `httpx.AsyncClient`, with the timeout `AEP_POLICY_TIMEOUT_MS` and no retry: a decision point that does
not answer in time has not answered, and a retry would only make the request wait twice as long to be refused.

Each of these is `PlatformError("policy.unavailable")` and never a decision (02 §12.5): a timeout; a
connection error; a status other than 200; a body that is not JSON; a body without `result` (OPA answers `200
{}` when the rule is undefined — no bundle, or `meta.rego` missing); a `result` that does not validate as
`PolicyDecision`. Nothing about the failure reaches the caller but the code; the log has the cause's class,
never the input.
"""

from typing import Final

import httpx
import structlog
from pydantic import ValidationError

from aep.common.errors import PlatformError
from aep.policies.models import PolicyDecision, PolicyInput, RunningBundle

_log = structlog.get_logger(__name__)

DECISION_PATH: Final = "/v1/data/aep/authz/decision"
REVISION_PATH: Final = "/v1/data/aep/meta/revision"
META_PATH: Final = "/v1/data/aep/meta"


def unavailable(cause: str) -> PlatformError:
    _log.error("policy.unavailable", cause=cause)
    return PlatformError("policy.unavailable", details={"cause": cause})


class OpaDecision(PolicyDecision):
    """A decision as OPA gave it, with OPA's own decision id when its decision logging is on (03 §6)."""

    opa_decision_id: str | None = None


class OpaPolicyDecisionPoint:
    def __init__(self, base_url: str, http: httpx.AsyncClient, *, timeout_ms: int) -> None:
        self._base = base_url.rstrip("/")
        self._http = http
        self._timeout = httpx.Timeout(timeout_ms / 1000)

    async def _post(self, path: str, body: dict[str, object] | None) -> httpx.Response:
        try:
            if body is None:
                return await self._http.get(self._base + path, timeout=self._timeout)
            return await self._http.post(self._base + path, json=body, timeout=self._timeout)
        except httpx.TimeoutException:
            raise unavailable("timeout") from None
        except httpx.HTTPError as exc:
            raise unavailable(type(exc).__name__) from None
        except Exception as exc:  # a closed client, a bad URL: still no decision, still the same answer
            raise unavailable(type(exc).__name__) from None

    async def _result(self, path: str, body: dict[str, object] | None) -> tuple[object, object]:
        response = await self._post(path, body)
        if response.status_code != 200:
            raise unavailable(f"status_{response.status_code}")
        try:
            document = response.json()
        except ValueError:
            raise unavailable("not_json") from None
        if not isinstance(document, dict) or "result" not in document:
            raise unavailable("no_result")
        return document["result"], document.get("decision_id")

    async def evaluate(self, request: PolicyInput) -> OpaDecision:
        result, opa_id = await self._result(DECISION_PATH, {"input": request.document()})
        if not isinstance(result, dict) or "decision_id" in result:
            raise unavailable("invalid_result")
        try:
            decision = PolicyDecision.model_validate(result, strict=True)
        except ValidationError:
            raise unavailable("invalid_result") from None
        return OpaDecision(
            **decision.model_dump(), opa_decision_id=opa_id if isinstance(opa_id, str) else None
        )

    async def revision(self) -> str:
        result, _ = await self._result(REVISION_PATH, None)
        if not isinstance(result, str) or not result:
            raise unavailable("invalid_revision")
        return result

    async def meta(self) -> RunningBundle:
        result, _ = await self._result(META_PATH, None)
        try:
            return RunningBundle.model_validate(result, strict=True)
        except ValidationError:
            raise unavailable("invalid_meta") from None

    async def health(self) -> None:
        """OPA's own `/health`: 200 once it serves its bundle."""
        response = await self._post("/health", None)
        if response.status_code != 200:
            raise unavailable(f"status_{response.status_code}")
