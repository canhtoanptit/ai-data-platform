"""The registry in memory: `RegistrySnapshot` (immutable) and `RegistryCache` (reloads when the revision
moves).

A snapshot is built from every item whose status is `active` or `deprecated`, the active releases of the
packs, and each tenant's enabled packs and capability switches. It is never changed in place: a reload
builds a new one and swaps the reference, so a request that holds one sees one consistent registry from
start to finish (01 §3.1: a request records the revision it started under).

The cache does not run a task of its own. `current()` asks the database for the revision at most once every
`poll_seconds` (5), and reloads when it has moved; a change made in this process calls `invalidate()` and is
seen at once. A reload that fails keeps the snapshot being served and tries again after the interval — the
platform serves what it last knew rather than nothing — and a process that never loaded one answers
`503 policy.unavailable` (fail closed).

A pinned look-up finds a deprecated version and raises `capability.revoked` for a suspended or retired one; a
look-up without a version finds only the active one (08 §9).
"""

import asyncio
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol

import structlog

from aep.common.clock import Clock
from aep.common.errors import PlatformError
from aep.common.ports import CapabilityRef, DefaultBinding, PermissionCatalogue, SharedCredentialTool
from aep.common.types import JsonValue
from aep.observability import counters
from aep.registry.manifests import DomainPackManifest
from aep.registry.repository import ItemRecord, RegistryRepository, ReleaseRecord
from aep.registry.views import (
    AgentView,
    CapabilityView,
    EntityTypeView,
    EvaluatorView,
    IntentView,
    ToolView,
    WorkflowView,
)
from aep.storage.engine import Engines
from aep.storage.session import control_session, platform_session

_log = structlog.get_logger(__name__)

POLL_SECONDS = 5
RELOAD_FAILED_COUNTER = "aep_registry_reload_failed_total"
# Credentials a tool holds for itself, as opposed to the caller's own (rule SF31).
_SHARED_CREDENTIAL_MODES = frozenset({"api_key", "oauth_client_credentials"})


@dataclass(frozen=True)
class TenantRegistry:
    """What one tenant has switched on: its enabled packs and its per-capability switches — and each enabled
    pack's configuration (`control.tenant_packs.config`), which a tool reads as `ctx.config` (02 §11.2)."""

    enabled_packs: frozenset[str] = frozenset()
    overrides: Mapping[str, bool] = field(default_factory=dict)
    configs: Mapping[str, Mapping[str, JsonValue]] = field(default_factory=dict)


@dataclass(frozen=True)
class PackFacts:
    """What the pack's active release declares: its permissions and the bindings it seeds."""

    pack_id: str
    release_id: str
    version: str
    permissions: frozenset[str]
    sensitive: frozenset[str]
    bindings: tuple[DefaultBinding, ...]


def _major(version: str) -> str:
    return version.split(".")[0]


def _semver_key(version: str) -> tuple[int, ...]:
    core = version.split("-")[0].split("+")[0]
    return tuple(int(part) if part.isdigit() else 0 for part in core.split("."))


