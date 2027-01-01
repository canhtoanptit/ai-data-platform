"""The composition root (05 §1 "Dependency injection"): every adapter, built once.

`build_container(settings)` makes no network call: the pools connect on first use and the key set is fetched
for the first token. The container owns what it built — the `Engines`, the HTTP client the key set is fetched
with, the writer of the folded `auth.denied` events — and `aclose()` disposes them; the application's lifespan
runs the writer and calls `aclose()` on shutdown. Tests build a container
with fakes, or pass `keys=StaticJwksProvider(...)` and a fixed clock.

The policy decision point (WP-3.1) is built here once: OPA over the container's HTTP client, or — only when
`AEP_ENV=test` — the static rendering of the same rules. `PolicyService` records every decision on the
request-path role; the revision watcher reads the running bundle and records each revision; the lifecycle
reads the same bundle to activate a release that ships a policy file.

The administration of WP-1.5 is wired here because it crosses layers by ports: `ChangeService` (`policies`)
owns the kinds `role_bindings` and `settings`, and this module registers `pack_enable`, whose `apply` is the
installer's `enable` — `policies` never imports `registry`. `LockService` (`auth`) cancels the subject's held
changes and counts who remains through two callables, and stops running work through the
`WorkflowCanceller` port, whose placeholder cancels nothing until WP-5.2 builds durable workflows.
"""

import asyncio
import random
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import httpx
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.agents.langgraph_runtime import LangGraphAgentRuntime, StoredAgentRuns
from aep.auth.denials import AuditDenialSink, DenialAuditor
from aep.auth.jwks import HttpJwksProvider, KeySetProvider
from aep.auth.locks import (
    IDENTITY_PROVIDER_CLIENTS,
    DatabaseLockLoader,
    LockCheck,
    LockService,
    ServiceClientAdmin,
)
from aep.auth.principal import IdentityRules
from aep.auth.service_clients import DatabaseServiceClientLoader, ServiceClientRegistry
from aep.auth.subjects import DatabaseSubjectWriter, SubjectRegistry
from aep.auth.tenant import TenantResolver
from aep.auth.tenant_settings import SessionTenantReader, TenantSettingsCache
from aep.auth.verifier import TokenVerifier
from aep.common.cache import TenantCache
from aep.common.clock import Clock, SystemClock
from aep.common.errors import PlatformError
from aep.common.plan import PlanSource
from aep.common.ports import (
    CapabilityCaller,
    NoApprovalsVerifier,
    NoConfirmationReplies,
    NoDurableWorkflows,
    NoProposalStore,
    NullTextGuard,
    PermissionCatalogue,
    TextGuard,
    UnconfiguredTokenIssuer,
    WorkflowCanceller,
)
from aep.common.secrets import EnvSecretResolver, SecretResolver
from aep.common.settings import Settings
from aep.common.types import JsonValue
from aep.guardrails.numeric import AuditFlagRecorder
from aep.intent.composite import CompositeClassifier
from aep.intent.examples import ExampleIndexes
from aep.intent.model_classifier import ModelClassifier
from aep.memory.context_window import ContextWindow
from aep.memory.conversations import ConversationService
from aep.models.fake import NO_INTENT_REPLY, FakeModelGateway, is_intent_prompt
from aep.models.litellm_gateway import LiteLLMGateway
from aep.models.ports import ModelGateway
from aep.models.profiles import DatabaseProfileLoader, ProfileRepository, TenantModelPolicy
from aep.models.usage import UsageRecorder
from aep.observability import counters
from aep.observability.audit import AuditEmitter
from aep.orchestration.direct import DirectExecutor
from aep.orchestration.entity_resolver import CapabilityEntityResolver
from aep.orchestration.inline import InlineEngine
from aep.orchestration.invoker import CapabilityInvoker
from aep.orchestration.retry import Sleeper
from aep.orchestration.service import ExecutionService
from aep.orchestration.tasks import TaskRunner
from aep.orchestration.views import WorkflowViews
from aep.planning.planner import ModelPlanner, PlanningService, StoredAttempts
from aep.planning.validator import ExampleChecker, PlanValidator
from aep.policies.bindings import IMPACT_WINDOW, ApplyActor, Problem, count_admin_holders, subject_principals
from aep.policies.changes import ACCESS_ADMIN, TENANTS_MANAGE, ChangeKind, ChangeService, Check
from aep.policies.denials import AuditDecisionEventSink, DenialFolder
from aep.policies.opa import OpaPolicyDecisionPoint
from aep.policies.permissions import DatabaseBindingReader, PermissionResolver
from aep.policies.ports import PolicyDecisionPoint
from aep.policies.revision import DatabaseBundleLedger, PolicyRevisionWatcher
from aep.policies.scopes import sensitive_defaults
from aep.policies.service import DatabaseDecisionRecorder, PolicyService
from aep.policies.static import StaticPolicyDecisionPoint
from aep.registry.installer import Confirmation, RegistryServices, build_registry
from aep.registry.snapshot import RegistryCache
from aep.response.compound import CompoundAnswer
from aep.response.renderer import ResponseRenderer
from aep.response.summariser import LlmSummariser, PlannedAnswer
from aep.routing.service import RoutingService
from aep.routing.thresholds import T_HIGH, T_LOW
from aep.runtime.executor import RoutedExecutor
from aep.runtime.finalize import PlanRenderer, RequestFinalizer, RequestFinisher
from aep.runtime.ports import TemplateResponder, Understanding
from aep.runtime.service import RequestService
from aep.runtime.understanding import ClassifierUnderstanding
from aep.storage.engine import Engines
from aep.storage.outbox import Outbox
from aep.storage.repositories.admin import AdminStore
from aep.storage.repositories.outputs import OutputStore
from aep.storage.repositories.tenants import TenantRepository
from aep.storage.repositories.workflows import WorkflowRepository
from aep.storage.session import PLATFORM_TENANT
from aep.tools.adapters.base import ToolAdapter
from aep.tools.adapters.http import HttpToolAdapter
from aep.tools.adapters.python import PythonToolAdapter
from aep.tools.gateway import ToolGateway
from aep.tools.ratelimit import ToolRateLimiter


