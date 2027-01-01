"""The outermost layers of 05 §2.1 and what is served at the edge of the API (no I/O).

- uvicorn's own access log is off on every line that starts the service: it prints the URL with its query
  string, and a query string can carry a token sent there by mistake;
- the correlation layer writes one access line instead, with the path only;
- the body limit holds on the bytes received, whatever `Content-Length` says, and `Content-Length` must be
  ASCII digits — proven on a test application with test-only routes, not on the product;
- the API documentation and the schema are served only in dev and test.
"""

import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from pydantic import BaseModel
from starlette.types import Message, Receive, Scope, Send

from aep.api.errors import install_error_handlers
from aep.api.main import create_app
from aep.api.middleware import MAX_BODY_BYTES, BodyLimitMiddleware, CorrelationMiddleware
from aep.common.settings import Settings
from aep.observability.logging import configure_logging

pytestmark = pytest.mark.unit

_AEP_DIR = Path(__file__).resolve().parents[2]
_REPO = _AEP_DIR.parent

# --- uvicorn's access log -----------------------------------------------------------------------------------

_START_FILES = [
    _REPO / "Makefile",
    _AEP_DIR / "Dockerfile",
    _AEP_DIR / "README.md",
    *sorted((_REPO / "deploy" / "compose").glob("*.yml")),
    *sorted((_REPO / "docs").rglob("*.md")),
    *sorted((_REPO / ".github").rglob("*.yml")),
]
_STARTS_THE_API = re.compile(r"uvicorn\W+aep\.api\.main:app")


