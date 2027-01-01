"""S21: the decision point unreachable — every answer that needs a decision is `503 policy.unavailable`, never
a guess (02 §12.5, fail closed). "Unreachable" is an address where nothing listens: the OPA container is not
touched.
"""

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from aep.api.main import create_app
from aep.auth.jwks import StaticJwksProvider
from aep.common.settings import Settings
from aep.policies.opa import OpaPolicyDecisionPoint
from aep.runtime.container import Container, build_container
from tests.conftest import TokenHeaders
from tests.support.determinism import FixedClock
from tests.support.registry import EnablePack, install_packs
from tests.support.tokens import TokenFactory
from tests.support.valkey import flush_test_valkey, valkey_test_url

pytestmark = pytest.mark.security

NOWHERE = "http://127.0.0.1:1"


@pytest.fixture
async def unreachable(clean_db: Settings, clock: FixedClock) -> AsyncIterator[Container]:
    """The composition root of the test suite, with `AEP_OPA_URL` where nothing listens."""
    await flush_test_valkey(clean_db.valkey_url)
    settings = clean_db.model_copy(
        update={"valkey_url": valkey_test_url(clean_db.valkey_url), "opa_url": NOWHERE}
    )
    built = build_container(settings, clock=clock, keys=StaticJwksProvider(TokenFactory.jwks()))
    yield built
    await built.aclose()


async def ask(container: Container, path: str, headers: dict[str, str] | None = None) -> httpx.Response:
    (response,) = await asks(container, [path], headers)
    return response


async def asks(
    container: Container, paths: list[str], headers: dict[str, str] | None = None
) -> list[httpx.Response]:
    """GETs inside one lifespan of the application (which closes the container's client when it ends)."""
    app = create_app(container)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            return [await client.get(path, headers=headers or {}) for path in paths]


async def test_capabilities_are_503_without_the_decision_point(
    unreachable: Container, token_headers: TokenHeaders
) -> None:
    response = await ask(unreachable, "/v1/capabilities", token_headers("alice"))
    assert (response.status_code, response.json()["code"]) == (503, "policy.unavailable")
    assert "127.0.0.1" not in response.text


async def test_ready_is_503_naming_policy(unreachable: Container) -> None:
    response = await ask(unreachable, "/v1/health/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "unavailable"
    assert body["dependencies"]["policy"]["status"] == "unavailable"
    assert body["dependencies"]["database"]["status"] == "ok"
    assert "127.0.0.1" not in response.text


async def test_discovery_fails_closed_even_with_a_revision_in_hand(
    container: Container, token_headers: TokenHeaders, enable_pack: EnablePack, tmp_path: Path
) -> None:
    """The process read a revision a moment ago, then the engine went away: discovery does not fall back to a
    list built without it (and does not answer an empty list, which would read as "nothing for you")."""
    await install_packs(container.registry, tmp_path, "valid_minimal")
    await enable_pack("acme", "valid_minimal")
    await container.policy_revision.refresh()
    container.policy._pdp = OpaPolicyDecisionPoint(NOWHERE, container.http, timeout_ms=200)  # type: ignore[attr-defined]
    listed, by_id = await asks(
        container, ["/v1/capabilities", "/v1/capabilities/weather.current.read"], token_headers("alice")
    )
    assert (listed.status_code, listed.json()["code"]) == (503, "policy.unavailable")
    assert (by_id.status_code, by_id.json()["code"]) == (503, "policy.unavailable")