@dataclass
class Container:
    settings: Settings
    clock: Clock
    engines: Engines
    http: httpx.AsyncClient
    verifier: TokenVerifier
    service_clients: ServiceClientRegistry
    tenants: TenantSettingsCache
    tenant_resolver: TenantResolver
    identity_rules: IdentityRules
    locks: LockCheck
    subjects: SubjectRegistry
    audit: AuditEmitter
    denials: DenialAuditor
    permissions: PermissionResolver
    registry: RegistryServices
    policy: PolicyService
    policy_revision: PolicyRevisionWatcher
    policy_denials: DenialFolder
    admin: AdminStore
    changes: ChangeService
    lock_service: LockService
    service_client_admin: ServiceClientAdmin
    canceller: WorkflowCanceller
    valkey: Redis
    cache: TenantCache
    conversations: ConversationService
    requests: RequestService
    models: ModelGateway
    invoker: CapabilityInvoker
    # WP-4.2: the one outbox of the process (its stamps order a request's events), the runs' records, the
    # execution service with the inline engine, and the way a run's request is ended.
    outbox: Outbox
    workflows: WorkflowRepository
    execution: ExecutionService
    finalizer: RequestFinalizer
    # The task group an inline run starts in (05 §2.2 step 9): entered and left by the application's lifespan,
    # whose leaving waits for the runs still going. Never a bare `asyncio.create_task`.
    background: asyncio.TaskGroup

    async def aclose(self) -> None:
        if isinstance(self.models, LiteLLMGateway):
            await self.models.aclose()
        await self.http.aclose()
        await self.valkey.aclose()
        await self.engines.dispose()


