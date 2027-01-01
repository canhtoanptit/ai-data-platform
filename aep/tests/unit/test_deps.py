"""The request path of 05 §2.1 with every database port replaced by an in-memory one (no I/O).

The security tests drive the same path against the real database; these pin the order of the steps, what is
counted and audited at each refusal — and when the audit event is written —, what a dependency that cannot be
reached answers, and the token's lifetime in the request context.
"""

import asyncio
import json
import random
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from fastapi import Depends, Request
from pydantic import SecretStr
from structlog.testing import capture_logs

from aep.api.deps import CtxDep, metric_reason, require_permission
from aep.api.main import create_app
from aep.auth.context import PLATFORM_ACTOR, actor_chain, current_token, effective_budget
from aep.auth.denials import MAX_LIVE_KEYS, Denial, DenialAuditor
from aep.auth.jwks import HttpJwksProvider, KeySetProvider, StaticJwksProvider
from aep.auth.locks import LockCheck
from aep.auth.principal import IdentityRules
from aep.auth.service_clients import ServiceClient, ServiceClientRegistry
from aep.auth.subjects import SubjectRegistry
from aep.auth.tenant import TenantResolver
from aep.auth.tenant_settings import TenantSettingsCache
from aep.auth.verifier import TokenVerifier
from aep.common.errors import PlatformError
from aep.common.routing_types import IntentResult
from aep.common.settings import Settings
from aep.common.types import ExecutionBudget, RequestContext, TenantSettings
from aep.memory.context_window import ConversationContext
from aep.models.fake import FakeModelGateway
from aep.observability import counters
from aep.observability.audit import AuditEmitter, AuditEvent
from aep.policies.denials import DenialFolder
from aep.policies.models import PolicyResource
from aep.policies.permissions import PermissionResolver
from aep.policies.resources import platform_resource
from aep.registry.installer import build_registry
from aep.registry.snapshot import RegistryCache, RegistrySnapshot
from aep.runtime.container import (
    Container,
    build_administration,
    build_container,
    build_invoker,
    build_orchestration,
    build_request_stage,
    tenant_cache,
    valkey_client,
)
from aep.storage.engine import Engines
from aep.storage.outbox import Outbox
from aep.storage.repositories.admin import AdminStore
from tests.support.context import make_ctx
from tests.support.determinism import FixedClock
from tests.support.fakes import (
    FakeBindingReader,
    FakeLockLoader,
    FakeServiceClientLoader,
    FakeSnapshotSource,
    FakeSubjectWriter,
    FakeTenantReader,
    RecordingDenialSink,
    tenant_row,
)
from tests.support.policy import MemoryDecisionEventSink, static_policy
from tests.support.tokens import TokenFactory, bearer

pytestmark = pytest.mark.unit

NOWHERE = "postgresql+asyncpg://nobody:nothing@127.0.0.1:1/none"
ALICE = "094a665b-68f5-4654-aec7-d3cffbb77d5e"


class _NoUnderstanding:
    """The classifier, for a test that routes nothing: a unit test of authentication never reaches it."""

    async def understand(self, ctx: RequestContext, text: str, window: ConversationContext) -> IntentResult:
        raise AssertionError("these tests classify nothing")


class GatedSink(RecordingDenialSink):
    """Holds every write until `gate` is set: a request that waited for its audit event would hang."""

    def __init__(self) -> None:
        super().__init__()
        self.gate = asyncio.Event()

    async def write(self, event: AuditEvent) -> None:
        await self.gate.wait()
        await super().write(event)


