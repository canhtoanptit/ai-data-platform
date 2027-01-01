"""The release lifecycle (08 §9): a state machine in which every transition the document does not list is
refused.

`draft → validated → security_review → approved → active → deprecated → retired`, with `rejected` and
`suspended` as side exits. A release moves as a unit: every item in it carries its status.

`TRANSITIONS` is the table of 08 §9 — who may make each move and what it asks of them. `check_transition` is
the pure part: the table, the plane, the permission, separation of duties, the comment.
`Lifecycle.transition` is the rest: it takes the pack's row, so that two moves of one release (or two
activations of one pack) cannot both win, re-reads the release under that lock, checks again, and writes the
new status, the items' status, the
`control.registry_transitions` row, the `registry.transition` audit event and the revision bump in ONE
transaction on `control_session("_platform")`.

A release that ships a policy file is activated — by anyone, the autoload included — only while the running
policy bundle's `pack_policies` entry for its pack equals the release's `policy_hash` (04 §4.2): otherwise the
pack would be live with its own rules silently missing, so the bundle is always deployed first. The bundle is
read through the `BundleMeta` port at the moment of activation; a lifecycle without one, or a decision point
that cannot answer, activates no such release.

Three checks belong to work packages that do not exist yet — a verified signature (WP-8.1), a passing
evaluation run for every suite (WP-7.2) and a stored containment report (WP-6.11). Their port is
`ActivationChecks`; until they land its placeholder names each as unmet, so **no one but the development
autoload (`system:autoload`, `dev`/`test` only) can activate a release**. That is the fail-closed reading of
an unbuilt check, never an open one.
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

import structlog
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.auth.context import PLATFORM_ACTOR
from aep.common.clock import Clock
from aep.common.errors import PlatformError
from aep.common.ids import IdPrefix, new_id
from aep.common.settings import Settings
from aep.common.types import Actor, JsonValue, Principal
from aep.observability.audit import AuditEmitter, AuditEvent
from aep.policies.ports import BundleMeta
from aep.policies.scopes import MACHINE_PERMISSIONS, has_permission, is_operator
from aep.registry.manifests import DomainPackManifest, ToolManifest
from aep.registry.repository import ItemRecord, RegistryRepository, ReleaseRecord, ReleaseStatus, TrustTier
from aep.registry.snapshot import RegistrySnapshot
from aep.storage.engine import Engines
from aep.storage.session import PLATFORM_TENANT, control_session

_log = structlog.get_logger(__name__)

AUTOLOAD_ACTOR = "system:autoload"
VALIDATOR_ACTOR = "system:validator"

# A transition to or from one of these changes what is routable, so it bumps `registry_revision` (03 §4).
_ROUTABLE = frozenset({"active", "deprecated", "suspended", "retired"})

Who = Literal["automatic", "submitter", "reviewer", "activator", "killswitch"]


@dataclass(frozen=True)
class Rule:
    """One row of the table in 08 §9."""

    who: Who
    permission: str | None  # None: nobody asks for it; the installer makes the move
    comment_required: bool = False
    not_submitter: bool = False  # the reviewer is not the person who submitted
    not_suspender: bool = False  # the re-activator is not the person who suspended


TRANSITIONS: dict[tuple[str, str], Rule] = {
    ("draft", "validated"): Rule("automatic", None),
    ("validated", "security_review"): Rule("submitter", "platform.registry.submit"),
    ("security_review", "approved"): Rule(
        "reviewer", "platform.registry.review", comment_required=True, not_submitter=True
    ),
    ("security_review", "rejected"): Rule("reviewer", "platform.registry.review", comment_required=True),
    ("approved", "active"): Rule("activator", "platform.registry.activate"),
    ("active", "deprecated"): Rule("activator", "platform.registry.activate"),
    ("deprecated", "retired"): Rule("activator", "platform.registry.activate"),
    ("active", "suspended"): Rule("killswitch", "platform.killswitch", comment_required=True),
    ("deprecated", "suspended"): Rule("killswitch", "platform.killswitch", comment_required=True),
    # Reinstate: back to the last good release, in one authorised step (08 §9, §10.1).
    ("deprecated", "active"): Rule("activator", "platform.registry.activate", comment_required=True),
    ("suspended", "active"): Rule(
        "activator", "platform.registry.activate", comment_required=True, not_suspender=True
    ),
}


@dataclass(frozen=True)
class TransitionActor:
    """Who asks for a move. `permissions` are the subject's resolved permissions — already without operator
    permissions unless the subject is of the operator tenant — and `check_transition` still asks the
    tenant."""

    subject_id: str
    tenant_id: str
    permissions: frozenset[str]
    kind: Literal["user", "service", "system"] = "user"

    @classmethod
    def from_principal(cls, principal: Principal) -> "TransitionActor":
        return cls(principal.subject_id, principal.tenant_id, principal.permissions, principal.subject_type)

    @classmethod
    def autoload(cls) -> "TransitionActor":
        return cls(AUTOLOAD_ACTOR, PLATFORM_TENANT, frozenset(), "system")

    @property
    def is_autoload(self) -> bool:
        return self.kind == "system" and self.subject_id == AUTOLOAD_ACTOR

    def chain(self) -> list[Actor]:
        if self.kind == "system":
            return [Actor(type="platform", id=self.subject_id)]
        return [Actor(type=self.kind, id=self.subject_id), PLATFORM_ACTOR]


@dataclass(frozen=True)
class ReleaseFacts:
    """What `check_transition` needs to know about the release, and nothing it could mutate."""

    status: str
    submitted_by: str
    suspended_by: str | None = None
    warning_rules: frozenset[str] = frozenset()


def _denied(reason: str, **details: JsonValue) -> PlatformError:
    return PlatformError("policy.denied", details={"reason": reason, **details})


def _autoload_allowed(settings: Settings) -> bool:
    return settings.env in ("dev", "test") and settings.registry_auto_approve


def check_transition(
    release: ReleaseFacts,
    to: str,
    actor: TransitionActor,
    comment: str,
    settings: Settings,
    *,
    trust_tier: str | None = None,
    automatic: bool = False,
) -> Rule:
    """Refuse a move the table does not list, or that this actor may not make; return its rule otherwise.

    `automatic` is for the installer's own `draft → validated`. Everything else comes from a person, a
    machine or the development autoload; whichever it is, the plane is checked first: every transition of
    08 §9 is an operator's action, and a permission counts only for a subject of the operator tenant (04
    §4.7)."""
    rule = TRANSITIONS.get((release.status, to))
    if actor.is_autoload:
        if not _autoload_allowed(settings):
            raise _denied("autoload_not_allowed")
    elif not automatic:
        if not is_operator(actor.tenant_id, settings):
            raise _denied("scope.operator_only")
    if rule is None:
        raise PlatformError(
            "conflict.state",
            f"A release does not move from {release.status} to {to}.",
            details={"reason": "illegal_transition", "from": release.status, "to": to},
        )
    if rule.who == "automatic":
        if not automatic:
            raise PlatformError(
                "conflict.state", details={"reason": "automatic_transition", "from": release.status, "to": to}
            )
        return rule
    if automatic:  # the installer asked for a move that is not its own
        raise PlatformError("conflict.state", details={"reason": "illegal_transition"})
    if rule.permission is not None and not actor.is_autoload:
        if actor.kind == "service" and rule.permission not in MACHINE_PERMISSIONS:
            # A machine does work; it does not administer (02 §21.1, 04 §3.8), whatever it was bound.
            raise _denied("service.not_permitted", permission=rule.permission)
        if not has_permission(actor.permissions, rule.permission):
            raise _denied("permission", permission=rule.permission)
    if actor.is_autoload:
        # The development loader walks its own packs through every step; it has no second person to be.
        _log.info("registry.autoload_skips_separation_of_duties", from_status=release.status, to=to)
    else:
        if rule.who == "submitter" and actor.subject_id != release.submitted_by:
            raise _denied("not_submitter")
        if rule.not_submitter and actor.subject_id == release.submitted_by:
            raise _denied("separation_of_duties", rule="reviewer_is_submitter")
        if (
            rule.not_suspender
            and release.suspended_by is not None
            and actor.subject_id == release.suspended_by
        ):
            raise _denied("separation_of_duties", rule="reactivator_is_suspender")
    if rule.comment_required and not comment.strip():
        raise PlatformError("request.invalid", details={"reason": "comment_required", "to": to})
    if to == "approved":
        if trust_tier is not None and trust_tier not in ("trusted_in_process", "isolated_remote"):
            raise PlatformError("request.invalid", details={"reason": "trust_tier"})
        unaccepted = sorted(
            r for r in release.warning_rules if re.search(rf"\b{re.escape(r)}\b", comment) is None
        )
        # The development autoload has no reviewer to write the comment; it is dev and test only.
        if unaccepted and not actor.is_autoload:
            # 08 §9: every coverage warning is fixed or accepted, by rule id, in the comment.
            raise PlatformError(
                "conflict.state",
                "Every warning is fixed or accepted by rule id in the comment; not yet: "
                f"{', '.join(unaccepted)}.",
                details={"reason": "warnings_not_accepted", "rules": list(unaccepted)},
            )
    return rule


# ----------------------------------------------------------------------------------------------- ports


@dataclass(frozen=True)
class ActivationContext:
    release: ReleaseRecord
    suites: int  # EvaluationSuite items in the release
    actor: TransitionActor


class ActivationChecks(Protocol):
    """The preconditions of `approved → active` that need what later work packages build (08 §9): the
    signature (WP-8.1), a passing run per suite (WP-7.2), a stored containment report (WP-6.11). Returns the
    names of those not met; an empty list means all are."""

    async def unmet(self, context: ActivationContext) -> list[str]: ...


class PendingActivationChecks:
    """The placeholder until those work packages land: each check that is not built is reported as not met.

    The signature is not asked of a development stack (`AEP_ENV` dev or test, 08 §9); every other check is
    asked everywhere. Fail closed: no one but the autoload — which the caller exempts — activates anything.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def unmet(self, context: ActivationContext) -> list[str]:
        unmet: list[str] = []
        if self._settings.env not in ("dev", "test"):
            unmet.append("signature_not_verified")
        if context.suites:
            unmet.append("evaluation_runs_missing")
        unmet.append("containment_report_missing")
        return unmet


