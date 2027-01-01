"""What the end-to-end scenarios share (WP-3.3): real tokens from Keycloak, a request to the running API, and
a read of what the running platform stored.

`token(user, org=None)` is the scripted browser sign-in on `aep-dev-cli` (`aep.devtools.dev_token`,
WP-0.2): no client of the realm accepts the password grant, whose tokens would carry no
`auth_time`. `audit_events` and `tool_executions` read the stack's own database through `tenant_session`,
as the platform's request path does — the audit-events endpoint arrives with WP-7.4 — so they see one
tenant's rows and no other's.

`stack_is_up` skips a scenario, saying so, on a machine where the stack is not running; a milestone's exit
check runs this folder with it up and accepts no skip.
"""

import asyncio
import os
import socket
import time
from collections.abc import Awaitable, Callable
from functools import cache
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from aep.common.settings import Settings
from aep.devtools.dev_token import fetch_user_token
from aep.storage.engine import Engines
from aep.storage.session import tenant_session

KEYCLOAK_PORT = int(os.environ.get("KEYCLOAK_PORT", "8180"))
AEP_PORT = int(os.environ.get("AEP_PORT", "8100"))
ISSUER = f"http://localhost:{KEYCLOAK_PORT}/realms/aep"
API = f"http://localhost:{AEP_PORT}"
_TOKEN_SECONDS = 120  # a token is reused for this long: a sign-in is a few pages

_tokens: dict[tuple[str, str | None], tuple[float, str]] = {}


@cache
def _listening(port: int) -> bool:
    try:
        with socket.create_connection(("localhost", port), timeout=1):
            return True
    except OSError:
        return False


@pytest.fixture
def stack_is_up() -> None:
    for service, port in (("keycloak", KEYCLOAK_PORT), ("aep-api", AEP_PORT)):
        if not _listening(port):
            pytest.skip(f"{service} unreachable on localhost:{port} — run `make aep-up`")


def token(user: str, org: str | None = None) -> str:
    """A person's access token, through the sign-in pages of the dev client."""
    key = (user, org)
    held = _tokens.get(key)
    if held is not None and time.monotonic() - held[0] < _TOKEN_SECONDS:
        return held[1]
    fresh = fetch_user_token(user, org=org, issuer=ISSUER)
    _tokens[key] = (time.monotonic(), fresh)
    return fresh


def ask(user: str, text: str, *, org: str | None = None, **body: Any) -> httpx.Response:
    """`POST /v1/requests` with a sentence, as `user`; `body` adds fields (`options`, `conversation_id`)."""
    return httpx.post(
        f"{API}/v1/requests",
        json={"input": {"text": text}, **body},
        headers={"Authorization": f"Bearer {token(user, org)}"},
        timeout=60,
    )


def _run[T](work: Callable[[Engines], Awaitable[T]]) -> T:
    async def go() -> T:
        engines = Engines(Settings())
        try:
            return await work(engines)
        finally:
            await engines.dispose()

    return asyncio.run(go())


def _rows(tenant_id: str, sql: str, **params: Any) -> list[dict[str, Any]]:
    async def read(engines: Engines) -> list[dict[str, Any]]:
        async with tenant_session(engines, tenant_id) as conn:
            result = await conn.execute(text(sql), params)
            return [dict(row) for row in result.mappings().all()]

    return _run(read)


def audit_events(
    tenant_id: str, event_type: str | None = None, request_id: str | None = None
) -> list[dict[str, Any]]:
    """The tenant's audit events, oldest first, optionally of one type and of one request."""
    return _rows(
        tenant_id,
        "select event_type, outcome, request_id, trace_id, subject_id, details, seq from audit.audit_events"
        " where tenant_id = :t and (cast(:e as text) is null or event_type = :e)"
        " and (cast(:r as text) is null or request_id = :r) order by seq",
        t=tenant_id,
        e=event_type,
        r=request_id,
    )


def tool_executions(tenant_id: str, request_id: str) -> list[dict[str, Any]]:
    return _rows(
        tenant_id,
        "select tool_id, status, attempt, capability_id from runtime.tool_executions"
        " where tenant_id = :t and request_id = :r order by started_at, attempt",
        t=tenant_id,
        r=request_id,
    )


def plans(tenant_id: str, request_id: str) -> list[dict[str, Any]]:
    """The request's stored plans — a planner's attempts — in revision order."""
    return _rows(
        tenant_id,
        "select plan_id, status, revision_count, plan, validation from runtime.plans"
        " where tenant_id = :t and request_id = :r order by revision_count",
        t=tenant_id,
        r=request_id,
    )


def task_runs(tenant_id: str, request_id: str) -> list[dict[str, Any]]:
    """The tasks of the request's run, with the engine that ran them."""
    return _rows(
        tenant_id,
        "select t.task_id, t.status, t.input, t.started_at, t.finished_at, w.engine"
        " from runtime.task_runs t join runtime.workflow_runs w on w.workflow_id = t.workflow_id"
        " where t.tenant_id = :t and w.request_id = :r order by t.task_id",
        t=tenant_id,
        r=request_id,
    )


def planner_calls(tenant_id: str, request_id: str) -> int:
    """How many model calls the request made for its plan (`runtime.model_calls`, purpose `plan`)."""
    found = _rows(
        tenant_id,
        "select count(*) as n from runtime.model_calls where tenant_id = :t and request_id = :r"
        " and purpose = 'plan'",
        t=tenant_id,
        r=request_id,
    )
    return int(found[0]["n"])
