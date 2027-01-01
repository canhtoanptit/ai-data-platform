"""The identity provider's signing keys (04 §3.1 check 2).

The key set is fetched from `AEP_AUTH_JWKS_URL`, configured separately from the issuer and never located
through OIDC discovery: in Compose the browser and the API reach Keycloak at different addresses, and a key
URL learnt from a document the network served is a key URL an attacker on that network can choose.

Only a key the provider published can verify a token. A token that names a key URL (`jku`, `x5u`) or carries
a key of its own (`jwk`, `x5c`) is refused by the verifier before any key is looked up; nothing here ever
fetches a URL a token chose.

`HttpJwksProvider`:

- caches the set for 10 minutes;
- on an unknown key id refetches it once, at most once every 30 seconds — a flood of tokens with made-up key
  ids costs the identity provider one request per 30 seconds, not one per token;
- fails closed: with no set it has fetched in the last 10 minutes, a key is not "unknown" but unavailable
  (`KeySetUnavailable`, answered `503 auth.unavailable`), and a failed fetch is not retried for 30 seconds
  either;
- reads the response as a stream and abandons it at `MAX_JWKS_BYTES`, so an endpoint that answers with
  something enormous costs at most that much memory.

Keys that cannot verify a signature under the allowed algorithms — an encryption key (Keycloak publishes an
`RSA-OAEP` key beside its signing key), a symmetric `oct` key, a key carrying private material, a key whose
own `alg` is not allowed — are dropped when the set is read. A key id that appears twice is dropped too: which
of the two a token meant cannot be known.
"""

import asyncio
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

import httpx
import jwt
import structlog

from aep.common.clock import Clock
from aep.observability import counters

_log = structlog.get_logger(__name__)

CACHE_TTL = timedelta(minutes=10)
REFETCH_INTERVAL = timedelta(seconds=30)
FETCH_TIMEOUT_S = 5.0
MAX_JWKS_BYTES = 256 * 1024  # a key set is a few kilobytes; anything near this is not one

_ASYMMETRIC_KEY_TYPES = frozenset({"RSA", "EC", "OKP"})
_PRIVATE_MEMBERS = frozenset({"d", "p", "q", "dp", "dq", "qi", "oth", "k"})


class KeySetUnavailable(Exception):
    """No key set fetched recently enough to verify anything: the request fails closed."""


@dataclass(frozen=True, slots=True)
class SigningKey:
    kid: str
    algorithm: str  # the one algorithm this key verifies: its own `alg`, or the default for its type
    jwk: jwt.PyJWK


class KeySetProvider(Protocol):
    async def key_for(self, kid: str) -> SigningKey | None:
        """The signing key with this id, or None when the provider does not publish one.

        Raises `KeySetUnavailable` when there is no usable key set to look in.
        """
        ...


def parse_jwks(document: object, allowed_algorithms: frozenset[str]) -> dict[str, SigningKey]:
    """The usable signing keys of a JWKS document, by key id. Unusable keys are dropped, never guessed at."""
    if not isinstance(document, Mapping) or not isinstance(document.get("keys"), list):
        raise ValueError("not a JSON Web Key Set")
    found: dict[str, SigningKey] = {}
    duplicated: set[str] = set()
    for entry in document["keys"]:
        key = _signing_key(entry, allowed_algorithms)
        if key is None:
            continue
        if key.kid in found:
            duplicated.add(key.kid)
        found[key.kid] = key
    for kid in duplicated:
        del found[kid]
    return found


def _signing_key(entry: object, allowed_algorithms: frozenset[str]) -> SigningKey | None:
    if not isinstance(entry, Mapping):
        return None
    kid = entry.get("kid")
    if not isinstance(kid, str) or not kid:
        return None
    if entry.get("kty") not in _ASYMMETRIC_KEY_TYPES or _PRIVATE_MEMBERS & set(entry):
        return None
    if entry.get("use", "sig") != "sig":
        return None
    key_ops = entry.get("key_ops")
    if key_ops is not None and (not isinstance(key_ops, list) or "verify" not in key_ops):
        return None
    declared = entry.get("alg")
    if declared is not None and declared not in allowed_algorithms:
        return None
    try:
        jwk = jwt.PyJWK(dict(entry))
    except jwt.PyJWTError:
        return None
    if jwk.algorithm_name not in allowed_algorithms:
        return None
    return SigningKey(kid=kid, algorithm=jwk.algorithm_name, jwk=jwk)