def build_container(
    settings: Settings,
    *,
    clock: Clock | None = None,
    keys: KeySetProvider | None = None,
    engines: Engines | None = None,
    tool_adapters: Mapping[str, ToolAdapter] | None = None,
    sleeper: Sleeper | None = None,
    rng: random.Random | None = None,
    models: ModelGateway | None = None,
    text_guard: TextGuard | None = None,
) -> Container:
    """`tool_adapters` replaces the adapters of the tool gateway, `sleeper` and `rng` the wait and the jitter
    of a retry, `models` the model gateway (a scripted one), `text_guard` the guard on request text a model
    wrote (one that blocks, in a tenant that enforces): what a test wraps in a spy, makes instant or scripts;
    the platform passes none of them. Until WP-6.4 the guard is `NullTextGuard`."""
    guard: TextGuard = text_guard or NullTextGuard()
    clock = clock or SystemClock()
    engines = engines or Engines(settings)
    # No redirects: the key set comes from the configured URL or not at all (04 §3.1).
    http = httpx.AsyncClient(follow_redirects=False)
    algorithms = frozenset(settings.auth_algorithms)
    keys = keys or HttpJwksProvider(settings.auth_jwks_url, http, clock, allowed_algorithms=algorithms)
    verifier = TokenVerifier(
        keys,
        issuer=settings.auth_issuer,
        audience=settings.auth_audience,
        algorithms=algorithms,
        leeway_seconds=settings.auth_leeway_seconds,
        clock=clock,
    )
    service_clients = ServiceClientRegistry(
        DatabaseServiceClientLoader(engines),
        clock,
        allowed_clients=settings.auth_allowed_clients,
        cache_seconds=settings.subject_lock_cache_s,
    )
    tenants = TenantSettingsCache(SessionTenantReader(engines, TenantRepository(clock)), clock)
    audit = AuditEmitter(engines, clock=clock)
    # A binding change bumps the registry revision, and the resolver drops what it cached under the old one;
    # a change made in this process drops it at once.
    permissions = PermissionResolver(
        DatabaseBindingReader(engines), clock, settings, revision=lambda: registry.cache.revision
    )
    pdp = build_policy_decision_point(settings, http)
    # Rule C10 in full (`POST /v1/registry/validate`, submission, the autoload): each plan example through the
    # plan validator. The registry never imports `aep.planning`; it is handed the checker here (WP-4.1).
    registry = build_registry(
        engines,
        settings,
        clock,
        audit,
        on_change=permissions.invalidate,
        bundle=pdp,
        plan_checker=ExampleChecker(),
    )
    policy_denials = DenialFolder(AuditDecisionEventSink(audit, engines), clock)
    policy = build_policy_service(
        pdp, engines, audit, permissions, tenants, settings, clock, folder=policy_denials
    )
    locks = LockCheck(DatabaseLockLoader(engines), clock, cache_seconds=settings.subject_lock_cache_s)
    admin = AdminStore(engines)
    administration = build_administration(
        admin,
        settings,
        clock,
        audit,
        registry,
        policy=policy,
        permissions=permissions,
        tenants=tenants,
        locks=locks,
        service_clients=service_clients,
    )
    valkey = valkey_client(settings.valkey_url)
    models = models or build_model_gateway(settings, engines, clock, tenants)
    understanding = build_understanding(models, registry, clock, guard=guard)
    invoker = build_invoker(
        settings, engines, clock, audit, registry.cache, policy, valkey, tool_adapters=tool_adapters
    )
    # The agent runtime reaches capabilities through the invoker, and the invoker runs agents through it: the
    # one cycle of the graph, closed here once both exist (WP-4.4).
    invoker.use_agents(
        build_agent_runtime(settings, engines, clock, models, invoker, registry.cache, rng=rng)
    )
    background = asyncio.TaskGroup()
    outbox = Outbox(engines, clock)
    orchestration = build_orchestration(
        settings,
        engines,
        clock,
        audit,
        registry.cache,
        invoker,
        permissions,
        tenants,
        outbox,
        background,
        sleeper=sleeper,
        rng=rng,
        models=models,
    )
    # One validator for the planner's plans and the platform's own compound plans (WP-4.5).
    validator = PlanValidator(registry.cache, policy, settings)
    planning = build_planning(
        settings, engines, clock, audit, registry.cache, policy, models, outbox, validator=validator
    )
    conversations, requests = build_request_stage(
        engines,
        clock,
        audit,
        registry.cache,
        policy,
        understanding,
        invoker,
        background,
        settings,
        sleeper=sleeper,
        rng=rng,
        outbox=outbox,
        finisher=orchestration.finisher,
        workflow_views=orchestration.views,
        planning=planning,
        execution=orchestration.execution,
        validator=validator,
        guard=guard,
    )
    return Container(
        settings=settings,
        clock=clock,
        engines=engines,
        http=http,
        verifier=verifier,
        service_clients=service_clients,
        tenants=tenants,
        tenant_resolver=TenantResolver(
            tenants,
            service_clients,
            tenant_claim=settings.auth_tenant_claim,
            cell_region=settings.cell_region,
        ),
        identity_rules=IdentityRules.from_settings(settings),
        locks=locks,
        subjects=SubjectRegistry(
            DatabaseSubjectWriter(engines), clock, interval_seconds=settings.subject_seen_interval_s
        ),
        audit=audit,
        denials=DenialAuditor(AuditDenialSink(audit, engines), clock),
        permissions=permissions,
        registry=registry,
        policy=policy,
        policy_revision=PolicyRevisionWatcher(pdp, DatabaseBundleLedger(engines, clock), clock),
        policy_denials=policy_denials,
        admin=admin,
        changes=administration.changes,
        lock_service=administration.lock_service,
        service_client_admin=administration.service_client_admin,
        canceller=administration.canceller,
        valkey=valkey,
        cache=tenant_cache(valkey),
        conversations=conversations,
        requests=requests,
        models=models,
        invoker=invoker,
        outbox=outbox,
        workflows=orchestration.workflows,
        execution=orchestration.execution,
        finalizer=orchestration.finalizer,
        background=background,
    )


