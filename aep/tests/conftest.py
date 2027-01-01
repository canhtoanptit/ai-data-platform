"""Fixtures every test directory sees. Add shared fixtures here, or in a module under `tests/support/`
that this file imports."""

import functools
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import AbstractAsyncContextManager

# AEP_ENV has no default (02 §19), and `aep.api.main` builds the application when it is imported: the suite
# says what it is before anything of the platform is loaded, whatever the developer's shell has set.
os.environ["AEP_ENV"] = "test"

import pytest
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.settings import Settings
from aep.devtools.seed import SeedReport
from aep.storage import session
from aep.storage.engine import Engines
from tests.support import db as test_db

TenantSession = Callable[[str], AbstractAsyncContextManager[AsyncConnection]]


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
