"""The platform as built, on `aep_test`, with a pack enabled for `acme` and its tools behind a spy (WP-3.3).

`stack` is the composition root with `testing_pack` installed through the real installer: the tool gateway,
the invoker, the router with the entity resolver that searches through the invoker, the direct path and the
renderer, OPA deciding, Valkey database 15. What a test replaces is what a test must control: the adapters
(wrapped in a `ToolSpy`, so "the tool was never entered" is an assertion), the `Sleeper` (a retry takes no
time and its delays can be read) and the jitter (fixed). The model gateway is the fake one the settings of the
test database name: nothing here can reach a real model.

`sample_stack` is the same with the sample pack, whose weather tool and template the acceptance scenarios use.
A test that uses either gets an application in its lifespan, so inline runs have their task group.
"""

import random
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from aep.api.main import create_app
from aep.auth.jwks import StaticJwksProvider
from aep.common.settings import Settings
from aep.common.types import JsonValue
from aep.registry.views import ToolView
from aep.runtime.container import Container, build_container
from aep.sdk.tools import ToolContext
from aep.tools.adapters.base import ToolAdapter
from aep.tools.adapters.http import HttpToolAdapter
from aep.tools.adapters.python import PythonToolAdapter
from tests.support.determinism import FixedClock
from tests.support.registry import make_enable_pack
from tests.support.spies import ToolSpy
from tests.support.tokens import TokenFactory, bearer
from tests.support.valkey import flush_test_valkey, valkey_test_url

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
DOMAIN_PACKS = Path(__file__).resolve().parents[3] / "domain_packs"
JITTER = 0.75  # the fixed draw of every retry's jitter: a delay is then the formula's, exactly


class RecordingSleeper:
    """A wait that takes no time and remembers how long it was asked to be (milliseconds)."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def sleep(self, milliseconds: float) -> None:
        self.delays.append(milliseconds)


class FixedRandom(random.Random):
    """A random source whose every draw is `JITTER`."""

    def random(self) -> float:
        return JITTER


class Dispatch:
    """One adapter per implementation type, for a spy to wrap."""

    def __init__(self, adapters: Mapping[str, ToolAdapter]) -> None:
        self.adapters = dict(adapters)

    async def run(
        self, tool: ToolView, arguments: Mapping[str, JsonValue], tool_ctx: ToolContext
    ) -> dict[str, JsonValue]:
        return await self.adapters[tool.implementation_type].run(tool, arguments, tool_ctx)


@dataclass
class Stack:
    container: Container
    app: FastAPI
    client: httpx.AsyncClient
    tokens: TokenFactory
    spy: ToolSpy
    sleeper: RecordingSleeper
    clock: FixedClock
    extra: dict[str, Any] = field(default_factory=dict)

    def headers(self, user: str = "alice", org: str | None = None, **overrides: Any) -> dict[str, str]:
        return bearer(self.tokens.mint(user, org, **overrides))

    async def ask(
        self, text: str, user: str = "alice", *, options: Mapping[str, bool] | None = None, **body: Any
    ) -> httpx.Response:
        payload: dict[str, Any] = {"input": {"text": text}, **body}
        if options:
            payload["options"] = dict(options)
        return await self.client.post("/v1/requests", json=payload, headers=self.headers(user))

    async def invoke(
        self, capability_id: str, arguments: Mapping[str, JsonValue], user: str = "alice", **body: Any
    ) -> httpx.Response:
        payload = {"invoke": {"capability_id": capability_id, "arguments": dict(arguments)}, **body}
        return await self.client.post("/v1/requests", json=payload, headers=self.headers(user))


async def build_stack(
    clean_db: Settings,
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    *,
    packs_dir: Path,
    pack_id: str,
    sync_timeout_s: int | None = None,
) -> AsyncIterator[Stack]:
    await flush_test_valkey(clean_db.valkey_url)
    update: dict[str, Any] = {"valkey_url": valkey_test_url(clean_db.valkey_url), "packs_dir": str(packs_dir)}
    settings = clean_db.model_copy(update=update)
    monkeypatch.syspath_prepend(str(packs_dir))
    holder: dict[str, Container] = {}
    python = PythonToolAdapter(packs_dir, revision=lambda: holder["c"].registry.cache.revision)
    spy = ToolSpy(Dispatch({"python": python, "http": HttpToolAdapter()}))
    sleeper = RecordingSleeper()
    container = build_container(
        settings,
        clock=clock,
        keys=StaticJwksProvider(TokenFactory.jwks()),
        tool_adapters={"python": spy, "http": spy},
        sleeper=sleeper,
        rng=FixedRandom(),
    )
    holder["c"] = container
    tokens = TokenFactory(clock)
    await container.registry.installer.autoload(packs_dir, [pack_id])
    await make_enable_pack(container.registry)("acme", pack_id)
    await container.registry.cache.refresh()
    app = create_app(container)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
            yield Stack(container, app, http, tokens, spy, sleeper, clock)
