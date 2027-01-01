"""`/v1/registry`: submitting a pack release and moving it through its lifecycle (02 §6, 08 §9).

Every route here is an operator's: the permission **and** a subject of the operator tenant (04 §4.7).
`POST /v1/registry/validate` never persists; `POST /v1/registry/releases` validates again with this
deployment's own settings, whatever the first call said. The transition endpoint asks for a recent sign-in and
for the operator plane; the permission each move needs — review, activate, kill switch, or being the
submitter — is the lifecycle's to check, because it depends on the move.

Until WP-8.1 builds the signed archive, a pack travels as `{"files": {"<path>": "<text>"}}`, within the 64 KiB
every body is held to; WP-8.1 replaces it with the multipart bundle and its own limit.
"""

import asyncio
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Response

from aep.api.body import StrictBody, StrictJsonRoute
from aep.api.deps import (
    ContainerDep,
    PrincipalDep,
    require_operator,
    require_operator_any,
    require_recent_sign_in,
)
from aep.common.clock import format_timestamp
from aep.common.errors import PlatformError
from aep.common.ids import is_id
from aep.common.types import ContractModel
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


@router.post("/validate", dependencies=[Depends(require_operator("platform.registry.submit"))])
async def validate_bundle(body: PackFiles, container: ContainerDep) -> ValidationReport:
    bundle = await asyncio.to_thread(load_pack_from_files, body.files)
    return await container.registry.installer.validate(bundle)


@router.post(
    "/releases", status_code=201, dependencies=[Depends(require_operator("platform.registry.submit"))]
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


@router.get("/releases/{release_id}", dependencies=[Depends(require_operator("platform.registry.read"))])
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


@router.post(
    "/releases/{release_id}/transitions",
    dependencies=[
        Depends(
            require_operator_any(
                "platform.registry.submit",
                "platform.registry.review",
                "platform.registry.activate",
                "platform.killswitch",
            )
        ),
        Depends(require_recent_sign_in),
    ],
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