def test_every_start_line_turns_off_the_access_log() -> None:
    """Every line that starts the API — the image, Compose, `make aep-dev`, and the documents that show
    them — passes `--no-access-log`; every `uvicorn.run` in the package passes `access_log=False`."""
    found: list[str] = []
    missing: list[str] = []
    for path in _START_FILES:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if _STARTS_THE_API.search(line):
                where = f"{path.relative_to(_REPO)}:{number}"
                found.append(where)
                if "--no-access-log" not in line:
                    missing.append(where)
    assert missing == []
    # The test found the lines it is about: the image, Compose and the make target at least.
    assert {where.split(":")[0] for where in found} >= {
        "aep/Dockerfile",
        "deploy/compose/aep.yml",
        "Makefile",
    }

    runs = []
    for path in sorted((_AEP_DIR / "src").rglob("*.py")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if "uvicorn.run(" in line:
                runs.append(f"{path.name}:{number}")
                assert "access_log=False" in line, f"{path.name}:{number}"
    assert runs  # the mock model gateway starts uvicorn itself


# --- the access line ----------------------------------------------------------------------------------------


async def _ok(scope: Scope, receive: Receive, send: Send) -> None:
    await send({"type": "http.response.start", "status": 204, "headers": []})
    await send({"type": "http.response.body", "body": b""})


async def test_access_line_has_the_path_only_and_the_duration(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    ticks = iter([10.0, 10.25])
    app = CorrelationMiddleware(_ok, monotonic=lambda: next(ticks))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        response = await client.get("/v1/things/7", params={"access_token": "SENTINEL", "x": "SENTINEL"})
    out = capsys.readouterr().out
    assert "SENTINEL" not in out
    [line] = [json.loads(raw) for raw in out.splitlines()]
    assert line == {
        "event": "http.request",
        "method": "GET",
        "path": "/v1/things/7",
        "status": 204,
        "duration_ms": 250.0,  # from the monotonic counter, not the wall clock
        "request_id": response.headers["x-request-id"],
        "trace_id": "0" * 32,
        "level": "info",
        "timestamp": line["timestamp"],
    }


# --- the body limit, on a test application ------------------------------------------------------------------


class _Body(BaseModel):
    text: str


def _test_app() -> FastAPI:
    """Only the outer layers and the error handlers of the product, around routes that exist only here."""
    app = FastAPI()
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(CorrelationMiddleware)
    install_error_handlers(app)

    @app.post("/test/raw")
    async def raw(request: Request) -> dict[str, int]:
        return {"bytes": len(await request.body())}

    @app.post("/test/stream")
    async def stream(request: Request) -> dict[str, int]:
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
        return {"bytes": total}

    @app.post("/test/model")
    async def model(body: _Body) -> dict[str, int]:
        return {"chars": len(body.text)}

    return app


async def _send_raw(
    app: FastAPI, path: str, chunks: list[bytes], headers: list[tuple[bytes, bytes]]
) -> tuple[int, dict[str, Any]]:
    """Drive the ASGI application by hand: any `Content-Length`, any body, sent in the chunks given."""
    pending: list[Message] = [
        {"type": "http.request", "body": chunk, "more_body": n < len(chunks) - 1}
        for n, chunk in enumerate(chunks)
    ] or [{"type": "http.request", "body": b"", "more_body": False}]
    sent: list[Message] = []

    async def receive() -> Message:
        return pending.pop(0) if pending else {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)

    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"t"), (b"content-type", b"application/json"), *headers],
        "client": ("127.0.0.1", 1),
        "server": ("t", 80),
    }
    await app(scope, receive, send)
    status = next(int(m["status"]) for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return status, json.loads(body)


_KIB = b"x" * 1024


async def test_chunked_body_over_the_limit_is_413() -> None:
    app = _test_app()
    over = [_KIB] * (MAX_BODY_BYTES // 1024) + [b"x"]  # one byte over, in 65 chunks
    under = [_KIB] * (MAX_BODY_BYTES // 1024)
    for path in ("/test/raw", "/test/stream"):
        # No Content-Length at all: chunked transfer coding.
        assert await _send_raw(app, path, under, []) == (200, {"bytes": MAX_BODY_BYTES})
        status, body = await _send_raw(app, path, over, [])
        assert (status, body["code"]) == (413, "request.too_large"), path
        # A Content-Length that lies: it says ten bytes and the body keeps coming.
        status, body = await _send_raw(app, path, over, [(b"content-length", b"10")])
        assert (status, body["code"]) == (413, "request.too_large"), path
    # A route that parses its body is behind the same cap.
    big = [b'{"text": "', *([_KIB] * 64), b'"}']
    status, body = await _send_raw(app, "/test/model", big, [])
    assert (status, body["code"]) == (413, "request.too_large")
    # Through an HTTP client, a streamed body (no length) over the limit.
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:

        async def chunks() -> Any:
            for chunk in over:
                yield chunk

        response = await client.post("/test/raw", content=chunks())
    assert (response.status_code, response.json()["code"]) == (413, "request.too_large")


async def test_content_length_must_be_ascii_digits() -> None:
    app = _test_app()

    def refused(status: int, body: dict[str, Any]) -> bool:
        # `request.invalid` is 422 in the catalogue (02 §4.2), whatever made the request invalid.
        return status == 422 and body["code"] == "request.invalid"

    for value in [
        b"abc",
        b"12a",
        b"-1",
        b"+2",
        b" 2",
        b"2 ",
        b"0x2",
        b"1e1",
        b"",
        b"\xb2",  # "²" once decoded: `str.isdigit()` says yes, `int()` says no
        b"1\xb9",
        "\uff11\uff12".encode(),  # fullwidth digits
        "\u0662".encode(),  # an Arabic-Indic digit
    ]:
        status, body = await _send_raw(app, "/test/raw", [b"{}"], [(b"content-length", value)])
        assert refused(status, body), value
    # Two different lengths: framing nobody can rely on.
    status, body = await _send_raw(
        app, "/test/raw", [b"{}"], [(b"content-length", b"2"), (b"content-length", b"3")]
    )
    assert refused(status, body)
    # The same length twice is one length (RFC 9110 §8.6).
    pair = [(b"content-length", b"2"), (b"content-length", b"2")]
    assert await _send_raw(app, "/test/raw", [b"{}"], pair) == (200, {"bytes": 2})
    assert await _send_raw(app, "/test/raw", [b"{}"], [(b"content-length", b"2")]) == (200, {"bytes": 2})
    # Digits, but more than the limit: refused before a byte is read, however long the number.
    for value in (str(MAX_BODY_BYTES + 1).encode(), b"9" * 40):
        status, body = await _send_raw(app, "/test/raw", [b"{}"], [(b"content-length", value)])
        assert (status, body["code"]) == (413, "request.too_large")


# --- the API documentation ----------------------------------------------------------------------------------


def _deployed(env: str) -> Settings:
    """A configuration that passes `validate_for_env()` outside dev and test (see test_settings `_prod`)."""
    return Settings(
        env=env,  # type: ignore[arg-type]
        db_runtime_url="postgresql+asyncpg://app:s3cret-a@db.internal:5432/aep",
        db_control_url="postgresql+asyncpg://control:s3cret-b@db.internal:5432/aep",
        db_ops_url="postgresql+asyncpg://ops:s3cret-c@db.internal:5432/aep",
        db_migrations_url="postgresql+psycopg://migrator:s3cret-d@db.internal:5432/aep",
        model_gateway_key="sk-live-1",
        model_key_secret="a-real-secret",
        packs_autoload="",
        operator_tenant="operations",
        cell_region="eu",
        auth_allowed_clients="aep-portal,aep-console",
    )


_DOCUMENTATION = ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect")


async def test_api_documentation_is_off_outside_dev(settings: Settings) -> None:
    for env in ("staging", "prod"):
        app = create_app(settings=_deployed(env))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
            for path in _DOCUMENTATION:
                response = await client.get(path)
                assert response.status_code == 404, (env, path)
                assert response.headers["content-type"] == "application/problem+json"
                assert response.json()["code"] == "resource.not_found"
        # The schema itself is still produced in process, for `make console-types` (M11 WP-11.3).
        assert "/v1/me" in app.openapi()["paths"]
        await app.state.container.aclose()

    for env in ("dev", "test"):
        app = create_app(settings=settings.model_copy(update={"env": env}))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
            for path in ("/docs", "/redoc", "/openapi.json"):
                assert (await client.get(path)).status_code == 200, (env, path)
        await app.state.container.aclose()
