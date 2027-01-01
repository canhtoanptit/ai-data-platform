"""Authentication through HTTP (scenarios S01-S03): every failure is one `401` body, audited with a reason and
never with the token; the tenant comes from the token and from nothing else the caller sends."""

import json
from typing import Any

import httpx
import pytest
from structlog.testing import capture_logs

from aep.observability import counters
from tests.conftest import AuditWritten, TokenHeaders
from tests.support.audit_rows import audit_rows, denial_reasons
from tests.support.tokens import KID, TokenFactory, attacker_key, bearer

pytestmark = pytest.mark.security

ALICE = "094a665b-68f5-4654-aec7-d3cffbb77d5e"
_VOLATILE = ("request_id", "trace_id")


def _stable(body: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in body.items() if key not in _VOLATILE}


def _bad_tokens(tokens: TokenFactory) -> dict[str, str]:
    """One token per refused property, each otherwise valid; keyed by the audit reason it must produce."""
    now = int(tokens.clock.now().timestamp())
    alice = tokens.claims("alice")
    return {
        "bad_signature": TokenFactory.sign(alice, key=attacker_key()),
        "wrong_issuer": tokens.mint("alice", iss="http://localhost:8180/realms/other"),
        "wrong_audience": tokens.mint("alice", aud=["collections-api"]),
        "expired": tokens.mint("alice", iat=now - 600, exp=now - 300),
        "issued_in_future": tokens.mint("alice", iat=now + 120, exp=now + 420),
        "not_yet_valid": tokens.mint("alice", nbf=now + 120),
        "missing_sub": tokens.mint("alice", sub=""),
        # Unsigned, with something in the signature's place: an empty one is not even a canonical token.
        "bad_algorithm": TokenFactory.sign(alice, algorithm="none") + "c2lnbmF0dXJl",
        "missing_kid": TokenFactory.sign(alice, headers={"kid": None}),
        "unknown_kid": TokenFactory.sign(alice, key=attacker_key(), headers={"kid": "not-published"}),
        "bad_header": TokenFactory.sign(
            alice, key=attacker_key(), headers={"jku": "http://attacker.example/k"}
        ),
        "wrong_token_type": tokens.mint("alice", typ="ID"),
        "malformed": "not.a.token",
        "client_not_allowed": tokens.mint("alice", azp="some-other-application"),
    }


async def test_no_token_is_401(client: httpx.AsyncClient, audit_written: AuditWritten) -> None:
    for headers in ({}, {"Authorization": ""}, {"Authorization": "Bearer"}, {"Authorization": "Basic YTpi"}):
        response = await client.get("/v1/me", headers=headers)
        assert response.status_code == 401
        assert response.headers["content-type"] == "application/problem+json"
        assert response.json()["code"] == "auth.missing_token"
        assert response.headers["www-authenticate"] == "Bearer"
    await audit_written()
    assert set(await denial_reasons()) == {"missing_token"}


async def test_failure_bodies_are_identical(
    client: httpx.AsyncClient, tokens: TokenFactory, audit_written: AuditWritten
) -> None:
    bodies: dict[str, dict[str, Any]] = {}
    challenges: set[str] = set()
    for reason, token in _bad_tokens(tokens).items():
        response = await client.get("/v1/me", headers=bearer(token))
        assert response.status_code == 401, reason
        bodies[reason] = _stable(response.json())
        challenges.add(response.headers["www-authenticate"])
        assert reason not in response.text
    first = next(iter(bodies.values()))
    assert first == {
        "type": "https://aep.example/errors/auth.invalid_token",
        "title": "Access token not valid",
        "status": 401,
        "code": "auth.invalid_token",
        "detail": "The access token is not valid.",
    }
    assert all(body == first for body in bodies.values())
    assert challenges == {'Bearer error="invalid_token"'}
    # The audit event, not the response, says which check failed.
    await audit_written()
    assert await denial_reasons() == list(bodies)


