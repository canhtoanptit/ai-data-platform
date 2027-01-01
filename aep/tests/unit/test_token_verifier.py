"""The six checks of 04 §3.1, each broken on its own in a token that is otherwise valid (scenario S01).

A refusal is always `auth.invalid_token`; the reason code — for the audit event only — says which check fired.
"""

import asyncio
import base64
import functools
import hashlib
import hmac
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

from aep.auth.jwks import (
    CACHE_TTL,
    MAX_JWKS_BYTES,
    HttpJwksProvider,
    KeySetProvider,
    KeySetUnavailable,
    StaticJwksProvider,
    parse_jwks,
)
from aep.auth.verifier import (
    MAX_TIMESTAMP,
    TokenVerifier,
    VerifiedClaims,
    claims_from_payload,
    parse_auth_time,
)
from aep.common.errors import PlatformError
from aep.observability import counters
from tests.support.determinism import FixedClock
from tests.support.tokens import AUDIENCE, ISSUER, KID, TokenFactory, attacker_key, signing_key

pytestmark = pytest.mark.unit

JWKS_URL = "http://keycloak:8080/realms/aep/protocol/openid-connect/certs"
ALLOWED = frozenset({"RS256"})


@functools.cache
def rotated_key() -> RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwk(key: RSAPrivateKey, kid: str, **extra: Any) -> dict[str, Any]:
    public = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    return {**public, "kid": kid, "use": "sig", "alg": "RS256", **extra}


def _verifier(
    keys: KeySetProvider | None = None, clock: FixedClock | None = None, **kw: Any
) -> TokenVerifier:
    options: dict[str, Any] = {
        "issuer": ISSUER,
        "audience": AUDIENCE,
        "algorithms": ["RS256"],
        "leeway_seconds": 30,
        "clock": clock or FixedClock(),
    }
    options.update(kw)
    return TokenVerifier(keys or StaticJwksProvider(TokenFactory.jwks()), **options)


async def _reason(verifier: TokenVerifier, token: str) -> str:
    with pytest.raises(PlatformError) as refused:
        await verifier.verify(token)
    assert refused.value.code == "auth.invalid_token"
    reason = refused.value.details["reason"]
    assert isinstance(reason, str)
    assert not token or token not in str(refused.value)  # the token is never in the error
    return reason


async def _unavailable(verifier: TokenVerifier, token: str) -> None:
    """No usable key set: the token could not be checked at all — `503 auth.unavailable`, not a refusal."""
    with pytest.raises(PlatformError) as refused:
        await verifier.verify(token)
    assert (refused.value.code, refused.value.details) == ("auth.unavailable", {"dependency": "keys"})