def build_policy_decision_point(
    settings: Settings, http: httpx.AsyncClient
) -> OpaPolicyDecisionPoint | StaticPolicyDecisionPoint:
    """OPA, or the static rules — the latter only when `AEP_ENV=test` (the settings refuse it elsewhere, and
    the static engine refuses again)."""
    if settings.policy_engine == "static":
        return StaticPolicyDecisionPoint(env=settings.env)
    return OpaPolicyDecisionPoint(settings.opa_url, http, timeout_ms=settings.policy_timeout_ms)


def build_policy_service(
    pdp: PolicyDecisionPoint,
    engines: Engines,
    audit: AuditEmitter,
    permissions: PermissionResolver,
    tenants: TenantSettingsCache,
    settings: Settings,
    clock: Clock,
    *,
    folder: DenialFolder | None = None,
) -> PolicyService:
    async def residency(tenant_id: str) -> str:
        tenant = await tenants.get_tenant(tenant_id)
        if (
            tenant is None
        ):  # resolved at authentication a moment ago: gone only if the row went with the cache
            raise PlatformError("auth.tenant_unresolved")
        return tenant.data_residency

    return PolicyService(
        pdp, DatabaseDecisionRecorder(engines, audit), permissions, residency, settings, clock, folder=folder
    )


class CachedTenantModelPolicy:
    """What the gateway checks a call against (04 §9.3), read from the tenant cache: the tenant's ceiling for
    data sent to a model outside the platform, and where its data may be processed. The platform's own
    account (`_platform`) has no tenant row and no ceiling."""

    def __init__(self, tenants: TenantSettingsCache) -> None:
        self._tenants = tenants

    async def read(self, tenant_id: str) -> TenantModelPolicy | None:
        if tenant_id == PLATFORM_TENANT:
            return None
        tenant = await self._tenants.get_tenant(tenant_id)
        if tenant is None:
            # A call for a tenant that does not exist is refused, not waved through without a ceiling.
            raise PlatformError("auth.tenant_unresolved")
        return TenantModelPolicy(
            max_classification_external=tenant.settings.model_policy.max_classification_external,
            data_residency=tenant.data_residency,
        )


