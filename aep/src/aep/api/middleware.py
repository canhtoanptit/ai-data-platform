"""Correlation: every request gets an id, echoed in `X-Request-Id` and bound to the log lines.

Trace handling arrives with WP-7.1; until then the trace id is 32 zeros.
"""

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from aep.common.ids import IdPrefix, new_id
from aep.observability.logging import bind_request, clear_request

NO_TRACE_ID = "0" * 32


class CorrelationMiddleware:
    """Pure ASGI rather than `BaseHTTPMiddleware`, which would hide exceptions from the error handlers."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = new_id(IdPrefix.REQUEST)
        scope.setdefault("state", {}).update(request_id=request_id, trace_id=NO_TRACE_ID)
        bind_request(request_id, NO_TRACE_ID)

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Request-Id"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            clear_request()