class World:
    """A container on fakes, and handles on each fake."""

    def __init__(
        self,
        settings: Settings,
        *,
        keys: KeySetProvider | None = None,
        sink: RecordingDenialSink | None = None,
    ) -> None:
        self.clock = FixedClock()
        self.tokens = TokenFactory(self.clock)
        self.settings = settings.model_copy(
            update={"db_runtime_url": NOWHERE, "db_control_url": NOWHERE, "db_ops_url": NOWHERE}
        )
        engines = Engines(self.settings)
        self.tenant_rows = FakeTenantReader(
            tenant_row("acme", display_name="Acme Finance"), tenant_row("globex")
        )
        self.clients = FakeServiceClientLoader(
            ServiceClient(client_id="kb-sync-acme", tenant_id="acme", status="active")
        )
        self.locks = FakeLockLoader({"acme": set(), "globex": set()})
        self.writer = FakeSubjectWriter()
        self.audit = sink or RecordingDenialSink()
        self.denials = DenialAuditor(self.audit, self.clock)
        verifier = TokenVerifier(
            keys or StaticJwksProvider(TokenFactory.jwks()),
            issuer=self.settings.auth_issuer,
            audience=self.settings.auth_audience,
            algorithms=self.settings.auth_algorithms,
            leeway_seconds=30,
            clock=self.clock,
        )
        registry = ServiceClientRegistry(
            self.clients, self.clock, allowed_clients=self.settings.auth_allowed_clients, cache_seconds=30
        )
        tenants = TenantSettingsCache(self.tenant_rows, self.clock)
        audit = AuditEmitter(engines, clock=self.clock)
        self.bindings = FakeBindingReader()
        # The registry's own parts are built as in production; only the snapshot source is a fake.
        self.registry = build_registry(engines, self.settings, self.clock, audit)
        self.registry.cache = RegistryCache(FakeSnapshotSource(RegistrySnapshot(1, [], [])), self.clock)
        locks = LockCheck(self.locks, self.clock, cache_seconds=30)
        permissions = PermissionResolver(self.bindings, self.clock, self.settings)
        # The decision point is the static rendering of the baseline (AEP_ENV=test), recording in memory.
        policy, policy_revision, self.decisions = static_policy(self.settings, self.clock, permissions)
        admin = AdminStore(engines)
        administration = build_administration(
            admin,
            self.settings,
            self.clock,
            audit,
            self.registry,
            policy=policy,
            permissions=permissions,
            tenants=tenants,
            locks=locks,
            service_clients=registry,
        )
        # Nothing listens on port 1: a unit test makes no network call, and the client connects lazily.
        valkey = valkey_client("redis://localhost:1/0")
        invoker = build_invoker(
            self.settings, engines, self.clock, audit, self.registry.cache, policy, valkey
        )
        background = asyncio.TaskGroup()
        outbox = Outbox(engines, self.clock)
        orchestration = build_orchestration(
            self.settings,
            engines,
            self.clock,
            audit,
            self.registry.cache,
            invoker,
            permissions,
            tenants,
            outbox,
            background,
        )
        conversations, requests = build_request_stage(
            engines,
            self.clock,
            audit,
            self.registry.cache,
            policy,
            _NoUnderstanding(),
            invoker,
            background,
            self.settings,
            outbox=outbox,
            finisher=orchestration.finisher,
        )
        self.container = Container(
            settings=self.settings,
            clock=self.clock,
            engines=engines,
            http=httpx.AsyncClient(),
            verifier=verifier,
            service_clients=registry,
            tenants=tenants,
            tenant_resolver=TenantResolver(tenants, registry, tenant_claim="organization", cell_region="any"),
            identity_rules=IdentityRules(),
            locks=locks,
            subjects=SubjectRegistry(self.writer, self.clock, interval_seconds=600),
            audit=audit,
            denials=self.denials,
            permissions=permissions,
            registry=self.registry,
            policy=policy,
            policy_revision=policy_revision,
            policy_denials=DenialFolder(MemoryDecisionEventSink(), self.clock),
            admin=admin,
            changes=administration.changes,
            lock_service=administration.lock_service,
            service_client_admin=administration.service_client_admin,
            canceller=administration.canceller,
            valkey=valkey,
            cache=tenant_cache(valkey),
            conversations=conversations,
            requests=requests,
            models=FakeModelGateway(),
            invoker=invoker,
            outbox=outbox,
            workflows=orchestration.workflows,
            execution=orchestration.execution,
            finalizer=orchestration.finalizer,
            background=background,
        )
        self.app = create_app(self.container)

        @self.app.get("/v1/test/context")
        async def context(ctx: CtxDep) -> dict[str, Any]:
            token = current_token()
            return {
                "budget": ctx.budget.model_dump(mode="json"),
                "origin": ctx.origin,
                "actors": [actor.model_dump() for actor in ctx.actor_chain],
                "token_is_secret": isinstance(token, SecretStr),
                "token_in_repr": token is not None and token.get_secret_value() in repr(token),
            }

        @self.app.post("/v1/test/body")
        async def body(request: Request) -> dict[str, int]:
            return {"bytes": len(await request.body())}

        @self.app.get("/v1/test/boom")
        async def boom(ctx: CtxDep) -> None:
            raise RuntimeError("something broke")

        @self.app.get("/v1/test/typed")
        async def typed(ctx: CtxDep, n: int) -> dict[str, int]:
            return {"n": n}

        @self.app.get("/v1/test/refuse")
        async def refuse(ctx: CtxDep) -> None:
            raise PlatformError("conflict.state", details={"why": "a test"})

    @asynccontextmanager
    async def client(self) -> AsyncIterator[httpx.AsyncClient]:
        async with self.app.router.lifespan_context(self.app):
            # A 500 is answered, not raised into the test: the answer is what the tests look at.
            transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
                yield c


