"""The subject record, `runtime.subjects` (04 §3.7, 02 §21.4), written from the request path through HTTP."""

from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from structlog.testing import capture_logs

from aep.storage.engine import Engines
from aep.storage.session import tenant_session
from tests.conftest import TokenHeaders
from tests.support.db import admin_conn
from tests.support.determinism import FixedClock
from tests.support.tokens import organization_entry

pytestmark = pytest.mark.integration

ALICE = "094a665b-68f5-4654-aec7-d3cffbb77d5e"
HEIDI = "91257613-9474-49c7-8362-3004c7cb8756"


async def _records(subject_id: str) -> list[dict[str, Any]]:
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select tenant_id, subject_type, username, roles, groups, attributes, first_seen_at, last_seen_at"
            " from runtime.subjects where subject_id = %s order by tenant_id",
            [subject_id],
        )
        names = [column.name for column in cursor.description or []]
        return [dict(zip(names, row, strict=True)) for row in await cursor.fetchall()]


async def test_first_request_creates_record(
    client: httpx.AsyncClient, token_headers: TokenHeaders, clock: FixedClock
) -> None:
    assert await _records(ALICE) == []
    assert (await client.get("/v1/me", headers=token_headers("alice"))).status_code == 200
    [record] = await _records(ALICE)
    assert record["tenant_id"] == "acme"
    assert record["subject_type"] == "user"
    assert record["username"] == "alice"
    assert record["roles"] == ["collections_analyst", "data_steward", "employee", "procurement_requester"]
    assert record["groups"] == [
        "/collections/analysts",
        "/data/stewards",
        "/procurement/requesters",
        "/staff",
        "/teams/early_stage",
    ]
    assert record["attributes"] == {"team": "early_stage"}
    assert record["first_seen_at"] == record["last_seen_at"] == clock.now()


async def test_role_change_rewrites_at_once(
    client: httpx.AsyncClient, token_headers: TokenHeaders, clock: FixedClock
) -> None:
    await client.get("/v1/me", headers=token_headers("alice"))
    first_seen = clock.now()
    clock.advance(seconds=5)
    fewer = {"acme": organization_entry("acme", ["employee"], "early_stage")}
    assert (await client.get("/v1/me", headers=token_headers("alice", organization=fewer))).status_code == 200
    [record] = await _records(ALICE)
    assert record["roles"] == ["employee"]
    assert record["first_seen_at"] == first_seen
    assert record["last_seen_at"] == clock.now()
    # A changed team is a change too.
    clock.advance(seconds=5)
    moved = {"acme": organization_entry("acme", ["employee"], "late_stage")}
    await client.get("/v1/me", headers=token_headers("alice", organization=moved))
    [record] = await _records(ALICE)
    assert record["attributes"] == {"team": "late_stage"}
    assert record["last_seen_at"] == clock.now()


async def test_unchanged_within_interval_is_not_rewritten(
    client: httpx.AsyncClient, token_headers: TokenHeaders, clock: FixedClock
) -> None:
    await client.get("/v1/me", headers=token_headers("alice"))
    written = clock.now()
    clock.advance(seconds=599)
    await client.get("/v1/me", headers=token_headers("alice"))
    [record] = await _records(ALICE)
    assert record["last_seen_at"] == written
    clock.advance(seconds=1)  # AEP_SUBJECT_SEEN_INTERVAL_S = 600
    await client.get("/v1/me", headers=token_headers("alice"))
    [record] = await _records(ALICE)
    assert record["last_seen_at"] == clock.now()


async def test_failure_does_not_fail_the_request(
    app: FastAPI, client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    broken = Engines(
        app.state.container.settings.model_copy(
            update={"db_runtime_url": "postgresql+asyncpg://aep_app:wrong@127.0.0.1:1/aep_test"}
        )
    )
    app.state.container.subjects._writer._engines = broken  # the record's writes fail; nothing else does
    try:
        with capture_logs() as logs:
            response = await client.get("/v1/me", headers=token_headers("alice"))
        assert response.status_code == 200
        assert response.json()["username"] == "alice"
        assert any(log["event"] == "auth.subject_seen_failed" for log in logs)
        assert "wrong" not in str(logs)  # the error's class, never its message
        assert await _records(ALICE) == []
    finally:
        await broken.dispose()


async def test_record_is_tenant_scoped(
    client: httpx.AsyncClient, token_headers: TokenHeaders, engines: Engines
) -> None:
    await client.get("/v1/me", headers=token_headers("heidi", "acme"))
    await client.get("/v1/me", headers=token_headers("heidi", "globex"))
    records = await _records(HEIDI)
    assert [(r["tenant_id"], r["roles"]) for r in records] == [
        ("acme", ["employee"]),
        ("globex", ["employee", "hr_staff", "procurement_requester"]),
    ]
    # Through the request path's own role, each tenant sees its own record and not the other's.
    async with tenant_session(engines, "acme") as conn:
        rows = (await conn.exec_driver_sql("select tenant_id, roles from runtime.subjects")).all()
    assert [(row[0], list(row[1])) for row in rows] == [("acme", ["employee"])]