class RegistrySnapshot:
    def __init__(
        self,
        revision: int,
        items: Iterable[ItemRecord],
        releases: Iterable[ReleaseRecord],
        tenants: Mapping[str, TenantRegistry] | None = None,
        revoked: Iterable[tuple[str, str, str]] = (),
    ) -> None:
        self.revision = revision
        self._tenants: dict[str, TenantRegistry] = dict(tenants or {})
        items = list(items)  # read twice: for what was stopped, then for what is served
        # (kind, item_id, version) of suspended and retired items: those the store lists apart, and any that
        # came in among the items (a snapshot built from records, in a test or a tool, holds them there).
        self._revoked = frozenset(revoked) | {
            (item.kind, item.item_id, item.version)
            for item in items
            if item.status in ("suspended", "retired")
        }
        releases = list(releases)  # read twice: for the tools' tiers, then for the packs' facts
        by_release = {release.release_id: release for release in releases}
        self._capabilities: dict[str, list[CapabilityView]] = {}
        self._tools: dict[str, list[ToolView]] = {}
        self._agents: dict[str, list[AgentView]] = {}
        self._intents: dict[str, list[IntentView]] = {}
        self._evaluators: dict[str, list[EvaluatorView]] = {}
        self._entity_types: dict[str, list[EntityTypeView]] = {}
        self._workflows: dict[str, list[WorkflowView]] = {}
        for item in items:
            if item.status not in ("active", "deprecated"):
                continue
            if item.kind == "capability":
                self._capabilities.setdefault(item.item_id, []).append(CapabilityView.from_item(item))
            elif item.kind == "tool":
                view = ToolView.from_item(item, by_release.get(item.release_id))
                self._tools.setdefault(item.item_id, []).append(view)
            elif item.kind == "agent":
                self._agents.setdefault(item.item_id, []).append(AgentView.from_item(item))
            elif item.kind == "intent":
                self._intents.setdefault(item.item_id, []).append(IntentView.from_item(item))
            elif item.kind == "evaluator":
                self._evaluators.setdefault(item.item_id, []).append(EvaluatorView.from_item(item))
            elif item.kind == "entity_type":
                self._entity_types.setdefault(item.item_id, []).append(EntityTypeView.from_item(item))
            elif item.kind == "workflow":
                self._workflows.setdefault(item.item_id, []).append(WorkflowView.from_item(item))
        self._packs: dict[str, PackFacts] = {}
        for release in releases:
            if release.status != "active":
                continue
            manifest = DomainPackManifest.model_validate(release.manifest)
            spec = manifest.spec
            self._packs[release.pack_id] = PackFacts(
                pack_id=release.pack_id,
                release_id=release.release_id,
                version=release.version,
                permissions=frozenset(p.id for p in spec.permissions),
                sensitive=frozenset(p.id for p in spec.permissions if p.sensitive),
                bindings=tuple(
                    DefaultBinding(principal=b.principal, permission=permission)
                    for b in spec.role_bindings
                    for permission in b.permissions
                ),
            )
        self.catalogue: PermissionCatalogue = SnapshotCatalogue(self)

    # ------------------------------------------------------------------------------------- look-ups

    def _find[V: (CapabilityView, ToolView, AgentView, EvaluatorView)](
        self, table: Mapping[str, list[V]], item_id: str, kind: str, version: str | None
    ) -> V | None:
        candidates = table.get(item_id, [])
        if version is None:
            return next((v for v in candidates if v.status == "active"), None)
        if (kind, item_id, version) in self._revoked:
            raise PlatformError(
                "capability.revoked",
                details={"kind": kind, "id": item_id, "version": version},
            )
        return next((v for v in candidates if v.version == version), None)

    def capability(self, capability_id: str, version: str | None = None) -> CapabilityView | None:
        return self._find(self._capabilities, capability_id, "capability", version)

    def has_capability(self, capability_id: str) -> bool:
        """Whether any version of the capability is registered — active, deprecated, or stopped — whatever a
        tenant has enabled: what "exists in the registry" means to the plan validator (02 §9.3 check 3)."""
        return bool(self._capabilities.get(capability_id)) or self.was_revoked("capability", capability_id)

    def only_stopped_capability(self, capability_id: str) -> bool:
        """Whether every known version of the capability was suspended or retired: none is served."""
        return not self._capabilities.get(capability_id) and self.was_revoked("capability", capability_id)

    def was_revoked(self, kind: str, item_id: str) -> bool:
        """Whether a version of the item was suspended or retired: what separates "stopped" from "never
        there" for a call that names no version and finds no active one."""
        return any(k == kind and i == item_id for k, i, _ in self._revoked)

    def tool(self, tool_id: str, major: str | int) -> ToolView | None:
        """The version of the tool a reference `tool_id@major` means: the active one if its major matches,
        else the newest deprecated one of that major (a plan that pinned it may still run it). A major whose
        every version was suspended or retired is `capability.revoked`."""
        wanted = str(major)
        candidates = [v for v in self._tools.get(tool_id, []) if _major(v.version) == wanted]
        active = next((v for v in candidates if v.status == "active"), None)
        if active is not None:
            return active
        if candidates:
            return max(candidates, key=lambda v: _semver_key(v.version))
        if any(k == "tool" and i == tool_id and _major(v) == wanted for k, i, v in self._revoked):
            raise PlatformError(
                "capability.revoked", details={"kind": "tool", "id": tool_id, "major": wanted}
            )
        return None

    def agent(self, agent_id: str, version: str | None = None) -> AgentView | None:
        return self._find(self._agents, agent_id, "agent", version)

    def agent_of_major(self, agent_id: str, major: str | int) -> AgentView | None:
        """The version of the agent a capability's `agentRef: agent_id@major` means, as `tool` reads a
        `toolRef`: the active one if its major matches, else the newest deprecated one of that major (a
        capability version a plan pinned may still run it). A major whose every version was suspended or
        retired is `capability.revoked`."""
        wanted = str(major)
        candidates = [v for v in self._agents.get(agent_id, []) if _major(v.version) == wanted]
        active = next((v for v in candidates if v.status == "active"), None)
        if active is not None:
            return active
        if candidates:
            return max(candidates, key=lambda v: _semver_key(v.version))
        if any(k == "agent" and i == agent_id and _major(v) == wanted for k, i, v in self._revoked):
            raise PlatformError(
                "capability.revoked", details={"kind": "agent", "id": agent_id, "major": wanted}
            )
        return None

    def workflow(self, workflow_id: str, major: str | int) -> WorkflowView | None:
        """The workflow a reference `workflow_id@major` means: the active version of that major, else the
        newest deprecated one (a request that pinned it may still be routed)."""
        wanted = str(major)
        candidates = [v for v in self._workflows.get(workflow_id, []) if _major(v.version) == wanted]
        active = next((v for v in candidates if v.status == "active"), None)
        if active is not None or not candidates:
            return active
        return max(candidates, key=lambda v: _semver_key(v.version))

    def evaluator(self, evaluator_id: str, version: str | None = None) -> EvaluatorView | None:
        return self._find(self._evaluators, evaluator_id, "evaluator", version)

    # ---------------------------------------------------------------------------- tenant-scoped views

    def tenant(self, tenant_id: str) -> TenantRegistry:
        return self._tenants.get(tenant_id, TenantRegistry())

    def enabled_packs(self, tenant_id: str) -> frozenset[str]:
        return self.tenant(tenant_id).enabled_packs

    def tenants_with_pack(self, pack_id: str) -> list[str]:
        return sorted(t for t, state in self._tenants.items() if pack_id in state.enabled_packs)

    def _active[V: (CapabilityView, ToolView, AgentView, IntentView, EvaluatorView, EntityTypeView)](
        self, table: Mapping[str, list[V]], tenant_id: str
    ) -> list[V]:
        enabled = self.enabled_packs(tenant_id)
        found = [
            (v.pack_id, item_id, v)
            for item_id, versions in table.items()
            for v in versions
            if v.status == "active" and v.pack_id in enabled
        ]
        return [v for _, _, v in sorted(found, key=lambda entry: entry[:2])]

    def capabilities_for(self, tenant_id: str) -> list[CapabilityView]:
        """Active capabilities of the packs the tenant has enabled, less those it switched off."""
        overrides = self.tenant(tenant_id).overrides
        return [
            c for c in self._active(self._capabilities, tenant_id) if overrides.get(c.capability_id, True)
        ]

    def is_enabled(self, tenant_id: str, capability_id: str) -> bool:
        capability = self.capability(capability_id)
        if capability is None or capability.pack_id not in self.enabled_packs(tenant_id):
            return False
        return self.tenant(tenant_id).overrides.get(capability_id, True)

    def intents_for(self, tenant_id: str) -> list[IntentView]:
        return self._active(self._intents, tenant_id)

    def entity_types_for(self, tenant_id: str) -> list[EntityTypeView]:
        """Active entity types of the packs the tenant has enabled — what the extractors know (05 §3.3)."""
        return self._active(self._entity_types, tenant_id)

    def agents_for(self, tenant_id: str) -> list[AgentView]:
        return self._active(self._agents, tenant_id)

    def evaluators_for(self, tenant_id: str) -> list[EvaluatorView]:
        return self._active(self._evaluators, tenant_id)

    # --------------------------------------------------------------------------------- pack facts

    def pack(self, pack_id: str) -> PackFacts | None:
        return self._packs.get(pack_id)

    def active_capabilities_of(self, pack_id: str) -> list[CapabilityView]:
        return [
            c
            for versions in self._capabilities.values()
            for c in versions
            if c.pack_id == pack_id and c.status == "active"
        ]

    def active_tools_of(self, pack_id: str) -> list[ToolView]:
        return [
            v
            for versions in self._tools.values()
            for v in versions
            if v.pack_id == pack_id and v.status == "active"
        ]


