"""Model profiles (02 §15): the rows of `control.model_profiles`, a cache of them, and the data-policy check.

A profile is what the platform asks for; the gateway's model group of the same name decides which provider
serves it. The repository keeps a profile for 60 seconds on the injected `Clock`: a profile changes by an
operator's command, and a minute is the longest a call can still use the old row.

The check is the one of 04 §9.3. A call's data classification must be one the profile allows *and* not above
the tenant's `max_classification_external`; and the residency part passes when the tenant's residency is
`any` (no requirement), the profile allows `any`, or it lists the tenant's region. A
violation is `model.policy_violation` — the gateway never tries another profile in its place.
"""

from collections import OrderedDict
from datetime import date, datetime, timedelta
from typing import Literal, Protocol, get_args

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.clock import Clock
from aep.common.errors import PlatformError
from aep.common.types import Classification, ContractModel, JsonValue
from aep.storage.engine import Engines
from aep.storage.session import platform_session
from aep.storage.tables import model_profiles

_log = structlog.get_logger(__name__)

PROFILE_CACHE_TTL = timedelta(seconds=60)
ANY_RESIDENCY = "any"
_RANK = {name: rank for rank, name in enumerate(get_args(Classification))}

ProfilePurpose = Literal["chat", "embedding", "rerank", "vision"]


class ModelProfile(ContractModel):
    name: str
    gateway_model: str  # the gateway's model group
    purpose: ProfilePurpose
    allowed_classifications: list[Classification]
    allowed_residencies: list[str]
    default_params: dict[str, JsonValue]  # temperature, max_tokens, timeout_s, query_prefix, document_prefix
    fallback_profile: str | None = None
    provider_model: str | None = None  # what the gateway is pinned to (02 §15)
    retires_on: date | None = None
    version: int = 1
    status: Literal["active", "disabled"] = "active"
    updated_at: datetime | None = None


class TenantModelPolicy(ContractModel):
    """What a tenant's own settings say about the models its data may reach."""

    max_classification_external: Classification
    data_residency: str


class TenantPolicyReader(Protocol):
    """The tenant's policy, or None for the platform itself (`_platform`), which has no tenant row and so no
    ceiling of its own: a call the platform makes for itself is checked against the profile only."""

    async def read(self, tenant_id: str) -> TenantModelPolicy | None: ...


class ProfileLoader(Protocol):
    async def load(self, name: str) -> ModelProfile | None: ...


class DatabaseProfileLoader:
    def __init__(self, engines: Engines) -> None:
        self._engines = engines

    async def load(self, name: str) -> ModelProfile | None:
        # A platform table, readable by the request path's role and holding no tenant's data.
        async with platform_session(self._engines) as conn:
            return await read_profile(conn, name)


async def read_profile(conn: AsyncConnection, name: str) -> ModelProfile | None:
    row = (await conn.execute(select(model_profiles).where(model_profiles.c.name == name))).mappings().first()
    return None if row is None else ModelProfile.model_validate(dict(row))


class ProfileRepository:
    def __init__(self, loader: ProfileLoader, clock: Clock) -> None:
        self._loader = loader
        self._clock = clock
        self._entries: OrderedDict[str, tuple[ModelProfile | None, datetime]] = OrderedDict()

    async def get(self, name: str) -> ModelProfile:
        """The active profile `name`. One that does not exist or is disabled is `model.policy_violation`:
        there is no permitted profile, and nothing else is tried."""
        profile = await self._find(name)
        if profile is None or profile.status != "active":
            raise PlatformError("model.policy_violation", details={"profile": name, "reason": "unavailable"})
        return profile

    def invalidate(self, name: str | None = None) -> None:
        if name is None:
            self._entries.clear()
        else:
            self._entries.pop(name, None)

    async def _find(self, name: str) -> ModelProfile | None:
        now = self._clock.now()
        entry = self._entries.get(name)
        if entry is not None and now - entry[1] < PROFILE_CACHE_TTL:
            return entry[0]
        try:
            profile = await self._loader.load(name)
        except Exception as exc:  # a row that cannot be read or does not validate
            _log.error("model.profile_load_failed", profile=name, error=type(exc).__name__)
            raise PlatformError("model.unavailable", details={"dependency": "profiles"}) from None
        self._entries[name] = (profile, now)
        self._entries.move_to_end(name)
        while len(self._entries) > 256:
            self._entries.popitem(last=False)
        return profile


def check_policy(
    profile: ModelProfile, classification: Classification, policy: TenantModelPolicy | None
) -> None:
    """Raise `model.policy_violation` unless this profile may receive data of this classification for this
    tenant. A tenant whose residency is `any` has no residency requirement (04 §5.1) and passes any
    profile."""

    def refuse(reason: str) -> PlatformError:
        return PlatformError("model.policy_violation", details={"profile": profile.name, "reason": reason})

    if classification not in profile.allowed_classifications:
        raise refuse("classification_not_allowed_for_profile")
    if policy is None:
        return
    if _RANK[classification] > _RANK[policy.max_classification_external]:
        raise refuse("classification_above_tenant_ceiling")
    if (
        policy.data_residency != ANY_RESIDENCY
        and ANY_RESIDENCY not in profile.allowed_residencies
        and policy.data_residency not in profile.allowed_residencies
    ):
        raise refuse("residency_not_allowed")