def build_model_gateway(
    settings: Settings, engines: Engines, clock: Clock, tenants: TenantSettingsCache
) -> ModelGateway:
    """The one gateway of the process. `fake` is allowed only when `AEP_ENV=test` (the settings refuse it
    elsewhere). The fake one is scripted for the one call every text request makes: the classifier prompt gets
    "no intent", as the mock model server's default does (05 §12.4); a test that wants more builds its own."""
    if settings.model_gateway == "fake":
        return FakeModelGateway([(is_intent_prompt, NO_INTENT_REPLY)])
    return LiteLLMGateway(
        base_url=settings.model_gateway_url,
        api_key=settings.model_gateway_key,
        profiles=ProfileRepository(DatabaseProfileLoader(engines), clock),
        tenant_policy=CachedTenantModelPolicy(tenants),
        usage=UsageRecorder(engines),
        clock=clock,
        default_timeout_seconds=float(settings.model_timeout_seconds),
        embedding_dim=settings.embedding_dim,
    )


def build_understanding(
    models: ModelGateway, registry: RegistryServices, clock: Clock, *, guard: TextGuard | None = None
) -> Understanding:
    """The classifier cascade as the pipeline's `Understanding` port (05 §3). `NullTextGuard` stands in for
    the injection guard until WP-6.4 registers the real one; `T_HIGH` and `T_LOW` are routing's own
    (`aep.routing.thresholds`), which this passes in."""
    classifier = CompositeClassifier(
        models,
        ExampleIndexes(clock),
        ModelClassifier(models, guard=guard or NullTextGuard()),
        t_high=T_HIGH,
        t_low=T_LOW,
    )
    return ClassifierUnderstanding(classifier, registry.cache, t_low=T_LOW)


def build_secret_resolver(settings: Settings) -> SecretResolver:
    """Where a tool's credential is read from (04 §9.5). Only the environment backend is built; another one is
    refused at start-up rather than answering "missing" to every tool that needs a secret."""
    if settings.secrets_backend != "env":
        raise ValueError(f"AEP_SECRETS_BACKEND={settings.secrets_backend} is not available in this build")
    return EnvSecretResolver()


def build_invoker(
    settings: Settings,
    engines: Engines,
    clock: Clock,
    audit: AuditEmitter,
    registry: RegistryCache,
    policy: PolicyService,
    valkey: Redis,
    *,
    tool_adapters: Mapping[str, ToolAdapter] | None = None,
) -> CapabilityInvoker:
    """The tool gateway and the capability invoker over it. The gateway is built here and reached only by the
    invoker (an import contract says so). Until milestone 5 the approval verifier finds no record and the
    token issuer mints nothing: a call that needs an approval, a confirmation or a caller's token fails closed
    (`NoApprovalsVerifier`, `UnconfiguredTokenIssuer`)."""
    outputs = OutputStore(engines, settings.object_store_url)
    approvals = NoApprovalsVerifier()
    adapters: Mapping[str, ToolAdapter] = tool_adapters or {
        "python": PythonToolAdapter(Path(settings.packs_dir), revision=lambda: registry.revision),
        "http": HttpToolAdapter(),
    }
    gateway = ToolGateway(
        engines=engines,
        registry=registry,
        policy=policy,
        approvals=approvals,
        rate_limiter=ToolRateLimiter(valkey, clock),
        outputs=outputs,
        audit=audit,
        adapters=adapters,
        secrets=build_secret_resolver(settings),
        tokens=UnconfiguredTokenIssuer(),
        settings=settings,
        clock=clock,
    )
    return CapabilityInvoker(
        engines=engines,
        registry=registry,
        policy=policy,
        gateway=gateway,
        approvals=approvals,
        outputs=outputs,
        clock=clock,
        settings=settings,
    )


def build_agent_runtime(
    settings: Settings,
    engines: Engines,
    clock: Clock,
    models: ModelGateway,
    caller: CapabilityCaller,
    registry: RegistryCache,
    *,
    rng: random.Random | None = None,
) -> LangGraphAgentRuntime:
    """WP-4.4: the agent loop over the model gateway and the capability caller, its runs recorded in
    `runtime.agent_runs`, the conversation window for an agent that is given history; content-marking
    boundaries drawn from `rng`, or from the system's source."""
    return LangGraphAgentRuntime(
        models=models,
        caller=caller,
        registry=registry,
        runs=StoredAgentRuns(engines),
        clock=clock,
        rng=rng or random.SystemRandom(),
        context_limit=settings.agent_context_max_chars,
        history=ContextWindow(engines, clock),
    )


