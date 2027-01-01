"""`TokenFactory`: RS256 tokens shaped exactly like the development realm's (00-plan §4, 04 §2.2, §3.8).

The shapes were read from the running Keycloak 26.8.4 (`make aep-token USER=alice CLAIMS=1`, `USER=heidi
ORG=globex`, `CLIENT=kb-sync-acme`):

- a person's token carries roles and groups **only** inside `organization.<alias>` — `realm_access.roles`
  and `groups` — and nothing at the top; `auth_time` from the sign-in; `typ: Bearer`; no `client_id`;
- a machine's token has `client_id == azp`, a top-level `roles` claim from the client's own mapper, a single
  `aud`, Keycloak's `clientHost` and `clientAddress`, and **no** `organization`, `preferred_username` or
  `auth_time` claim.

The subject ids, e-mail addresses and memberships are the realm file's (`deploy/keycloak/aep-realm.json`,
`bootstrap.py`); a unit test compares them. Every test helper that builds a principal goes through this
factory, so no test can construct roles the real claim shape could not carry.

One RSA key per test session (`jwks()` publishes it); an attacker's key for the tests that forge.
"""

import functools
from collections.abc import Mapping, Sequence
from typing import Any, Final

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

from aep.common.clock import Clock
from tests.support.determinism import FixedClock

ISSUER: Final = "http://localhost:8180/realms/aep"  # Settings.auth_issuer's default
AUDIENCE: Final = "aep-api"
KID: Final = "test-signing-key-1"
TOKEN_LIFETIME_S: Final = 300  # the realm's access-token lifespan (04 §2.1)
DEFAULT_CLIENT: Final = "aep-portal"
SERVICE_SUBJECTS: Final = {"kb-sync-acme": "d27dcdcb-af9c-4071-a683-792cdfc145f7"}

ORGANIZATION_IDS: Final = {
    "acme": "52541780-e0b1-4ec5-80fd-ac874335bbf0",
    "globex": "060d8750-87bf-4481-9736-2eb7863afa15",
}

# bootstrap.py ROLE_GROUPS: one group per realm role, at the same path in every organization.
ROLE_GROUPS: Final = {
    "employee": "/staff",
    "hr_staff": "/hr/staff",
    "procurement_requester": "/procurement/requesters",
    "approver": "/approvals/approvers",
    "collections_analyst": "/collections/analysts",
    "collections_team_lead": "/collections/team_leads",
    "collections_manager": "/collections/managers",
    "data_steward": "/data/stewards",
    "tenant_admin": "/administration/tenant_admins",
    "access_admin": "/administration/access_admins",
    "auditor": "/audit/auditors",
    "platform_admin": "/operators/platform_admins",
    "registry_approver": "/operators/registry_approvers",
    "usecase_owner": "/usecases/owners",
}

_ADMINS = ("employee", "platform_admin", "registry_approver", "tenant_admin", "access_admin")


class DevUser:
    def __init__(self, subject: str, memberships: Mapping[str, tuple[tuple[str, ...], str | None]]) -> None:
        self.subject = subject
        self.memberships = dict(memberships)  # alias -> (roles, team)


# 04 §2.4, as the realm file and bootstrap.py have them.
USERS: Final[dict[str, DevUser]] = {
    "alice": DevUser(
        "094a665b-68f5-4654-aec7-d3cffbb77d5e",
        {
            "acme": (
                ("employee", "collections_analyst", "procurement_requester", "data_steward"),
                "early_stage",
            )
        },
    ),
    "bob": DevUser(
        "ae966d70-57dd-4209-924a-589f443025a6",
        {"acme": (("employee", "collections_team_lead", "approver", "data_steward"), "late_stage")},
    ),
    "carol": DevUser("0089c6dd-b740-47d8-85c9-78336aa12bf6", {"acme": ((*_ADMINS, "auditor"), None)}),
    "erin": DevUser(
        "71f40b8a-c383-4e37-8744-436572dfd78b",
        {"acme": (("employee", "hr_staff", "collections_manager"), None)},
    ),
    "frank": DevUser("f1597e5c-c098-4fc8-a181-e97e8d585e14", {"acme": (_ADMINS, None)}),
    "dave": DevUser("4fe5fbf5-06b4-434c-b481-9db1ee1cb403", {"globex": (("employee",), None)}),
    "grace": DevUser(
        "656e97a8-c7bf-4a39-9564-09c94761b932",
        {"globex": (("employee", "tenant_admin", "access_admin", "platform_admin"), None)},
    ),
    "olga": DevUser("dfbabd72-cfca-43ec-9adb-88ad47a337c5", {"acme": (("employee", "usecase_owner"), None)}),
    "heidi": DevUser(
        "91257613-9474-49c7-8362-3004c7cb8756",
        {
            "acme": (("employee",), None),
            "globex": (("employee", "hr_staff", "procurement_requester"), None),
        },
    ),
}

EMAIL_DOMAINS: Final = {"dave": "globex.example", "grace": "globex.example"}