@pytest.fixture
def world(settings: Settings) -> World:
    counters.reset()
    return World(settings)


async def test_missing_token_is_counted_and_audited(world: World) -> None:
    async with world.client() as client:
        response = await client.get("/v1/me")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert [event.details for event in world.audit.platform] == [{"reason": "missing_token", "count": 1}]
    assert counters.value("aep_auth_denied_total", reason="invalid_token") == 1


async def test_two_authorization_headers_are_refused(world: World) -> None:
    token = world.tokens.mint("alice")
    async with world.client() as client:
        response = await client.get(
            "/v1/me", headers=[("Authorization", f"Bearer {token}"), ("Authorization", f"Bearer {token}")]
        )
    assert response.status_code == 401
    assert response.json()["code"] == "auth.invalid_token"
    assert [event.details["reason"] for event in world.audit.platform] == ["malformed"]


async def test_me_through_the_fakes(world: World) -> None:
    async with world.client() as client:
        response = await client.get("/v1/me", headers=bearer(world.tokens.mint("alice")))
    assert response.status_code == 200
    assert response.json()["tenant"] == {"tenant_id": "acme", "display_name": "Acme Finance"}
    assert response.json()["plane"] == "tenant"
    assert world.audit.platform == [] and world.audit.tenant == []
    # Step 7: the subject is recorded after the response.
    assert [(p.subject_id, p.tenant_id) for p, _ in world.writer.writes] == [(ALICE, "acme")]


async def test_service_caller(world: World) -> None:
    async with world.client() as client:
        response = await client.get("/v1/test/context", headers=bearer(world.tokens.mint_service()))
    assert response.status_code == 200
    assert response.json()["origin"] == "service"
    assert response.json()["actors"] == [
        {"type": "service", "id": "kb-sync-acme", "version": None},
        {"type": "platform", "id": "aep-api", "version": None},
    ]


async def test_the_token_is_a_secret_of_the_request_only(world: World) -> None:
    async with world.client() as client:
        response = await client.get("/v1/test/context", headers=bearer(world.tokens.mint("alice")))
    assert response.json()["token_is_secret"] is True
    assert response.json()["token_in_repr"] is False
    assert current_token() is None  # gone once the request is served


async def test_budget_is_the_lower_of_platform_and_tenant(world: World) -> None:
    world.tenant_rows.rows["acme"] = tenant_row(
        "acme", settings={"budget": {"per_request": {"max_tasks": 4, "max_tool_calls": 99}}}
    )
    async with world.client() as client:
        response = await client.get("/v1/test/context", headers=bearer(world.tokens.mint("alice")))
    budget = response.json()["budget"]
    assert budget["max_tasks"] == 4  # the tenant's, lower
    assert budget["max_tool_calls"] == 20  # the platform's, lower
    assert response.json()["origin"] == "text"
    lowered = effective_budget(ExecutionBudget(max_cost_usd="0.10"), TenantSettings())  # type: ignore[arg-type]
    assert str(lowered.max_cost_usd) == "0.10"


async def test_suspended_tenant_is_audited_under_the_platform(world: World) -> None:
    world.tenant_rows.rows["acme"] = tenant_row("acme", status="offboarding")
    async with world.client() as client:
        response = await client.get("/v1/me", headers=bearer(world.tokens.mint("alice")))
    assert (response.status_code, response.json()["code"]) == (403, "auth.tenant_suspended")
    [event] = world.audit.platform
    assert event.details == {"reason": "tenant_suspended", "count": 1}
    assert event.subject_id == ALICE
    assert world.audit.tenant == []  # an offboarding tenant's own trail gets nothing new
    assert counters.value("aep_auth_denied_total", reason="tenant_suspended") == 1


