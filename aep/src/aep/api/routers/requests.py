"""`POST /v1/requests` and `GET /v1/requests/{request_id}` (02 §5.1, §5.3).

The route is an adapter: it reads the headers, hands the body to `RequestService`, and chooses the HTTP
answer (`aep.runtime.outcomes`) — `200` with the result when the request has an answer, `202` with where to
follow it when it has not, the error's own status as Problem Details when it failed (02 §5.1). Everything
that decides anything is in `aep.runtime.service`.

Reading a request is `request.read` (02 §12.3): the owner's and nobody else's — an auditor reads another
person's request as the inspector's record (§5.11), with its own permission and audit event. The owner's row
is looked for first, then the tenant's row of that id. An id that names nothing in the tenant is `404` with no
decision — nothing to decide, nothing recorded (02 §12.5); a request that is someone else's is a recorded
`owner.mismatch`, and the same `404` to the caller.
"""

import re
from typing import Annotated, Final

from fastapi import APIRouter, Depends, Header, Response
from fastapi.responses import JSONResponse

from aep.api.body import StrictJsonRoute
from aep.api.deps import ContainerDep, CtxDep
from aep.api.ratelimit import enforce_rate_limit
from aep.api.schemas import AcceptedResponse, RequestBody, RequestResult
from aep.common.errors import PlatformError
from aep.policies.resources import owned_resource
from aep.runtime.outcomes import answer_for
from aep.runtime.results import to_result

router = APIRouter(prefix="/v1", tags=["requests"], route_class=StrictJsonRoute)

# 02 §5: at most 128 visible ASCII characters.
_IDEMPOTENCY_KEY: Final = re.compile(r"[\x21-\x7e]{1,128}")
_REQUEST_ID: Final = re.compile(r"[A-Za-z0-9_]{1,64}")


def _idempotency_key(value: str | None) -> str | None:
    if value is None:
        return None
    if _IDEMPOTENCY_KEY.fullmatch(value) is None:
        raise PlatformError(
            "request.invalid", "The Idempotency-Key must be 1 to 128 visible ASCII characters."
        )
    return value


@router.post(
    "/requests",
    response_model=RequestResult,
    responses={202: {"model": AcceptedResponse}},
    dependencies=[Depends(enforce_rate_limit)],
)
async def create_request(
    body: RequestBody,
    ctx: CtxDep,
    container: ContainerDep,
    idempotency_key: Annotated[str | None, Header()] = None,
    accept_language: Annotated[str | None, Header()] = None,
) -> Response:
    result = await container.requests.submit(
        ctx.principal,
        body,
        tenant_settings=ctx.tenant_settings,
        request_id=ctx.request_id,
        trace_id=ctx.trace_id,
        registry_revision=ctx.registry_revision,
        policy_revision=ctx.policy_revision,
        idempotency_key=_idempotency_key(idempotency_key),
        accept_language=accept_language,
    )
    answer = answer_for(result)
    if answer.problem is not None:
        raise answer.problem  # a failed request: the catalogue's status, as Problem Details (02 §5.1)
    if answer.accepted is not None:
        return JSONResponse(
            answer.accepted.model_dump(mode="json"),
            status_code=202,
            headers={"Location": answer.accepted.status_url},
        )
    return JSONResponse(result.model_dump(mode="json"), status_code=200)


@router.get("/requests/{request_id}", response_model=RequestResult)
async def get_request(request_id: str, ctx: CtxDep, container: ContainerDep) -> RequestResult:
    # An id that cannot be one is not looked up, and answers as an id nobody has: 404, like any other.
    if _REQUEST_ID.fullmatch(request_id) is None:
        raise PlatformError("resource.not_found")
    found = await container.requests.find(ctx.principal, request_id)
    if found is None:
        raise PlatformError("resource.not_found")  # nothing to decide, nothing recorded (02 §12.5)
    decision = await container.policy.authorize(
        "request.read", owned_resource("request", request_id, ctx.tenant_id, found.subject_id), ctx
    )
    if not decision.allow:
        raise PlatformError("resource.not_found")
    return to_result(found)
