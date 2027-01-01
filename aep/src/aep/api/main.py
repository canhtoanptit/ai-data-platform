import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from aep import __version__
from aep.api.errors import install_error_handlers
from aep.api.middleware import BodyLimitMiddleware, CorrelationMiddleware
from aep.api.routers import admin, capabilities, health, me, registry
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
                try:
                    yield
                finally:
                    await container.denials.close()  # folds and writes what is pending, then stops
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
    # Outermost last (05 §2.1): correlation, then the body limit. Authentication is a route dependency.
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(CorrelationMiddleware)
    install_error_handlers(app)
    app.include_router(health.router)
    app.include_router(me.router)
    app.include_router(capabilities.router)
    app.include_router(registry.router)
    app.include_router(admin.router)
    return app


try:
    app = create_app()
except ValueError as exc:  # SettingsError, or a refusal of validate_for_env(): one line, then stop
    raise SystemExit(f"aep: refusing to start: {exc}") from None
