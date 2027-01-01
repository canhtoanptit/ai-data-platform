"""`/v1/registry`: submitting a pack release and moving it through its lifecycle (02 §6, 08 §9).

Every route here is an operator's: the permission **and** a subject of the operator tenant (04 §4.7), as the
policy engine decides it (`registry.submit`, `registry.read`, … on a `release`, 02 §12.3; from outside the
operator tenant `scope.operator_only`). `POST /v1/registry/validate` never persists; `POST
/v1/registry/releases` validates again with this deployment's own settings, whatever the first call said. The
transition endpoint asks the engine for the action of the status it moves to — `registry.submit` into review,
`registry.review` to approve or reject, `registry.activate` to activate, deprecate or retire,
`killswitch.use` to suspend — and for a recent sign-in; the lifecycle then checks the move itself again (the
table of 08 §9: the plane, the permission, the submitter, separation of duties), as it does for the command
line and the development autoload, which no engine is asked about.

Until WP-8.1 builds the signed archive, a pack travels as `{"files": {"<path>": "<text>"}}`, within the 64 KiB
every body is held to; WP-8.1 replaces it with the multipart bundle and its own limit.
"""

import asyncio
from datetime import datetime
from typing import Final, Literal

from fastapi import APIRouter, Depends, Request, Response

from aep.api.body import StrictBody, StrictJsonRoute
from aep.api.deps import ContainerDep, CtxDep, PrincipalDep, require_permission, require_recent_sign_in
from aep.common.clock import format_timestamp
from aep.common.errors import PlatformError
from aep.common.ids import is_id
from aep.common.types import ContractModel, RequestContext
from aep.policies.models import PolicyDecision, PolicyResource
from aep.policies.resources import platform_resource
from aep.registry.installer import load_pack_from_files
from aep.registry.issues import ValidationReport
from aep.registry.lifecycle import TransitionActor
from aep.registry.repository import ReleaseRecord, TransitionRecord, TrustTier
from aep.storage.session import PLATFORM_TENANT, control_session

router = APIRouter(prefix="/v1/registry", tags=["registry"], route_class=StrictJsonRoute)


class PackFiles(StrictBody):
    files: dict[str, str]


class SubmitRequest(PackFiles):
    signature: str | None = None  # recorded with the release; verified at activation (WP-8.1)


class ReleaseSummary(ContractModel):
    release_id: str
    pack_id: str
    version: str
    status: str
    trust_tier: str
    content_hash: str
    platform_compat: str
    signed: bool
    submitted_by: str
    submitted_at: str
    reviewed_by: str | None
    reviewed_at: str | None
    activated_at: str | None


class SubmitResponse(ContractModel):
    release_id: str
    status: str
    created: bool
    validation: ValidationReport


class TransitionView(ContractModel):
    from_status: str
    to_status: str
    actor: str
    comment: str
    created_at: str


class ReleaseDetail(ContractModel):
    release: ReleaseSummary
    validation: ValidationReport
    transitions: list[TransitionView]


class TransitionRequest(StrictBody):
    to: Literal[
        "draft",
        "validated",
        "security_review",
        "approved",
        "active",
        "deprecated",
        "retired",
        "rejected",
        "suspended",
    ]
    trust_tier: TrustTier | None = None
    comment: str = ""
    force: bool = False


class TransitionResponse(ContractModel):
    release: ReleaseSummary
    superseded: str | None
    follow_up_failed: list[str]


def _stamp(value: datetime | None) -> str | None:
    return None if value is None else format_timestamp(value)


def summary(release: ReleaseRecord) -> ReleaseSummary:
    return ReleaseSummary(
        release_id=release.release_id,
        pack_id=release.pack_id,
        version=release.version,
        status=release.status,
        trust_tier=release.trust_tier,
        content_hash=release.content_hash,
        platform_compat=release.platform_compat,
        signed=release.signature is not None,
        submitted_by=release.submitted_by,
        submitted_at=format_timestamp(release.submitted_at),
        reviewed_by=release.reviewed_by,
        reviewed_at=_stamp(release.reviewed_at),
        activated_at=_stamp(release.activated_at),
    )