def _segment(value: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
def tokens(clock: FixedClock) -> TokenFactory:
    return TokenFactory(clock)


@pytest.fixture
def verifier(clock: FixedClock) -> TokenVerifier:
    return _verifier(clock=clock)


async def _streamed(body: bytes) -> AsyncIterator[bytes]:
    # As a server sends it: the provider reads the body as a stream (an in-memory body is already read).
    yield body


class RedirectingKeyServer:
    """A key-set URL that answers with a redirect: the redirect is never followed."""

    def __init__(self) -> None:
        self.urls: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.urls.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://attacker.example/jwks"})


class KeyServer:
    """The identity provider's key-set endpoint, in memory: counts the fetches, can fail or change."""

    def __init__(self, document: dict[str, Any]) -> None:
        self.document = document
        self.calls = 0
        self.failing = False
        self.urls: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        self.urls.append(str(request.url))
        if self.failing:
            return httpx.Response(503)
        return httpx.Response(200, content=_streamed(json.dumps(self.document).encode()))

    def provider(self, clock: FixedClock) -> HttpJwksProvider:
        http = httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
        return HttpJwksProvider(JWKS_URL, http, clock, allowed_algorithms=ALLOWED)


# --- the named tests ----------------------------------------------------------------------------------------


async def test_valid_token(verifier: TokenVerifier, tokens: TokenFactory) -> None:
    claims = await verifier.verify(tokens.mint("alice"))
    assert isinstance(claims, VerifiedClaims)
    assert claims.subject == "094a665b-68f5-4654-aec7-d3cffbb77d5e"
    assert claims.authorized_party == "aep-portal"
    assert claims.username == "alice"
    assert claims.client_id is None
    assert claims.email_verified is True
    assert "organization" in claims.claims
    assert "openid" in claims.scopes
    # The verified payload is kept out of repr, so logging the model by mistake does not log the token.
    assert "/teams/early_stage" not in repr(claims) and "realm_access" not in repr(claims)


async def test_bad_signature(verifier: TokenVerifier, tokens: TokenFactory) -> None:
    forged = TokenFactory.sign(tokens.claims("alice"), key=attacker_key())  # the published kid, another key
    assert await _reason(verifier, forged) == "bad_signature"
    # A valid token whose payload was changed after signing.
    header, _, signature = tokens.mint("alice").split(".")
    other_payload = tokens.mint("bob").split(".")[1]
    assert await _reason(verifier, f"{header}.{other_payload}.{signature}") == "bad_signature"


async def test_wrong_issuer(verifier: TokenVerifier, tokens: TokenFactory) -> None:
    token = tokens.mint("alice", iss="http://localhost:8180/realms/other")
    assert await _reason(verifier, token) == "wrong_issuer"


async def test_wrong_audience(verifier: TokenVerifier, tokens: TokenFactory) -> None:
    assert await _reason(verifier, tokens.mint("alice", aud=["collections-api"])) == "wrong_audience"
    assert await _reason(verifier, tokens.mint("alice", aud="aep-api-other")) == "wrong_audience"


async def test_expired(verifier: TokenVerifier, tokens: TokenFactory, clock: FixedClock) -> None:
    token = tokens.mint("alice")
    clock.advance(seconds=300 + 31)  # its lifetime, and past the leeway
    assert await _reason(verifier, token) == "expired"


async def test_issued_in_future(verifier: TokenVerifier, tokens: TokenFactory, clock: FixedClock) -> None:
    now = int(clock.now().timestamp())
    token = tokens.mint("alice", iat=now + 31, exp=now + 600)
    assert await _reason(verifier, token) == "issued_in_future"


async def test_missing_sub(verifier: TokenVerifier, tokens: TokenFactory) -> None:
    assert await _reason(verifier, tokens.mint("alice", sub=None)) == "missing_claim"
    assert await _reason(verifier, tokens.mint("alice", sub="")) == "missing_sub"
    assert await _reason(verifier, tokens.mint("alice", sub="   ")) == "missing_sub"
    assert await _reason(verifier, tokens.mint("alice", sub=42)) == "bad_claim"


async def test_alg_none_rejected(verifier: TokenVerifier, tokens: TokenFactory) -> None:
    unsigned = TokenFactory.sign(tokens.claims("alice"), algorithm="none")
    assert unsigned.endswith(".")
    assert await _reason(verifier, unsigned) == "malformed"  # an empty signature is not a canonical token
    # The same with the signature of a real token appended.
    signature = tokens.mint("alice").split(".")[2]
    assert await _reason(verifier, unsigned + signature) == "bad_algorithm"


async def test_hs256_rejected(verifier: TokenVerifier, tokens: TokenFactory) -> None:
    # The classic confusion: the provider's public key, which anyone can read, used as an HMAC secret.
    public_pem = (
        signing_key()
        .public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    # PyJWT itself refuses to sign so; the forger does it by hand.
    signing_input = (
        f"{_segment({'alg': 'HS256', 'typ': 'JWT', 'kid': KID})}.{_segment(tokens.claims('alice'))}"
    )
    mac = hmac.new(public_pem, signing_input.encode(), hashlib.sha256).digest()
    hmac_token = f"{signing_input}.{base64.urlsafe_b64encode(mac).rstrip(b'=').decode()}"
    assert await _reason(verifier, hmac_token) == "bad_algorithm"
    # And a verifier cannot be built to accept one.
    with pytest.raises(ValueError, match="asymmetric"):
        _verifier(algorithms=["RS256", "HS256"])
    with pytest.raises(ValueError, match="asymmetric"):
        _verifier(algorithms=["none"])
    with pytest.raises(ValueError, match="asymmetric"):
        _verifier(algorithms=[])


async def test_missing_kid_rejected(verifier: TokenVerifier, tokens: TokenFactory) -> None:
    token = TokenFactory.sign(tokens.claims("alice"), headers={"kid": None})
    assert await _reason(verifier, token) == "missing_kid"
    assert (
        await _reason(verifier, TokenFactory.sign(tokens.claims("alice"), headers={"kid": ""}))
        == "missing_kid"
    )


async def test_unknown_kid_triggers_one_refetch(tokens: TokenFactory, clock: FixedClock) -> None:
    server = KeyServer({"keys": [_jwk(signing_key(), KID)]})
    verifier = _verifier(server.provider(clock), clock=clock)
    await verifier.verify(tokens.mint("alice"))
    assert server.calls == 1

    # The provider rotates: a new key appears, signing tokens the cached set does not know.
    server.document = {"keys": [_jwk(signing_key(), KID), _jwk(rotated_key(), "rotated-2")]}
    clock.advance(seconds=31)
    rotated = TokenFactory.sign(tokens.claims("alice"), key=rotated_key(), headers={"kid": "rotated-2"})
    claims = await verifier.verify(rotated)
    assert claims.username == "alice"
    assert server.calls == 2  # one refetch, then the key was known

    # A key id the provider does not publish, even after the refetch: refused, and only one fetch for it.
    clock.advance(seconds=31)
    ghost = TokenFactory.sign(tokens.claims("alice"), key=attacker_key(), headers={"kid": "ghost"})
    assert await _reason(verifier, ghost) == "unknown_kid"
    assert server.calls == 3
    assert set(server.urls) == {JWKS_URL}


async def test_refetch_is_rate_limited(tokens: TokenFactory, clock: FixedClock) -> None:
    server = KeyServer({"keys": [_jwk(signing_key(), KID)]})
    verifier = _verifier(server.provider(clock), clock=clock)
    await verifier.verify(tokens.mint("alice"))
    clock.advance(seconds=31)

    # A flood of made-up key ids, sequential and concurrent: one fetch per 30 seconds, whatever the count.
    flood = [
        TokenFactory.sign(tokens.claims("alice"), key=attacker_key(), headers={"kid": f"made-up-{n}"})
        for n in range(50)
    ]
    for token in flood[:10]:
        assert await _reason(verifier, token) == "unknown_kid"
    reasons = await asyncio.gather(*(_reason(verifier, token) for token in flood[10:]))
    assert set(reasons) == {"unknown_kid"}
    assert server.calls == 2

    clock.advance(seconds=29)
    assert await _reason(verifier, flood[0]) == "unknown_kid"
    assert server.calls == 2
    clock.advance(seconds=1)
    assert await _reason(verifier, flood[0]) == "unknown_kid"
    assert server.calls == 3
    # Tokens with the known key id are unaffected by the limit.
    await verifier.verify(tokens.mint("bob"))
    assert server.calls == 3


async def test_leeway_applied(verifier: TokenVerifier, tokens: TokenFactory, clock: FixedClock) -> None:
    now = int(clock.now().timestamp())
    # Expired 20 seconds ago, inside the 30 seconds of leeway: accepted; 30 seconds ago and more: refused.
    await verifier.verify(tokens.mint("alice", iat=now - 320, exp=now - 20))
    assert await _reason(verifier, tokens.mint("alice", iat=now - 330, exp=now - 30)) == "expired"
    assert await _reason(verifier, tokens.mint("alice", iat=now - 340, exp=now - 40)) == "expired"
    # Issued 20 seconds ahead of this clock: accepted; 31 seconds ahead: refused.
    await verifier.verify(tokens.mint("alice", iat=now + 20, exp=now + 320))
    assert await _reason(verifier, tokens.mint("alice", iat=now + 31, exp=now + 331)) == "issued_in_future"
    # Without leeway the first is refused too.
    strict = _verifier(clock=clock, leeway_seconds=0)
    assert await _reason(strict, tokens.mint("alice", iat=now - 320, exp=now - 20)) == "expired"


# --- the auth_time claim (M1 WP-1.1 specification notes) ----------------------------------------------------


async def test_auth_time_parsed(verifier: TokenVerifier, tokens: TokenFactory, clock: FixedClock) -> None:
    signed_in = int(clock.now().timestamp()) - 120
    claims = await verifier.verify(tokens.mint("alice", auth_time=signed_in))
    assert claims.auth_time == datetime.fromtimestamp(signed_in, UTC)


async def test_auth_time_absent_is_none(verifier: TokenVerifier, tokens: TokenFactory) -> None:
    claims = await verifier.verify(tokens.mint("alice", auth_time=None))
    assert claims.auth_time is None
    for not_an_integer in ("1798729029", 1798729029.5, True, [1798729029], 10**20):
        assert parse_auth_time(not_an_integer) is None


async def test_auth_time_not_taken_from_iat(verifier: TokenVerifier, tokens: TokenFactory) -> None:
    claims = await verifier.verify(tokens.mint("alice", auth_time=None))
    assert claims.auth_time is None and claims.issued_at is not None
    service = await verifier.verify(tokens.mint_service())
    assert service.auth_time is None  # a client-credentials token records no sign-in


# --- further checks -----------------------------------------------------------------------------------------


async def test_issuer_must_match_exactly(verifier: TokenVerifier, tokens: TokenFactory) -> None:
    # PyJWT 2.10.0 matched a substring of the expected issuer (CVE-2024-53861); each of these is refused.
    for issuer in ("http://localhost:8180/realms/ae", "http://localhost:8180/realms/aep/", "localhost", ""):
        assert await _reason(verifier, tokens.mint("alice", iss=issuer)) == "wrong_issuer"
    assert await _reason(verifier, tokens.mint("alice", iss=None)) == "missing_claim"


async def test_audience_is_required(verifier: TokenVerifier, tokens: TokenFactory) -> None:
    assert await _reason(verifier, tokens.mint("alice", aud=None)) == "missing_claim"
    assert await _reason(verifier, tokens.mint("alice", aud=[])) == "missing_claim"
    assert await _reason(verifier, tokens.mint("alice", aud=[AUDIENCE, 7])) == "wrong_audience"


async def test_expiry_and_issue_time_are_required_numbers(
    verifier: TokenVerifier, tokens: TokenFactory
) -> None:
    assert await _reason(verifier, tokens.mint("alice", exp=None)) == "missing_claim"
    assert await _reason(verifier, tokens.mint("alice", iat=None)) == "missing_claim"
    for exp in ("9999999999", True, float("nan"), float("inf"), [1]):
        assert await _reason(verifier, tokens.mint("alice", exp=exp)) == "bad_claim"
    assert await _reason(verifier, tokens.mint("alice", iat="0")) == "bad_claim"


async def test_not_before_in_the_future_rejected(
    verifier: TokenVerifier, tokens: TokenFactory, clock: FixedClock
) -> None:
    now = int(clock.now().timestamp())
    assert await _reason(verifier, tokens.mint("alice", nbf=now + 31)) == "not_yet_valid"
    assert await _reason(verifier, tokens.mint("alice", nbf="soon")) == "bad_claim"
    null_nbf = TokenFactory.sign({**tokens.claims("alice"), "nbf": None})
    assert await _reason(verifier, null_nbf) == "bad_claim"
    await verifier.verify(tokens.mint("alice", nbf=now + 29))  # inside the leeway
    await verifier.verify(tokens.mint("alice", nbf=now - 60))


async def test_token_cannot_choose_its_key(tokens: TokenFactory, clock: FixedClock) -> None:
    server = KeyServer({"keys": [_jwk(signing_key(), KID)]})
    verifier = _verifier(server.provider(clock), clock=clock)
    claims = tokens.claims("alice")
    attacker_jwk = _jwk(attacker_key(), KID)
    attacker_jwk.pop("use")
    attacker_jwk.pop("alg")
    forged = [
        TokenFactory.sign(claims, key=attacker_key(), headers={"jwk": attacker_jwk}),
        TokenFactory.sign(claims, key=attacker_key(), headers={"jku": "http://attacker.example/jwks"}),
        TokenFactory.sign(claims, key=attacker_key(), headers={"x5u": "http://attacker.example/cert.pem"}),
        TokenFactory.sign(claims, key=attacker_key(), headers={"x5c": ["MIIB"]}),
    ]
    for token in forged:
        assert await _reason(verifier, token) == "bad_header"
    # Even signed with the real key, a token that names a key URL is refused, and the URL is never fetched.
    named = TokenFactory.sign(claims, headers={"jku": "http://attacker.example/jwks"})
    assert await _reason(verifier, named) == "bad_header"
    assert server.calls == 0


async def test_critical_extension_rejected(verifier: TokenVerifier, tokens: TokenFactory) -> None:
    token = TokenFactory.sign(tokens.claims("alice"), headers={"crit": ["exp"], "exp": 1})
    assert await _reason(verifier, token) in {"malformed", "bad_header"}
    b64 = TokenFactory.sign(tokens.claims("alice"), headers={"crit": ["b64"], "b64": True})
    assert await _reason(verifier, b64) in {"malformed", "bad_header"}


async def test_only_access_tokens_are_accepted(verifier: TokenVerifier, tokens: TokenFactory) -> None:
    # Keycloak's ID token: same issuer, same key — refused even with the audience it would need.
    assert await _reason(verifier, tokens.mint("alice", typ="ID")) == "wrong_token_type"
    assert await _reason(verifier, tokens.mint("alice", typ="Refresh")) == "wrong_token_type"
    assert await _reason(verifier, tokens.mint("alice", typ=None)) == "wrong_token_type"
    # The platform's own transaction token type (02 §18), whatever its claims say.
    txn = TokenFactory.sign(tokens.claims("alice"), headers={"typ": "txntoken+jwt"})
    assert await _reason(verifier, txn) == "wrong_token_type"
    # An RFC 9068 access token needs no Keycloak claim; a contradicting one is still refused.
    rfc9068 = TokenFactory.sign(tokens.claims("alice", typ=None), headers={"typ": "at+jwt"})
    assert (await verifier.verify(rfc9068)).username == "alice"
    contradicting = TokenFactory.sign(tokens.claims("alice", typ="ID"), headers={"typ": "at+jwt"})
    assert await _reason(verifier, contradicting) == "wrong_token_type"
    no_header_type = TokenFactory.sign(tokens.claims("alice"), headers={"typ": None})
    assert (await verifier.verify(no_header_type)).username == "alice"


async def test_key_published_for_another_algorithm_does_not_verify(
    tokens: TokenFactory, clock: FixedClock
) -> None:
    keys = StaticJwksProvider(
        {"keys": [_jwk(signing_key(), KID, alg="RS512")]}, allowed_algorithms=frozenset({"RS256", "RS512"})
    )
    verifier = _verifier(keys, clock=clock, algorithms=["RS256", "RS512"])
    assert await _reason(verifier, tokens.mint("alice")) == "bad_signature"  # RS256 header, RS512 key
    rs512 = TokenFactory.sign(tokens.claims("alice"), algorithm="RS512")
    assert (await verifier.verify(rs512)).username == "alice"


async def test_malformed_and_oversized_tokens(verifier: TokenVerifier, tokens: TokenFactory) -> None:
    for garbage in ("", "abc", "a.b.c", "....", "eyJhbGciOiJSUzI1NiJ9.e30"):
        assert await _reason(verifier, garbage) == "malformed"
    huge = tokens.mint("alice", padding="x" * 20_000)
    assert await _reason(verifier, huge) == "malformed"
    # Canonical only: three non-empty base64url segments, no padding, nothing around them. Each of these
    # is a valid token bent out of shape; a lenient decoder would accept most of them.
    header, payload, signature = tokens.mint("alice").split(".")
    bent = [
        f"{header}.{payload}.{signature}=",  # padding on the signature
        f"{header}.{payload}=.{signature}",
        f"{header}==.{payload}.{signature}",
        f"{header}.{payload}.{signature}.",  # a fourth, empty segment
        f"{header}.{payload}.{signature}.{signature}",  # a fourth segment
        f"{header}..{signature}",  # an empty payload
        f".{payload}.{signature}",
        f"{header}.{payload}",
        f" {header}.{payload}.{signature}",
        f"{header}.{payload}.{signature}\n",
        f"{header}.{payload}.{signature.replace('-', '+').replace('_', '/')}x+/",  # base64, not base64url
        f"{header}.{payload}.{signature[:10]} {signature[10:]}",
        f"{header}.{payload}.{signature}\u0661",  # a digit, but not ASCII
    ]
    for token in bent:
        assert await _reason(verifier, token) == "malformed", repr(token[-12:])


async def test_key_set_unavailable_fails_closed(tokens: TokenFactory, clock: FixedClock) -> None:
    server = KeyServer({"keys": [_jwk(signing_key(), KID)]})
    server.failing = True
    verifier = _verifier(server.provider(clock), clock=clock)
    counters.reset()
    await _unavailable(verifier, tokens.mint("alice"))
    assert server.calls == 1
    # Not retried for 30 seconds, however many tokens arrive.
    for _ in range(5):
        await _unavailable(verifier, tokens.mint("alice"))
    assert server.calls == 1
    assert counters.value("aep_auth_jwks_fetch_failed_total") == 1
    clock.advance(seconds=30)
    server.failing = False
    await verifier.verify(tokens.mint("alice"))
    assert server.calls == 2


async def test_expired_key_set_is_not_used(tokens: TokenFactory, clock: FixedClock) -> None:
    server = KeyServer({"keys": [_jwk(signing_key(), KID)]})
    verifier = _verifier(server.provider(clock), clock=clock)
    await verifier.verify(tokens.mint("alice"))
    clock.advance(seconds=CACHE_TTL.total_seconds() - 1)
    await verifier.verify(tokens.mint("alice"))
    assert server.calls == 1  # served from the cache for ten minutes
    clock.advance(seconds=1)
    server.failing = True
    # Ten minutes old and the provider does not answer: the old keys verify nothing.
    await _unavailable(verifier, tokens.mint("alice"))
    server.failing = False
    clock.advance(seconds=30)
    await verifier.verify(tokens.mint("alice"))
    assert server.calls == 3


async def test_key_set_fetch_refuses_what_is_not_a_key_set(clock: FixedClock) -> None:
    for document in ({"keys": []}, {"no": "keys"}, {"keys": [{"kty": "oct", "kid": "k", "k": "c2VjcmV0"}]}):
        server = KeyServer(document)
        with pytest.raises(KeySetUnavailable):
            await server.provider(clock).key_for(KID)


def test_unusable_keys_are_dropped() -> None:
    good = _jwk(signing_key(), "good")
    private = jwt.algorithms.RSAAlgorithm.to_jwk(signing_key(), as_dict=True)
    document = {
        "keys": [
            good,
            {**_jwk(rotated_key(), "enc"), "use": "enc", "alg": "RSA-OAEP"},  # Keycloak's encryption key
            {**_jwk(rotated_key(), "oaep-no-use"), "alg": "RSA-OAEP"},
            {"kty": "oct", "kid": "hmac", "k": "c2VjcmV0"},
            {**private, "kid": "private"},
            {**_jwk(rotated_key(), "ops"), "key_ops": ["encrypt"]},
            {**_jwk(rotated_key(), "twice")},
            {**_jwk(attacker_key(), "twice")},
            {**_jwk(rotated_key(), ""), "kid": ""},
            "not-an-object",
            {**_jwk(rotated_key(), "bad-n"), "n": "!!"},
        ]
    }
    keys = parse_jwks(document, ALLOWED)
    assert set(keys) == {"good"}
    assert keys["good"].algorithm == "RS256"
    with pytest.raises(ValueError):
        parse_jwks(["keys"], ALLOWED)


def test_claims_from_payload_needs_checked_times() -> None:
    # Whatever it cannot read is the verifier's own refusal, never another exception (a 500).
    for payload in (
        {"sub": "x", "exp": "soon", "iat": 1},
        {"sub": "x", "exp": 10**30, "iat": 1},
        {"sub": "x", "exp": 2, "iat": -1e13},
        {"sub": 7, "exp": 2, "iat": 1},
    ):
        with pytest.raises(PlatformError) as refused:
            claims_from_payload(payload)  # type: ignore[arg-type]
        assert refused.value.details == {"reason": "bad_claim"}, payload
    assert claims_from_payload({"sub": "x", "exp": 2, "iat": 1, "auth_time": 10**30}).auth_time is None
    claims = claims_from_payload(
        {"sub": "x", "exp": 2, "iat": 1, "email_verified": "true", "scope": 7, "azp": "", "jti": 3}
    )
    assert claims.email_verified is False  # only the boolean true verifies an address
    assert claims.scopes == frozenset()
    assert claims.authorized_party is None and claims.token_id is None


def test_verifier_needs_issuer_and_audience() -> None:
    with pytest.raises(ValueError):
        _verifier(issuer="")
    with pytest.raises(ValueError):
        _verifier(audience="")


async def test_a_redirected_key_set_is_not_followed(clock: FixedClock) -> None:
    server = RedirectingKeyServer()
    http = httpx.AsyncClient(transport=httpx.MockTransport(server.handler), follow_redirects=False)
    provider = HttpJwksProvider(JWKS_URL, http, clock, allowed_algorithms=ALLOWED)
    with pytest.raises(KeySetUnavailable):
        await provider.key_for(KID)
    assert server.urls == [JWKS_URL]


async def test_out_of_range_times_are_refused(
    verifier: TokenVerifier, tokens: TokenFactory, clock: FixedClock
) -> None:
    """A time claim no `datetime` can hold is `bad_claim` — never an `OverflowError` that answers 500."""
    now = int(clock.now().timestamp())
    beyond = [
        10**30,  # huge
        -(10**30),  # hugely negative
        -1e13,
        1e300,  # a float beyond the range
        -1e300,
        float("inf"),
        MAX_TIMESTAMP + 1,  # one second past the last one a datetime holds
        -1,  # before 1970
    ]
    for claim in ("exp", "iat", "nbf", "auth_time"):
        for value in beyond:
            token = tokens.mint("alice", **{claim: value})
            assert await _reason(verifier, token) == "bad_claim", (claim, value)
    # The edges of the range are times, and are judged as times.
    claims = await verifier.verify(tokens.mint("alice", exp=MAX_TIMESTAMP, iat=0, auth_time=now))
    assert claims.expires_at == datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)
    assert claims.issued_at == datetime(1970, 1, 1, tzinfo=UTC)
    assert await _reason(verifier, tokens.mint("alice", exp=0)) == "expired"


async def test_unknown_kid_stays_401_while_a_fresh_set_is_cached(
    tokens: TokenFactory, clock: FixedClock
) -> None:
    server = KeyServer({"keys": [_jwk(signing_key(), KID)]})
    verifier = _verifier(server.provider(clock), clock=clock)
    await verifier.verify(tokens.mint("alice"))
    server.failing = True
    clock.advance(seconds=31)
    stranger = TokenFactory.sign(tokens.claims("alice"), key=rotated_key(), headers={"kid": "not-published"})
    # The refetch fails, but the platform holds a fresh set that does not name this key: the token is the
    # problem, not the platform.
    assert await _reason(verifier, stranger) == "unknown_kid"
    assert server.calls == 2
    await verifier.verify(tokens.mint("alice"))  # the fresh set still verifies its own keys


class StreamingKeyServer:
    """A key-set endpoint that sends its body in chunks and counts how many were taken from it."""

    def __init__(self, body: bytes | None = None, *, encoding: str | None = None) -> None:
        self.body = body  # None: an endless body
        self.encoding = encoding
        self.chunks_sent = 0
        self.accept_encoding: str | None = None

    async def _stream(self) -> Any:
        chunk = 4096
        if self.body is None:
            while True:
                self.chunks_sent += 1
                yield b" " * chunk
        for start in range(0, len(self.body), chunk):
            self.chunks_sent += 1
            yield self.body[start : start + chunk]

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.accept_encoding = request.headers.get("accept-encoding")
        headers = {"Content-Encoding": self.encoding} if self.encoding else {}
        return httpx.Response(200, content=self._stream(), headers=headers)

    def provider(self, clock: FixedClock) -> HttpJwksProvider:
        http = httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
        return HttpJwksProvider(JWKS_URL, http, clock, allowed_algorithms=ALLOWED)


def _padded_key_set(size: int) -> bytes:
    document = json.dumps({"keys": [_jwk(signing_key(), KID)]}).encode()
    return document + b" " * (size - len(document))  # whitespace after the document is still valid JSON


async def test_key_set_one_byte_over_the_cap_is_refused(clock: FixedClock) -> None:
    at_cap = StreamingKeyServer(_padded_key_set(MAX_JWKS_BYTES))
    assert (await at_cap.provider(clock).key_for(KID)) is not None
    assert at_cap.accept_encoding == "identity"

    counters.reset()
    over = StreamingKeyServer(_padded_key_set(MAX_JWKS_BYTES + 1))
    with pytest.raises(KeySetUnavailable):
        await over.provider(clock).key_for(KID)
    assert counters.value("aep_auth_jwks_fetch_failed_total") == 1

    # Streamed: an endless body is abandoned at the cap, not read to the end first.
    endless = StreamingKeyServer()
    with pytest.raises(KeySetUnavailable):
        await endless.provider(clock).key_for(KID)
    assert endless.chunks_sent <= MAX_JWKS_BYTES // 4096 + 2

    # A compressed body could expand past the cap in one chunk: it is refused unread.
    compressed = StreamingKeyServer(_padded_key_set(1024), encoding="gzip")
    with pytest.raises(KeySetUnavailable):
        await compressed.provider(clock).key_for(KID)