class StaticJwksProvider:
    """A fixed key set: tests, and a deployment that pins its keys. Never refetches."""

    def __init__(self, document: Mapping[str, Any], allowed_algorithms: frozenset[str] | None = None) -> None:
        self._keys = parse_jwks(document, allowed_algorithms or frozenset({"RS256"}))

    async def key_for(self, kid: str) -> SigningKey | None:
        return self._keys.get(kid)


class HttpJwksProvider:
    def __init__(
        self,
        url: str,
        http: httpx.AsyncClient,
        clock: Clock,
        *,
        allowed_algorithms: frozenset[str],
        timeout_s: float = FETCH_TIMEOUT_S,
    ) -> None:
        self._url = url
        self._http = http
        self._clock = clock
        self._allowed = allowed_algorithms
        self._timeout_s = timeout_s
        self._keys: dict[str, SigningKey] | None = None
        self._fetched_at: datetime | None = None
        self._last_attempt_at: datetime | None = None
        # One fetch at a time: the tokens that arrive while one is in flight wait for its answer instead of
        # each starting their own.
        self._lock = asyncio.Lock()

    async def key_for(self, kid: str) -> SigningKey | None:
        keys = await self._current()
        if kid in keys:
            return keys[kid]
        return (await self._refetch_for(kid)).get(kid)

    def _fresh(self, now: datetime) -> dict[str, SigningKey] | None:
        if self._keys is not None and self._fetched_at is not None and now - self._fetched_at < CACHE_TTL:
            return self._keys
        return None

    def _may_fetch(self, now: datetime) -> bool:
        return self._last_attempt_at is None or now - self._last_attempt_at >= REFETCH_INTERVAL

    async def _current(self) -> dict[str, SigningKey]:
        keys = self._fresh(self._clock.now())
        if keys is not None:
            return keys
        async with self._lock:
            now = self._clock.now()
            keys = self._fresh(now)
            if keys is not None:  # fetched by the task that held the lock before us
                return keys
            if not self._may_fetch(now) or not await self._fetch(now):
                # An expired set is not used: a key the provider withdrew must stop verifying tokens.
                raise KeySetUnavailable
            assert self._keys is not None
            return self._keys

    async def _refetch_for(self, kid: str) -> dict[str, SigningKey]:
        async with self._lock:
            now = self._clock.now()
            keys = self._fresh(now) or {}
            if kid in keys or not self._may_fetch(now):
                return keys
            counters.inc("aep_auth_jwks_refetch_total")
            await self._fetch(now)
            # A failed refetch keeps the set that is still fresh; the token's key is simply not in it.
            return self._fresh(now) or keys

    async def _fetch(self, now: datetime) -> bool:
        self._last_attempt_at = now
        try:
            body = await self._read()
            keys = parse_jwks(json.loads(body), self._allowed)
            if not keys:
                raise ValueError("no usable signing key in the key set")
        except Exception as exc:
            # The class only: a message can carry the URL, and the URL is configuration, not a log value.
            _log.error("auth.jwks_fetch_failed", error=type(exc).__name__)
            counters.inc("aep_auth_jwks_fetch_failed_total")
            return False
        self._keys, self._fetched_at = keys, now
        return True

    async def _read(self) -> bytes:
        body = bytearray()
        # Uncompressed, and read as it arrives: a compressed body could expand past the cap in one chunk.
        headers = {"Accept-Encoding": "identity"}
        async with self._http.stream("GET", self._url, headers=headers, timeout=self._timeout_s) as response:
            response.raise_for_status()  # a redirect included: it is never followed
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise ValueError("key set sent compressed")
            async for chunk in response.aiter_raw():
                body.extend(chunk)
                if len(body) > MAX_JWKS_BYTES:
                    raise ValueError("key set too large")  # the rest is never read
        return bytes(body)