def _ref(capability: CapabilityView) -> CapabilityRef:
    return CapabilityRef(capability.capability_id, capability.risk_tier, capability.classification)


class SnapshotCatalogue:
    """`PermissionCatalogue` over one snapshot (the port of `common.ports`): what `policies` may ask about
    packs. A separate object because the snapshot's own `capabilities_for(tenant_id)` is a different question
    from the catalogue's `capabilities_for(tenant_id, permission)`."""

    def __init__(self, snapshot: RegistrySnapshot) -> None:
        self._s = snapshot

    def _facts(self, tenant_id: str) -> list[PackFacts]:
        return [f for p in sorted(self._s.enabled_packs(tenant_id)) if (f := self._s.pack(p)) is not None]

    def declared_permissions(self, tenant_id: str) -> frozenset[str]:
        return frozenset(p for f in self._facts(tenant_id) for p in f.permissions)

    def declared_sensitive(self, tenant_id: str) -> frozenset[str]:
        return frozenset(p for f in self._facts(tenant_id) for p in f.sensitive)

    def capabilities_for(self, tenant_id: str, permission: str) -> Sequence[CapabilityRef]:
        # Over the registry, not the tenant's switches: a capability a tenant switched off is still one that
        # an upgrade could switch back on, and "sensitive" is about what the registry makes of a permission.
        return [
            _ref(c)
            for f in self._facts(tenant_id)
            for c in self._s.active_capabilities_of(f.pack_id)
            if c.permission == permission
        ]

    def shared_credential_tools(self, tenant_id: str) -> Sequence[SharedCredentialTool]:
        return [
            SharedCredentialTool(tool_id=tool.tool_id, pack_id=f.pack_id, auth_mode=tool.auth_mode)
            for f in self._facts(tenant_id)
            for tool in self._s.active_tools_of(f.pack_id)
            if tool.auth_mode in _SHARED_CREDENTIAL_MODES
        ]

    def domains(self, tenant_id: str) -> frozenset[str]:
        return frozenset(
            c.domain for f in self._facts(tenant_id) for c in self._s.active_capabilities_of(f.pack_id)
        )

    def default_bindings(self, pack_id: str) -> Sequence[DefaultBinding]:
        facts = self._s.pack(pack_id)
        return list(facts.bindings) if facts else []

    def pack_declared_sensitive(self, pack_id: str) -> frozenset[str]:
        facts = self._s.pack(pack_id)
        return facts.sensitive if facts else frozenset()

    def pack_capabilities_for(self, pack_id: str, permission: str) -> Sequence[CapabilityRef]:
        return [_ref(c) for c in self._s.active_capabilities_of(pack_id) if c.permission == permission]

    def active_release_id(self, pack_id: str) -> str | None:
        facts = self._s.pack(pack_id)
        return facts.release_id if facts else None


