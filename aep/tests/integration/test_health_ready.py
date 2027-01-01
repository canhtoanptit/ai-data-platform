"""`GET /v1/health/ready` against a real database (WP-0.3): the runtime pool is in the dependency report."""

import httpx
import pytest

from aep.api.main import create_app
from aep.common.settings import Settings

pytestmark = pytest.mark.integration


async def _ready(settings: Settings) -> httpx.Response:
    app = create_app(settings=settings)
    # The lifespan disposes the container's pools on the way out.
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            return await client.get("/v1/health/ready")


async def test_ready_checks_the_runtime_database(db: Settings) -> None:
    response = await _ready(db)
    assert response.status_code == 200
    # WP-3.1: readiness also needs the policy decision point to name a loaded bundle.
    assert response.json() == {
        "status": "ok",
        "dependencies": {"database": {"status": "ok"}, "policy": {"status": "ok"}},
    }


async def test_ready_is_503_without_the_database(db: Settings) -> None:
    unreachable = "postgresql+asyncpg://aep_app:not-the-password@127.0.0.1:1/aep_test"
    response = await _ready(db.model_copy(update={"db_runtime_url": unreachable}))
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "unavailable"
    assert body["dependencies"]["database"]["status"] == "unavailable"
    # A class name, never the message: that could carry the host, the user or the URL.
    assert "127.0.0.1" not in response.text and "not-the-password" not in response.text
