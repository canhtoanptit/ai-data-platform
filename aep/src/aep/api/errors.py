"""RFC 9457 problem bodies for every failure (02 §4.1)."""

import traceback
from collections.abc import Mapping
from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from aep.api.middleware import NO_TRACE_ID
from aep.common.errors import ERROR_CATALOGUE, PlatformError
from aep.common.types import JsonValue
from aep.observability import counters

PROBLEM_MEDIA_TYPE = "application/problem+json"
_TYPE_BASE = "https://aep.example/errors/"
_LOCATION_SOURCES = {"body", "query", "path", "header", "cookie"}

_log = structlog.get_logger()


def _ids(request: Request) -> tuple[str, str]:
    state = request.scope.get("state", {})
    return state.get("request_id", ""), state.get("trace_id", NO_TRACE_ID)


def problem_response(
    request: Request,
    code: str,
    detail: str | None = None,
    *,
    errors: list[dict[str, str]] | None = None,
    reason: str | None = None,
    headers: Mapping[str, str] | None = None,
    public: Mapping[str, JsonValue] | None = None,
) -> JSONResponse:
    spec = ERROR_CATALOGUE[code]
    request_id, trace_id = _ids(request)
    body: dict[str, Any] = {
        "type": f"{_TYPE_BASE}{code}",
        "title": spec.title,
        "status": spec.http_status,
        "code": code,
        "detail": detail if detail is not None else spec.message,
        "request_id": request_id,
        "trace_id": trace_id,
    }
    if errors is not None:
        body["errors"] = errors
    if reason is not None:
        body["reason"] = reason
    for key, value in (public or {}).items():
        body[key] = value
    # Set here as well: an error answered by the outermost server-error layer never passes the middleware.
    return JSONResponse(
        body,
        status_code=spec.http_status,
        media_type=PROBLEM_MEDIA_TYPE,
        headers={**(headers or {}), "X-Request-Id": request_id},
    )


# How long a caller should wait before trying again, for the codes that say "not now" (RFC 9110 §10.2.3).
RETRY_AFTER_SECONDS: dict[str, int] = {"auth.unavailable": 5}
# What `auth.unavailable` may name as the dependency that could not be reached (02 §17.3).
AUTH_DEPENDENCIES = frozenset({"keys", "clients", "tenant", "locks"})


def _auth_unavailable(exc: PlatformError) -> None:
    """A platform fault, not a denial of the caller: counted and logged by dependency, never audited."""
    dependency = exc.details.get("dependency")
    name = dependency if isinstance(dependency, str) and dependency in AUTH_DEPENDENCIES else "unknown"
    counters.inc("aep_auth_unavailable_total", dependency=name)
    _log.error("auth.unavailable", dependency=name)


# The codes whose `details.reason` is a machine-readable cause a caller can act on — `stale`, `last_admin`,
# `needs_second_person`, `separation_of_duties` (02 §4.1). Every other code keeps its reasons server-side:
# for an authentication failure the reason is exactly what must not reach the caller (04 §3.1).
_REASON_CODES = frozenset({"conflict.state", "policy.denied", "request.invalid"})


def _client_reason(exc: PlatformError) -> str | None:
    reason = exc.details.get("reason")
    return reason if exc.code in _REASON_CODES and isinstance(reason, str) else None


def _public_details(exc: PlatformError) -> dict[str, JsonValue]:
    """The parts of `details` a caller is told besides `reason`, and no others (02 §4.1): `cause` (a code,
    on `superseded`), `problems` (on a refused binding change: at most twenty `{rule, reason, entry}`) and
    `fields` (the field paths of an invalid settings result). Each is about the caller's own request, and only
    on the codes that carry a reason; everything else in `details` stays on the server."""
    if exc.code not in _REASON_CODES:
        return {}
    public: dict[str, JsonValue] = {}
    cause = exc.details.get("cause")
    if isinstance(cause, str):
        public["cause"] = cause
    problems = exc.details.get("problems")
    if isinstance(problems, list):
        public["problems"] = [
            {key: item[key] for key in ("rule", "reason", "entry") if key in item}
            for item in problems[:20]
            if isinstance(item, dict)
        ]
    fields = exc.details.get("fields")
    if isinstance(fields, list):
        public["fields"] = [f for f in fields if isinstance(f, str)]
    return public


async def _platform_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, PlatformError)
    # A 401 carries its WWW-Authenticate challenge (RFC 6750 §3, RFC 9470 §3): `aep.api.deps.AuthChallenge`.
    headers: dict[str, str] = dict(getattr(exc, "response_headers", None) or {})
    if exc.code in RETRY_AFTER_SECONDS:
        headers["Retry-After"] = str(RETRY_AFTER_SECONDS[exc.code])
    if exc.code == "auth.unavailable":
        _auth_unavailable(exc)
    response = problem_response(
        request,
        exc.code,
        exc.message,
        reason=_client_reason(exc),
        headers=headers,
        public=_public_details(exc),
    )
    if exc.details:
        # `details` is structured and redacted by the raiser (02 §3.8); it is not part of the problem body
        # in 02 §4.1, so it stays server-side.
        _log.info("platform_error", code=exc.code, details=_loggable(exc.details))
    return response


def _loggable(details: dict[str, JsonValue]) -> list[str]:
    return sorted(details)  # keys only: values may carry identifiers a log line has no need of


async def _validation_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    errors: list[dict[str, str]] = []
    for item in exc.errors():
        loc = [str(part) for part in item["loc"]]
        if loc and loc[0] in _LOCATION_SOURCES:
            loc = loc[1:]
        # The message names the rule that failed, never the value that was sent.
        errors.append({"path": ".".join(loc), "message": str(item["msg"])})
    return problem_response(request, "request.invalid", errors=errors)


async def _http_exception(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    if exc.status_code == 404:
        return problem_response(request, "resource.not_found")
    if exc.status_code == 413:  # the body limit of aep.api.middleware, raised while the body is read
        return problem_response(request, "request.too_large")
    if exc.status_code == 405:
        allow = (exc.headers or {}).get("Allow")  # the framework lists the methods the path does take
        return problem_response(
            request, "request.method_not_allowed", headers={"Allow": allow} if allow else None
        )
    # Our own code raises PlatformError (plan rule 14), so any other status came from somewhere unplanned.
    _log.error("unexpected_http_exception", status=exc.status_code, request_id=_ids(request)[0])
    return problem_response(request, "internal.error")


async def _unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    request_id, trace_id = _ids(request)
    # The class and the stack go to the log; the caller gets neither. The stack is the frames only: the
    # exception's own text may hold content or a secret (plan rule 15), and a frame's source line does not.
    _log.error(
        "unhandled_exception",
        exception_class=type(exc).__name__,
        stack="".join(traceback.format_tb(exc.__traceback__)),
        request_id=request_id,
        trace_id=trace_id,
    )
    return problem_response(request, "internal.error")


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(PlatformError, _platform_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(StarletteHTTPException, _http_exception)
    app.add_exception_handler(Exception, _unexpected_error)
