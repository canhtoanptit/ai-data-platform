"""Bearer-token verification: the six cryptographic and claim checks of 04 §3.1, in the document's order.

1. The header's `alg` is in `AEP_AUTH_ALGORITHMS` — asymmetric only, so neither `none` nor an HMAC keyed with
   the provider's public key can pass. The algorithm is never taken from the token: the allow-list is fixed by
   configuration, and the key must be one published for that very algorithm.
2. The signature verifies against the provider's key with the header's `kid` (a missing `kid` is refused; an
   unknown one makes the key set refetch once, rate-limited, `aep.auth.jwks`). A token that names a key URL
   or carries a key (`jku`, `x5u`, `jwk`, `x5c`) is refused outright, and so is a critical extension.
3. `iss` equals `AEP_AUTH_ISSUER` exactly.
4. `aud` contains `AEP_AUTH_AUDIENCE`.
5. `exp` is in the future, and `iat` — and `nbf` when present — not in the future, each with
   `AEP_AUTH_LEEWAY_SECONDS` of tolerance.
6. `sub` is present and not empty, and the token is an access token: Keycloak's `typ` claim `Bearer`, or the
   RFC 9068 header type `at+jwt`. An ID token or a transaction token is refused even where its audience would
   pass.

Check 7, the calling client, is `ServiceClientRegistry.classify` (`aep.auth.service_clients`).

Steps 1-4 use PyJWT (`jwt.decode` with the allow-list, the audience, the issuer and the required claims). The
time checks of step 5 are made here, from the injected `Clock`, because PyJWT reads the system clock (plan
rule 13); they are the same comparisons PyJWT makes, and stricter about the claim's type.

Before any of them the token must be canonical — three non-empty base64url segments, no padding — and every
time claim (`exp`, `iat`, `nbf`, `auth_time`) a finite number of seconds within the range of a `datetime`.

Every failure raises `PlatformError("auth.invalid_token")` whose `details["reason"]` is a code — for the audit
event only. The token, and the values of its claims, are never logged or put in an error. When no usable key
set can be had, the token cannot be checked at all: that is `PlatformError("auth.unavailable")` (dependency
`keys`), a `503`, not a refusal of the token.
"""

import math
import re
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any, Final, NoReturn

import jwt
from jwt.exceptions import InvalidJTIError, InvalidSubjectError
from pydantic import Field, JsonValue, TypeAdapter, ValidationError

from aep.auth.jwks import KeySetProvider, KeySetUnavailable
from aep.common.clock import Clock
from aep.common.errors import PlatformError
from aep.common.settings import ASYMMETRIC_ALGORITHMS
from aep.common.types import ContractModel

# A Keycloak access token is a few kilobytes even for a member of many groups. Anything far larger is not
# one, and is refused before it is decoded.
MAX_TOKEN_CHARS: Final = 16 * 1024

REQUIRED_CLAIMS: Final = ["exp", "iat", "sub", "iss", "aud"]

# A compact JWS as an issuer writes one: three non-empty base64url segments, no padding, nothing else. A token
# that is not canonical is refused before any part of it is decoded.
CANONICAL_TOKEN: Final = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")

# The time claims a token may carry, as seconds since the epoch: from 1970 to the last second a `datetime` can
# hold. Outside it a value cannot be a real time, and converting it would raise instead of refusing.
MIN_TIMESTAMP: Final = 0
MAX_TIMESTAMP: Final = 253_402_300_799  # 9999-12-31T23:59:59Z
TIME_CLAIMS: Final = ("exp", "iat", "nbf", "auth_time")

# Header parameters with which a token would choose the key that verifies it (RFC 8725 §3.10), and the
# critical-extension mechanism, which this verifier supports for no extension.
FORBIDDEN_HEADER_PARAMETERS: Final = frozenset({"jku", "x5u", "jwk", "x5c", "crit", "b64"})

# What marks an access token: Keycloak's own claim, or the RFC 9068 media type in the header.
ACCESS_TOKEN_CLAIM_TYPE: Final = "Bearer"
ACCESS_TOKEN_HEADER_TYPES: Final = frozenset({"at+jwt", "application/at+jwt"})
GENERIC_HEADER_TYPES: Final = frozenset({"jwt", "application/jwt"})

_CLAIMS = TypeAdapter(dict[str, JsonValue])