def build_planning(
    settings: Settings,
    engines: Engines,
    clock: Clock,
    audit: AuditEmitter,
    registry: RegistryCache,
    policy: PolicyService,
    models: ModelGateway,
    outbox: Outbox,
    *,
    validator: PlanValidator | None = None,
) -> PlanningService:
    """WP-4.3: the plan validator over the registry and the policy service (the deployment's host lists say
    which tools reach outside), the model planner over the gateway, and the planning loop that stores every
    attempt with its report and puts `plan.validated` on the audit trail and the progress stream."""
    validator = validator or PlanValidator(registry, policy, settings)
    return PlanningService(
        registry, validator, ModelPlanner(models), StoredAttempts(engines, clock, audit, outbox)
    )


def build_request_stage(
    engines: Engines,
    clock: Clock,
    audit: AuditEmitter,
    registry: RegistryCache,
    policy: PolicyService,
    understanding: Understanding,
    caller: CapabilityCaller,
    background: asyncio.TaskGroup,
    settings: Settings,
    *,
    sleeper: Sleeper | None = None,
    rng: random.Random | None = None,
    outbox: Outbox | None = None,
    finisher: RequestFinisher | None = None,
    workflow_views: WorkflowViews | None = None,
    planning: PlanningService | None = None,
    execution: ExecutionService | None = None,
    validator: PlanValidator | None = None,
    guard: TextGuard | None = None,
) -> tuple[ConversationService, RequestService]:
    """The conversation endpoints and the request pipeline. Routing is `RoutingService`, with the entity
    resolver that searches through the invoker as the caller (05 §4.5), the guard on the parts of a compound
    request and `AEP_COMPOUND_MAX_PARTS`; the executor runs the direct path and renders its answer with no
    model (05 §13); a planned request goes through the planning loop and the execution service (WP-4.3), a
    compound one through the validator and the execution service (WP-4.5). A mode whose work package is not
    built ends `failed` with `capability.unavailable`."""
    router = RoutingService(
        registry,
        policy,
        understanding,
        CapabilityEntityResolver(caller),
        clock,
        guard=guard,
        max_parts=settings.compound_max_parts,
    )
    direct = DirectExecutor(caller, registry, sleeper=sleeper, rng=rng)
    return ConversationService(engines, clock, audit), RequestService(
        engines,
        clock,
        audit,
        router=router,
        executor=RoutedExecutor(direct, ResponseRenderer(), registry, AuditFlagRecorder(engines, audit)),
        responder=TemplateResponder(),
        replies=NoConfirmationReplies(),
        proposals=NoProposalStore(),
        window=ContextWindow(engines, clock),
        background=background,
        sync_timeout_s=settings.sync_timeout_s,
        inline_detached_max_per_subject=settings.inline_detached_max_per_subject,
        outbox=outbox,
        finisher=finisher,
        workflow_views=workflow_views,
        planning=planning,
        execution=execution,
        registry=registry,
        validator=validator,
    )


@dataclass(frozen=True)
class Orchestration:
    workflows: WorkflowRepository
    execution: ExecutionService
    finalizer: RequestFinalizer
    finisher: RequestFinisher
    views: WorkflowViews