# ------------------------------------------------------------------------------------------ the cache


class SnapshotSource(Protocol):
    async def revision(self) -> int: ...

    async def load(self) -> RegistrySnapshot: ...


class DatabaseSnapshotSource:
    """Reads the registry: the revision on the request-path role, the load on the control role — the list of
    tenants, and each tenant's packs and switches in a session of that tenant (row security holds them)."""

    def __init__(self, engines: Engines, repository: RegistryRepository | None = None) -> None:
        self._engines = engines
        self._repository = repository or RegistryRepository()

    async def revision(self) -> int:
        async with platform_session(self._engines) as conn:
            return await self._repository.revision(conn)

    async def load(self) -> RegistrySnapshot:
        repo = self._repository
        async with control_session(self._engines) as conn:
            revision = await repo.revision(conn)
            items = await repo.load_items(conn)
            releases = await repo.load_releases(conn)
            revoked = await repo.revoked_keys(conn)
            tenant_ids = await repo.tenant_ids(conn)
        tenants: dict[str, TenantRegistry] = {}
        for tenant_id in tenant_ids:
            async with control_session(self._engines, tenant_id) as conn:
                packs = await repo.tenant_packs(conn, tenant_id)
                overrides = await repo.tenant_overrides(conn, tenant_id)
            tenants[tenant_id] = TenantRegistry(
                enabled_packs=frozenset(p.pack_id for p in packs if p.enabled),
                overrides={o.capability_id: o.enabled for o in overrides},
                configs={p.pack_id: p.config for p in packs if p.enabled},
            )
        return RegistrySnapshot(revision, items, releases, tenants, revoked)