def _transition_view(row: TransitionRecord) -> TransitionView:
    return TransitionView(
        from_status=row.from_status,
        to_status=row.to_status,
        actor=row.actor,
        comment=row.comment,
        created_at=format_timestamp(row.created_at),
    )


def _release_id(release_id: str) -> str:
    # A malformed id names nothing: the same 404 as an unknown one.
    if not is_id(release_id, "rel"):
        raise PlatformError("resource.not_found")
    return release_id


def _release(request: Request) -> PolicyResource:
    """The release a path names, as policy sees it; a malformed id is recorded as `*`, not as what was
    sent."""
    named = request.path_params.get("release_id")
    return platform_resource("release", named if isinstance(named, str) and is_id(named, "rel") else "*")


def _releases(_ctx: RequestContext, _request: Request) -> PolicyResource:
    return platform_resource("release")


def _named_release(_ctx: RequestContext, request: Request) -> PolicyResource:
    return _release(request)


# The action of a move, by the status it moves to (08 §9, 02 §12.3). `draft` and `validated` are the
# installer's own moves, which the lifecycle refuses to anyone who asks; asking for one is the submitter's
# business, so it is decided as `registry.submit` and then refused by the lifecycle.
MOVE_ACTIONS: Final[dict[str, str]] = {
    "draft": "registry.submit",
    "validated": "registry.submit",
    "security_review": "registry.submit",
    "approved": "registry.review",
    "rejected": "registry.review",
    "active": "registry.activate",
    "deprecated": "registry.activate",
    "retired": "registry.activate",
    "suspended": "killswitch.use",
}


@router.post("/validate", dependencies=[Depends(require_permission("registry.submit", _releases))])
async def validate_bundle(body: PackFiles, container: ContainerDep) -> ValidationReport:
    bundle = await asyncio.to_thread(load_pack_from_files, body.files)
    return await container.registry.installer.validate(bundle)


@router.post(
    "/releases", status_code=201, dependencies=[Depends(require_permission("registry.submit", _releases))]
)
async def submit_release(
    body: SubmitRequest, principal: PrincipalDep, container: ContainerDep, response: Response
) -> SubmitResponse:
    bundle = await asyncio.to_thread(load_pack_from_files, body.files)
    result = await container.registry.installer.submit(bundle, principal.subject_id, signature=body.signature)
    if not result.created:
        response.status_code = 200  # the same bundle again is the same release
    return SubmitResponse(
        release_id=result.release_id, status=result.status, created=result.created, validation=result.report
    )


@router.get(
    "/releases/{release_id}", dependencies=[Depends(require_permission("registry.read", _named_release))]
)
async def get_release(release_id: str, container: ContainerDep) -> ReleaseDetail:
    repo = container.registry.repository
    async with control_session(container.engines, PLATFORM_TENANT) as conn:
        release = await repo.get_release(conn, _release_id(release_id))
        if release is None:
            raise PlatformError("resource.not_found")
        transitions = await repo.transitions_of(conn, release.release_id)
    return ReleaseDetail(
        release=summary(release),
        validation=ValidationReport.model_validate(release.validation),
        transitions=[_transition_view(t) for t in transitions],
    )


async def move_allowed(
    body: TransitionRequest,
    request: Request,
    ctx: CtxDep,
    container: ContainerDep,
) -> PolicyDecision:
    """The engine's decision on the move asked for, before the release is looked up: from outside the operator
    plane a `403` whether or not the release exists."""
    return await container.policy.require(MOVE_ACTIONS[body.to], _release(request), ctx)


@router.post(
    "/releases/{release_id}/transitions",
    dependencies=[Depends(move_allowed), Depends(require_recent_sign_in)],
)
async def transition_release(
    release_id: str, body: TransitionRequest, principal: PrincipalDep, container: ContainerDep
) -> TransitionResponse:
    result = await container.registry.lifecycle.transition(
        _release_id(release_id),
        body.to,
        TransitionActor.from_principal(principal),
        body.comment,
        trust_tier=body.trust_tier,
        force=body.force,
    )
    return TransitionResponse(
        release=summary(result.release),
        superseded=result.superseded.release_id if result.superseded else None,
        follow_up_failed=list(result.failed_tenants),
    )
