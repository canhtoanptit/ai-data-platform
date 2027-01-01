"""`POST /v1/requests`, `GET /v1/requests/{request_id}` and its progress stream `…/events` (02 §5.1, §5.3,
§5.4).

The route is an adapter: it reads the headers, hands the body to `RequestService`, and chooses the HTTP
answer (`aep.runtime.outcomes`) — `200` with the result when the request has an answer, `202` with where to
follow it when it has not, the error's own status as Problem Details when it failed (02 §5.1). Everything
that decides anything is in `aep.runtime.service`.

Reading a request is `request.read` (02 §12.3): the owner's and nobody else's — an auditor reads another
person's request as the inspector's record (§5.11), with its own permission and audit event. The owner's row
is looked for first, then the tenant's row of that id. An id that names nothing in the tenant is `404` with no
decision — nothing to decide, nothing recorded (02 §12.5); a request that is someone else's is a recorded
`owner.mismatch`, and the same `404` to the caller. The progress stream is checked exactly so, before the
first byte is sent (`aep.api.sse` is the loop). A subject holds at most `AEP_STREAM_MAX_PER_SUBJECT` streams
open at once in this process — one more is `429 rate_limit.exceeded` with `Retry-After: 5` — and each lives
at most `AEP_STREAM_MAX_SECONDS` (02 §5.4).
"""

import re
from collections.abc import AsyncIterator
from typing import Annotated, Final

from fastapi import APIRouter, Depends, Header, Response
from fastapi.responses import JSONResponse, StreamingResponse

from aep.api import sse
from aep.api.body import StrictJsonRoute
from aep.api.deps import ContainerDep, CtxDep, require_owned
from aep.api.ratelimit import RateLimited, enforce_rate_limit
from aep.api.schemas import AcceptedResponse, RequestBody, RequestResult
from aep.common.errors import PlatformError
from aep.common.types import RequestContext
from aep.runtime.container import Container
from aep.runtime.finalize import OPEN_STATUSES
from aep.runtime.outcomes import answer_for
from aep.storage.repositories.requests import StoredRequest

router = APIRouter(prefix="/v1", tags=["requests"], route_class=StrictJsonRoute)

# 02 §5: at most 128 visible ASCII characters.
_IDEMPOTENCY_KEY: Final = re.compile(r"[\x21-\x7e]{1,128}")
_REQUEST_ID: Final = re.compile(r"[A-Za-z0-9_]{1,64}")
_EVENT_ID: Final = re.compile(r"[A-Za-z0-9_]{1,64}")
# The progress streams open in this process, per subject (02 §5.4); one more than the limit waits this long.
_STREAMS: Final = sse.StreamSlots()
STREAM_RETRY_AFTER_SECONDS: Final = 5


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


async def _readable(request_id: str, ctx: RequestContext, container: Container) -> StoredRequest:
    """The request if the caller may read it (`request.read`); otherwise `404`, one answer for all."""
    # An id that cannot be one is not looked up, and answers as an id nobody has: 404, like any other.
    if _REQUEST_ID.fullmatch(request_id) is None:
        raise PlatformError("resource.not_found")
    found = await container.requests.find(ctx.principal, request_id)
    if found is None:
        raise PlatformError("resource.not_found")  # nothing to decide, nothing recorded (02 §12.5)
    await require_owned("request.read", "request", request_id, found.subject_id, ctx, container)
    return found


@router.get("/requests/{request_id}", response_model=RequestResult)
async def get_request(request_id: str, ctx: CtxDep, container: ContainerDep) -> RequestResult:
    return await container.requests.result(await _readable(request_id, ctx, container))


@router.get(
    "/requests/{request_id}/events",
    response_class=StreamingResponse,
    responses={200: {"content": {sse.MEDIA_TYPE: {}}}},
)
async def request_events(
    request_id: str,
    ctx: CtxDep,
    container: ContainerDep,
    last_event_id: Annotated[str | None, Header()] = None,
) -> StreamingResponse:
    await _readable(request_id, ctx, container)
    tenant_id, subject_id = ctx.tenant_id, ctx.principal.subject_id
    settings = container.settings
    if not _STREAMS.take(tenant_id, subject_id, settings.stream_max_per_subject):
        # 02 §5.4: one more than the subject may hold open in this process.
        raise RateLimited(STREAM_RETRY_AFTER_SECONDS, "streams")

    async def poll(after: str | None) -> tuple[list[sse.EventEnvelope], bool]:
        events, status = await container.outbox.poll_request(tenant_id, request_id, after)
        return events, status is None or status not in OPEN_STATUSES

    async def stream(after: str | None) -> AsyncIterator[str]:
        try:
            async for chunk in sse.event_stream(
                poll, after, clock=container.clock, max_seconds=settings.stream_max_seconds
            ):
                yield chunk
        finally:
            _STREAMS.give_back(tenant_id, subject_id)

    after = last_event_id if last_event_id and _EVENT_ID.fullmatch(last_event_id) else None
    return StreamingResponse(
        stream(after),
        media_type=sse.MEDIA_TYPE,
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