async def test_locked_subject_is_audited_in_the_tenants_trail(world: World) -> None:
    world.locks.locks["acme"].add(ALICE)
    async with world.client() as client:
        response = await client.get("/v1/me", headers=bearer(world.tokens.mint("alice")))
    assert (response.status_code, response.json()["code"]) == (403, "auth.subject_locked")
    [event] = world.audit.tenant
    assert (event.tenant_id, event.subject_id, event.details) == (
        "acme",
        ALICE,
        {"reason": "subject_locked", "count": 1},
    )
    assert world.writer.writes == []  # a refused request records nothing
    assert counters.value("aep_auth_denied_total", reason="subject_locked") == 1


async def test_disabled_and_vanished_service_clients_are_locked(world: World) -> None:
    world.clients.clients["kb-sync-acme"] = ServiceClient(
        client_id="kb-sync-acme", tenant_id="acme", status="disabled"
    )
    async with world.client() as client:
        response = await client.get("/v1/me", headers=bearer(world.tokens.mint_service()))
    assert (response.status_code, response.json()["code"]) == (403, "auth.subject_locked")
    assert world.locks.loads == []  # a disabled client is a lock without asking the lock table


async def test_a_failing_audit_never_changes_the_answer(world: World) -> None:
    world.audit.failing = True
    world.locks.locks["acme"].add(ALICE)
    async with world.client() as client:
        unauthenticated = await client.get("/v1/me")
        locked = await client.get("/v1/me", headers=bearer(world.tokens.mint("alice")))
    assert unauthenticated.status_code == 401 and locked.status_code == 403
    assert counters.value("aep_auth_denied_audit_failed_total") == 2


async def test_body_limit(world: World) -> None:
    token = bearer(world.tokens.mint("alice"))
    async with world.client() as client:
        small = await client.post("/v1/test/body", content=b"x" * 1024, headers=token)
        declared = await client.post("/v1/test/body", content=b"x" * (64 * 1024 + 1))

        async def chunks() -> AsyncIterator[bytes]:
            for _ in range(70):
                yield b"x" * 1024

        streamed = await client.post("/v1/test/body", content=chunks())
        nonsense = await client.post("/v1/test/body", content=b"{}", headers={"Content-Length": "abc"})
    assert small.json() == {"bytes": 1024}
    for response in (declared, streamed):
        assert response.status_code == 413
        assert response.json()["code"] == "request.too_large"
        assert response.headers["x-request-id"].startswith("req_")
    assert (nonsense.status_code, nonsense.json()["code"]) == (422, "request.invalid")


def test_metric_reasons() -> None:
    for reason in ("bad_signature", "expired", "missing_token", "unknown_kid", "malformed"):
        assert metric_reason(reason) == "invalid_token"
    for reason in (
        "client_not_allowed",
        "tenant_unresolved",
        "tenant_suspended",
        "subject_locked",
        "step_up_required",
    ):
        assert metric_reason(reason) == reason


def test_actor_chain_starts_with_the_caller() -> None:
    from tests.support.context import make_ctx

    ctx = make_ctx("alice")
    assert [a.type for a in actor_chain(ctx.principal)] == ["user", "platform"]


async def test_container_builds_without_network(settings: Settings) -> None:
    container = build_container(settings)
    assert container.engines.runtime.url.username == "aep_app"
    await container.aclose()


# --- a dependency authentication cannot reach: 503 auth.unavailable, counted, never audited -----------------


def _assert_unavailable(world: World, response: httpx.Response, dependency: str, logs: list[Any]) -> None:
    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert (body["code"], body["detail"]) == (
        "auth.unavailable",
        "The platform cannot verify identity right now.",
    )
    assert body["type"].endswith("/auth.unavailable")
    assert counters.value("aep_auth_unavailable_total", dependency=dependency) == 1
    assert counters.value("aep_auth_denied_total", reason="invalid_token") == 0  # not a denial
    assert world.audit.events == []  # read after the lifespan has flushed: no audit row at all
    [line] = [entry for entry in logs if entry["event"] == "auth.unavailable"]
    assert line == {"event": "auth.unavailable", "dependency": dependency, "log_level": "error"}
    assert world.writer.writes == []