class CurrentSnapshot(Protocol):
    """What a caller that only reads the registry needs: the snapshot being served. `RegistryCache` is one;
    a test may give a fixed one."""

    async def current(self) -> RegistrySnapshot: ...


class RegistryCache:
    def __init__(self, source: SnapshotSource, clock: Clock, *, poll_seconds: float = POLL_SECONDS) -> None:
        self._source = source
        self._clock = clock
        self._poll = timedelta(seconds=poll_seconds)
        self._snapshot: RegistrySnapshot | None = None
        self._next_check: datetime | None = None
        self._lock = asyncio.Lock()

    @property
    def revision(self) -> int:
        """The revision of the snapshot being served; 0 before the first load."""
        return self._snapshot.revision if self._snapshot is not None else 0

    def invalidate(self) -> None:
        """A change made in this process: look at the revision on the next call, not in five seconds."""
        self._next_check = None

    async def current(self) -> RegistrySnapshot:
        snapshot = self._snapshot
        if snapshot is not None and self._next_check is not None and self._clock.now() < self._next_check:
            return snapshot
        async with self._lock:
            # Another task may have reloaded while this one waited for the lock.
            snapshot = self._snapshot
            if snapshot is not None and self._next_check is not None and self._clock.now() < self._next_check:
                return snapshot
            return await self._reload(snapshot)

    async def _reload(self, snapshot: RegistrySnapshot | None) -> RegistrySnapshot:
        try:
            revision = await self._source.revision()
            if snapshot is None or revision != snapshot.revision:
                snapshot = await self._source.load()
        except Exception as exc:
            counters.inc(RELOAD_FAILED_COUNTER)
            _log.error("registry.reload_failed", error=type(exc).__name__)
            if snapshot is None:
                raise PlatformError("policy.unavailable", "The registry cannot be read right now.") from None
            self._next_check = self._clock.now() + self._poll
            return snapshot
        self._snapshot = snapshot
        self._next_check = self._clock.now() + self._poll
        return snapshot

    async def refresh(self) -> RegistrySnapshot:
        """Look at the revision now, whatever the interval says."""
        self.invalidate()
        return await self.current()
