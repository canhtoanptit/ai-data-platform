"""Installing packs (08 §9): `submit`, `autoload`, and enabling a pack for a tenant.

`submit` validates the bundle **again, here**, with this deployment's own host lists (rule SF27) and against
what is registered now (R4, V2) — whatever an author's machine or `POST /v1/registry/validate` said. A valid
bundle is stored as a release with one row per item and moves `draft → validated` in the same transaction; an
invalid one is stored as a `draft` with its report and nothing in it is routable. The signature, the signer
list and the evaluation gates are checked where the lifecycle says they are: at activation (WP-8.1, WP-7.2).

`enable` is one transaction on the tenant's own session: the `tenant_packs` row, the pack's default bindings,
the revision bump and the audit events commit together, so a tenant is never half-enabled. An activation
that finds tenants with the pack already enabled syncs each of them in a transaction of its own — a single
transaction cannot hold two tenants (03 §2.1) — and a tenant that fails is named in the result and retried by
the next sync, never left with half of its defaults.
"""

import asyncio
import json
import re
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import structlog
import yaml
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from aep import __version__
from aep.auth.context import PLATFORM_ACTOR
from aep.common.clock import Clock
from aep.common.errors import PlatformError
from aep.common.ids import IdPrefix, new_id
from aep.common.ports import PlanExampleChecker
from aep.common.settings import Settings
from aep.common.types import Actor, JsonValue, TenantSettings
from aep.observability import counters
from aep.observability.audit import AuditEmitter, AuditEvent
from aep.policies.bundle import POLICY_FILE
from aep.policies.ports import BundleMeta
from aep.policies.scopes import ActiveBinding, newly_sensitive
from aep.registry.contract_hash import contract_hash
from aep.registry.issues import ValidationReport
from aep.registry.lifecycle import (
    AUTOLOAD_ACTOR,
    ActivationChecks,
    Lifecycle,
    PinnedVersions,
    TransitionActor,
)
from aep.registry.loader import PackBundle, load_pack, normalise, stored_files, unsafe_reason
from aep.registry.manifests import DomainPackManifest
from aep.registry.repository import (
    ITEM_KINDS,
    NewItem,
    RegistryRepository,
    ReleaseRecord,
    TrustTier,
)
from aep.registry.rules.context import PACK_ID_RE, Index
from aep.registry.snapshot import DatabaseSnapshotSource, RegistryCache, RegistrySnapshot
from aep.registry.validator import validate_pack
from aep.sdk.pack_yaml import load_pack_yaml
from aep.storage.engine import Engines
from aep.storage.session import PLATFORM_TENANT, control_session

_log = structlog.get_logger(__name__)

SYNC_FAILED_COUNTER = "aep_registry_tenant_sync_failed_total"
_SEMVER = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
_UNIQUE_VIOLATION = "23505"
# The walk the development autoload takes a validated release along, as `system:autoload`.
_AUTOLOAD_NEXT = {"validated": "security_review", "security_review": "approved", "approved": "active"}


class PackAutoloadError(ValueError):
    """`AEP_PACKS_AUTOLOAD` cannot be honoured; the message is one line that says why."""


@dataclass(frozen=True)
class SubmitResult:
    release_id: str
    status: str
    report: ValidationReport
    created: bool  # False when the same bundle had already been submitted and nothing was written


@dataclass(frozen=True)
class AutoloadedPack:
    pack_id: str
    version: str
    release_id: str
    outcome: str  # installed | unchanged | skipped:<status>


@dataclass(frozen=True)
class AutoloadReport:
    packs: tuple[AutoloadedPack, ...] = ()

    def active(self) -> list[str]:
        """The packs that are active after the autoload, in the order they were named."""
        return [p.pack_id for p in self.packs if not p.outcome.startswith("skipped")]


@dataclass(frozen=True)
class EnableResult:
    pack_id: str
    release_id: str
    version: str
    seeded: int  # bindings this call added; rows that already existed keep their status