def _failing_key_server(request: httpx.Request) -> httpx.Response:
    return httpx.Response(503)


async def test_keys_unavailable_is_503_not_401(settings: Settings) -> None:
    counters.reset()
    clock = FixedClock()
    keys = HttpJwksProvider(
        "http://keycloak.invalid/certs",
        httpx.AsyncClient(transport=httpx.MockTransport(_failing_key_server)),
        clock,
        allowed_algorithms=["RS256"],
    )
    world = World(settings, keys=keys)
    with capture_logs() as logs:
        async with world.client() as client:
            response = await client.get("/v1/me", headers=bearer(world.tokens.mint("alice")))
    _assert_unavailable(world, response, "keys", logs)
    assert "www-authenticate" not in response.headers  # nothing is wrong with the caller's token


async def test_client_registry_unavailable_is_503(world: World) -> None:
    world.clients.failing = True
    with capture_logs() as logs:
        async with world.client() as client:
            response = await client.get("/v1/me", headers=bearer(world.tokens.mint_service()))
    _assert_unavailable(world, response, "clients", logs)


async def test_tenant_lookup_unavailable_is_503(world: World) -> None:
    world.tenant_rows.failing = True
    with capture_logs() as logs:
        async with world.client() as client:
            response = await client.get("/v1/me", headers=bearer(world.tokens.mint("alice")))
    _assert_unavailable(world, response, "tenant", logs)


async def test_lock_set_never_loaded_is_503(world: World) -> None:
    world.locks.failing = True
    with capture_logs() as logs:
        async with world.client() as client:
            response = await client.get("/v1/me", headers=bearer(world.tokens.mint("alice")))
    _assert_unavailable(world, response, "locks", logs)


async def test_cached_answers_outlive_a_failing_dependency(world: World) -> None:
    """What was read while the database answered keeps being served for its cache time."""
    async with world.client() as client:
        first = await client.get("/v1/me", headers=bearer(world.tokens.mint_service()))
        world.clients.failing = world.tenant_rows.failing = world.locks.failing = True
        again = await client.get("/v1/me", headers=bearer(world.tokens.mint_service()))
    assert first.status_code == again.status_code == 200


# --- auth.denied: written after the response, folded (02 §16.2) --------------------------------------------


async def test_first_denial_is_written_without_waiting(settings: Settings) -> None:
    counters.reset()
    world = World(settings, sink=GatedSink())
    sink = world.audit
    assert isinstance(sink, GatedSink)
    async with world.client() as client:
        # The write is held, and the answer still comes: the event is not written in the request.
        response = await asyncio.wait_for(client.get("/v1/me"), timeout=5)
        assert response.status_code == 401
        assert sink.events == []
        sink.gate.set()
        await world.denials.drain()  # no clock moved, no window closed: the first denial goes at once
        assert [event.details for event in sink.events] == [{"reason": "missing_token", "count": 1}]
        [event] = sink.events
        assert event.request_id == response.headers["x-request-id"]
        assert event.actor == [PLATFORM_ACTOR]


async def test_repeated_denials_fold_into_one_audit_event(world: World) -> None:
    world.tenant_rows.rows["acme"] = tenant_row("acme", status="suspended")
    with capture_logs() as logs:
        async with world.client() as client:
            responses = [
                await client.get("/v1/me", headers=bearer(world.tokens.mint("alice"))) for _ in range(5)
            ]
            await world.denials.drain()
            assert [event.details["count"] for event in world.audit.events] == [1]
            world.clock.advance(seconds=59)
            world.denials.flush_due()
            await world.denials.drain()
            assert len(world.audit.events) == 1  # the window is still open
            world.clock.advance(seconds=1)
            world.denials.flush_due()
            await world.denials.drain()
            assert [event.details for event in world.audit.events] == [
                {"reason": "tenant_suspended", "count": 1},
                {"reason": "tenant_suspended", "count": 4},  # the repeats, in one event
            ]
    assert all(event.subject_id == ALICE for event in world.audit.events)
    # The last repeat is the one the folded event names.
    assert world.audit.events[1].request_id == responses[-1].headers["x-request-id"]
    # Every denial is still counted and logged with its own request id.
    assert counters.value("aep_auth_denied_total", reason="tenant_suspended") == 5
    logged = [entry["request_id"] for entry in logs if entry["event"] == "auth.denied"]
    assert logged == [response.headers["x-request-id"] for response in responses]