def build_orchestration(
    settings: Settings,
    engines: Engines,
    clock: Clock,
    audit: AuditEmitter,
    registry: RegistryCache,
    caller: CapabilityCaller,
    permissions: PermissionResolver,
    tenants: TenantSettingsCache,
    outbox: Outbox,
    background: asyncio.TaskGroup,
    *,
    sleeper: Sleeper | None = None,
    rng: random.Random | None = None,
    models: ModelGateway | None = None,
) -> Orchestration:
    """WP-4.2: the task runner over the invoker, the inline engine in the application's task group, and the
    execution service. No durable engine is built until WP-5.2, so a plan that needs one is
    `workflow.durable_engine_unavailable` whatever `AEP_DURABLE_ENGINE` says. WP-4.3: a planner's plan is
    answered by `PlannedAnswer` (the final capability's template, else `llm_summary` through `models`); a
    summary's data block is marked with a boundary drawn from `rng`, or from the system's source."""
    workflows = WorkflowRepository(engines, audit, outbox, clock)
    outputs = OutputStore(engines, settings.object_store_url)
    # The inline engine cannot wait for a person: its runner refuses an obligation (02 §10.6).
    runner = TaskRunner(caller, registry, outputs, workflows, clock, waits_for_people=False, rng=rng)
    inline = InlineEngine(runner, workflows, registry, clock, background, sleeper=sleeper, rng=rng)
    finisher = RequestFinisher(audit, outbox)
    flags = AuditFlagRecorder(engines, audit)
    # A compound request's parts, each rendered as the same request asked alone (WP-4.5); no model call.
    renderers: dict[PlanSource, PlanRenderer] = {"compound": CompoundAnswer(registry, outputs, flags=flags)}
    if models is not None:
        summariser = LlmSummariser(models, rng or random.SystemRandom())
        renderers["planner"] = PlannedAnswer(registry, summariser, flags=flags, outputs=outputs)
    finalizer = RequestFinalizer(engines, clock, finisher, workflows, outputs, tenants, renderers=renderers)
    inline.attach_finalizer(finalizer)
    execution = ExecutionService(
        engines, clock, audit, registry, workflows, permissions, settings, inline=inline, durable=None
    )
    return Orchestration(workflows, execution, finalizer, finisher, WorkflowViews(workflows, registry))


def valkey_client(url: str) -> Redis:
    """The client of Valkey. No connection is made here; a read or write that cannot connect fails within half
    a second and is not retried: the callers (the cache, the rate limiter) treat an unreachable Valkey as a
    miss or as fail-open, and a retry with back-off would make every request wait for it."""
    return Redis.from_url(
        url,
        socket_connect_timeout=0.5,
        socket_timeout=0.5,
        retry=Retry(NoBackoff(), 0),
        health_check_interval=0,
    )


def tenant_cache(client: Redis) -> TenantCache:
    """The tenant cache; a value found under another tenant's name is counted in
    `aep_cache_tenant_mismatch_total`."""
    return TenantCache(
        client,
        on_mismatch=lambda namespace: counters.inc("aep_cache_tenant_mismatch_total", namespace=namespace),
    )


@dataclass(frozen=True)
class Administration:
    changes: ChangeService
    lock_service: LockService
    service_client_admin: ServiceClientAdmin
    canceller: WorkflowCanceller


def build_administration(
    admin: AdminStore,
    settings: Settings,
    clock: Clock,
    audit: AuditEmitter,
    registry: RegistryServices,
    *,
    policy: PolicyService,
    permissions: PermissionResolver,
    tenants: TenantSettingsCache,
    locks: LockCheck,
    service_clients: ServiceClientRegistry,
    canceller: WorkflowCanceller | None = None,
) -> Administration:
    """The services of WP-1.5 and the ports between them (05 §1)."""

    async def catalogue() -> PermissionCatalogue:
        # The registry as it is now: a binding is checked against the packs enabled this instant, not five
        # seconds ago.
        return (await registry.cache.refresh()).catalogue

    def bindings_changed(tenant_id: str) -> None:
        permissions.invalidate(tenant_id)
        registry.cache.invalidate()

    changes = ChangeService(
        admin,
        settings,
        clock,
        audit,
        policy=policy,
        catalogue=catalogue,
        on_bindings_changed=bindings_changed,
        on_settings_changed=tenants.invalidate,
    )
    changes.register("pack_enable", pack_enable_kind(admin, registry, clock))

    async def admins(conn: AsyncConnection, tenant_id: str) -> int:
        return await count_admin_holders(
            conn, tenant_id, settings=settings, now=clock.now(), repository=admin.repo
        )

    canceller = canceller or NoDurableWorkflows()
    lock_service = LockService(
        admin, clock, audit, locks, changes=changes, admins=admins, canceller=canceller
    )
    service_client_admin = ServiceClientAdmin(
        admin,
        clock,
        audit,
        service_clients,
        allowed_clients=settings.auth_allowed_clients,
        # The API's own audience and the identity provider's clients are never a tenant's machine (02 §21.5).
        reserved_clients={settings.auth_audience, *IDENTITY_PROVIDER_CLIENTS},
    )
    return Administration(changes, lock_service, service_client_admin, canceller)


