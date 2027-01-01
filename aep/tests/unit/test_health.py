import asyncio

import httpx
import pytest

from aep.api.main import app, create_app
from aep.api.routers import health
from aep.common.settings import Settings
from aep.storage.engine import Engines

pytestmark = pytest.mark.unit


def _client(application: object = app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="http://test")  # type: ignore[arg-type]


async def test_live() -> None:
    async with _client() as client:
        response = await client.get("/v1/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["x-request-id"].startswith("req_")


async def _ok() -> None:
    return None


async def _refused() -> None:
    raise ConnectionRefusedError("connect to postgresql://aep_app:secret@db:5432/aep refused")


async def _hangs() -> None:
    await asyncio.sleep(10)


async def test_ready_when_every_dependency_answers(settings: Settings) -> None:
    application = create_app(settings=settings)
    application.state.readiness_checks = {"database": _ok}
    async with _client(application) as client:
        response = await client.get("/v1/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "dependencies": {"database": {"status": "ok"}}}


async def test_ready_is_503_naming_the_dependency_and_its_error_class_only(settings: Settings) -> None:
    application = create_app(settings=settings)
    application.state.readiness_checks = {"database": _refused}
    async with _client(application) as client:
        response = await client.get("/v1/health/ready")
    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "dependencies": {"database": {"status": "unavailable", "error": "ConnectionRefusedError"}},
    }
    assert "secret" not in response.text


async def test_a_check_that_hangs_is_not_ready(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(health, "CHECK_TIMEOUT_S", 0.01)
    application = create_app(settings=settings)
    application.state.readiness_checks = {"database": _hangs}
    async with _client(application) as client:
        response = await client.get("/v1/health/ready")
    assert response.status_code == 503
    assert response.json()["dependencies"]["database"]["error"] == "TimeoutError"


def test_the_default_check_is_the_runtime_database(settings: Settings) -> None:
    # Built once, on the container's pools — the ones requests use; making the pools opens no connection.
    application = create_app(settings=settings)
    checks = health._checks(application)
    # WP-3.1: and the policy decision point, which must name the bundle it has loaded.
    assert list(checks) == ["database", "policy"]
    assert health._checks(application) is checks
    engines = application.state.container.engines
    assert isinstance(engines, Engines)
    assert engines.runtime.url.username == "aep_app"