class VerifiedClaims(ContractModel):
    """A token that passed the six checks: the claims the platform reads by name, and the whole payload.

    `claims` is the verified payload, for the claims whose names are configured (`AEP_AUTH_TENANT_CLAIM`,
    `AEP_AUTH_ROLES_CLAIM`, `AEP_AUTH_ATTRIBUTE_CLAIMS`). It is kept out of `repr` so that logging the model
    by mistake does not log the token's contents.
    """

    subject: str
    authorized_party: str | None = None  # `azp`
    client_id: str | None = None  # `client_id`: set by Keycloak on a client-credentials token only
    token_id: str | None = None  # `jti`
    issued_at: datetime
    expires_at: datetime
    auth_time: datetime | None = None
    username: str | None = None  # `preferred_username`
    email: str | None = None
    email_verified: bool = False
    scopes: frozenset[str] = frozenset()
    claims: dict[str, JsonValue] = Field(default_factory=dict, repr=False)


def reject(reason: str) -> NoReturn:
    """Refuse the token. `reason` reaches the audit event and the log, never the response body."""
    raise PlatformError("auth.invalid_token", details={"reason": reason})


def keys_unavailable() -> NoReturn:
    """No usable key set: the platform cannot check the token, which is not the token being invalid."""
    raise PlatformError("auth.unavailable", details={"dependency": "keys"})


def _is_number(value: object) -> bool:
    # bool is an int to Python and is not a time.
    return isinstance(value, int | float) and not isinstance(value, bool)


def _is_time(value: object) -> bool:
    # NaN and infinities compare false with everything and would make an expiry check pass; a value beyond the
    # range a datetime holds would raise where it is converted.
    return (
        _is_number(value)
        and math.isfinite(value)  # type: ignore[arg-type]
        and MIN_TIMESTAMP <= value <= MAX_TIMESTAMP  # type: ignore[operator]
    )


def _timestamp(value: float) -> datetime:
    return datetime.fromtimestamp(value, UTC)


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def parse_auth_time(value: object) -> datetime | None:
    """The `auth_time` claim as a UTC datetime; None when absent or not an integer — never `iat`, never now.

    A decision that needs a recent sign-in treats None as too old, so a missing claim fails closed. An integer
    outside the range of a time gives None here; the verifier refuses such a token before it gets this far.
    """
    if not isinstance(value, int) or isinstance(value, bool) or not _is_time(value):
        return None
    return _timestamp(value)


def claims_from_payload(payload: Mapping[str, JsonValue]) -> VerifiedClaims:
    """The typed view of a payload that has passed every check of `TokenVerifier.verify`.

    Pure; called by the verifier after the checks and by test helpers that build a principal without HTTP. It
    raises nothing but the verifier's own refusal: whatever it cannot read is `bad_claim`.
    """
    exp, iat, sub = payload.get("exp"), payload.get("iat"), payload.get("sub")
    if not _is_time(exp) or not _is_time(iat) or not isinstance(sub, str):
        reject("bad_claim")
    assert isinstance(exp, int | float) and isinstance(iat, int | float)
    scope = payload.get("scope")
    try:
        return VerifiedClaims(
            subject=sub,
            authorized_party=_optional_str(payload.get("azp")),
            client_id=_optional_str(payload.get("client_id")),
            token_id=_optional_str(payload.get("jti")),
            issued_at=_timestamp(iat),
            expires_at=_timestamp(exp),
            auth_time=parse_auth_time(payload.get("auth_time")),
            username=_optional_str(payload.get("preferred_username")),
            email=_optional_str(payload.get("email")),
            email_verified=payload.get("email_verified") is True,
            scopes=frozenset(scope.split()) if isinstance(scope, str) else frozenset(),
            claims=dict(payload),
        )
    except (ValueError, OverflowError, OSError):  # ValidationError is a ValueError
        reject("bad_claim")