async def test_pending_denials_are_flushed_at_shutdown(world: World) -> None:
    async with world.client() as client:
        for _ in range(3):
            assert (await client.get("/v1/me")).status_code == 401
        await world.denials.drain()
        assert [event.details["count"] for event in world.audit.events] == [1]
    # The lifespan has ended, no clock has moved: the open window was folded and written on the way out.
    assert [event.details["count"] for event in world.audit.events] == [1, 2]


async def test_a_flood_of_bad_tokens_writes_a_bounded_number_of_audit_rows() -> None:
    sink = RecordingDenialSink()
    clock = FixedClock()
    auditor = DenialAuditor(sink, clock)
    rng = random.Random(7)
    flood = 10_000
    for n in range(flood):
        identified = n % 2 == 0  # half carry a verified (random) subject, half are garbage tokens
        auditor.record(
            Denial(
                trail="_platform",
                reason="tenant_unresolved" if identified else "bad_signature",
                actor=(PLATFORM_ACTOR,),
                subject_id=f"{rng.getrandbits(128):032x}" if identified else None,
                request_id=f"req_{n}",
                trace_id="0" * 32,
            )
        )
    await auditor.close()
    # At most one first event and one folded event per live key: the bound, plus the keys with no subject.
    assert len(sink.events) <= 2 * (MAX_LIVE_KEYS + 2)
    assert sum(int(event.details["count"]) for event in sink.events) == flood  # nothing is lost
    assert {event.details["reason"] for event in sink.events if event.subject_id is None} == {
        "bad_signature",
        "tenant_unresolved",  # the overflow, folded into its reason
    }


# --- no query string in any log line ------------------------------------------------------------------------

SENTINEL = "QS-SENTINEL-7f3a"