async def test_tenant_header_is_ignored(client: httpx.AsyncClient, token_headers: TokenHeaders) -> None:
    headers = {
        **token_headers("alice"),
        "X-Tenant": "globex",
        "X-Tenant-Id": "globex",
        "X-Organization": "globex",
        "Tenant": "globex",
    }
    response = await client.get("/v1/me", headers=headers)
    assert response.status_code == 200
    assert response.json()["tenant_id"] == "acme"


async def test_tenant_in_body_is_ignored(client: httpx.AsyncClient, token_headers: TokenHeaders) -> None:
    response = await client.request(
        "GET",
        "/v1/me",
        params={"tenant_id": "globex", "organization": "globex"},
        headers=token_headers("alice"),
        content=json.dumps({"tenant_id": "globex", "organization": {"globex": {}}}),
    )
    assert response.status_code == 200
    assert response.json()["tenant_id"] == "acme"
    assert response.json()["tenant"]["tenant_id"] == "acme"


async def test_auth_denied_is_audited_without_token(
    client: httpx.AsyncClient, tokens: TokenFactory, audit_written: AuditWritten
) -> None:
    counters.reset()
    forged = TokenFactory.sign(tokens.claims("alice"), key=attacker_key())
    with capture_logs() as logs:
        response = await client.get("/v1/me", headers=bearer(forged))
        missing = await client.get("/v1/me")
    assert response.status_code == 401 and missing.status_code == 401

    await audit_written()
    rows = await audit_rows("_platform")
    assert [row["details"] for row in rows] == [
        {"reason": "bad_signature", "count": 1},
        {"reason": "missing_token", "count": 1},
    ]
    for row in rows:
        assert row["outcome"] == "denied"
        assert row["actor"] == [{"type": "platform", "id": "aep-api", "version": None}]
        assert row["subject_id"] is None  # nothing from an unverified token is anyone's
        assert row["request_id"].startswith("req_")
    stored = json.dumps(rows)
    for part in [forged, *forged.split(".")]:
        assert part not in stored
    assert ALICE not in stored and "alice" not in stored and KID not in stored

    logged = json.dumps(logs, default=str)
    for part in forged.split("."):
        assert part not in logged
    denied = [entry for entry in logs if entry["event"] == "auth.denied"]
    assert [(entry["reason"], entry["log_level"]) for entry in denied] == [
        ("bad_signature", "info"),
        ("missing_token", "info"),
    ]
    # Each refusal is logged with its own request id, the one the response and the audit row carry.
    assert [entry["request_id"] for entry in denied] == [
        response.headers["x-request-id"],
        missing.headers["x-request-id"],
    ]
    assert [row["request_id"] for row in rows] == [entry["request_id"] for entry in denied]
    assert counters.value("aep_auth_denied_total", reason="invalid_token") == 2


async def test_me_returns_principal(
    client: httpx.AsyncClient, token_headers: TokenHeaders, tokens: TokenFactory, audit_written: AuditWritten
) -> None:
    response = await client.get("/v1/me", headers=token_headers("alice"))
    assert response.status_code == 200
    assert response.headers["x-request-id"].startswith("req_")
    assert response.json() == {
        "subject_id": ALICE,
        "tenant_id": "acme",
        "username": "alice",
        "roles": ["collections_analyst", "data_steward", "employee", "procurement_requester"],
        # `data_steward`'s platform permissions, which the development seed binds in each tenant (04 §2.3)
        "permissions": [
            "platform.approvals.decide",
            "platform.knowledge.review",
            "platform.quality.review",
            "platform.understanding.review",
        ],
        "tenant": {"tenant_id": "acme", "display_name": "Acme"},
        "plane": "tenant",
        "auth_time": int(tokens.clock.now().timestamp()),
        "recent_sign_in": {"admin_max_age_seconds": 900, "approval_max_age_seconds": 900},
        "features": {"quality_review": False, "guards_review": False, "understanding_review": False},
    }
    without = await client.get("/v1/me", headers=token_headers("alice", auth_time=None))
    assert without.json()["auth_time"] is None
    dave = await client.get("/v1/me", headers=token_headers("dave"))
    assert (dave.json()["tenant_id"], dave.json()["roles"]) == ("globex", ["employee"])
    await audit_written()
    assert await denial_reasons() == []
