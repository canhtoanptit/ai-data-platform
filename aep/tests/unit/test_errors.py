import ast
import re
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from structlog.testing import capture_logs

from aep.api.main import create_app
from aep.common.errors import ERROR_CATALOGUE, ErrorCategory, PlatformError
from aep.common.ids import is_id
from aep.common.settings import Settings

pytestmark = pytest.mark.unit

_AEP_DIR = Path(__file__).resolve().parents[2]
_REPO = _AEP_DIR.parent
_CONTRACTS = _REPO / "docs" / "platform" / "02-contracts.md"


def _section(text: str, heading: str) -> str:
    start = text.index(heading)
    end = text.index("\n### ", start + len(heading))
    return text[start:end]


def _documented_catalogue() -> dict[str, tuple[int | None, str, bool]]:
    """The codes of 02 §4.2 with their status, category and retry flag, `plan.*` expanded per §9.3."""
    text = _CONTRACTS.read_text(encoding="utf-8")
    rows = re.findall(
        r"^\| `([a-z_.*]+)` \| (\d{3}|—) \| (\w+) \| (yes|no) \|", _section(text, "### 4.2 Error"), re.M
    )
    plan_codes = set(re.findall(r"`(plan\.[a-z_]+)`", _section(text, "### 9.3 Plan validation")))
    documented: dict[str, tuple[int | None, str, bool]] = {}
    for code, status, category, retryable in rows:
        entry = (None if status == "—" else int(status), category, retryable == "yes")
        if code == "plan.*":
            documented.update({plan_code: entry for plan_code in plan_codes})
        else:
            documented[code] = entry
    return documented


def test_catalogue_is_complete() -> None:
    documented = _documented_catalogue()
    assert len(documented) > 50  # the parser found the table
    assert set(ERROR_CATALOGUE) == set(documented)
    for code, (status, category, retryable) in documented.items():
        spec = ERROR_CATALOGUE[code]
        assert spec.category == ErrorCategory(category), code
        assert spec.retryable == retryable, code
        if status is not None:  # `plan.*` has no HTTP status in the document
            assert spec.http_status == status, code
        assert spec.code == code
        assert spec.title and spec.message


def test_unknown_code_raises() -> None:
    with pytest.raises(KeyError):
        PlatformError("no.such_code")


def _codes_raised_in(source: str) -> list[str]:
    codes: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
        first = node.args[0]
        if name in {"PlatformError", "ToolError"} and isinstance(first, ast.Constant):
            if isinstance(first.value, str):
                codes.append(first.value)
    return codes


def test_scanner_finds_literal_codes() -> None:
    source = "\n".join(
        [
            "raise PlatformError('policy.denied')",
            "raise errors.ToolError('tool.timeout', 'x')",
            "PlatformError(code)",
        ]
    )
    assert _codes_raised_in(source) == ["policy.denied", "tool.timeout"]


def test_every_raised_code_is_catalogued() -> None:
    roots = [root for root in (_AEP_DIR / "src", _REPO / "domain_packs") if root.is_dir()]
    assert roots, "aep/src must exist"
    unknown: list[str] = []
    for root in roots:
        for path in root.rglob("*.py"):
            for code in _codes_raised_in(path.read_text(encoding="utf-8")):
                if code not in ERROR_CATALOGUE:
                    unknown.append(f"{path.relative_to(_REPO)}: {code}")
    assert not unknown


def test_error_info_carries_the_catalogue_entry() -> None:
    info = PlatformError("tool.timeout", details={"tool_id": "weather.current"}).to_error_info()
    assert (info.code, info.category, info.retryable) == ("tool.timeout", ErrorCategory.TIMEOUT, True)
    assert info.details == {"tool_id": "weather.current"}
    assert PlatformError("policy.denied", "custom text").message == "custom text"
    cause = ValueError("x")
    assert PlatformError("internal.error", cause=cause).__cause__ is cause


_SECRET = "-".join(["secret", "token", "abc123"])  # not a literal, so the logged source line cannot hold it


class _Body(BaseModel):
    text: str


def _app() -> FastAPI:
    app = create_app(settings=Settings(env="test"))

    @app.get("/denied")
    async def denied() -> None:
        raise PlatformError("policy.denied", details={"capability": "weather.current.read"})

    @app.post("/echo")
    async def echo(body: _Body) -> None: ...

    @app.get("/teapot")
    async def teapot() -> None:
        raise HTTPException(status_code=418, detail="SENTINEL-DETAIL")

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError(f"{_SECRET} and a stack")

    return app


def _client(app: FastAPI) -> httpx.AsyncClient:
    # raise_app_exceptions=False: a real server answers 500 instead of re-raising into the caller.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


async def test_problem_details_shape() -> None:
    async with _client(_app()) as client:
        response = await client.get("/denied")
        invalid = await client.post("/echo", json={"text": 5, "extra": "SENTINEL-VALUE"})
        missing = await client.post("/echo", json={})
    assert response.status_code == 403
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert set(body) == {"type", "title", "status", "code", "detail", "request_id", "trace_id"}
    assert body["type"] == "https://aep.example/errors/policy.denied"
    assert (body["title"], body["status"], body["code"]) == ("Action not permitted", 403, "policy.denied")
    assert is_id(body["request_id"], "req")
    assert response.headers["x-request-id"] == body["request_id"]
    assert body["trace_id"] == "0" * 32
    assert "weather.current.read" not in response.text  # details stay server-side

    assert invalid.status_code == 422
    problem = invalid.json()
    assert problem["code"] == "request.invalid"
    assert {"path": "text", "message": "Input should be a valid string"} in problem["errors"]
    assert "SENTINEL-VALUE" not in invalid.text  # the message never repeats what the caller sent
    assert missing.json()["errors"][0]["path"] == "text"
    assert invalid.headers["x-request-id"] != missing.headers["x-request-id"]


async def test_unexpected_exception_hides_message() -> None:
    app = _app()  # built first: create_app configures logging, which would replace the capture
    with capture_logs() as logs:
        async with _client(app) as client:
            response = await client.get("/boom")
    assert response.status_code == 500
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert set(body) == {"type", "title", "status", "code", "detail", "request_id", "trace_id"}
    assert body["code"] == "internal.error"
    assert _SECRET not in response.text
    assert "RuntimeError" not in response.text
    assert response.headers["x-request-id"] == body["request_id"]
    (entry,) = [e for e in logs if e["event"] == "unhandled_exception"]
    assert entry["exception_class"] == "RuntimeError"
    assert entry["request_id"] == body["request_id"]
    assert "boom" in entry["stack"]  # the stack is logged ...
    assert _SECRET not in str(entry)  # ... without the exception's own text


async def test_unknown_route_is_problem_json() -> None:
    async with _client(_app()) as client:
        response = await client.get("/no/such/path")
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["code"] == "resource.not_found"
    assert body["type"] == "https://aep.example/errors/resource.not_found"
    assert is_id(body["request_id"], "req")
    assert response.headers["x-request-id"] == body["request_id"]


async def test_wrong_method_is_problem_json() -> None:
    async with _client(_app()) as client:
        response = await client.post("/denied")
    assert response.status_code == 405
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "request.method_not_allowed"
    assert "GET" in response.headers["allow"]


async def test_other_http_exception_is_internal_error() -> None:
    app = _app()
    with capture_logs() as logs:
        async with _client(app) as client:
            response = await client.get("/teapot")
    assert response.status_code == 500
    assert response.json()["code"] == "internal.error"
    assert "SENTINEL-DETAIL" not in response.text
    assert [e["status"] for e in logs if e["event"] == "unexpected_http_exception"] == [418]