class PinnedVersions(Protocol):
    """How many in-flight workflows pin a release (`deprecated → retired`, 08 §9)."""

    async def in_flight(self, release_id: str) -> int: ...


class NoDurableWork:
    """Correct, not merely convenient, until WP-4.2: before any workflow table exists nothing can be in
    flight."""

    async def in_flight(self, release_id: str) -> int:
        return 0


class ActivationFollowUp(Protocol):
    """What happens in each tenant that has the pack enabled once a release of it is active (the
    installer)."""

    async def before_activation(self) -> RegistrySnapshot: ...

    async def release_activated(
        self, release: ReleaseRecord, before: RegistrySnapshot, actor: TransitionActor
    ) -> list[str]: ...


@dataclass(frozen=True)
class TransitionResult:
    release: ReleaseRecord
    from_status: str
    superseded: ReleaseRecord | None = None
    failed_tenants: tuple[str, ...] = ()


ChangeListener = Callable[[], None]


class Lifecycle:
    def __init__(
        self,
        engines: Engines,
        settings: Settings,
        clock: Clock,
        audit: AuditEmitter,
        repository: RegistryRepository,
        *,
        checks: ActivationChecks | None = None,
        pins: PinnedVersions | None = None,
        bundle: BundleMeta | None = None,
        follow_up: ActivationFollowUp | None = None,
        on_change: ChangeListener | None = None,
        id_factory: Callable[[str], str] = new_id,
    ) -> None:
        self._engines = engines
        self._settings = settings
        self._clock = clock
        self._audit = audit
        self._repo = repository
        self._checks: ActivationChecks = checks or PendingActivationChecks(settings)
        self._pins: PinnedVersions = pins or NoDurableWork()
        self._bundle = bundle
        self._follow_up = follow_up
        self._on_change: ChangeListener = on_change or (lambda: None)
        self._new_id = id_factory

    async def transition(
        self,
        release_id: str,
        to: str,
        actor: TransitionActor,
        comment: str = "",
        *,
        trust_tier: TrustTier | None = None,
        force: bool = False,
    ) -> TransitionResult:
        """One move of one release, with its items, its history row, its audit event and its revision bump in
        one transaction. Anything the table or the preconditions refuse is a `PlatformError` and changes
        nothing."""
        before = await self._follow_up.before_activation() if self._follow_up and to == "active" else None
        try:
            async with control_session(self._engines, PLATFORM_TENANT) as conn:
                result = await self.transition_in(
                    conn, release_id, to, actor, comment, trust_tier=trust_tier, force=force
                )
        except PlatformError as exc:
            if exc.code == "policy.denied":
                await self._audit_denied(release_id, to, actor, exc)
            raise
        self._on_change()
        if (
            before is not None
            and self._follow_up is not None
            and result.from_status in ("approved", "deprecated")
        ):
            failed = await self._follow_up.release_activated(result.release, before, actor)
            result = TransitionResult(result.release, result.from_status, result.superseded, tuple(failed))
            self._on_change()
        return result

    async def _audit_denied(
        self, release_id: str, to: str, actor: TransitionActor, exc: PlatformError
    ) -> None:
        await self._audit.emit_platform(
            AuditEvent(
                tenant_id=PLATFORM_TENANT,
                event_type="registry.transition",
                outcome="denied",
                actor=actor.chain(),
                subject_id=actor.subject_id,
                target={"type": "release", "id": release_id},
                details={"to": to, **exc.details},
            )
        )

    async def move_to_validated(self, conn: AsyncConnection, release_id: str) -> ReleaseRecord:
        """The installer's own move, `draft → validated`, in the transaction that stores the release: not
        anyone's request, so it carries no actor's permission — and `check_transition` refuses it to everyone
        who is not the installer."""
        actor = TransitionActor(VALIDATOR_ACTOR, PLATFORM_TENANT, frozenset(), "system")
        result = await self.transition_in(
            conn, release_id, "validated", actor, "validation passed", automatic=True
        )
        return result.release

    async def transition_in(
        self,
        conn: AsyncConnection,
        release_id: str,
        to: str,
        actor: TransitionActor,
        comment: str,
        *,
        trust_tier: TrustTier | None = None,
        force: bool = False,
        automatic: bool = False,
    ) -> TransitionResult:
        now = self._clock.now()
        repo = self._repo
        release = await repo.get_release(conn, release_id)
        if release is None:
            raise PlatformError("resource.not_found")
        # One pack, one move at a time: a second request for the same release waits here, then finds the
        # release where the first left it. The pack's row is always taken before the release's.
        await repo.lock_pack(conn, release.pack_id)
        locked = await repo.get_release(conn, release_id, for_update=True)
        assert locked is not None  # releases are never deleted
        release = locked
        suspended_by = await repo.last_actor_into(conn, release_id, "suspended")
        rule = check_transition(
            ReleaseFacts(
                release.status, release.submitted_by, suspended_by, _warning_rules(release.validation)
            ),
            to,
            actor,
            comment,
            self._settings,
            trust_tier=trust_tier,
            automatic=automatic,
        )
        from_status = release.status
        items = await repo.items_of_release(conn, release_id)
        superseded: ReleaseRecord | None = None
        if to == "active":
            await self._check_pack_policy(release)
            if from_status == "approved":
                await self._check_activation(conn, release, items, actor)
                superseded = await self._supersede(conn, release, actor, now)
            else:  # suspended or deprecated → active: never a second active release of one pack
                current = await repo.active_release(conn, release.pack_id)
                if current is not None:
                    raise PlatformError(
                        "conflict.state",
                        "Another release of this pack is active; suspend it first, a reinstated or "
                        "reactivated release does not replace it.",
                        details={"reason": "another_release_active", "release_id": current.release_id},
                    )
                if from_status == "deprecated":
                    # Reinstate: the deployment must be able to activate it today, exactly as for approval.
                    await self._check_activation(conn, release, items, actor)
        if (from_status, to) == ("active", "deprecated"):
            # 08 §9: "a newer version is active, or a retirement date is set". Activating a newer version
            # deprecates this one in the same transaction, so by hand this move is never allowed; there is no
            # retirement date to set yet.
            raise PlatformError(
                "conflict.state",
                "A release is deprecated by activating a newer one; there is no retirement date to set.",
                details={"reason": "no_newer_version_active"},
            )
        if (from_status, to) == ("deprecated", "retired"):
            if force and not comment.strip():
                raise PlatformError("request.invalid", details={"reason": "comment_required", "to": to})
            pinned = 0 if force else await self._pins.in_flight(release_id)
            if pinned:
                raise PlatformError(
                    "conflict.state",
                    f"{pinned} workflow(s) in flight pin this release; retire it with `force` and a comment.",
                    details={"reason": "in_flight_workflows", "count": pinned},
                )
        await self._apply(conn, release, to, actor, comment, now, trust_tier, rule)
        updated = await repo.get_release(conn, release_id)
        assert updated is not None
        return TransitionResult(updated, from_status, superseded)

    async def _check_pack_policy(self, release: ReleaseRecord) -> None:
        """04 §4.2: the release's policy file is the one the running bundle serves for its pack."""
        if release.policy_hash is None:
            return
        served = (
            None if self._bundle is None else (await self._bundle.meta()).pack_policies.get(release.pack_id)
        )
        if served != release.policy_hash:
            raise PlatformError(
                "conflict.state",
                "The release ships a policy file the running policy bundle does not hold; deploy the bundle "
                "first (aep policies build), then activate.",
                details={"reason": "activation_preconditions", "unmet": ["pack_policy_not_in_bundle"]},
            )

    async def _check_activation(
        self,
        conn: AsyncConnection,
        release: ReleaseRecord,
        items: Sequence[ItemRecord],
        actor: TransitionActor,
    ) -> None:
        owners = await self._repo.foreign_active_items(
            conn, release.pack_id, [(i.kind, i.item_id) for i in items]
        )
        if owners:
            raise PlatformError(
                "conflict.state",
                "Another pack's active release already owns an item of this one.",
                details={
                    "reason": "collision",
                    "items": [f"{kind}:{item_id} (pack {pack})" for kind, item_id, pack in owners],
                },
            )
        if actor.is_autoload:
            return  # exempt, and `check_transition` allows the autoload only in dev and test
        suites = sum(1 for item in items if item.kind == "evaluation_suite")
        unmet = await self._checks.unmet(ActivationContext(release, suites, actor))
        if unmet:
            raise PlatformError(
                "conflict.state",
                f"The release cannot be activated yet; not met: {', '.join(unmet)}.",
                details={"reason": "activation_preconditions", "unmet": list(unmet)},
            )

    async def _supersede(
        self, conn: AsyncConnection, release: ReleaseRecord, actor: TransitionActor, now: datetime
    ) -> ReleaseRecord | None:
        """Activation deprecates the pack's previously active release, and its items, in the same transaction
        (08 §9): one move more, with its own history row and audit event."""
        previous = await self._repo.active_release(conn, release.pack_id)
        if previous is None or previous.release_id == release.release_id:
            return None
        await self._move(
            conn,
            previous,
            "deprecated",
            actor,
            f"superseded by {release.release_id} ({release.version})",
            now,
            only_from=("active",),
            extra={"superseded_by": release.release_id},
        )
        return previous

    async def _apply(
        self,
        conn: AsyncConnection,
        release: ReleaseRecord,
        to: str,
        actor: TransitionActor,
        comment: str,
        now: datetime,
        trust_tier: TrustTier | None,
        rule: Rule,
    ) -> None:
        values: dict[str, object] = {}
        granted = release.trust_tier
        if to in ("approved", "rejected"):
            values.update(reviewed_by=actor.subject_id, reviewed_at=now)
        if to == "approved":
            granted = trust_tier or release.trust_tier
            values["trust_tier"] = granted
        if to == "active" and release.status == "approved":
            values["activated_at"] = now
        only_from = (release.status,)
        await self._move(conn, release, to, actor, comment, now, only_from=only_from, release_values=values)
        if to == "active":
            manifest = DomainPackManifest.model_validate(release.manifest)
            await self._repo.describe_pack(
                conn,
                pack_id=release.pack_id,
                display_name=manifest.metadata.title,
                owner=manifest.metadata.owner,
                description=manifest.metadata.description,
                trust_tier=granted,
            )
            await self._identities(conn, release)

    async def _identities(self, conn: AsyncConnection, release: ReleaseRecord) -> None:
        """A distinct identity for each agent and each connector the release brings (04 §3.3, 03 §4): an
        agent's by its id, a tool's by its `connector.identity`. Activating a release that names one already
        on record adds nothing."""
        wanted: dict[tuple[str, str], None] = {}
        for item in await self._repo.items_of_release(conn, release.release_id):
            if item.kind == "agent":
                wanted[("agent", item.item_id)] = None
            elif item.kind == "tool":
                wanted[("connector", ToolManifest.model_validate(item.manifest).spec.connector.identity)] = (
                    None
                )
        added = await self._repo.ensure_identities(
            conn, [(self._new_id(IdPrefix.AGENT_IDENTITY), kind, ref) for kind, ref in wanted]
        )
        _log.info("registry.identities", release_id=release.release_id, wanted=len(wanted), added=added)

    async def _move(
        self,
        conn: AsyncConnection,
        release: ReleaseRecord,
        to: str,
        actor: TransitionActor,
        comment: str,
        now: datetime,
        *,
        only_from: Sequence[str],
        release_values: dict[str, object] | None = None,
        extra: dict[str, JsonValue] | None = None,
    ) -> None:
        repo = self._repo
        target: ReleaseStatus = to  # type: ignore[assignment]  # `check_transition` knows only legal targets
        await repo.update_release(conn, release.release_id, status=target, **(release_values or {}))
        moved = await repo.set_items_status(
            conn, release.release_id, to=target, actor=actor.subject_id, now=now, only_from=only_from
        )
        await repo.insert_transition(
            conn,
            transition_id=self._new_id(IdPrefix.REGISTRY_TRANSITION),
            release_id=release.release_id,
            from_status=release.status,
            to_status=to,
            actor=actor.subject_id,
            comment=comment,
            now=now,
        )
        details: dict[str, JsonValue] = {
            "pack_id": release.pack_id,
            "version": release.version,
            "from": release.status,
            "to": to,
            "items": moved,
            "has_comment": bool(comment.strip()),
            **(extra or {}),
        }
        if release.status in _ROUTABLE or to in _ROUTABLE:
            details["registry_revision"] = await repo.bump_revision(conn, now)
        await self._audit.emit(
            conn,
            AuditEvent(
                tenant_id=PLATFORM_TENANT,
                event_type="registry.transition",
                outcome="success",
                actor=actor.chain(),
                subject_id=actor.subject_id,
                target={"type": "release", "id": release.release_id},
                details=details,
            ),
        )


def _warning_rules(validation: dict[str, JsonValue]) -> frozenset[str]:
    issues = validation.get("issues")
    if not isinstance(issues, list):
        return frozenset()
    return frozenset(
        str(issue["rule"])
        for issue in issues
        if isinstance(issue, dict) and issue.get("severity") == "warning" and "rule" in issue
    )
