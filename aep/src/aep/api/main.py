from fastapi import FastAPI

from aep import __version__
from aep.api.errors import install_error_handlers
from aep.api.middleware import CorrelationMiddleware
from aep.api.routers import health
from aep.common.settings import Settings, load_settings
from aep.observability.logging import configure_logging


def create_app(container: object | None = None, *, settings: Settings | None = None) -> FastAPI:
    """Build the application.

    `container` is the composition root (`aep.runtime.container.Container`, WP-1.1); it is typed `object`
    until that module exists. A refused configuration stops start-up here, before anything is served.
    """
    settings = settings or load_settings()
    settings.validate_for_env()
    configure_logging(settings.log_level)
    app = FastAPI(title="Agentic enterprise platform", version=__version__)
    app.state.container = container
    app.state.settings = settings
    app.add_middleware(CorrelationMiddleware)
    install_error_handlers(app)
    app.include_router(health.router)
    return app


try:
    app = create_app()
except ValueError as exc:  # SettingsError, or a refusal of validate_for_env(): one line, then stop
    raise SystemExit(f"aep: refusing to start: {exc}") from None
