"""Authentication against the running stack (WP-1.1): real Keycloak tokens at the running `aep-api`.

Needs `make aep-up`. A test whose service is unreachable skips and says so. People's tokens come from the
scripted browser sign-in (`aep.devtools.dev_token`), a machine's from the client-credentials grant.
"""

import base64
import json
import os
import socket
from functools import cache
from typing import Any

import httpx
import pytest

from aep.devtools.dev_token import client_secret_from_env, decode_claims, fetch_client_token, fetch_user_token
from tests.support.token_shapes import live_shapes, load_shapes
from tests.support.tokens import TokenFactory

pytestmark = pytest.mark.e2e

KEYCLOAK_PORT = int(os.environ.get("KEYCLOAK_PORT", "8180"))
AEP_PORT = int(os.environ.get("AEP_PORT", "8100"))
ISSUER = f"http://localhost:{KEYCLOAK_PORT}/realms/aep"
API = f"http://localhost:{AEP_PORT}"


@cache
def _listening(port: int) -> bool:
    try:
        with socket.create_connection(("localhost", port), timeout=1):
            return True
    except OSError:
        return False


@pytest.fixture(autouse=True)
def stack() -> None:
    for service, port in (("keycloak", KEYCLOAK_PORT), ("aep-api", AEP_PORT)):
        if not _listening(port):
            pytest.skip(f"{service} unreachable on localhost:{port} — run `make aep-up`")


def _me(token: str | None) -> httpx.Response:
    headers = {} if token is None else {"Authorization": f"Bearer {token}"}
    return httpx.get(f"{API}/v1/me", headers=headers, timeout=10)


def _header(token: str) -> dict[str, Any]:
    segment = token.split(".")[0]
    decoded: dict[str, Any] = json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
    return decoded


def _tamper(token: str) -> str:
    """The same token with a role added to its organization entry, signature unchanged."""
    header, payload, signature = token.split(".")
    claims = decode_claims(token)
    claims["organization"]["acme"]["realm_access"]["roles"].append("platform_admin")
    forged = (
        base64.urlsafe_b64encode(json.dumps(claims, separators=(",", ":")).encode()).rstrip(b"=").decode()
    )
    assert forged != payload
    return f"{header}.{forged}.{signature}"


def test_a_real_token_is_accepted() -> None:
    response = _me(fetch_user_token("alice", issuer=ISSUER))
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["tenant_id"], body["username"]) == ("acme", "alice")
    assert body["roles"] == ["collections_analyst", "data_steward", "employee", "procurement_requester"]
    # Resolved from the bindings the development seed wrote (04 §2.3): `data_steward`'s platform permissions,
    # and — since the seed enables `sample_pack` for acme (WP-1.4) — `employee`'s defaults of that pack (the
    # two of its plan intent's reads since WP-4.3, the briefing since WP-4.4).
    assert body["permissions"] == [
        "analytics.compare",
        "platform.approvals.decide",
        "platform.knowledge.review",
        "platform.quality.review",
        "platform.understanding.review",
        "sales.revenue.read",
        "sample.briefing.read",
        "weather.read",
    ]
    assert isinstance(body["auth_time"], int)


def test_a_tampered_token_is_refused() -> None:
    response = _me(_tamper(fetch_user_token("alice", issuer=ISSUER)))
    assert response.status_code == 401
    assert response.json()["code"] == "auth.invalid_token"
    assert response.headers["www-authenticate"] == 'Bearer error="invalid_token"'
    assert _me(None).json()["code"] == "auth.missing_token"


def test_a_member_of_two_organizations_gets_each_ones_roles_and_never_both() -> None:
    globex = _me(fetch_user_token("heidi", org="globex", issuer=ISSUER))
    assert globex.json()["roles"] == ["employee", "hr_staff", "procurement_requester"]
    acme = _me(fetch_user_token("heidi", org="acme", issuer=ISSUER))
    assert (acme.json()["tenant_id"], acme.json()["roles"]) == ("acme", ["employee"])
    both = _me(fetch_user_token("heidi", org=["acme", "globex"], issuer=ISSUER))
    assert (both.status_code, both.json()["code"]) == (403, "auth.tenant_unresolved")


def test_a_machine_resolves_to_its_registered_tenant() -> None:
    token = fetch_client_token("kb-sync-acme", client_secret_from_env("kb-sync-acme"), issuer=ISSUER)
    response = _me(token)
    assert response.status_code == 200, response.text
    assert (response.json()["tenant_id"], response.json()["roles"]) == ("acme", ["knowledge_publisher"])


def test_token_factory_mints_the_realms_shapes() -> None:
    """The test tokens have the claims, the nesting and the header of the real ones — no more, no less."""
    factory = TokenFactory()
    real_person = fetch_user_token("heidi", org="globex", issuer=ISSUER)
    real_machine = fetch_client_token("kb-sync-acme", client_secret_from_env("kb-sync-acme"), issuer=ISSUER)
    minted_person = factory.mint("heidi", "globex")
    minted_machine = factory.mint_service()

    person, minted = decode_claims(real_person), decode_claims(minted_person)
    assert set(person) == set(minted)
    assert set(person["organization"]) == set(minted["organization"]) == {"globex"}
    assert set(person["organization"]["globex"]) == set(minted["organization"]["globex"])
    assert sorted(person["organization"]["globex"]["realm_access"]["roles"]) == sorted(
        minted["organization"]["globex"]["realm_access"]["roles"]
    )
    assert sorted(person["organization"]["globex"]["groups"]) == sorted(
        minted["organization"]["globex"]["groups"]
    )
    assert (person["sub"], person["typ"]) == (minted["sub"], minted["typ"])

    machine, minted_m = decode_claims(real_machine), decode_claims(minted_machine)
    assert set(machine) == set(minted_m)
    assert (machine["client_id"], machine["azp"], machine["roles"]) == (
        minted_m["client_id"],
        minted_m["azp"],
        minted_m["roles"],
    )
    assert machine["sub"] == minted_m["sub"]
    assert set(_header(real_person)) == set(_header(minted_person)) == {"alg", "typ", "kid"}
    assert _header(real_person)["typ"] == _header(minted_person)["typ"] == "JWT"


def test_live_tokens_have_the_recorded_shapes() -> None:
    """The realm still issues what `tests/fixtures/token_shapes.json` records — the file `TokenFactory` is
    held to. A difference means the realm changed: regenerate the file
    (`python -m tests.support.token_shapes`) and bring `TokenFactory` along."""
    assert live_shapes(ISSUER) == load_shapes()
