"""Structured JSON logging. Log identifiers, never content: no tokens, message text, model output or raw
tool arguments (plan rule 15)."""

import logging

import structlog
from structlog.contextvars import bind_contextvars, clear_contextvars


def configure_logging(level: str = "INFO") -> None:
    numeric = logging.getLevelNamesMapping().get(level.upper(), logging.INFO)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(numeric),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=False,
    )


def bind_request(request_id: str, trace_id: str, tenant_id: str | None = None) -> None:
    """Attach the correlation ids to every log line written while this request is handled."""
    bind_contextvars(request_id=request_id, trace_id=trace_id)
    if tenant_id is not None:
        bind_contextvars(tenant_id=tenant_id)


def clear_request() -> None:
    clear_contextvars()