def to_json(value: Any) -> Any:
    """A manifest as JSON. YAML reads `2026-12-01` as a date; a manifest means the text."""
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): to_json(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [to_json(v) for v in value]
    return value


def _evaluator_spec(spec: Mapping[str, Any]) -> dict[str, Any]:
    """An evaluator's contract is what a caller of its verdict relies on (08 §8.7): the target, the failure it
    judges, what it is shown and how it was validated — not its prompt's wording or its sampling."""
    return {key: spec.get(key) for key in ("target", "failureMode", "shows", "validation")}


def _gazetteer_values(bundle: PackBundle, spec: Mapping[str, Any]) -> dict[str, list[str]] | None:
    """The content of an entity type's gazetteer file — canonical value to aliases — or None.

    A request is classified from the registry, never from files on disk (a pack may have come in as an upload,
    and the files may have changed since), so the stored item carries the data it needs: the entries go into
    the item's manifest as `spec.values`, the field an enum already uses. The contract hash is computed from
    the spec as written, so it does not move."""
    rel = spec.get("gazetteer")
    if not isinstance(rel, str) or unsafe_reason(rel) is not None:
        return None
    text = bundle.texts.get(normalise(rel))
    if text is None:
        return None
    try:
        document = load_pack_yaml(text)
    except yaml.YAMLError:
        return None
    if not isinstance(document, dict):
        return None
    values = {str(k): [str(a) for a in v] for k, v in document.items() if isinstance(v, list)}
    return values if len(values) == len(document) else None


def build_items(bundle: PackBundle, ix: Index) -> list[NewItem]:
    """One `NewItem` per manifest of the bundle but the pack's own: manifest as validated, resolved schemas
    and contract hash (ADR-004: sha256 of the canonical spec plus the resolved schemas)."""
    items: list[NewItem] = []
    for entry in ix.all:
        kind = entry.manifest.kind
        if kind == "DomainPack":
            continue
        input_schema = output_schema = None
        if kind == "Capability":
            input_schema, output_schema = ix.cap_schemas(entry)
        elif kind == "Tool":
            input_schema, output_schema = ix.tool_schemas(entry)
        elif kind in ("Agent", "Workflow"):
            input_schema = ix.schema(entry.spec.input_schema)
            output_schema = ix.schema(entry.spec.output_schema)
        manifest = to_json(entry.manifest.raw)
        spec = to_json(entry.manifest.raw.get("spec", {}))
        if kind == "EntityType" and "values" not in spec:
            gazetteer = _gazetteer_values(bundle, spec)
            if gazetteer is not None:
                manifest = {**manifest, "spec": {**spec, "values": gazetteer}}
        hashed_spec = _evaluator_spec(spec) if kind == "Evaluator" else spec
        items.append(
            NewItem(
                kind=ITEM_KINDS[kind],
                item_id=entry.id,
                version=entry.version,
                manifest=manifest,
                input_schema=to_json(input_schema),
                output_schema=to_json(output_schema),
                contract_hash=contract_hash(hashed_spec, input_schema, output_schema),
                # Not in the contract hash (ADR-004: spec and schemas); the release's `content_hash` covers
                # every file.
                files=stored_files(bundle, entry.manifest),
            )
        )
    return items


MAX_UPLOADED_FILES = 2000


def policy_hash(bundle: PackBundle) -> str | None:
    """`sha256:<hex>` of the release's policy file — what activation compares with the running bundle's
    `pack_policies` (04 §4.2) — or None for a pack that ships none. `bundle.files` holds each file's hash."""
    digest = bundle.files.get(POLICY_FILE)
    return None if digest is None else f"sha256:{digest}"


def load_pack_from_files(files: Mapping[str, str]) -> PackBundle:
    """A pack sent as a map of relative path to UTF-8 text (until WP-8.1 brings the signed archive).

    Each file is written by this function, to a path it has checked, in a directory of its own named as the
    pack names itself (rule V2 compares the two) — nothing is extracted from an archive, so there is nothing
    to traverse. Blocking: call it from a thread. A path that is empty, absolute, has `..`, a backslash or a
    NUL, or ends in `/` is `request.invalid`.
    """
    if len(files) > MAX_UPLOADED_FILES:
        raise PlatformError("request.invalid", f"A pack has at most {MAX_UPLOADED_FILES} files.")
    name = "pack"
    try:
        document = load_pack_yaml(files.get("pack.yaml", ""))
        candidate = document["metadata"]["id"] if isinstance(document, dict) else None
        if isinstance(candidate, str) and PACK_ID_RE.match(candidate):
            name = candidate
    except (yaml.YAMLError, KeyError, TypeError):
        pass  # the loader reports an unreadable pack.yaml
    with tempfile.TemporaryDirectory(prefix="aep-pack-") as tmp:
        root = Path(tmp) / name
        root.mkdir()
        for rel, text in files.items():
            reason = unsafe_reason(rel) or ("the path names a directory" if rel.endswith("/") else None)
            if reason is not None:
                raise PlatformError("request.invalid", f"{rel!r}: {reason}", details={"reason": "path"})
            target = root / normalise(rel)
            if root.resolve() not in target.resolve().parents:
                raise PlatformError("request.invalid", f"{rel!r} leaves the pack", details={"reason": "path"})
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        return load_pack(root)


def autoload_problem(packs_dir: Path, names: Sequence[str]) -> str | None:
    """One line saying which autoloaded names have no directory, or None. A typo in `AEP_PACKS_AUTOLOAD` stops
    the seed here, before anything is written: a platform that silently has no packs is the worse outcome."""
    missing = [name for name in names if not (packs_dir / name).is_dir()]
    if not missing:
        return None
    return (
        f"AEP_PACKS_AUTOLOAD names {', '.join(repr(m) for m in missing)} but there is no such directory "
        f"under AEP_PACKS_DIR ({packs_dir}); check the spelling"
    )


def _pack_manifest(bundle: PackBundle) -> DomainPackManifest | None:
    packs = bundle.of_kind("DomainPack")
    model = packs[0].model if packs else None
    return model if isinstance(model, DomainPackManifest) else None


class TenantReleaseSync:
    """What happens in each tenant that has a pack enabled when a release of it becomes active (02 §21.2):
    the release's default bindings are seeded — a suppressed one stays suppressed — and audited in that
    tenant's trail, and every active binding whose permission the release made sensitive is audited too, with
    whether its principal is broad. Nothing is suspended: an upgrade must not take away access people use."""

    def __init__(
        self,
        engines: Engines,
        clock: Clock,
        audit: AuditEmitter,
        repository: RegistryRepository,
        cache: RegistryCache,
    ) -> None:
        self._engines = engines
        self._clock = clock
        self._audit = audit
        self._repo = repository
        self._cache = cache

    async def before_activation(self) -> RegistrySnapshot:
        return await self._cache.current()

    async def release_activated(
        self, release: ReleaseRecord, before: RegistrySnapshot, actor: TransitionActor
    ) -> list[str]:
        after = await self._cache.refresh()
        failed: list[str] = []
        for tenant_id in sorted(after.tenants_with_pack(release.pack_id)):
            try:
                await self.sync_tenant(tenant_id, release, before, after, actor.subject_id)
            except Exception as exc:  # one tenant's failure must not strand the others
                counters.inc(SYNC_FAILED_COUNTER)
                _log.error("registry.tenant_sync_failed", tenant_id=tenant_id, error=type(exc).__name__)
                failed.append(tenant_id)
        self._cache.invalidate()
        return failed

    async def sync_tenant(
        self,
        tenant_id: str,
        release: ReleaseRecord,
        before: RegistrySnapshot,
        after: RegistrySnapshot,
        actor: str,
    ) -> None:
        """One tenant, one transaction: seed, audit, bump — or nothing."""
        now = self._clock.now()
        facts = after.pack(release.pack_id)
        defaults = [(b.principal, b.permission) for b in facts.bindings] if facts else []
        async with control_session(self._engines, tenant_id) as conn:
            added = await self._repo.seed_default_bindings(
                conn,
                tenant_id=tenant_id,
                pack_id=release.pack_id,
                defaults=defaults,
                actor="system:pack",
                now=now,
            )
            if added:
                await self._repo.bump_bindings_version(conn, tenant_id, now)
                await self._repo.bump_revision(conn, now)
                await self._audit.emit(
                    conn,
                    AuditEvent(
                        tenant_id=tenant_id,
                        event_type="tenant.role_bindings_changed",
                        outcome="success",
                        actor=[Actor(type="platform", id=actor)],
                        target={"type": "pack", "id": release.pack_id},
                        details={
                            "source": "pack",
                            "pack_id": release.pack_id,
                            "version": release.version,
                            "release_id": release.release_id,
                            "added": [{"principal": p, "permission": q} for p, q in added],
                        },
                    ),
                )
            enabled = after.enabled_packs(tenant_id)
            granting = [
                ActiveBinding(row.principal, row.permission, row.source, row.pack_id)
                for row in await self._repo.active_bindings(conn, tenant_id)
                if row.source != "pack" or row.pack_id in enabled
            ]
            flagged = newly_sensitive(tenant_id, granting, before.catalogue, after.catalogue)
            if flagged:
                broad = set(await self._broad_principals(conn, tenant_id))
                for binding in flagged:
                    await self._audit.emit(
                        conn,
                        AuditEvent(
                            tenant_id=tenant_id,
                            event_type="access.binding_became_sensitive",
                            outcome="success",
                            actor=[Actor(type="platform", id=actor)],
                            target={"type": "role_binding", "id": binding.principal},
                            details={
                                "principal": binding.principal,
                                "permission": binding.permission,
                                "source": binding.source,
                                "release_id": release.release_id,
                                "pack_id": release.pack_id,
                                "version": release.version,
                                "broad": binding.principal in broad,
                            },
                        ),
                    )

    async def _broad_principals(self, conn: AsyncConnection, tenant_id: str) -> list[str]:
        raw = await self._repo.tenant_settings(conn, tenant_id)
        try:
            return TenantSettings.model_validate(raw).access.broad_principals
        except ValidationError:
            # Unreadable settings are the tenant resolver's to refuse; here the default is the safer guess.
            return TenantSettings().access.broad_principals


@dataclass(frozen=True)
class Confirmation:
    """Who confirmed a held enable (02 §21.3): the second person, their actor chain and the change."""

    subject_id: str
    chain: tuple[Actor, ...]
    change_id: str


class Installer:
    def __init__(
        self,
        engines: Engines,
        settings: Settings,
        clock: Clock,
        audit: AuditEmitter,
        repository: RegistryRepository,
        lifecycle: Lifecycle,
        *,
        on_change: Callable[[], None] | None = None,
        id_factory: Callable[[str], str] = new_id,
        plan_checker: PlanExampleChecker | None = None,
    ) -> None:
        self._engines = engines
        self._settings = settings
        self._clock = clock
        self._audit = audit
        self._repo = repository
        self._lifecycle = lifecycle
        self._on_change = on_change or (lambda: None)
        self._new_id = id_factory
        # Rule C10 in full needs the planner's validator (WP-4.1); the composition roots pass it. Without it
        # C10 checks only that each example parses and uses the intent's capabilities.
        self._plan_checker = plan_checker

    # ------------------------------------------------------------------------------------ validation

    async def validate(self, bundle: PackBundle) -> ValidationReport:
        """Every rule of 08 §12 against this deployment and what is registered now. Persists nothing."""
        async with control_session(self._engines, PLATFORM_TENANT) as conn:
            existing = await self._repo.existing_for_validation(conn)
        return await self._validate(bundle, existing)

    async def _validate(self, bundle: PackBundle, existing: Any) -> ValidationReport:
        manifest = _pack_manifest(bundle)
        tier: TrustTier = manifest.spec.trust_tier if manifest else "isolated_remote"
        return await asyncio.to_thread(
            validate_pack,
            bundle,
            platform_version=__version__,
            granted_tier=tier,
            existing=existing,
            internal_hosts=self._settings,
            plan_checker=self._plan_checker,
            clock=self._clock,
        )

    # --------------------------------------------------------------------------------------- submit

    async def submit(
        self, bundle: PackBundle, actor: str, *, signature: str | None = None, signer: str | None = None
    ) -> SubmitResult:
        """Validate and store a release. Returns its id and what validation said.

        The same bundle again is the same release (nothing is written); the same version with other content is
        `409 conflict.state` — a release is immutable, a changed pack is a new version (03 §4). A bundle that
        does not name its pack, with a pack id and a version the registry can store, is `422`: there is
        nothing to keep a draft under.
        """
        pack = _pack_manifest(bundle)
        async with control_session(self._engines, PLATFORM_TENANT) as conn:
            existing = await self._repo.existing_for_validation(conn)
        report = await self._validate(bundle, existing)
        if pack is None or not PACK_ID_RE.match(pack.metadata.id) or not _SEMVER.match(pack.metadata.version):
            raise PlatformError(
                "request.invalid",
                "The bundle does not name a pack the registry can store.",
                details={
                    "reason": "no_pack",
                    "issues": [i.model_dump(mode="json") for i in report.issues[:20]],
                },
            )
        try:
            return await self._store(bundle, pack, report, existing, actor, signature, signer)
        except IntegrityError as exc:
            if getattr(getattr(exc, "orig", None), "sqlstate", None) != _UNIQUE_VIOLATION:
                raise
            # A concurrent submission of the same release won the insert: this is the second one.
            async with control_session(self._engines, PLATFORM_TENANT) as conn:
                found = await self._repo.find_release(conn, pack.metadata.id, pack.metadata.version)
            if found is None:
                raise PlatformError("conflict.state", details={"reason": "item_version_exists"}) from None
            return self._same_or_conflict(found, bundle)

    def _same_or_conflict(self, found: ReleaseRecord, bundle: PackBundle) -> SubmitResult:
        if found.content_hash != bundle.content_hash:
            raise PlatformError(
                "conflict.state",
                f"Release {found.version} of this pack exists with other content; raise the version.",
                details={
                    "reason": "version_exists",
                    "release_id": found.release_id,
                    "hint": "a release never changes; raise the version",
                },
            )
        return SubmitResult(
            found.release_id, found.status, ValidationReport.model_validate(found.validation), False
        )

    async def _store(
        self,
        bundle: PackBundle,
        pack: DomainPackManifest,
        report: ValidationReport,
        existing: Any,
        actor: str,
        signature: str | None,
        signer: str | None,
    ) -> SubmitResult:
        now = self._clock.now()
        pack_id, version = pack.metadata.id, pack.metadata.version
        async with control_session(self._engines, PLATFORM_TENANT) as conn:
            found = await self._repo.find_release(conn, pack_id, version)
            if found is not None and found.content_hash != bundle.content_hash and found.status == "draft":
                # A release that never validated has been reviewed by no one and run by nothing; its author
                # corrects it under the same version rather than burn a version on a typo.
                await self._repo.lock_pack(conn, pack_id)
                if await self._repo.delete_draft(conn, found.release_id):
                    found = None
            if found is not None:
                return self._same_or_conflict(found, bundle)
            items = build_items(bundle, Index(bundle, existing)) if report.valid else []
            taken = await self._repo.existing_item_versions(
                conn, [(i.kind, i.item_id, i.version) for i in items]
            )
            if taken:
                raise PlatformError(
                    "conflict.state",
                    "An item version belongs to one release; raise the version of: "
                    + ", ".join(
                        f"{kind}:{item_id}@{item_version}" for kind, item_id, item_version, _ in taken
                    )
                    + ".",
                    details={
                        "reason": "item_version_exists",
                        "items": [
                            f"{kind}:{item_id}@{item_version}" for kind, item_id, item_version, _ in taken
                        ],
                        "hint": "an item version belongs to one release; raise the version of the item",
                    },
                )
            await self._repo.ensure_pack(
                conn,
                pack_id=pack_id,
                display_name=pack.metadata.title,
                owner=pack.metadata.owner,
                description=pack.metadata.description,
                trust_tier="isolated_remote",
                now=now,
            )
            release = ReleaseRecord(
                release_id=self._new_id(IdPrefix.PACK_RELEASE),
                pack_id=pack_id,
                version=version,
                content_hash=bundle.content_hash,
                signature=signature,
                signer=signer,
                platform_compat=pack.spec.platform_compat,
                trust_tier=pack.spec.trust_tier,
                manifest=to_json(bundle.of_kind("DomainPack")[0].raw),
                status="draft",
                validation=json.loads(report.model_dump_json()),
                submitted_by=actor,
                submitted_at=now,
                reviewed_by=None,
                reviewed_at=None,
                activated_at=None,
                notes="",
                policy_hash=policy_hash(bundle),
            )
            await self._repo.insert_release(conn, release)
            await self._repo.insert_items(
                conn, release=release, items=items, status="draft", actor=actor, now=now
            )
            await self._audit.emit(
                conn,
                AuditEvent(
                    tenant_id=PLATFORM_TENANT,
                    event_type="registry.release_submitted",
                    outcome="success",
                    actor=_chain(actor),
                    subject_id=actor,
                    target={"type": "release", "id": release.release_id},
                    details={
                        "pack_id": pack_id,
                        "version": version,
                        "content_hash": release.content_hash,
                        "valid": report.valid,
                        "errors": len(report.errors),
                        "warnings": len(report.warnings),
                        "items": len(items),
                    },
                ),
            )
            status = release.status
            if report.valid:
                status = (await self._lifecycle.move_to_validated(conn, release.release_id)).status
        self._on_change()
        return SubmitResult(release.release_id, status, report, True)

    # ------------------------------------------------------------------------------------ autoload

    async def autoload(self, packs_dir: str | Path, names: Sequence[str]) -> AutoloadReport:
        """Install each named pack from `packs_dir` and walk it to `active` as `system:autoload` — `dev` and
        `test` with `AEP_REGISTRY_AUTO_APPROVE` only (08 §9). Idempotent: a pack already registered with the
        same content is left where it is, and one that was suspended or retired stays so.

        Stops, before touching anything, when a name has no directory: a typo must never leave a platform that
        silently has no packs. Stops at the first pack that does not validate, naming its first errors.
        """
        if not names:
            return AutoloadReport()
        if self._settings.env not in ("dev", "test") or not self._settings.registry_auto_approve:
            raise PackAutoloadError(
                "AEP_PACKS_AUTOLOAD needs AEP_ENV dev or test with AEP_REGISTRY_AUTO_APPROVE=true"
            )
        root = Path(packs_dir)
        problem = await asyncio.to_thread(autoload_problem, root, names)
        if problem is not None:
            raise PackAutoloadError(problem)
        walked: list[AutoloadedPack] = []
        for name in names:
            bundle = await asyncio.to_thread(load_pack, root / name)
            walked.append(await self._autoload_one(bundle, name))
        return AutoloadReport(tuple(walked))

    async def _autoload_one(self, bundle: PackBundle, name: str) -> AutoloadedPack:
        actor = TransitionActor.autoload()
        checked = await self.validate(bundle)
        if not checked.valid:
            # Nothing is stored for a pack that does not validate: the typo is fixed and the seed run again.
            first = "; ".join(f"{i.rule} {i.file} {i.message}" for i in checked.errors[:3])
            raise PackAutoloadError(
                f"pack {name!r} does not validate ({len(checked.errors)} errors): {first}"
            )
        try:
            result = await self.submit(bundle, AUTOLOAD_ACTOR)
        except PlatformError as exc:
            if exc.details.get("reason") == "version_exists":
                raise PackAutoloadError(
                    f"pack {name!r}: this version is already registered with different content; "
                    "raise `metadata.version` in pack.yaml (a release never changes)"
                ) from None
            raise PackAutoloadError(f"pack {name!r} cannot be installed: {exc.code} {exc.details}") from None
        pack = _pack_manifest(bundle)
        assert pack is not None  # `submit` refused a bundle that names none
        if not result.report.valid:
            first = "; ".join(f"{i.rule} {i.file} {i.message}" for i in result.report.errors[:3])
            raise PackAutoloadError(
                f"pack {name!r} does not validate ({len(result.report.errors)} errors): {first}"
            )
        outcome = "installed" if result.created else "unchanged"
        status = result.status
        while status in _AUTOLOAD_NEXT:
            moved = await self._lifecycle.transition(
                result.release_id, _AUTOLOAD_NEXT[status], actor, "development autoload"
            )
            status = moved.release.status
        if status not in ("active", "deprecated"):
            # Suspended, retired or rejected by someone: the autoload never undoes a person's decision.
            outcome = f"skipped:{status}"
        return AutoloadedPack(pack.metadata.id, pack.metadata.version, result.release_id, outcome)

    # ------------------------------------------------------------------------------ tenant packs

    async def enable(
        self,
        tenant_id: str,
        pack_id: str,
        actor: str,
        *,
        config: Mapping[str, JsonValue] | None = None,
        conn: AsyncConnection | None = None,
        confirmed: Confirmation | None = None,
    ) -> EnableResult:
        """Enable a pack for a tenant: the row, the pack's default bindings (a row the tenant already has
        keeps its status, so a suppressed default stays suppressed), the revision bump and the audit events
        — one transaction. Callers that are an interface hold a pack with a sensitive default for a second
        person first (`sensitive_defaults`); this method is the act itself.

        Given `conn` — a control session of `tenant_id` — it writes in the caller's transaction, commits
        nothing and leaves dropping the caches to the caller once that commits (`changed()`): a held enable is
        applied in its decision's transaction (02 §21.3). `confirmed` names who confirmed a held enable; the
        event's actor is then that person, with `requested_by` (`actor`), `change_id` and `confirmed_by`.
        """
        if conn is not None:
            return await self._enable(conn, tenant_id, pack_id, actor, config, confirmed)
        async with control_session(self._engines, tenant_id) as own:
            result = await self._enable(own, tenant_id, pack_id, actor, config, confirmed)
        self._on_change()
        return result

    def changed(self) -> None:
        """Drop this process's caches after a transaction that enabled a pack through `enable(conn=…)`."""
        self._on_change()

    async def _enable(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        pack_id: str,
        actor: str,
        config: Mapping[str, JsonValue] | None,
        confirmed: Confirmation | None,
    ) -> EnableResult:
        now = self._clock.now()
        if not await self._repo.tenant_exists(conn, tenant_id):
            raise PlatformError("resource.not_found")
        # Shared with the pack's activation, which takes the row for update: an enable never reads a
        # release that is being replaced.
        if not await self._repo.share_pack(conn, pack_id):
            raise PlatformError("resource.not_found")
        release = await self._repo.active_release(conn, pack_id)
        if release is None:
            raise PlatformError("conflict.state", details={"reason": "pack_not_active", "pack_id": pack_id})
        spec = DomainPackManifest.model_validate(release.manifest).spec
        defaults = [(b.principal, permission) for b in spec.role_bindings for permission in b.permissions]
        await self._repo.upsert_tenant_pack(
            conn, tenant_id=tenant_id, pack_id=pack_id, enabled=True, config=config, actor=actor, now=now
        )
        added = await self._repo.seed_default_bindings(
            conn, tenant_id=tenant_id, pack_id=pack_id, defaults=defaults, actor="system:pack", now=now
        )
        if added:
            await self._repo.bump_bindings_version(conn, tenant_id, now)
        revision = await self._repo.bump_revision(conn, now)
        chain = list(confirmed.chain) if confirmed is not None else _chain(actor)
        details: dict[str, JsonValue] = {
            "pack_id": pack_id,
            "version": release.version,
            "release_id": release.release_id,
            "enabled": True,
            "seeded": len(added),
            "registry_revision": revision,
        }
        if confirmed is not None:
            details |= {
                "requested_by": actor,
                "change_id": confirmed.change_id,
                "confirmed_by": confirmed.subject_id,
            }
        subject = confirmed.subject_id if confirmed is not None else actor
        await self._audit.emit(
            conn,
            AuditEvent(
                tenant_id=tenant_id,
                event_type="tenant.pack_changed",
                outcome="success",
                actor=chain,
                subject_id=None if subject.startswith("system:") else subject,
                target={"type": "pack", "id": pack_id},
                details=details,
            ),
        )
        if added:
            await self._audit.emit(
                conn,
                AuditEvent(
                    tenant_id=tenant_id,
                    event_type="tenant.role_bindings_changed",
                    outcome="success",
                    actor=chain,
                    target={"type": "pack", "id": pack_id},
                    details={
                        "source": "pack",
                        "pack_id": pack_id,
                        "version": release.version,
                        "release_id": release.release_id,
                        "added": [{"principal": p, "permission": q} for p, q in added],
                    },
                ),
            )
        return EnableResult(pack_id, release.release_id, release.version, len(added))

    async def disable(self, tenant_id: str, pack_id: str, actor: str) -> bool:
        """Turn a pack off for a tenant. The rows stay — the resolver ignores the bindings of a pack that is
        not enabled — so suppressions survive a disable and a re-enable. False when it was not enabled."""
        now = self._clock.now()
        async with control_session(self._engines, tenant_id) as conn:
            rows = [
                r
                for r in await self._repo.tenant_packs(conn, tenant_id)
                if r.pack_id == pack_id and r.enabled
            ]
            if not rows:
                return False
            await self._repo.upsert_tenant_pack(
                conn, tenant_id=tenant_id, pack_id=pack_id, enabled=False, config=None, actor=actor, now=now
            )
            revision = await self._repo.bump_revision(conn, now)
            await self._audit.emit(
                conn,
                AuditEvent(
                    tenant_id=tenant_id,
                    event_type="tenant.pack_changed",
                    outcome="success",
                    actor=_chain(actor),
                    subject_id=None if actor.startswith("system:") else actor,
                    target={"type": "pack", "id": pack_id},
                    details={"pack_id": pack_id, "enabled": False, "registry_revision": revision},
                ),
            )
        self._on_change()
        return True


def _chain(actor: str) -> list[Actor]:
    if actor.startswith("system:"):
        return [Actor(type="platform", id=actor)]
    return [Actor(type="user", id=actor), PLATFORM_ACTOR]


# --------------------------------------------------------------------------------------- composition


@dataclass
class RegistryServices:
    """The registry's parts, built once by the composition root (05 §1)."""

    cache: RegistryCache
    lifecycle: Lifecycle
    installer: Installer
    repository: RegistryRepository = field(default_factory=RegistryRepository)


def build_registry(
    engines: Engines,
    settings: Settings,
    clock: Clock,
    audit: AuditEmitter,
    *,
    on_change: Callable[[], None] | None = None,
    checks: ActivationChecks | None = None,
    pins: PinnedVersions | None = None,
    bundle: BundleMeta | None = None,
    id_factory: Callable[[str], str] = new_id,
    plan_checker: PlanExampleChecker | None = None,
) -> RegistryServices:
    repository = RegistryRepository()
    cache = RegistryCache(DatabaseSnapshotSource(engines, repository), clock)

    def changed() -> None:
        cache.invalidate()
        if on_change is not None:
            on_change()

    lifecycle = Lifecycle(
        engines,
        settings,
        clock,
        audit,
        repository,
        checks=checks,
        pins=pins,
        bundle=bundle,
        follow_up=TenantReleaseSync(engines, clock, audit, repository, cache),
        on_change=changed,
        id_factory=id_factory,
    )
    installer = Installer(
        engines,
        settings,
        clock,
        audit,
        repository,
        lifecycle,
        on_change=changed,
        id_factory=id_factory,
        plan_checker=plan_checker,
    )
    return RegistryServices(cache, lifecycle, installer, repository)