@functools.cache
def signing_key() -> RSAPrivateKey:
    """The session's key: generated once, published by `TokenFactory.jwks()`."""
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@functools.cache
def attacker_key() -> RSAPrivateKey:
    """A key nobody published: what a forger signs with."""
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def organization_entry(alias: str, roles: Sequence[str], team: str | None = None) -> dict[str, Any]:
    """One organization's entry, as Keycloak's two organization mappers write it (04 §2.1)."""
    groups = [ROLE_GROUPS[role] for role in roles]
    if team:
        groups.insert(0, f"/teams/{team}")
    organization_id = ORGANIZATION_IDS.get(alias, "00000000-0000-0000-0000-000000000000")
    return {"id": organization_id, "groups": groups, "realm_access": {"roles": list(roles)}}


class TokenFactory:
    def __init__(self, clock: Clock | None = None) -> None:
        self.clock: Clock = clock or FixedClock()

    # --- keys ---------------------------------------------------------------------------------------------

    @staticmethod
    def jwks() -> dict[str, Any]:
        """The key set that verifies what this factory mints, as Keycloak publishes one."""
        public = jwt.algorithms.RSAAlgorithm.to_jwk(signing_key().public_key(), as_dict=True)
        return {"keys": [{**public, "kid": KID, "use": "sig", "alg": "RS256"}]}

    # --- payloads ----------------------------------------------------------------------------------------

    def _times(self) -> dict[str, int]:
        now = int(self.clock.now().timestamp())
        return {"exp": now + TOKEN_LIFETIME_S, "iat": now, "auth_time": now}

    def claims(
        self, user: str = "alice", org: str | Sequence[str] | None = None, **overrides: Any
    ) -> dict[str, Any]:
        """A person's payload. `org` names the organization(s) the token is for — `heidi` must be given one.

        An override replaces a claim; an override of `None` removes it (`auth_time=None`: no such claim).
        """
        person = USERS[user]
        aliases = [org] if isinstance(org, str) else list(org or person.memberships)
        if len(person.memberships) > 1 and org is None:
            raise ValueError(f"{user} is a member of several organizations: name one with org=")
        organization = {}
        for alias in aliases:
            roles, team = person.memberships.get(alias, ((), None))
            # Keycloak names an organization one is not a member of with no claim at all (04 §2.1).
            if alias in person.memberships:
                organization[alias] = organization_entry(alias, roles, team)
        payload: dict[str, Any] = {
            **self._times(),
            "jti": f"onrtac:{user}-{self.clock.now().timestamp():.0f}",
            "iss": ISSUER,
            "aud": ["collections-api", AUDIENCE],
            "sub": person.subject,
            "typ": "Bearer",
            "azp": DEFAULT_CLIENT,
            "sid": f"session-{user}",
            "scope": "openid organization aep email profile",
            "email_verified": True,
            "name": f"{user.title()} Test",
            "preferred_username": user,
            "given_name": user.title(),
            "family_name": "Test",
            "email": f"{user}@{EMAIL_DOMAINS.get(user, 'acme.example')}",
        }
        if organization:
            payload["organization"] = organization
        return _apply(payload, overrides)

    def service_claims(
        self,
        client_id: str = "kb-sync-acme",
        roles: Sequence[str] = ("knowledge_publisher",),
        **overrides: Any,
    ) -> dict[str, Any]:
        """A machine's payload: the client-credentials token of `client_id` (04 §3.8)."""
        now = self._times()
        del now["auth_time"]  # a client-credentials token records no sign-in
        payload: dict[str, Any] = {
            **now,
            "jti": f"trrtcc:{client_id}-{self.clock.now().timestamp():.0f}",
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": SERVICE_SUBJECTS.get(client_id, f"service-account-{client_id}"),
            "typ": "Bearer",
            "azp": client_id,
            "scope": "",
            "clientHost": "192.0.2.10",
            "roles": list(roles),
            "clientAddress": "192.0.2.10",
            "client_id": client_id,
        }
        return _apply(payload, overrides)

    # --- tokens ------------------------------------------------------------------------------------------

    def mint(self, user: str = "alice", org: str | Sequence[str] | None = None, **overrides: Any) -> str:
        return self.sign(self.claims(user, org, **overrides))

    def mint_service(
        self,
        client_id: str = "kb-sync-acme",
        roles: Sequence[str] = ("knowledge_publisher",),
        **overrides: Any,
    ) -> str:
        return self.sign(self.service_claims(client_id, roles, **overrides))

    @staticmethod
    def sign(
        payload: Mapping[str, Any],
        *,
        key: Any = None,
        algorithm: str = "RS256",
        headers: Mapping[str, Any] | None = None,
    ) -> str:
        """Sign any payload — the tampering tests' entry point. Keycloak's header: `alg`, `typ: JWT`, `kid`.

        A header given as `None` is left out (`headers={"kid": None}`: a token with no key id).
        """
        header: dict[str, Any] = {"typ": "JWT", "kid": KID}
        for name, value in (headers or {}).items():
            if value is None:
                header.pop(name, None)
            else:
                header[name] = value
        if "typ" not in header:
            header["typ"] = None  # PyJWT adds `typ: JWT` unless told to leave it out
        signing = key if key is not None or algorithm == "none" else signing_key()
        return jwt.encode(dict(payload), signing, algorithm=algorithm, headers=header)


def _apply(payload: dict[str, Any], overrides: Mapping[str, Any]) -> dict[str, Any]:
    for name, value in overrides.items():
        if value is None:
            payload.pop(name, None)
        else:
            payload[name] = value
    return payload


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