async def test_access_log_never_carries_the_query_string(
    world: World, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """A token in the query string is not read, and neither the access line nor any error handler's line
    records it — whatever the answer was."""
    query = {"access_token": SENTINEL, "x": SENTINEL}
    alice = bearer(world.tokens.mint("alice"))
    capsys.readouterr()
    async with world.client() as client:
        answers = {
            "no token": await client.get("/v1/me", params=query),
            "authenticated": await client.get("/v1/me", params=query, headers=alice),
            "bad token": await client.get("/v1/me", params=query, headers=bearer("a.b.c")),
            "not found": await client.get("/v1/nowhere", params=query),
            "method": await client.post("/v1/me", params=query, headers=alice),
            "unhandled": await client.get("/v1/test/boom", params=query, headers=alice),
            "invalid": await client.get("/v1/test/typed", params={**query, "n": SENTINEL}, headers=alice),
            "refused": await client.get("/v1/test/refuse", params=query, headers=alice),
            "too large": await client.post("/v1/test/body", params=query, content=b"x" * (64 * 1024 + 1)),
        }
    statuses = {name: response.status_code for name, response in answers.items()}
    assert statuses == {
        "no token": 401,  # the query parameter is not a token
        "authenticated": 200,
        "bad token": 401,
        "not found": 404,
        "method": 405,
        "unhandled": 500,
        "invalid": 422,
        "refused": 409,
        "too large": 413,
    }
    captured = capsys.readouterr()
    logged = captured.out + captured.err + caplog.text
    assert SENTINEL not in logged
    assert "access_token" not in logged
    lines = [json.loads(raw) for raw in captured.out.splitlines() if raw.startswith("{")]
    access = [line for line in lines if line["event"] == "http.request"]
    assert len(access) == len(answers)  # one access line per request, each with the path only
    assert {line["path"] for line in access} == {
        "/v1/me",
        "/v1/nowhere",
        "/v1/test/boom",
        "/v1/test/typed",
        "/v1/test/refuse",
        "/v1/test/body",
    }
    assert sorted(line["status"] for line in access) == sorted(statuses.values())
    by_request = {line["request_id"]: line for line in access}
    ok = by_request[answers["authenticated"].headers["x-request-id"]]
    assert (ok["method"], ok["tenant_id"]) == ("GET", "acme")
    assert "tenant_id" not in by_request[answers["no token"].headers["x-request-id"]]
    assert isinstance(ok["duration_ms"], float)
    # The error handlers wrote their own lines too, and those are clean as well.
    events = {line["event"] for line in lines}
    assert {"auth.denied", "unhandled_exception", "platform_error"} <= events


async def test_out_of_range_times_answer_401_and_are_counted(world: World) -> None:
    async with world.client() as client:
        for claim in ("exp", "iat", "nbf", "auth_time"):
            response = await client.get(
                "/v1/me", headers=bearer(world.tokens.mint("alice", **{claim: 10**30}))
            )
            assert (response.status_code, response.json()["code"]) == (401, "auth.invalid_token"), claim
    assert counters.value("aep_auth_denied_total", reason="invalid_token") == 4
    assert [event.details for event in world.audit.events] == [
        {"reason": "bad_claim", "count": 1},
        {"reason": "bad_claim", "count": 3},  # folded, written at shutdown
    ]


def _weather(_ctx: object, _request: object) -> PolicyResource:
    """A capability gated on `weather.read`, as discovery describes one to the engine."""
    return PolicyResource(
        type="capability",
        id="weather.current.read",
        permission="weather.read",
        risk_tier="R1",
        side_effect=False,
        external_communication=False,
        execution_type="tool",
        classification="internal",
        enabled_for_tenant=True,
        status="active",
    )


async def test_require_permission_is_a_role_binding_check(world: World) -> None:
    world.bindings.grants[("acme", "role:employee")] = frozenset({"weather.read"})

    @world.app.get(
        "/v1/test/weather", dependencies=[Depends(require_permission("capability.invoke", _weather))]
    )
    async def weather() -> dict[str, bool]:
        return {"ok": True}

    async with world.client() as client:
        allowed = await client.get("/v1/test/weather", headers=bearer(world.tokens.mint("alice")))
        refused = await client.get("/v1/test/weather", headers=bearer(world.tokens.mint("dave")))
    assert allowed.status_code == 200
    assert (refused.status_code, refused.json()["code"], refused.json()["reason"]) == (
        403,
        "policy.denied",
        "permission",
    )


async def test_require_operator_is_the_permission_and_the_plane_each_checked_on_its_own(world: World) -> None:
    for tenant in ("acme", "globex"):
        world.bindings.grants[(tenant, "role:employee")] = frozenset({"platform.registry.read"})

    @world.app.get(
        "/v1/test/operators",
        dependencies=[Depends(require_permission("registry.read", lambda *_: platform_resource("release")))],
    )
    async def operators() -> dict[str, bool]:
        return {"ok": True}

    async with world.client() as client:
        carol_like = await client.get("/v1/test/operators", headers=bearer(world.tokens.mint("alice")))
        outside = await client.get("/v1/test/operators", headers=bearer(world.tokens.mint("dave")))
        # The resolver dropped the permission for `dave`: refused for the permission. Were it to hand one over
        # all the same, the plane is a check of its own.
        real = world.container.permissions.resolve

        async def careless(tenant_id: str, principals: list[str], **_: object) -> frozenset[str]:
            return frozenset({"platform.registry.read"})

        world.container.permissions.resolve = careless  # type: ignore[method-assign]
        still_outside = await client.get("/v1/test/operators", headers=bearer(world.tokens.mint("dave")))
        world.container.permissions.resolve = real  # type: ignore[method-assign]
    assert carol_like.status_code == 200
    assert (outside.status_code, outside.json()["reason"]) == (403, "scope.operator_only")
    assert (still_outside.status_code, still_outside.json()["reason"]) == (403, "scope.operator_only")


def test_a_machine_is_never_an_operator_caller(settings: Settings) -> None:
    """D1: even a service principal of the operator tenant that holds `platform.tenants.manage` is not an
    operator acting on another tenant (04 §3.8)."""
    from aep.api.deps import is_operator_caller

    person = make_ctx("carol").principal.model_copy(
        update={"permissions": frozenset({"platform.tenants.manage"})}
    )
    assert is_operator_caller(person, "acme")
    machine = person.model_copy(update={"subject_type": "service"})
    assert not is_operator_caller(machine, "acme")
    assert not is_operator_caller(person, "globex") and not is_operator_caller(person, None)
