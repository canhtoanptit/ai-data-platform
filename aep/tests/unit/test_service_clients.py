"""Check 7 of 04 §3.1 — which list the token's `azp` is on decides the kind of caller (02 §21.5)."""

from typing import Any

import pytest
from structlog.testing import capture_logs

from aep.auth import service_clients as module
from aep.auth.service_clients import ServiceClient, ServiceClientRegistry
from aep.auth.verifier import VerifiedClaims, claims_from_payload
from aep.common.errors import PlatformError
from tests.support.determinism import FixedClock
from tests.support.fakes import FakeServiceClientLoader
from tests.support.tokens import TokenFactory

pytestmark = pytest.mark.unit

KB_SYNC = ServiceClient(client_id="kb-sync-acme", tenant_id="acme", status="active")


def _registry(*clients: ServiceClient) -> tuple[ServiceClientRegistry, FakeServiceClientLoader, FixedClock]:
    clock = FixedClock()
    loader = FakeServiceClientLoader(*clients)
    registry = ServiceClientRegistry(
        loader, clock, allowed_clients=["aep-portal", "aep-console", "aep-dev-cli"], cache_seconds=30
    )
    return registry, loader, clock


def _person(**overrides: Any) -> VerifiedClaims:
    return claims_from_payload(TokenFactory().claims("alice", **overrides))


def _machine(client_id: str = "kb-sync-acme", **overrides: Any) -> VerifiedClaims:
    return claims_from_payload(TokenFactory().service_claims(client_id, **overrides))


async def _refused(registry: ServiceClientRegistry, claims: VerifiedClaims) -> str:
    with pytest.raises(PlatformError) as refused:
        await registry.classify(claims)
    assert refused.value.code == "auth.invalid_token"
    return str(refused.value.details["reason"])


async def test_the_list_decides() -> None:
    registry, _, _ = _registry(KB_SYNC)
    assert await registry.classify(_person()) == "user"
    assert await registry.classify(_person(azp="aep-console")) == "user"
    assert await registry.classify(_machine()) == "service"
    # A person's token that carries `client_id` is still a person's: the list decides, not the shape.
    assert await registry.classify(_person(client_id="aep-portal")) == "user"
    # A machine's token with a `preferred_username` (some providers add one) is still a machine's.
    assert await registry.classify(_machine(preferred_username="service-account-kb-sync-acme")) == "service"


async def test_refusals_are_client_not_allowed() -> None:
    registry, _, _ = _registry(KB_SYNC)
    assert await _refused(registry, _person(azp=None)) == "client_not_allowed"
    assert await _refused(registry, _person(azp="unknown-app")) == "client_not_allowed"
    assert await _refused(registry, _person(azp="kb-sync-acme")) == "client_not_allowed"  # no client_id
    other_client_id = claims_from_payload({**TokenFactory().service_claims(), "client_id": "kb-sync-other"})
    assert await _refused(registry, other_client_id) == "client_not_allowed"
    assert await _refused(registry, _machine("kb-sync-unknown")) == "client_not_allowed"
    assert await _refused(registry, _person(azp="Not A Client Id")) == "client_not_allowed"


async def test_a_client_on_both_lists_is_refused() -> None:
    portal = ServiceClient(client_id="aep-portal", tenant_id="acme", status="active")
    registry, _, _ = _registry(portal)
    with capture_logs() as logs:
        assert await _refused(registry, _person()) == "client_not_allowed"
    assert any(log["event"] == "auth.client_on_both_lists" and log["log_level"] == "error" for log in logs)


async def test_a_disabled_client_is_still_a_machine_here() -> None:
    disabled = ServiceClient(client_id="kb-sync-acme", tenant_id="acme", status="disabled")
    registry, _, _ = _registry(disabled)
    assert await registry.classify(_machine()) == "service"  # refused as locked after the tenant is known


async def test_lookups_are_cached_for_the_lock_cache_time() -> None:
    registry, loader, clock = _registry(KB_SYNC)
    for _ in range(3):
        await registry.lookup("kb-sync-acme")
        await registry.lookup("aep-portal")  # an absent row is cached too
    assert loader.loads == ["kb-sync-acme", "aep-portal"]
    loader.clients["kb-sync-acme"] = KB_SYNC.model_copy(update={"status": "disabled"})
    clock.advance(seconds=29)
    assert (await registry.lookup("kb-sync-acme")).status == "active"  # type: ignore[union-attr]
    clock.advance(seconds=1)
    assert (await registry.lookup("kb-sync-acme")).status == "disabled"  # type: ignore[union-attr]
    registry.invalidate("kb-sync-acme")
    registry.invalidate()
    await registry.lookup("kb-sync-acme")
    assert loader.loads.count("kb-sync-acme") == 3
    assert await registry.lookup("UPPER") is None and "UPPER" not in loader.loads


async def test_the_cache_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "MAX_CACHED_CLIENTS", 2)
    registry, loader, _ = _registry()
    for client_id in ("aa", "bb", "cc", "aa"):
        await registry.lookup(client_id)
    assert loader.loads == ["aa", "bb", "cc", "aa"]
