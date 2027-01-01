"""The two outermost layers of 05 §2.1: correlation, then the body size limit.

Correlation: every request gets an id, echoed in `X-Request-Id` and bound to the log lines, and leaves exactly
one structured access line — method, path, status, duration, request id, and the tenant once authentication
has resolved one. The path is written **without its query string**, and uvicorn's own access log is switched
off wherever the service starts (`--no-access-log`): a query string can carry a token someone put there by
mistake, and no process of the platform records one. Trace handling arrives with WP-7.1; until then the trace
id is 32 zeros.

Body size: at most 64 KiB, refused `413 request.too_large` — at once when `Content-Length` says so, and as
soon as the bytes read pass the limit when it does not or when it lies (the cap is on what is received, on
every route that reads a body). `Content-Length` must be ASCII digits, and one value; anything else is
refused `request.invalid` before the application sees the request. The routes that take documents (02 §14.6)
are added later with their own limit.

Both are pure ASGI rather than `BaseHTTPMiddleware`, which would hide exceptions from the error handlers.
"""

import re
import time
from collections.abc import Callable

import structlog
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from aep.common.ids import IdPrefix, new_id
from aep.observability.logging import bind_request, clear_request

NO_TRACE_ID = "0" * 32
MAX_BODY_BYTES = 64 * 1024
_ASCII_DIGITS = re.compile(r"[0-9]+")

_log = structlog.get_logger(__name__)


class CorrelationMiddleware:
    """`monotonic` measures the duration. It is an injected port like the `Clock` (plan rule 13), so a test
    fixes it; it is a monotonic counter rather than the `Clock` because a duration taken from wall-clock time
    is wrong, even negative, when the clock is stepped — and this one decides nothing, it only reaches a log
    line."""

    def __init__(self, app: ASGIApp, monotonic: Callable[[], float] = time.perf_counter) -> None:
        self.app = app
        self.monotonic = monotonic

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = new_id(IdPrefix.REQUEST)
        state = scope.setdefault("state", {})
        state.update(request_id=request_id, trace_id=NO_TRACE_ID)
        bind_request(request_id, NO_TRACE_ID)
        started = self.monotonic()
        status = 500  # what the outermost error layer answers if nothing below sends a response

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
                MutableHeaders(scope=message)["X-Request-Id"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            fields: dict[str, object] = {
                "method": scope.get("method", ""),
                "path": scope.get("path", ""),  # never `query_string`
                "status": status,
                "duration_ms": round((self.monotonic() - started) * 1000, 1),
                "request_id": request_id,
            }
            tenant_id = state.get("tenant_id")
            if isinstance(tenant_id, str):
                fields["tenant_id"] = tenant_id
            _log.info("http.request", **fields)
            clear_request()


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp, max_bytes: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = Headers(scope=scope).getlist("content-length")
        refusal = None
        if declared:
            if len(set(declared)) != 1 or _ASCII_DIGITS.fullmatch(declared[0]) is None:
                refusal = "request.invalid"  # framing nobody can rely on
            elif int(declared[0]) > self.max_bytes:
                refusal = "request.too_large"
        if refusal is not None:
            # Imported here: the error module imports this one for NO_TRACE_ID.
            from aep.api.errors import problem_response

            await problem_response(Request(scope), refusal)(scope, receive, send)
            return

        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    # Raised into whatever is reading the body; the error handler answers 413.
                    raise HTTPException(status_code=413)
            return message

        await self.app(scope, limited_receive, send)