def pack_enable_kind(admin: AdminStore, registry: RegistryServices, clock: Clock) -> ChangeKind:
    """Enabling a pack for a tenant (02 §21.3, kind `pack_enable`): asked for by an operator, held when the
    pack's defaults grant a sensitive permission, confirmed by the tenant's access administrator or a second
    operator, applied by `installer.enable`.

    The stored change names the release that was active when it was asked for; it is re-checked against the
    release active now, so a confirmation never enables a release nobody was shown.
    """

    async def recheck(conn: AsyncConnection, tenant_id: str, change: dict[str, JsonValue]) -> Check:
        snapshot = await registry.cache.refresh()
        pack_id = str(change.get("pack_id"))
        versions = await admin.repo.tenant_versions(conn, tenant_id)
        if versions is None:
            missing = Problem(
                rule=0, reason="not_found", message="No such tenant.", code="resource.not_found"
            )
            return Check([missing], False, 0)
        if snapshot.catalogue.active_release_id(pack_id) != change.get("release_id"):
            return Check([_moved()], False, versions.bindings_version)
        return Check([], bool(sensitive_defaults(pack_id, snapshot.catalogue)), versions.bindings_version)

    async def summarise(
        conn: AsyncConnection, tenant_id: str, change: dict[str, JsonValue]
    ) -> dict[str, JsonValue]:
        snapshot = await registry.cache.refresh()
        pack_id = str(change.get("pack_id"))
        facts = snapshot.pack(pack_id)
        sensitive = set(sensitive_defaults(pack_id, snapshot.catalogue))
        seen = await admin.repo.subjects_seen_since(conn, tenant_id, seen_since=clock.now() - IMPACT_WINDOW)
        holding = [subject_principals(subject) for subject in seen]

        def counted(principal: str) -> int:
            return sum(1 for principals in holding if principal in principals)

        defaults = list(snapshot.catalogue.default_bindings(pack_id))
        return {
            "pack_id": pack_id,
            "release_id": None if facts is None else facts.release_id,
            "version": None if facts is None else facts.version,
            "sensitive_defaults": [
                {"principal": d.principal, "permission": d.permission, "subjects": counted(d.principal)}
                for d in defaults
                if d in sensitive
            ],
            "defaults": [
                {"principal": d.principal, "permission": d.permission, "sensitive": d in sensitive}
                for d in defaults
            ],
        }

    async def apply(
        conn: AsyncConnection, tenant_id: str, change: dict[str, JsonValue], actor: ApplyActor
    ) -> dict[str, JsonValue]:
        # In the decision's own transaction (02 §21.3): the row, the defaults, the revision, the audit events
        # and the change's `applied` commit together or not at all. The caches drop after it commits.
        config = change.get("config")
        confirmed = (
            Confirmation(actor.subject_id, tuple(actor.chain), actor.change_id)
            if actor.change_id is not None
            else None
        )
        result = await registry.installer.enable(
            tenant_id,
            str(change.get("pack_id")),
            actor.requested_by,
            config=config if isinstance(config, dict) else None,
            conn=conn,
            confirmed=confirmed,
        )
        return {
            "pack_id": result.pack_id,
            "release_id": result.release_id,
            "version": result.version,
            "seeded": result.seeded,
        }

    return ChangeKind(
        permission=ACCESS_ADMIN,
        requester_permission=TENANTS_MANAGE,
        summarise=summarise,
        recheck=recheck,
        apply=apply,
        after_commit=lambda _tenant_id: registry.installer.changed(),
    )


def _moved() -> Problem:
    return Problem(
        rule=0,
        reason="release_moved",
        code="conflict.state",
        message="The pack's active release is not the one this change was asked for.",
    )