class TokenVerifier:
    def __init__(
        self,
        keys: KeySetProvider,
        *,
        issuer: str,
        audience: str,
        algorithms: Iterable[str],
        leeway_seconds: int,
        clock: Clock,
    ) -> None:
        allowed = frozenset(algorithms)
        if not allowed or not allowed <= ASYMMETRIC_ALGORITHMS:
            # Settings.validate_for_env() refuses this at start-up; a verifier built otherwise refuses too.
            raise ValueError("a token verifier accepts asymmetric signature algorithms only")
        if not issuer or not audience:
            raise ValueError("a token verifier needs an issuer and an audience")
        self._keys = keys
        self._issuer = issuer
        self._audience = audience
        self._algorithms = sorted(allowed)
        self._leeway = leeway_seconds
        self._clock = clock

    async def verify(self, token: str) -> VerifiedClaims:
        if len(token) > MAX_TOKEN_CHARS or CANONICAL_TOKEN.fullmatch(token) is None:
            reject("malformed")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            reject("malformed")

        # 1. The algorithm, against the configured list — before any key is looked up.
        alg = header.get("alg")
        if not isinstance(alg, str) or alg not in self._algorithms:
            reject("bad_algorithm")
        if FORBIDDEN_HEADER_PARAMETERS & set(header):
            reject("bad_header")

        # 2. The key the provider published under the token's `kid`, then the signature.
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            reject("missing_kid")
        try:
            key = await self._keys.key_for(kid)
        except KeySetUnavailable:
            keys_unavailable()
        if key is None:
            reject("unknown_kid")
        if key.algorithm != alg:
            # The key with that id was published for another algorithm: it does not verify this token.
            reject("bad_signature")

        payload = self._decode(token, key.jwk)

        # 5. Time, from the injected clock.
        self._check_times(payload)

        # 6. The subject, and that this is an access token.
        sub = payload.get("sub")
        if not isinstance(sub, str) or not sub.strip():
            reject("missing_sub")
        if not _is_access_token(header, payload):
            reject("wrong_token_type")

        try:
            claims = _CLAIMS.validate_python(payload)
        except ValidationError:
            reject("malformed")
        return claims_from_payload(claims)

    def _decode(self, token: str, key: jwt.PyJWK) -> dict[str, Any]:
        """Checks 2 (the signature), 3 and 4, and the presence of the required claims, by PyJWT."""
        try:
            return jwt.decode(
                token,
                key,
                algorithms=self._algorithms,
                audience=self._audience,
                issuer=self._issuer,
                options={
                    "require": REQUIRED_CLAIMS,
                    "verify_signature": True,
                    "verify_iss": True,
                    "verify_aud": True,
                    "strict_aud": False,  # `aud` may be a list that contains the audience (04 §3.1 check 4)
                    "verify_sub": True,
                    "verify_jti": True,
                    # Made in _check_times from the injected clock: PyJWT would read the system clock.
                    "verify_exp": False,
                    "verify_iat": False,
                    "verify_nbf": False,
                    # A provider key below 2048 bits does not verify anything.
                    "enforce_minimum_key_length": True,
                },
            )
        except jwt.InvalidSignatureError:
            reject("bad_signature")
        except jwt.InvalidIssuerError:
            reject("wrong_issuer")
        except jwt.InvalidAudienceError:
            reject("wrong_audience")
        except jwt.MissingRequiredClaimError:
            reject("missing_claim")
        except jwt.InvalidAlgorithmError:
            reject("bad_algorithm")
        except jwt.InvalidKeyError:
            reject("bad_signature")
        except (InvalidSubjectError, InvalidJTIError):
            reject("bad_claim")
        except jwt.PyJWTError:
            reject("malformed")

    def _check_times(self, payload: Mapping[str, Any]) -> None:
        now = self._clock.now().timestamp()
        exp, iat, nbf = payload["exp"], payload["iat"], payload.get("nbf")
        if not _is_time(exp) or not _is_time(iat) or ("nbf" in payload and not _is_time(nbf)):
            reject("bad_claim")
        auth_time = payload.get("auth_time")
        if _is_number(auth_time) and not _is_time(auth_time):
            # A number that cannot be a time; a value of another type is simply no `auth_time` (02 §3.1).
            reject("bad_claim")
        if exp <= now - self._leeway:
            reject("expired")
        if iat > now + self._leeway:
            reject("issued_in_future")
        if nbf is not None and nbf > now + self._leeway:
            reject("not_yet_valid")


def _is_access_token(header: Mapping[str, Any], payload: Mapping[str, Any]) -> bool:
    claim_type = payload.get("typ")
    if claim_type is not None and claim_type != ACCESS_TOKEN_CLAIM_TYPE:
        return False  # Keycloak's `ID`, `Refresh`, `Logout`, …: whatever the header says
    header_type = header.get("typ")
    if header_type is not None:
        if not isinstance(header_type, str):
            return False
        normalised = header_type.lower()
        if normalised in ACCESS_TOKEN_HEADER_TYPES:
            return True
        if normalised not in GENERIC_HEADER_TYPES:
            return False  # `txntoken+jwt`, `logout+jwt`, …: a token of another kind
    return claim_type == ACCESS_TOKEN_CLAIM_TYPE
