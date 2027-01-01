"""A machine-readable `reason` reaches the caller for the codes that name one (02 §4.1) and for no other:
an authentication failure's reason is what must not be said."""

import httpx
import pytest
from fastapi import FastAPI

from aep.api.errors import install_error_handlers
from aep.common.errors import PlatformError

pytestmark = pytest.mark.unit


def app() -> FastAPI:
    application = FastAPI()
    install_error_handlers(application)

    @application.get("/{code}")
    async def raise_it(code: str) -> None:
        raise PlatformError(code, details={"reason": "stale", "secret": "x"})

    @application.get("/none/{code}")
    async def raise_without(code: str) -> None:
        raise PlatformError(code)

    @application.get("/number/{code}")
    async def raise_with_a_number(code: str) -> None:
        raise PlatformError(code, details={"reason": 7})

    return application


@pytest.mark.parametrize("code", ["conflict.state", "policy.denied", "request.invalid"])
async def test_these_codes_carry_their_reason(code: str) -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app()), base_url="http://t") as client:
        body = (await client.get(f"/{code}")).json()
        assert body["reason"] == "stale" and "secret" not in body
        assert "reason" not in (await client.get(f"/none/{code}")).json()
        assert "reason" not in (await client.get(f"/number/{code}")).json()


@pytest.mark.parametrize(
    "code", ["auth.invalid_token", "auth.subject_locked", "resource.not_found", "internal.error"]
)
async def test_no_other_code_does(code: str) -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app()), base_url="http://t") as client:
        assert "reason" not in (await client.get(f"/{code}")).json()
