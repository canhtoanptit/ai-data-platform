import asyncio
from collections.abc import Awaitable, Callable, Mapping

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from aep.api.body import StrictJsonRoute
from aep.policies.ports import PolicyDecisionPoint
from aep.storage.engine import Engines

router = APIRouter(prefix="/v1/health", tags=["health"], route_class=StrictJsonRoute)

ReadinessCheck = Callable[[], Awaitable[None]]

# A probe that hangs is a dependency that is not ready; the orchestrator's own timeout is not ours to spend.
CHECK_TIMEOUT_S = 2.0


def database_check(engines: Engines) -> ReadinessCheck:
    """The runtime pool can hand out a connection that answers."""

    async def check() -> None:
        async with engines.runtime.connect() as conn:
            await conn.execute(text("select 1"))

    return check


def policy_check(pdp: PolicyDecisionPoint) -> ReadinessCheck:
    """The policy decision point serves a bundle: it names the revision it has loaded (04 §4.5). An engine
    that is unreachable, or up with no bundle — `data.aep.meta.revision` undefined — is not ready: nothing it
    would decide could be given."""

    async def check() -> None:
        await pdp.revision()

    return check


def _checks(app: FastAPI) -> Mapping[str, ReadinessCheck]:
    # The checks live on the application so that a test can replace them; by default they are built once,
    # on the container's pools and decision point — the ones the requests use. The registry cache joins here
    # with the work package that adds it.
    checks: Mapping[str, ReadinessCheck] | None = getattr(app.state, "readiness_checks", None)
    if checks is None:
        container = app.state.container
        checks = {"database": database_check(container.engines), "policy": policy_check(container.policy.pdp)}
        app.state.readiness_checks = checks
    return checks


async def _run(check: ReadinessCheck) -> dict[str, str]:
    try:
        async with asyncio.timeout(CHECK_TIMEOUT_S):
            await check()
    except Exception as exc:
        # The class name only: an exception message can carry a host, a user or a connection string.
        return {"status": "unavailable", "error": type(exc).__name__}
    return {"status": "ok"}


@router.get("/live")
async def live() -> dict[str, str]:
    """Answers whenever the process is serving."""
    return {"status": "ok"}


@router.get("/ready")
async def ready(request: Request) -> JSONResponse:
    """`200` when every dependency is usable, else `503`, with a report per dependency (02 §7)."""
    checks = _checks(request.app)
    names = list(checks)
    results = await asyncio.gather(*(_run(checks[name]) for name in names))
    report = dict(zip(names, results, strict=True))
    ok = all(result["status"] == "ok" for result in results)
    return JSONResponse(
        {"status": "ok" if ok else "unavailable", "dependencies": report},
        status_code=200 if ok else 503,
    )
