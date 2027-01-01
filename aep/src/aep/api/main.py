import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from aep import __version__
from aep.api.errors import install_error_handlers
from aep.api.middleware import BodyLimitMiddleware, CorrelationMiddleware
from aep.api.ratelimit import RateLimiter
from aep.api.routers import admin, capabilities, conversations, health, me, registry, requests, workflows
from aep.common.settings import Settings, load_settings
from aep.observability.logging import configure_logging
from aep.runtime.container import Container, build_container

# The interactive documentation and the schema are a development aid. Outside dev and test the routes do not
# exist; the schema is still produced in process, from `app.openapi()` (`make console-types`, M11 WP-11.3).
_DOCUMENTED_ENVS = ("dev", "test")


def create_app(container: Container | None = None, *, settings: Settings | None = None) -> FastAPI:
    """Build the application around its composition root (05 §1).

    Without a `container`, one is built from `settings` — which opens no connection. The application owns the
    container either way: its lifespan runs the container's audit writer as a supervised task and, on
    shutdown, flushes it and disposes the pools and the HTTP client. A refused configuration stops start-up
    here, before anything is served.
    """
    settings = container.settings if container is not None else (settings or load_settings())
    settings.validate_for_env()
    configure_logging(settings.log_level)
    container = container or build_container(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            async with asyncio.TaskGroup() as group:
                container.denials.start(group)
                # Repeated policy denials folded (02 §12.5): the event closing each window is written here.
                container.policy_denials.start(group)
                # The running policy bundle, read now and every 30 s, each new revision recorded (04 §4.5).
                container.policy_revision.start(group)
                try:
                    # Inline runs start here (05 §2.2 step 9); leaving the group waits for those still going,
                    # before the writers they audit through are closed below.
                    async with container.background:
                        yield
                finally:
                    container.policy_revision.close()
                    await container.denials.close()  # folds and writes what is pending, then stops
                    await container.policy_denials.close()  # the same for folded policy denials
        finally:
            await container.aclose()

    documented = settings.env in _DOCUMENTED_ENVS
    app = FastAPI(
        title="Agentic enterprise platform",
        version=__version__,
        lifespan=lifespan,
        openapi_url="/openapi.json" if documented else None,
        docs_url="/docs" if documented else None,
        redoc_url="/redoc" if documented else None,
    )
    app.state.container = container
    app.state.settings = settings
    # Built here, not in the container: the limiter is the API's (05 §2.1 step 4) and the container, in the
    # layer below, may not import it. It uses the container's Valkey client and clock.
    app.state.rate_limiter = RateLimiter(container.valkey, container.clock)
    # Outermost last (05 §2.1): correlation, then the body limit. Authentication is a route dependency.
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(CorrelationMiddleware)
    install_error_handlers(app)
    app.include_router(health.router)
    app.include_router(me.router)
    app.include_router(capabilities.router)
    app.include_router(registry.router)
    app.include_router(admin.router)
    app.include_router(requests.router)
    app.include_router(conversations.router)
    app.include_router(workflows.router)
    return app


try:
    app = create_app()
except ValueError as exc:  # SettingsError, or a refusal of validate_for_env(): one line, then stop
    raise SystemExit(f"aep: refusing to start: {exc}") from None
