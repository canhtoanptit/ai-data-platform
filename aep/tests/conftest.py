"""Fixtures every test directory sees. Add shared fixtures here, or in a module under `tests/support/`
that this file imports."""

import functools
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from contextlib import AbstractAsyncContextManager
from typing import Any

# AEP_ENV has no default (02 §19), and `aep.api.main` builds the application when it is imported: the suite
# says what it is before anything of the platform is loaded, whatever the developer's shell has set.
os.environ["AEP_ENV"] = "test"

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.api.main import create_app
from aep.auth.jwks import StaticJwksProvider
from aep.common.settings import Settings
from aep.devtools.seed import SeedReport
from aep.runtime.container import Container, build_container
from aep.storage import session
from aep.storage.engine import Engines
from tests.support import db as test_db
from tests.support.determinism import FixedClock
from tests.support.pytools import temp_pack  # noqa: F401 - a fixture, found by name
from tests.support.registry import EnablePack, make_enable_pack
from tests.support.stack import DOMAIN_PACKS, FIXTURES, Stack, build_stack
from tests.support.tokens import TokenFactory, bearer
from tests.support.valkey import flush_test_valkey, valkey_test_url

TenantSession = Callable[[str], AbstractAsyncContextManager[AsyncConnection]]
TokenHeaders = Callable[..., dict[str, str]]
AuditWritten = Callable[[], Awaitable[None]]


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[Settings]:
    """`Settings` for `AEP_ENV=test`, whatever the developer's shell has set."""
    for name in [n for n in os.environ if n.startswith("AEP_") or n.startswith("OTEL_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("AEP_ENV", "test")
    yield Settings()


# --- the test database (WP-0.3, tests/support/db.py) --------------------------------------------------------


@pytest.fixture(scope="session")
def db() -> Settings:
    """`aep_test` migrated from empty and seeded, once per session: the settings that reach it."""
    return test_db.prepare_database()


@pytest.fixture
def clean_db(db: Settings) -> Settings:
    """`aep_test` emptied of everything but the seed rows, before the test."""
    test_db.clean()
    return db


@pytest.fixture
async def engines(clean_db: Settings) -> AsyncIterator[Engines]:
    """The platform's pools on `aep_test`, for one test."""
    engines = Engines(clean_db)
    yield engines
    await engines.dispose()


@pytest.fixture
def tenant_session(engines: Engines) -> TenantSession:
    """`async with tenant_session("acme") as conn:` — a request-path transaction on `aep_test`."""
    return functools.partial(session.tenant_session, engines)


@pytest.fixture
def reseed(db: Settings) -> Callable[[], Awaitable[SeedReport]]:
    """`await reseed()` after a test changed a seed row."""
    return functools.partial(test_db.reseed, db)


# --- authentication and the HTTP client (WP-1.1) ------------------------------------------------------------


@pytest.fixture
def clock() -> FixedClock:
    """The one clock of a test: the container's, and the token factory's — a token is minted at its now."""
    return FixedClock()


@pytest.fixture
def tokens(clock: FixedClock) -> TokenFactory:
    return TokenFactory(clock)


@pytest.fixture
async def container(clean_db: Settings, clock: FixedClock) -> AsyncIterator[Container]:
    """The composition root on `aep_test`, verifying tokens against `TokenFactory.jwks()`."""
    # Valkey database 15, emptied: the platform's own database holds buckets under the same key names.
    await flush_test_valkey(clean_db.valkey_url)
    settings = clean_db.model_copy(update={"valkey_url": valkey_test_url(clean_db.valkey_url)})
    built = build_container(settings, clock=clock, keys=StaticJwksProvider(TokenFactory.jwks()))
    yield built
    await built.aclose()  # the application's lifespan has usually done it; closing twice is harmless


@pytest.fixture
async def app(container: Container) -> AsyncIterator[FastAPI]:
    """The application around the test container, inside its lifespan — an ASGI transport sends no lifespan
    events, and from WP-3.3 on the lifespan holds the task group every inline run starts in."""
    application = create_app(container)
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """`httpx.AsyncClient` on the ASGI app, no network: `client.get("/v1/me", headers=token_headers())`."""
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        yield http


@pytest.fixture
def audit_written(container: Container) -> AuditWritten:
    """`await audit_written()`: the `auth.denied` events queued so far are in the database. They are written
    after the response by the lifespan's writer (`aep.auth.denials`); a repeat still inside its folding window
    is not queued yet — move `clock` past the window and call `container.denials.flush_due()` for those."""
    return container.denials.drain


@pytest.fixture
def token_headers(tokens: TokenFactory) -> TokenHeaders:
    """`token_headers(user, org=None, **overrides)`: the `Authorization` header of a freshly minted token."""

    def headers(
        user: str = "alice", org: str | Sequence[str] | None = None, **overrides: Any
    ) -> dict[str, str]:
        return bearer(tokens.mint(user, org, **overrides))

    return headers


# --- the registry (WP-1.3, tests/support/registry.py) -------------------------------------------------------


@pytest.fixture
def enable_pack(container: Container) -> EnablePack:
    """`await enable_pack("acme", "valid_minimal")`: the installer, below the interface's two-person rule."""
    return make_enable_pack(container.registry)


# --- the platform with a pack enabled and its tools behind a spy (WP-3.3, tests/support/stack.py) -----------


@pytest.fixture
async def stack(
    clean_db: Settings, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Stack]:
    """The composition root with `testing_pack` installed and enabled for `acme`, inside the application's
    lifespan."""
    async for built in build_stack(clean_db, clock, monkeypatch, packs_dir=FIXTURES, pack_id="testing_pack"):
        yield built


@pytest.fixture
async def sample_stack(
    clean_db: Settings, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Stack]:
    """The same with `sample_pack` (weather), whose intent, entity type, tool and template a text request
    goes through."""
    async for built in build_stack(
        clean_db, clock, monkeypatch, packs_dir=DOMAIN_PACKS, pack_id="sample_pack"
    ):
        yield built
